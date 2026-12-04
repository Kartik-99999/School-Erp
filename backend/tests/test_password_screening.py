"""Compromised-password screening (G07): NIST SP 800-63B §5.1.1.2 requires
rejecting known-breached secrets. Enforcement is a local denylist (always,
offline) plus HaveIBeenPwned k-anonymity range screening (only the 5-char
SHA-1 prefix leaves the host; outages degrade to denylist-only, logged).

Network is mocked throughout — no test depends on HIBP availability. Live
behavior was verified manually (password123/qwerty123 flagged; all
test-suite passwords clean) and is recorded in the ledger, not asserted here.
"""

import hashlib
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import security
from app.core.config import settings
from app.main import app

API = settings.API_V1_STR


async def test_denylist_rejects_without_network(monkeypatch):
    called = []

    async def spy(prefix):
        called.append(prefix)
        raise AssertionError("denylist hits must not touch the network")

    monkeypatch.setattr(security, "_hibp_suffixes", spy)
    for bad in ("password123", "  QWERTY123 ", "erpcore", "School123"):
        assert await security.is_password_breached(bad) is True
    assert called == []


async def test_hibp_hit_rejects(monkeypatch):
    pw = "uniquely-random-not-breached-Zz9!"
    digest = hashlib.sha1(pw.encode()).hexdigest().upper()

    async def hit(prefix):
        assert prefix == digest[:5]
        return {digest[5:]}

    monkeypatch.setattr(security, "_hibp_suffixes", hit)
    assert await security.is_password_breached(pw) is True
    with pytest.raises(ValueError, match="appeared in data breaches"):
        await security.validate_password_acceptable(pw)


async def test_hibp_miss_accepts(monkeypatch):
    async def miss(prefix):
        return set()

    monkeypatch.setattr(security, "_hibp_suffixes", miss)
    assert await security.is_password_breached("Xq9!vR2#mK8&dL4$p") is False
    assert await security.validate_password_acceptable("Xq9!vR2#mK8&dL4$p")


async def test_outage_degrades_open_but_denylisted(monkeypatch):
    async def down(prefix):
        return None

    monkeypatch.setattr(security, "_hibp_suffixes", down)
    # Unknown to the denylist + API down: allowed (hashing/MFA/limits remain).
    assert await security.is_password_breached("Xq9!vR2#mK8&dL4$p") is False
    # ...but the denylist still bites with no network at all.
    assert await security.is_password_breached("password123") is True


async def test_length_still_first(monkeypatch):
    async def boom(prefix):
        raise AssertionError("length failures must not reach screening")

    monkeypatch.setattr(security, "_hibp_suffixes", boom)
    with pytest.raises(ValueError, match="between 8 and 128"):
        await security.validate_password_acceptable("short")


async def test_prefix_is_five_hex_chars(monkeypatch):
    seen = []

    async def capture(prefix):
        seen.append(prefix)
        return set()

    monkeypatch.setattr(security, "_hibp_suffixes", capture)
    pw = "Some!Password42"
    await security.is_password_breached(pw)
    expect = hashlib.sha1(pw.encode()).hexdigest().upper()[:5]
    assert seen == [expect] and len(seen[0]) == 5


async def test_range_response_cached(monkeypatch):
    calls = []

    async def fake_get(self, url):
        calls.append(url)

        class R:
            def raise_for_status(self):
                pass

            text = "ABCDEF1234567890:5\n"

        return R()

    import httpx

    monkeypatch.setattr(security, "_hibp_cache", {})
    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    await security.is_password_breached("Cache!Probe01")
    await security.is_password_breached("Cache!Probe01")
    assert len(calls) == 1, calls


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
        pytest.skip("DB not reachable for screening endpoint tests")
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


async def test_signup_rejects_breached_password(ac, owner_session):
    r = await ac.post(
        f"{API}/schools/signup",
        json={
            "school_name": "Nope High",
            "subdomain": f"nope-{uuid.uuid4().hex[:8]}",
            "admin_name": "X",
            "admin_email": f"nope-{uuid.uuid4().hex[:8]}@x.com",
            "admin_password": "password123",
        },
    )
    assert r.status_code == 400, r.text
    assert "data breaches" in r.json()["detail"]


async def test_signup_accepts_strong_password(ac, owner_session):
    suf = uuid.uuid4().hex[:8]
    sub = f"ok-{suf}"
    r = await ac.post(
        f"{API}/schools/signup",
        json={
            "school_name": "Ok High",
            "subdomain": sub,
            "admin_name": "X",
            "admin_email": f"ok-{suf}@x.com",
            "admin_password": "Xq9!vR2#mK8&dL4$pT7s",
        },
    )
    assert r.status_code in (200, 201), r.text
    sch = (
        await owner_session.execute(text("SELECT id FROM schools WHERE subdomain = :s"), {"s": sub})
    ).scalar()
    try:
        assert sch is not None
    finally:
        await owner_session.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": sch})
        await owner_session.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": sch})
        await owner_session.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": sch})
        await owner_session.execute(
            text("DELETE FROM academic_years WHERE school_id = :s"), {"s": sch}
        )
        await owner_session.execute(text("DELETE FROM schools WHERE id = :s"), {"s": sch})
        await owner_session.commit()
