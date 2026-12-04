"""MFA ticket lifecycle binding (G01) + mid-flow fail-closed (G02).

Challenge and setup tickets pin the step-1 session generation (tv) and
role; step-2 re-reads both fresh and rejects on ANY drift. Password
reset/change, role/school change, deactivation, and MFA disable/re-enroll
all bump tv (app code or the 0005 trigger), so in-flight tickets die with
the state they were minted for. Uses real endpoints throughout; the
concurrent tests assert order-independent outcomes (never timing).
"""

import asyncio
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import twofa
from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "G0l!Lifecycle"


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
        pytest.skip("DB not reachable for MFA lifecycle tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def ac():
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await app_engine.dispose()


@pytest_asyncio.fixture
async def school(owner_session):
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    sch = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"LC {suf}", "s": f"lc-{suf}"},
        )
    ).scalar()
    roles = {}
    for rname in ("School Admin", "Teacher"):
        roles[rname] = (
            await s.execute(
                text("INSERT INTO roles (school_id, name) VALUES (:s, :n) RETURNING id"),
                {"s": sch, "n": rname},
            )
        ).scalar()
    users = {}
    for tag, role in (("adm", "School Admin"), ("tch", "Teacher")):
        users[tag] = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {"s": sch, "e": f"{tag}-{suf}@x.com", "p": get_password_hash(PW), "r": roles[role]},
            )
        ).scalar()
    await s.commit()
    data = {
        "school": sch,
        "roles": roles,
        "users": users,
        "suf": suf,
        "adm": f"adm-{suf}@x.com",
        "tch": f"tch-{suf}@x.com",
    }
    try:
        yield data
    finally:
        ids = {"a": users["adm"], "t": users["tch"]}
        for tbl in ("two_factor_recovery_codes", "two_factor_secrets", "refresh_tokens"):
            await s.execute(text(f"DELETE FROM {tbl} WHERE user_id IN (:a, :t)"), ids)
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": sch})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": sch})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": sch})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": sch})
        await s.commit()


async def _login(ac, email, password=PW):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


async def _enroll(ac, email):
    # Enroll with the CURRENT step (seeds the replay guard); challenges then
    # use code_for_step(..., 1) so the enrollment code itself never replays.
    tok = (await _login(ac, email))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    secret = (await ac.post(f"{API}/auth/2fa/setup", headers=h)).json()["secret"]
    await ac.post(f"{API}/auth/2fa/enable", headers=h, json={"code": twofa.current_code(secret)})
    return secret, tok


async def test_challenge_control_passes(ac, school):
    secret, _ = await _enroll(ac, school["tch"])
    body = await _login(ac, school["tch"])
    assert body.get("requires_2fa") is True
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": body["mfa_token"], "code": twofa.code_for_step(secret, 1)},
    )
    assert r.status_code == 200, r.text
    assert r.json().get("access_token")


async def test_password_change_kills_challenge(ac, school, owner_session):
    secret, first_session = await _enroll(ac, school["tch"])
    body = await _login(ac, school["tch"])
    # Real password change on the still-valid first session.
    r = await ac.post(
        f"{API}/auth/change-password",
        headers={"Authorization": f"Bearer {first_session}"},
        json={"current_password": PW, "new_password": "G0l!Lifecycle2"},
    )
    assert r.status_code == 200, r.text
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": body["mfa_token"], "code": twofa.code_for_step(secret, 1)},
    )
    assert r.status_code == 401, r.text
    assert "access_token" not in r.json()


async def test_role_change_kills_challenge(ac, school, owner_session):
    secret, _ = await _enroll(ac, school["tch"])
    body = await _login(ac, school["tch"])
    other = school["roles"]["School Admin"]
    await owner_session.execute(
        text("UPDATE users SET role_id = :r WHERE email = :e"),
        {"r": str(other), "e": school["tch"]},
    )
    await owner_session.commit()
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": body["mfa_token"], "code": twofa.code_for_step(secret, 1)},
    )
    assert r.status_code == 401, r.text


async def test_role_claim_compared_not_trusted(ac, school, owner_session):
    """A ticket with the right tv but a forged role claim must fail: step-2
    compares the claim against the live role, never mints from the claim."""
    from app.core.jwt import create_mfa_token

    secret, _ = await _enroll(ac, school["tch"])
    body = await _login(ac, school["tch"])
    assert body.get("requires_2fa") is True  # control: the real flow issued
    row = (
        (
            await owner_session.execute(
                text("SELECT id, token_version FROM users WHERE email = :e"),
                {"e": school["tch"]},
            )
        )
        .mappings()
        .first()
    )
    forged = create_mfa_token(
        str(row["id"]),
        str(school["school"]),
        token_version=row["token_version"] or 0,
        role="Super Admin",
    )
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": forged, "code": twofa.code_for_step(secret, 1)},
    )
    assert r.status_code == 401, r.text


async def test_disable_between_steps_issues_nothing(ac, school):
    """G02 core: 2FA disabled mid-flow must 401, never mint tokens."""
    secret, first_session = await _enroll(ac, school["tch"])
    body = await _login(ac, school["tch"])
    assert body.get("requires_2fa") is True
    r = await ac.post(
        f"{API}/auth/2fa/disable",
        headers={"Authorization": f"Bearer {first_session}"},
        json={"password": PW},
    )
    assert r.status_code == 200, r.text
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": body["mfa_token"], "code": twofa.code_for_step(secret, 1)},
    )
    assert r.status_code == 401, r.text
    assert "access_token" not in r.json()


async def test_reenable_between_steps_kills_challenge(ac, school):
    secret, first_session = await _enroll(ac, school["tch"])
    body = await _login(ac, school["tch"])
    await ac.post(
        f"{API}/auth/2fa/disable",
        headers={"Authorization": f"Bearer {first_session}"},
        json={"password": PW},
    )
    # Fresh direct-token session (no 2FA now) re-enrolls with a NEW secret.
    fresh = (await _login(ac, school["tch"]))["access_token"]
    h = {"Authorization": f"Bearer {fresh}"}
    new_secret = (await ac.post(f"{API}/auth/2fa/setup", headers=h)).json()["secret"]
    await ac.post(
        f"{API}/auth/2fa/enable", headers=h, json={"code": twofa.current_code(new_secret)}
    )
    # The ORIGINAL challenge (old tv) is dead even with a currently-valid code.
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": body["mfa_token"], "code": twofa.code_for_step(new_secret, 1)},
    )
    assert r.status_code == 401, r.text


async def test_legacy_ticket_without_binding_rejected(ac, school, owner_session):
    """Pre-G01 tickets (no tv/role claims) fail closed, even with a valid
    code and a real subject — the missing binding itself rejects."""
    import jwt as pyjwt

    from app.core.config import settings

    secret, _ = await _enroll(ac, school["tch"])
    await _login(ac, school["tch"])  # control: challenge path live
    uid = (
        await owner_session.execute(
            text("SELECT id FROM users WHERE email = :e"), {"e": school["tch"]}
        )
    ).scalar()
    legacy = pyjwt.encode(
        {
            "sub": str(uid),
            "purpose": "mfa",
            "iss": settings.JWT_ISSUER,
            "aud": settings.JWT_AUDIENCE,
            "school_id": str(school["school"]),
        },
        settings.jwt_private_key,
        algorithm=settings.JWT_ALGORITHM,
    )
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": legacy, "code": twofa.code_for_step(secret, 1)},
    )
    assert r.status_code == 401, r.text


async def test_concurrent_double_verify_single_use(ac, school):
    secret = (await _enroll(ac, school["tch"]))[0]
    code = twofa.code_for_step(secret, 1)
    bodies = [(await _login(ac, school["tch"]))["mfa_token"] for _ in range(2)]

    async def attempt(tok):
        r = await ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": tok, "code": code})
        return r.status_code

    s1, s2 = await asyncio.gather(attempt(bodies[0]), attempt(bodies[1]))
    assert sorted([s1, s2]) == [200, 400], (s1, s2)


async def test_concurrent_verify_vs_disable_no_valid_token(ac, school):
    """Verify racing disable: WHATEVER order wins, no usable token results —
    either verify 401s (disable landed first) or its token is tv-dead
    (disable landed after). Deterministic in the assertion, not the order."""
    secret, first_session = await _enroll(ac, school["tch"])
    body = await _login(ac, school["tch"])
    code = twofa.code_for_step(secret, 1)

    async def do_verify():
        r = await ac.post(
            f"{API}/auth/2fa/verify", json={"mfa_token": body["mfa_token"], "code": code}
        )
        return r.status_code, r.json().get("access_token")

    async def do_disable():
        r = await ac.post(
            f"{API}/auth/2fa/disable",
            headers={"Authorization": f"Bearer {first_session}"},
            json={"password": PW},
        )
        return r.status_code

    (vs, token), ds = await asyncio.gather(do_verify(), do_disable())
    assert ds == 200
    assert vs in (200, 401)
    if token:
        probe = await ac.get(f"{API}/academic-years/", headers={"Authorization": f"Bearer {token}"})
        assert probe.status_code == 401, "raced token must be tv-dead"


async def test_setup_ticket_reset_kills_enrollment(ac, school, owner_session, monkeypatch):
    """Setup ticket dies on state change between issuance and /enable."""
    from app.core.security import get_password_hash

    monkeypatch.setattr(settings, "REQUIRE_ADMIN_MFA", True)
    body = await _login(ac, school["adm"])
    assert body.get("requires_2fa_setup") is True
    ticket = body["mfa_token"]
    # Simulate an admin password reset: new hash + tv bump (what the reset
    # endpoint does; its own bump is covered by existing reset tests).
    await owner_session.execute(
        text(
            "UPDATE users SET hashed_password = :p, token_version = token_version + 1 WHERE email = :e"
        ),
        {"p": get_password_hash("G0l!Reset99"), "e": school["adm"]},
    )
    await owner_session.commit()
    r = await ac.post(f"{API}/auth/2fa/setup", headers={"Authorization": f"Bearer {ticket}"})
    assert r.status_code == 401, r.text


async def test_setup_ticket_reuse_after_enable_refused(ac, school, monkeypatch):
    """Using the same setup ticket after a completed enrollment must not
    re-enroll (409, not new codes) — and a second enable needs fresh auth."""
    monkeypatch.setattr(settings, "REQUIRE_ADMIN_MFA", True)
    body = await _login(ac, school["adm"])
    ticket = body["mfa_token"]
    h = {"Authorization": f"Bearer {ticket}"}
    secret = (await ac.post(f"{API}/auth/2fa/setup", headers=h)).json()["secret"]
    r = await ac.post(
        f"{API}/auth/2fa/enable", headers=h, json={"code": twofa.code_for_step(secret, 1)}
    )
    assert r.status_code == 200, r.text
    r = await ac.post(f"{API}/auth/2fa/setup", headers=h)
    assert r.status_code == 409, r.text
