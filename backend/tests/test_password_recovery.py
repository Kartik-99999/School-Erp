"""Password-recovery flow tests (G15): forgot-password scoping, reset-confirm
single-use/expiry, and post-reset session invalidation. DB-backed."""

import re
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
PW = "R3cov3ry!Pass"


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
        pytest.skip("DB not reachable for recovery tests")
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
async def env(owner_session, monkeypatch):
    """School + user; captures outbound reset emails instead of sending."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"R {suf}", "s": f"rec-{suf}"},
        )
    ).scalar()
    role = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Student') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    user = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": school, "e": f"r-{suf}@x.com", "p": get_password_hash(PW), "r": role},
        )
    ).scalar()
    await s.commit()
    sent = []
    import app.api.v1.endpoints.auth as authmod

    monkeypatch.setattr(
        authmod, "send_email", lambda to, subject, body: sent.append((to, subject, body))
    )
    try:
        yield {
            "school": str(school),
            "sub": f"rec-{suf}",
            "email": f"r-{suf}@x.com",
            "uid": str(user),
            "sent": sent,
        }
    finally:
        await s.execute(text("DELETE FROM password_reset_tokens WHERE user_id = :u"), {"u": user})
        await s.execute(text("DELETE FROM refresh_tokens WHERE user_id = :u"), {"u": user})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": user})
        await s.execute(text("DELETE FROM roles WHERE id = :r"), {"r": role})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


def _raw_token(sent):
    m = re.search(r"token=([A-Za-z0-9_-]+)", sent[0][2])
    assert m, sent
    return m.group(1)


async def test_forgot_always_succeeds_but_only_emails_real_users(env, ac):
    r = await ac.post(f"{API}/auth/forgot-password", json={"email": env["email"]})
    assert r.status_code == 200
    assert len(env["sent"]) == 1 and env["sent"][0][0] == env["email"]
    # Unknown email: identical response, no email, no token row.
    r = await ac.post(f"{API}/auth/forgot-password", json={"email": "nobody@x.com"})
    assert r.status_code == 200
    assert len(env["sent"]) == 1


async def test_forgot_subdomain_scoping(env, ac):
    r = await ac.post(
        f"{API}/auth/forgot-password",
        json={"email": env["email"], "subdomain": env["sub"]},
    )
    assert r.status_code == 200 and len(env["sent"]) == 1
    # Right email, wrong tenant: silent no-op (no user enumeration).
    r = await ac.post(
        f"{API}/auth/forgot-password",
        json={"email": env["email"], "subdomain": "other-school"},
    )
    assert r.status_code == 200 and len(env["sent"]) == 1


async def test_reset_confirm_single_use_expiry_and_policy(env, ac, owner_session):
    await ac.post(f"{API}/auth/forgot-password", json={"email": env["email"]})
    raw = _raw_token(env["sent"])
    # Policy enforced on the new password.
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": raw, "new_password": "short"}
    )
    assert r.status_code == 400
    # Valid reset works and the new password logs in.
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": raw, "new_password": "N3w!Rec0very"}
    )
    assert r.status_code == 200, r.text
    # S04: reset-confirm writes Argon2id, not bcrypt.
    stored = (
        await owner_session.execute(
            text("SELECT hashed_password FROM users WHERE email = :e"), {"e": env["email"]}
        )
    ).scalar()
    assert stored.startswith("$argon2id$"), stored[:20]
    r = await ac.post(
        f"{API}/auth/login", data={"username": env["email"], "password": "N3w!Rec0very"}
    )
    assert r.status_code == 200, r.text
    # Single-use: replaying the link fails.
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": raw, "new_password": "N3w!Again1"}
    )
    assert r.status_code == 400
    # Garbage tokens fail closed.
    r = await ac.post(
        f"{API}/auth/reset-password/confirm",
        json={"token": "bogus-token-value", "new_password": "N3w!Again1"},
    )
    assert r.status_code == 400


async def test_reset_confirm_burns_sibling_links(env, ac):
    """S01-AUTH-F3: completing a reset ends the recovery episode — an older
    outstanding link for the same user must no longer work."""
    await ac.post(f"{API}/auth/forgot-password", json={"email": env["email"]})
    first = _raw_token(env["sent"][-1:])
    await ac.post(f"{API}/auth/forgot-password", json={"email": env["email"]})
    second = _raw_token(env["sent"][-1:])
    assert first != second
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": second, "new_password": "N3w!Sib1ng"}
    )
    assert r.status_code == 200, r.text
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": first, "new_password": "N3w!Sib1ng2"}
    )
    assert r.status_code == 400, r.text
    # The winner's password is the one that logs in.
    r = await ac.post(
        f"{API}/auth/login", data={"username": env["email"], "password": "N3w!Sib1ng"}
    )
    assert r.status_code == 200, r.text


async def test_reset_kills_existing_sessions(env, ac):
    r = await ac.post(f"{API}/auth/login", data={"username": env["email"], "password": PW})
    old_access = r.json()["access_token"]
    old_refresh = r.json()["refresh_token"]
    h = {"Authorization": f"Bearer {old_access}"}
    assert (await ac.get(f"{API}/academic-years", headers=h)).status_code == 200
    await ac.post(f"{API}/auth/forgot-password", json={"email": env["email"]})
    raw = _raw_token(env["sent"])
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": raw, "new_password": "N3w!Rec0very"}
    )
    assert r.status_code == 200, r.text
    assert (await ac.get(f"{API}/academic-years", headers=h)).status_code == 401
    assert (
        await ac.post(f"{API}/auth/refresh", json={"refresh_token": old_refresh})
    ).status_code == 401


async def test_expired_reset_link_rejected(env, ac, owner_session):
    await ac.post(f"{API}/auth/forgot-password", json={"email": env["email"]})
    raw = _raw_token(env["sent"])
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    await owner_session.execute(
        text(
            "UPDATE password_reset_tokens SET expires_at = :t WHERE used_at IS NULL"
            " AND user_id = (SELECT id FROM users WHERE email = :e)"
        ),
        {"t": past, "e": env["email"]},
    )
    await owner_session.commit()
    r = await ac.post(
        f"{API}/auth/reset-password/confirm", json={"token": raw, "new_password": "N3w!Rec0very"}
    )
    assert r.status_code == 400
