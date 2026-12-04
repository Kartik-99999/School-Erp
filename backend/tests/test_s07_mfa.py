"""S07 privileged-MFA tests: TOTP replay rejection, single-use races,
controlled admin recovery, expired challenges, and the production gate."""

import asyncio
import time
import uuid

import pyotp
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import twofa
from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "Mfa!S07test"


def test_matched_step_unit(monkeypatch):
    secret = twofa.generate_secret()
    assert isinstance(twofa.totp_matched_step(secret, twofa.current_code(secret)), int)
    assert twofa.totp_matched_step(secret, "not-a-code") is None
    assert twofa.totp_matched_step("", twofa.current_code(secret)) is None
    # Frozen clock: ±1 steps match, ±2 do not — deterministically.
    frozen = 1_760_000_000
    monkeypatch.setattr(time, "time", lambda: frozen)
    base = frozen // 30
    assert twofa.totp_matched_step(secret, pyotp.TOTP(secret).at((base - 1) * 30)) == base - 1
    assert twofa.totp_matched_step(secret, pyotp.TOTP(secret).at((base + 1) * 30)) == base + 1
    assert twofa.totp_matched_step(secret, pyotp.TOTP(secret).at((base - 2) * 30)) is None
    assert twofa.totp_matched_step(secret, pyotp.TOTP(secret).at((base + 2) * 30)) is None


async def _reachable(uri: str) -> bool:
    eng = create_async_engine(uri)
    try:
        async with eng.connect() as c:
            await c.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def owner_session():
    uri = settings.async_database_uri
    if not await _reachable(uri):
        pytest.skip("DB not reachable for S07 tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def ac():
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=True
    ) as client:
        yield client
    await app_engine.dispose()


@pytest_asyncio.fixture
async def mfa(owner_session):
    """School + admin/teacher/student users with known passwords."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"MFA {suf}", "s": f"mfa-{suf}"},
        )
    ).scalar()
    roles = {}
    for rname in ("School Admin", "Teacher", "Student"):
        roles[rname] = (
            await s.execute(
                text("INSERT INTO roles (school_id, name) VALUES (:s, :n) RETURNING id"),
                {"s": school, "n": rname},
            )
        ).scalar()
    users = {}
    for tag, role in (
        ("adm", "School Admin"),
        ("adm2", "School Admin"),
        ("tch", "Teacher"),
        ("stu", "Student"),
    ):
        users[tag] = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {
                    "s": school,
                    "e": f"{tag}-{suf}@x.com",
                    "p": get_password_hash(PW),
                    "r": roles[role],
                },
            )
        ).scalar()
    await s.commit()
    data = {
        "school": str(school),
        "adm": f"adm-{suf}@x.com",
        "adm2_id": str(users["adm2"]),
        "tch": f"tch-{suf}@x.com",
        "stu": f"stu-{suf}@x.com",
        "tch_id": str(users["tch"]),
        "stu_id": str(users["stu"]),
    }
    try:
        yield data
    finally:
        await s.execute(
            text("DELETE FROM two_factor_recovery_codes WHERE user_id IN (:a, :t, :u)"),
            {"a": users["adm"], "t": users["tch"], "u": users["stu"]},
        )
        await s.execute(
            text("DELETE FROM two_factor_secrets WHERE user_id IN (:a, :t, :u)"),
            {"a": users["adm"], "t": users["tch"], "u": users["stu"]},
        )
        await s.execute(
            text("DELETE FROM refresh_tokens WHERE user_id IN (:a, :t, :u)"),
            {"a": users["adm"], "t": users["tch"], "u": users["stu"]},
        )
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def _login(ac, email, password=PW):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


async def _enroll(ac, email):
    """Enroll TOTP for a user; returns (secret, recovery_codes)."""
    tok = (await _login(ac, email))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    secret = (await ac.post(f"{API}/auth/2fa/setup", headers=h)).json()["secret"]
    codes = (
        await ac.post(
            f"{API}/auth/2fa/enable", headers=h, json={"code": twofa.current_code(secret)}
        )
    ).json()["recovery_codes"]
    return secret, codes


async def test_totp_replay_rejected(mfa, ac):
    secret, _ = await _enroll(ac, mfa["tch"])
    code = twofa.code_for_step(secret, 1)
    tok1 = (await _login(ac, mfa["tch"]))["mfa_token"]
    r = await ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": tok1, "code": code})
    assert r.status_code == 200, r.text
    # Same code on a FRESH challenge: consumed step, same generic 400.
    tok2 = (await _login(ac, mfa["tch"]))["mfa_token"]
    r = await ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": tok2, "code": code})
    assert r.status_code == 400, r.text
    assert "Invalid 2FA code" in r.json()["detail"]


async def test_concurrent_recovery_code_single_use(mfa, ac, owner_session):
    _, codes = await _enroll(ac, mfa["tch"])
    tok = (await _login(ac, mfa["tch"]))["mfa_token"]
    results = await asyncio.gather(
        ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": tok, "code": codes[0]}),
        ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": tok, "code": codes[0]}),
    )
    assert sorted(r.status_code for r in results) == [200, 400]
    n = (
        await owner_session.execute(
            text(
                "SELECT count(*) FROM two_factor_recovery_codes"
                " WHERE code_hash = :h AND used_at IS NOT NULL"
            ),
            {"h": twofa.hash_recovery_code(codes[0])},
        )
    ).scalar()
    assert n == 1


async def test_concurrent_totp_single_use(mfa, ac):
    secret, _ = await _enroll(ac, mfa["tch"])
    code = twofa.code_for_step(secret, 1)
    tok = (await _login(ac, mfa["tch"]))["mfa_token"]
    results = await asyncio.gather(
        ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": tok, "code": code}),
        ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": tok, "code": code}),
    )
    assert sorted(r.status_code for r in results) == [200, 400]


async def test_expired_mfa_session_rejected(mfa, ac):
    from datetime import datetime, timedelta, timezone

    import jwt

    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    forged = jwt.encode(
        {
            "exp": past,
            "iss": settings.JWT_ISSUER,
            "aud": settings.JWT_AUDIENCE,
            "sub": mfa["tch_id"],
            "purpose": "mfa",
            "school_id": mfa["school"],
        },
        settings.jwt_private_key,
        algorithm=settings.JWT_ALGORITHM,
    )
    r = await ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": forged, "code": "123456"})
    assert r.status_code == 401, r.text


async def test_admin_reset_recovers_locked_account(mfa, ac, owner_session):
    secret, _ = await _enroll(ac, mfa["tch"])
    # Teacher's session dies with the reset: capture a token first.
    tok = (await _login(ac, mfa["tch"]))["mfa_token"]
    good = (
        await ac.post(
            f"{API}/auth/2fa/verify",
            json={"mfa_token": tok, "code": twofa.code_for_step(secret, 1)},
        )
    ).json()["access_token"]
    h_teacher = {"Authorization": f"Bearer {good}"}
    assert (await ac.get(f"{API}/academic-years", headers=h_teacher)).status_code == 200

    adm_tok = (await _login(ac, mfa["adm"]))["access_token"]
    h_adm = {"Authorization": f"Bearer {adm_tok}"}
    # Wrong requester password blocks the reset.
    r = await ac.post(
        f"{API}/auth/2fa/admin-reset",
        headers=h_adm,
        json={"user_id": mfa["tch_id"], "password": "Wrong!Pass1"},
    )
    assert r.status_code == 400, r.text
    r = await ac.post(
        f"{API}/auth/2fa/admin-reset",
        headers=h_adm,
        json={"user_id": mfa["tch_id"], "password": PW},
    )
    assert r.status_code == 200, r.text
    # Target logs in password-only again; old token is dead (tv bump).
    assert (await _login(ac, mfa["tch"])).get("access_token")
    assert (await ac.get(f"{API}/academic-years", headers=h_teacher)).status_code == 401
    n = (
        await owner_session.execute(
            text(
                "SELECT count(*) FROM audit_logs WHERE action = 'auth.2fa_admin_reset'"
                " AND school_id = CAST(:s AS uuid)"
            ),
            {"s": mfa["school"]},
        )
    ).scalar()
    assert n == 1


async def test_admin_reset_hierarchy(mfa, ac):
    tch_tok = (await _login(ac, mfa["tch"]))["access_token"]
    h_tch = {"Authorization": f"Bearer {tch_tok}"}
    # Non-admins cannot reset anyone.
    r = await ac.post(
        f"{API}/auth/2fa/admin-reset",
        headers=h_tch,
        json={"user_id": mfa["stu_id"], "password": PW},
    )
    assert r.status_code == 403, r.text
    adm_tok = (await _login(ac, mfa["adm"]))["access_token"]
    h_adm = {"Authorization": f"Bearer {adm_tok}"}
    # Unknown users 404 (no enumeration beyond the caller's school).
    r = await ac.post(
        f"{API}/auth/2fa/admin-reset",
        headers=h_adm,
        json={"user_id": str(uuid.uuid4()), "password": PW},
    )
    assert r.status_code == 404, r.text
    # A School Admin cannot strip a peer admin's second factor.
    r = await ac.post(
        f"{API}/auth/2fa/admin-reset",
        headers=h_adm,
        json={"user_id": mfa["adm2_id"], "password": PW},
    )
    assert r.status_code == 403, r.text
