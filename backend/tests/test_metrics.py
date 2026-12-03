"""Metrics endpoint tests (G18): route counts/status/latency shape, path
sanitization, and the login-failure security signal. The endpoint itself is
DB-free; the signal test needs Postgres (skips cleanly without it)."""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import metrics
from app.core.config import settings
from app.main import app


@pytest_asyncio.fixture
async def ac():
    from app.db.session import engine as app_engine

    metrics.reset()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await app_engine.dispose()


def test_sanitize_collapses_ids():
    uid = str(uuid.uuid4())
    assert metrics.sanitize(f"/api/v1/students/{uid}") == "/api/v1/students/{id}"
    assert metrics.sanitize("/api/v1/fees/dues/123") == "/api/v1/fees/dues/{n}"
    assert metrics.sanitize("/health") == "/health"


def test_route_key_collapses_routed_params():
    assert (
        metrics.route_key("/api/v1/students/3fa85f64", {"id": "3fa85f64"})
        == "/api/v1/students/{id}"
    )
    assert (
        metrics.route_key("/api/v1/schools/s/abc-school", {"sub": "abc-school"})
        == "/api/v1/schools/s/{sub}"
    )
    # Unmatched paths still get UUID/numeric collapsing.
    uid = str(uuid.uuid4())
    assert metrics.route_key(f"/nope/{uid}", {}) == "/nope/{id}"


async def test_metrics_shape_and_counts(ac):
    assert (await ac.get("/health")).status_code == 200
    assert (await ac.get("/health")).status_code == 200
    assert (await ac.get("/no-such-route")).status_code == 404
    m = (await ac.get("/metrics")).json()
    assert m["uptime_seconds"] >= 0
    assert m["db_pool"]["size"] >= 1
    health = m["routes"]["GET /health"]
    assert health["count"] == 2 and health["2xx"] == 2
    assert health["latency_ms"]["samples"] == 2
    assert health["latency_ms"]["p50"] >= 0
    missing = m["routes"]["GET /no-such-route"]
    assert missing["count"] == 1 and missing["4xx"] == 1
    assert isinstance(m["signals"], dict)


async def test_login_failure_signal(ac):
    eng = create_async_engine(settings.async_database_uri)
    try:
        async with eng.connect() as c:
            await c.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("DB not reachable for metrics signal test")
    finally:
        await eng.dispose()
    r = await ac.post(
        f"{settings.API_V1_STR}/auth/login",
        data={"username": "nobody-metrics@x.com", "password": "Wrong!12345"},
    )
    assert r.status_code == 401, r.text
    m = (await ac.get("/metrics")).json()
    assert m["signals"].get("auth_login_failure", 0) >= 1
    login = m["routes"].get("POST /api/v1/auth/login", {})
    assert login.get("4xx", 0) >= 1
    # A routed UUID path collapses to its {param} template (401 is fine —
    # routing still resolved before the auth dependency rejected it).
    uid = str(uuid.uuid4())
    r = await ac.get(f"{settings.API_V1_STR}/students/{uid}")
    assert r.status_code in (401, 403, 404), r.text
    m = (await ac.get("/metrics")).json()
    key = f"GET {settings.API_V1_STR}/students/{{id}}"
    assert m["routes"].get(key, {}).get("count", 0) >= 1
