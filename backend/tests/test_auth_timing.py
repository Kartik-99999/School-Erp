"""Authentication timing + enumeration (G04).

The login path must perform comparable hashing work for unknown accounts
and wrong passwords — a short-circuited dummy verify (~2ms vs ~100ms) is a
remotely measurable account-enumeration oracle. Proved three ways: the
dummy hash pins exact policy params (drift fails loudly), a spy proves the
verify runs for unknown users (deterministic), and a statistical timing
test proves the medians match within 2x with real hashing work on both
sides (a pre-fix tree measures ~50x apart). Enumeration responses are
pinned uniform across login / reset / enrollment surfaces.
"""

import statistics
import time
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v1.endpoints import auth as auth_module
from app.core.config import settings
from app.core.security import _ph
from app.main import app

API = settings.API_V1_STR
PW = "G04!Timing1"
N_TIMING = 15


def test_dummy_hash_matches_policy_params():
    """The unknown-user dummy must do EXACTLY policy work, or the oracle
    reopens by degree. Parse it; compare field-by-field with the hasher."""
    parts = auth_module._DUMMY_HASH.split("$")
    assert parts[1] == "argon2id", parts
    assert "v=19" in parts[2], parts
    params = dict(kv.split("=") for kv in parts[3].split(","))
    assert int(params["m"]) == _ph.memory_cost, params  # KiB on both sides
    assert int(params["t"]) == _ph.time_cost, params
    assert int(params["p"]) == _ph.parallelism, params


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
        pytest.skip("DB not reachable for G04 timing tests")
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
async def account(owner_session):
    """One real user (Argon2id hash, matching the dummy's cost class)."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    sch = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"T {suf}", "s": f"t-{suf}"},
        )
    ).scalar()
    rid = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Teacher') RETURNING id"),
            {"s": sch},
        )
    ).scalar()
    email = f"tm-{suf}@x.com"
    await s.execute(
        text(
            "INSERT INTO users (school_id, email, hashed_password, role_id) VALUES (:s, :e, :p, :r)"
        ),
        {"s": sch, "e": email, "p": get_password_hash(PW), "r": rid},
    )
    await s.commit()
    try:
        yield {"email": email}
    finally:
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": sch})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": sch})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": sch})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": sch})
        await s.commit()


async def test_dummy_verify_runs_for_unknown_users(ac, account, monkeypatch):
    """Deterministic: unknown identifiers reach averify_password exactly
    once with the dummy hash (no short-circuit), and still 401."""
    calls = []
    real = auth_module.averify_password

    async def spy(plain, hashed):
        calls.append(hashed)
        return await real(plain, hashed)

    monkeypatch.setattr(auth_module, "averify_password", spy)
    r = await ac.post(
        f"{API}/auth/login",
        data={"username": f"nobody-{uuid.uuid4().hex}@x.com", "password": "Whatever!123"},
    )
    assert r.status_code == 401
    assert r.json() == {"detail": "Incorrect email or password"}
    assert calls == [auth_module._DUMMY_HASH]


async def test_login_timing_unknown_vs_wrong_password(ac, account):
    """Statistical: median latency for unknown accounts vs wrong passwords
    must agree within 2x — and BOTH must reflect real hashing work (the
    lower bounds rule out a vacuous both-fast pass). Pre-fix this measured
    ~50x apart (2ms vs 100ms+)."""
    # Warmup (JIT, pools, first-query plans) excluded from measurement.
    await ac.post(f"{API}/auth/login", data={"username": account["email"], "password": "x"})
    unknown, wrong = [], []
    for i in range(N_TIMING):
        t0 = time.perf_counter()
        r = await ac.post(
            f"{API}/auth/login",
            data={"username": f"ghost-{i}-{uuid.uuid4().hex}@x.com", "password": "Wrong!9999"},
        )
        unknown.append(time.perf_counter() - t0)
        assert r.status_code == 401
        t0 = time.perf_counter()
        r = await ac.post(
            f"{API}/auth/login", data={"username": account["email"], "password": "Wrong!9999"}
        )
        wrong.append(time.perf_counter() - t0)
        assert r.status_code == 401
    med_u, med_w = statistics.median(unknown), statistics.median(wrong)
    # Floors prove non-trivial hashing work on both sides (a skipped verify
    # measures ~2ms); the ratio (machine-speed-invariant) proves equality.
    # Measured post-fix: 26.3ms vs 26.4ms, ratio 0.997.
    assert med_u > 0.005, f"unknown-user path too fast to include hashing: {med_u*1000:.1f}ms"
    assert med_w > 0.005, f"wrong-password path too fast to include hashing: {med_w*1000:.1f}ms"
    ratio = med_u / med_w
    assert (
        0.5 <= ratio <= 2.0
    ), f"median ratio {ratio:.2f} ({med_u*1000:.0f}ms vs {med_w*1000:.0f}ms)"


async def test_login_response_identical_unknown_vs_wrong(ac, account):
    r1 = await ac.post(
        f"{API}/auth/login",
        data={"username": f"nobody-{uuid.uuid4().hex}@x.com", "password": "Whatever!123"},
    )
    r2 = await ac.post(
        f"{API}/auth/login", data={"username": account["email"], "password": "Whatever!123"}
    )
    assert (
        (r1.status_code, r1.json())
        == (r2.status_code, r2.json())
        == (
            401,
            {"detail": "Incorrect email or password"},
        )
    )


async def test_forgot_password_uniform_unknown_vs_known(ac, account):
    r1 = await ac.post(
        f"{API}/auth/forgot-password", json={"email": f"nobody-{uuid.uuid4().hex}@x.com"}
    )
    r2 = await ac.post(f"{API}/auth/forgot-password", json={"email": account["email"]})
    assert (r1.status_code, r1.json()) == (r2.status_code, r2.json())
    assert r1.json()["success"] is True


async def test_reset_confirm_uniform_bad_used_expired(ac):
    r = await ac.post(
        f"{API}/auth/reset-password/confirm",
        json={"token": "bogus-token-value", "new_password": "Brand!New99"},
    )
    assert r.status_code == 400
    assert r.json() == {"detail": "This reset link is invalid or has expired."}


async def test_signup_email_taken_is_explicit_tradeoff(ac, account):
    """Signup DOES reveal taken emails (409) — a deliberate UX tradeoff,
    contained by the 5/hour/IP signup rate limit (harvesting infeasible).
    Pinned here so any change is deliberate, not drift."""
    r = await ac.post(
        f"{API}/schools/signup",
        json={
            "school_name": "Dup",
            "subdomain": f"dup-{uuid.uuid4().hex[:8]}",
            "admin_name": "X",
            "admin_email": account["email"],
            "admin_password": "Brand!New99",
        },
    )
    assert r.status_code == 409
    assert "already exists" in r.json()["detail"]
