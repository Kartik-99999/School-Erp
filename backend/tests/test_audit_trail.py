"""Audit-trail tests (G07): request correlation + event coverage. DB-backed."""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "Aud1t!Pass"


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
        pytest.skip("DB not reachable for audit-trail tests")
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
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"A {suf}", "s": f"aud-{suf}"},
        )
    ).scalar()
    role = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    user = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": school, "e": f"a-{suf}@x.com", "p": get_password_hash(PW), "r": role},
        )
    ).scalar()
    await s.commit()
    try:
        yield {"school": str(school), "email": f"a-{suf}@x.com", "uid": str(user)}
    finally:
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM refresh_tokens WHERE user_id = :u"), {"u": user})
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": user})
        await s.execute(text("DELETE FROM roles WHERE id = :r"), {"r": role})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def test_request_id_echoed_and_audited(env, ac, owner_session):
    # A client-supplied id is honored and echoed...
    r = await ac.post(
        f"{API}/auth/login",
        data={"username": env["email"], "password": PW},
        headers={"X-Request-ID": "corr-test-123"},
    )
    assert r.status_code == 200, r.text
    assert r.headers["x-request-id"] == "corr-test-123"
    # ...and stamped on the audit row it produced.
    row = (
        (
            await owner_session.execute(
                text(
                    "SELECT request_id, action, content_hash FROM audit_logs"
                    " WHERE actor_email = :e ORDER BY created_at DESC LIMIT 1"
                ),
                {"e": env["email"]},
            )
        )
        .mappings()
        .first()
    )
    assert row["action"] == "auth.login"
    assert row["request_id"] == "corr-test-123"
    assert len(row["content_hash"]) == 64
    # Without one, the server mints and echoes a fresh id.
    r = await ac.get("/health")
    assert len(r.headers["x-request-id"]) == 32


async def test_new_events_fire(env, ac, owner_session):
    r = await ac.post(f"{API}/auth/login", data={"username": env["email"], "password": PW})
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    # School settings change is audited (field names only, no values).
    r = await ac.put(f"{API}/settings/me", headers=h, json={"name": "Renamed School"})
    assert r.status_code == 200, r.text
    # Admin self password reset is audited.
    r = await ac.post(
        f"{API}/auth/reset-password",
        headers=h,
        json={"user_id": env["uid"], "new_password": "N3w!Passwd", "current_password": PW},
    )
    assert r.status_code == 200, r.text
    actions = {
        row["action"]
        for row in (
            await owner_session.execute(
                text("SELECT action FROM audit_logs WHERE school_id = CAST(:s AS uuid)"),
                {"s": env["school"]},
            )
        ).mappings()
    }
    assert "school.settings_updated" in actions
    assert "auth.password_admin_reset" in actions
