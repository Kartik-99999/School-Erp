"""Session-security regression tests (G04): live token validation, refresh
rotation/reuse, password policy, and privileged MFA. DB-backed; auto-skips
without Postgres."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "S3ssion!Pass"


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
        pytest.skip("DB not reachable for session-security tests")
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
async def env(owner_session):
    """One school + admin + student users with known passwords."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school_id = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active')"
                " RETURNING id"
            ),
            {"n": f"SES {suf}", "s": f"ses-{suf}"},
        )
    ).scalar()
    roles = {}
    for rname in ("School Admin", "Student"):
        roles[rname] = (
            await s.execute(
                text("INSERT INTO roles (school_id, name) VALUES (:s, :n) RETURNING id"),
                {"s": school_id, "n": rname},
            )
        ).scalar()
    users = {}
    for tag, role in (("adm", "School Admin"), ("stu", "Student")):
        users[tag] = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {
                    "s": school_id,
                    "e": f"{tag}-{suf}@x.com",
                    "p": get_password_hash(PW),
                    "r": roles[role],
                },
            )
        ).scalar()
    await s.commit()
    data = {
        "school": str(school_id),
        "sub": f"ses-{suf}",
        "adm": f"adm-{suf}@x.com",
        "stu": f"stu-{suf}@x.com",
        "adm_id": str(users["adm"]),
        "stu_id": str(users["stu"]),
        "admin_role": str(roles["School Admin"]),
        "student_role": str(roles["Student"]),
    }
    try:
        yield data
    finally:
        await s.execute(
            text("DELETE FROM refresh_tokens WHERE user_id IN (:a, :u)"),
            {"a": users["adm"], "u": users["stu"]},
        )
        await s.execute(
            text("DELETE FROM two_factor_secrets WHERE user_id IN (:a, :u)"),
            {"a": users["adm"], "u": users["stu"]},
        )
        await s.execute(
            text("DELETE FROM two_factor_recovery_codes WHERE user_id IN (:a, :u)"),
            {"a": users["adm"], "u": users["stu"]},
        )
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school_id})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school_id})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school_id})
        await s.commit()


async def _login(ac, email, password):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


async def test_access_token_dies_on_password_change(env, ac, owner_session):
    body = await _login(ac, env["stu"], PW)
    h = {"Authorization": f"Bearer {body['access_token']}"}
    assert (await ac.get(f"{API}/students/me", headers=h)).status_code in (200, 404)
    r = await ac.post(
        f"{API}/auth/change-password",
        headers=h,
        json={"current_password": PW, "new_password": "Br4nd!NewPass"},
    )
    assert r.status_code == 200, r.text
    # The pre-change access token is dead at next use (tv bumped)...
    assert (await ac.get(f"{API}/students/me", headers=h)).status_code == 401
    # ...as is the pre-change refresh token (revoked).
    assert (
        await ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]})
    ).status_code == 401
    # The new password logs in fine.
    body2 = await _login(ac, env["stu"], "Br4nd!NewPass")
    h2 = {"Authorization": f"Bearer {body2['access_token']}"}
    assert (await ac.get(f"{API}/students/me", headers=h2)).status_code in (200, 404)


async def test_access_token_dies_on_deactivation_and_role_change(env, ac, owner_session):
    body = await _login(ac, env["stu"], PW)
    h = {"Authorization": f"Bearer {body['access_token']}"}
    assert (await ac.get(f"{API}/academic-years", headers=h)).status_code == 200
    # Deactivate out-of-band: the outstanding token dies immediately.
    await owner_session.execute(
        text("UPDATE users SET is_active = FALSE WHERE id = CAST(:u AS uuid)"),
        {"u": env["stu_id"]},
    )
    await owner_session.commit()
    assert (await ac.get(f"{API}/academic-years", headers=h)).status_code == 401
    # Reactivate but switch role: still dead (role claim now stale).
    await owner_session.execute(
        text(
            "UPDATE users SET is_active = TRUE, role_id = CAST(:r AS uuid)"
            " WHERE id = CAST(:u AS uuid)"
        ),
        {"u": env["stu_id"], "r": env["admin_role"]},
    )
    await owner_session.commit()
    assert (await ac.get(f"{API}/academic-years", headers=h)).status_code == 401
    # A fresh login mints the new role and works.
    body2 = await _login(ac, env["stu"], PW)
    assert body2["role"] == "School Admin"
    h2 = {"Authorization": f"Bearer {body2['access_token']}"}
    assert (await ac.get(f"{API}/academic-years", headers=h2)).status_code == 200


async def test_refresh_rotation_reuse_grace_and_theft(env, ac, owner_session):
    body = await _login(ac, env["stu"], PW)
    r1 = await ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert r1.status_code == 200, r1.text
    fresh = r1.json()["refresh_token"]
    # Immediate replay of the rotated token: 401, but the family survives
    # (benign concurrent-refresh race inside the grace window).
    assert (
        await ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]})
    ).status_code == 401
    r2 = await ac.post(f"{API}/auth/refresh", json={"refresh_token": fresh})
    assert r2.status_code == 200, r2.text
    fresh2 = r2.json()["refresh_token"]
    # Age the rotated token past the grace window, then replay: theft response —
    # the whole family burns (fresh2 dies too) and an audit row lands.
    old = datetime.now(timezone.utc) - timedelta(minutes=5)
    await owner_session.execute(
        text(
            "UPDATE refresh_tokens SET revoked_at = :t WHERE revoked_at IS NOT NULL"
            " AND user_id = (SELECT id FROM users WHERE email = :e)"
        ),
        {"t": old, "e": env["stu"]},
    )
    await owner_session.commit()
    assert (
        await ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]})
    ).status_code == 401
    assert (await ac.post(f"{API}/auth/refresh", json={"refresh_token": fresh2})).status_code == 401
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE action = 'auth.refresh_reuse_detected'")
        )
    ).scalar()
    assert n >= 1


async def test_concurrent_refresh_single_winner(env, ac):
    body = await _login(ac, env["stu"], PW)
    results = await asyncio.gather(
        ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]}),
        ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]}),
    )
    codes = sorted(r.status_code for r in results)
    assert codes == [200, 401], codes
    winner = next(r.json() for r in results if r.status_code == 200)
    # The loser's 401 fell inside the grace window, so the family survives and
    # the winner's new token keeps working.
    r = await ac.post(f"{API}/auth/refresh", json={"refresh_token": winner["refresh_token"]})
    assert r.status_code == 200, r.text


async def test_password_policy_consistent(env, ac):
    body = await _login(ac, env["stu"], PW)
    h = {"Authorization": f"Bearer {body['access_token']}"}
    # Too short / too long rejected everywhere with the same message shape.
    r = await ac.post(
        f"{API}/auth/change-password",
        headers=h,
        json={"current_password": PW, "new_password": "short7!"},
    )
    assert r.status_code == 400 and "between 8 and 128" in r.text
    r = await ac.post(
        f"{API}/auth/change-password",
        headers=h,
        json={"current_password": PW, "new_password": "x" * 73},
    )
    assert r.status_code == 200, r.text  # S04: 73 chars valid under Argon2id
    # Password change killed the old access token (tv bump) — re-login.
    h = {"Authorization": f"Bearer {(await _login(ac, env['stu'], 'x' * 73))['access_token']}"}
    r = await ac.post(
        f"{API}/auth/change-password",
        headers=h,
        json={"current_password": "x" * 73, "new_password": "y" * 129},
    )
    assert r.status_code == 400 and "between 8 and 128" in r.text
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": "x", "new_password": "123"}
    )
    assert r.status_code == 400 and "between 8 and 128" in r.text
    r = await ac.post(
        "/api/v1/schools/signup",
        json={
            "school_name": "Pw School",
            "subdomain": f"pw-{uuid.uuid4().hex[:8]}",
            "admin_name": "X",
            "admin_email": "pw@x.com",
            "admin_password": "short7!",
        },
    )
    assert r.status_code == 400 and "between 8 and 128" in r.text


async def test_mfa_token_cannot_call_apis(env, ac, owner_session):
    from app.core import twofa
    from app.core.jwt import create_mfa_token

    body = await _login(ac, env["adm"], PW)
    h = {"Authorization": f"Bearer {body['access_token']}"}
    # Enroll TOTP so login yields an MFA challenge token.
    r = await ac.post(f"{API}/auth/2fa/setup", headers=h)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = await ac.post(
        f"{API}/auth/2fa/enable", headers=h, json={"code": twofa.current_code(secret)}
    )
    assert r.status_code == 200, r.text
    r = await ac.post(f"{API}/auth/login", data={"username": env["adm"], "password": PW})
    assert r.json().get("requires_2fa") is True
    mfa_h = {"Authorization": f"Bearer {r.json()['mfa_token']}"}
    # Purpose enforcement: the MFA credential is not an access token...
    assert (await ac.get(f"{API}/academic-years", headers=mfa_h)).status_code == 401
    # ...and a *challenge* token is not a *setup* ticket either (S01-AUTH-F1):
    # /setup accepts access tokens or setup tickets, never challenge tokens.
    assert (await ac.post(f"{API}/auth/2fa/setup", headers=mfa_h)).status_code == 401
    assert (
        create_mfa_token("u", token_version=0, role="Teacher") is not None
    )  # helper import sanity


async def test_admin_mfa_requirement_and_enrollment(env, ac, owner_session, monkeypatch):
    monkeypatch.setattr(settings, "REQUIRE_ADMIN_MFA", True)
    # Admin without TOTP gets a setup ticket instead of tokens...
    r = await ac.post(f"{API}/auth/login", data={"username": env["adm"], "password": PW})
    assert r.json().get("requires_2fa_setup") is True, r.text
    ticket = {"Authorization": f"Bearer {r.json()['mfa_token']}"}
    # ...enrolls with that ticket (no access token exists yet)...
    from app.core import twofa

    r = await ac.post(f"{API}/auth/2fa/setup", headers=ticket)
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = await ac.post(
        f"{API}/auth/2fa/enable", headers=ticket, json={"code": twofa.current_code(secret)}
    )
    assert r.status_code == 200, r.text
    # ...and now logs in through the normal TOTP challenge (next-step code:
    # the enable step is consumed by the S07 replay guard).
    r = await ac.post(f"{API}/auth/login", data={"username": env["adm"], "password": PW})
    assert r.json().get("requires_2fa") is True, r.text
    r = await ac.post(
        f"{API}/auth/2fa/verify",
        json={"mfa_token": r.json()["mfa_token"], "code": twofa.code_for_step(secret, 1)},
    )
    assert r.status_code == 200 and r.json().get("access_token"), r.text
    # Non-admins are unaffected by the flag.
    r = await ac.post(f"{API}/auth/login", data={"username": env["stu"], "password": PW})
    assert r.json().get("access_token"), r.text


async def test_admin_login_without_mfa_by_default(env, ac):
    assert settings.REQUIRE_ADMIN_MFA is None  # tri-state (S07)
    assert settings.require_admin_mfa is False  # non-production default
    r = await ac.post(f"{API}/auth/login", data={"username": env["adm"], "password": PW})
    assert r.json().get("access_token"), r.text


def test_admin_mfa_required_in_production_unless_overridden(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.delenv("REQUIRE_ADMIN_MFA", raising=False)
    assert Settings().require_admin_mfa is True
    monkeypatch.setenv("REQUIRE_ADMIN_MFA", "false")
    assert Settings().require_admin_mfa is False
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("REQUIRE_ADMIN_MFA", raising=False)
    assert Settings().require_admin_mfa is False


async def test_logout_idempotent_and_kills_refresh(env, ac):
    """S17: logout revokes the refresh token; repeats and garbage are still
    200 (no oracle, no crash); the token no longer refreshes."""
    body = await _login(ac, env["stu"], PW)
    rt = body["refresh_token"]
    assert (await ac.post(f"{API}/auth/logout", json={"refresh_token": rt})).status_code == 200
    assert (await ac.post(f"{API}/auth/logout", json={"refresh_token": rt})).status_code == 200
    assert (
        await ac.post(f"{API}/auth/logout", json={"refresh_token": "garbage-token"})
    ).status_code == 200
    assert (await ac.post(f"{API}/auth/refresh", json={"refresh_token": rt})).status_code == 401


async def test_refresh_family_cap_set_and_inherited(env, ac, owner_session):
    """S01-F6: login starts a ~30-day family; rotations inherit the same cap."""
    body = await _login(ac, env["stu"], PW)
    cap0 = (
        await owner_session.execute(
            text(
                "SELECT family_expires_at FROM refresh_tokens WHERE revoked_at IS NULL"
                " AND user_id = (SELECT id FROM users WHERE email = :e)"
            ),
            {"e": env["stu"]},
        )
    ).scalar()
    assert cap0 is not None
    assert cap0 > datetime.now(timezone.utc) + timedelta(days=29)
    r = await ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert r.status_code == 200, r.text
    cap1 = (
        await owner_session.execute(
            text(
                "SELECT family_expires_at FROM refresh_tokens WHERE revoked_at IS NULL"
                " AND user_id = (SELECT id FROM users WHERE email = :e)"
            ),
            {"e": env["stu"]},
        )
    ).scalar()
    assert cap1 == cap0  # rotation must not extend the family


async def test_refresh_family_expiry_forces_relogin(env, ac, owner_session):
    """S01-F6: an expired family cap 401s even with a live refresh token."""
    body = await _login(ac, env["stu"], PW)
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    await owner_session.execute(
        text(
            "UPDATE refresh_tokens SET family_expires_at = :t"
            " WHERE revoked_at IS NULL"
            " AND user_id = (SELECT id FROM users WHERE email = :e)"
        ),
        {"t": past, "e": env["stu"]},
    )
    await owner_session.commit()
    r = await ac.post(f"{API}/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert r.status_code == 401, r.text
    assert "log in again" in r.json()["detail"]


def test_production_requires_rs256(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("JWT_ALGORITHM", "HS256")
    try:
        Settings()
    except ValueError as e:
        assert "RS256" in str(e)
    else:
        raise AssertionError("production + HS256 must fail settings validation")
