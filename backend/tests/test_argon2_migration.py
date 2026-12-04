"""S04 password-hashing modernization: Argon2id default + transparent upgrade.

Unit: new-hash format/params, legacy bcrypt verification with exact
historical (72-byte truncation) semantics, fail-closed unknowns, policy
bounds. DB-backed: login upgrades legacy hashes (incl. MFA-gated and
long-password accounts), wrong passwords never upgrade, concurrent
logins race safely, change-password writes Argon2id.
"""

import asyncio
import uuid

import bcrypt
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.security import (
    get_password_hash,
    needs_update,
    validate_password_policy,
    verify_password,
)
from app.main import app

API = settings.API_V1_STR
PW = "Arg0n!Legacy"


def _legacy_hash(password: str) -> str:
    """A synthetic legacy row: raw bcrypt, low cost for test speed."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=4)).decode()


# --------------------------------------------------------------------------- #
# unit (no DB)
# --------------------------------------------------------------------------- #
def test_new_hash_is_argon2id_with_policy_params():
    h = get_password_hash("Brand!New9")
    assert h.startswith("$argon2id$v=19$m=65536,t=3,p=4$"), h[:40]
    assert len(h) < 255  # fits users.hashed_password
    assert verify_password("Brand!New9", h) is True
    assert verify_password("brand!new9", h) is False
    assert needs_update(h) is False


def test_legacy_bcrypt_verifies_and_flags_update():
    h = _legacy_hash(PW)
    assert verify_password(PW, h) is True
    assert verify_password("wrong-pass", h) is False
    assert needs_update(h) is True


def test_legacy_truncation_semantics_preserved():
    """The old stack (passlib+bcrypt3) truncated to 72 bytes; legacy rows
    keep verifying EXACTLY as before so nobody is locked out."""
    h72 = bcrypt.hashpw(b"C" * 72, bcrypt.gensalt(rounds=4)).decode()
    assert verify_password("C" * 72, h72) is True
    assert verify_password("C" * 72 + "EXTRA", h72) is True  # prefix match, as before
    assert verify_password("C" * 71 + "X", h72) is False
    assert verify_password("D" * 100, h72) is False


def test_unknown_and_garbage_hashes_fail_closed():
    for bad in ["", "notahash", "$2b$12$short", "$argon2id$v=19$m=1", None]:
        assert verify_password("whatever1!", bad) is False
        assert needs_update(bad) is False


def test_policy_bounds_characters_not_bytes():
    assert validate_password_policy("ok-length-1!") == "ok-length-1!"
    assert validate_password_policy("x" * 128) == "x" * 128  # new S04 ceiling
    assert validate_password_policy("🔑" * 20) == "🔑" * 20  # multibyte counts as chars
    for bad in ["short7!", "", None, "y" * 129]:
        try:
            validate_password_policy(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"policy must reject {str(bad)[:12]!r}")


# --------------------------------------------------------------------------- #
# DB-backed login upgrade
# --------------------------------------------------------------------------- #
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
        pytest.skip("DB not reachable for argon2-migration tests")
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
async def legacy_env(owner_session):
    """School + role + one user per test case, all on legacy bcrypt rows."""
    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"AR {suf}", "s": f"ar-{suf}"},
        )
    ).scalar()
    role = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    users = {}
    for tag in ("basic", "wrong", "long", "race", "chg", "mfa"):
        email = f"{tag}-{suf}@x.com"
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r)"
            ),
            {"s": school, "e": email, "p": _legacy_hash(PW), "r": role},
        )
        users[tag] = email
    # A pre-policy long-password row: bcrypt holds only the 72-byte prefix.
    long_pw = "L" * 100
    await s.execute(
        text("UPDATE users SET hashed_password = :p WHERE email = :e"),
        {
            "p": bcrypt.hashpw(long_pw.encode()[:72], bcrypt.gensalt(rounds=4)).decode(),
            "e": users["long"],
        },
    )
    await s.commit()
    try:
        yield {"school": str(school), "users": users, "long_pw": long_pw}
    finally:
        await s.execute(
            text(
                "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
            ),
            {"s": school},
        )
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def _stored_hash(owner_session, email: str) -> str:
    return (
        await owner_session.execute(
            text("SELECT hashed_password FROM users WHERE email = :e"), {"e": email}
        )
    ).scalar()


async def test_login_upgrades_legacy_bcrypt(legacy_env, ac, owner_session):
    email = legacy_env["users"]["basic"]
    assert (await _stored_hash(owner_session, email)).startswith("$2b$")
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text
    assert r.json().get("access_token")
    assert (await _stored_hash(owner_session, email)).startswith("$argon2id$")
    # The upgraded hash authenticates on the next login.
    r2 = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r2.status_code == 200, r2.text


async def test_wrong_password_never_upgrades(legacy_env, ac, owner_session):
    email = legacy_env["users"]["wrong"]
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": "nope-nope-1!"})
    assert r.status_code == 401
    assert (await _stored_hash(owner_session, email)).startswith("$2b$")


async def test_long_legacy_password_migrates_to_full(legacy_env, ac, owner_session):
    email = legacy_env["users"]["long"]
    long_pw = legacy_env["long_pw"]
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": long_pw})
    assert r.status_code == 200, r.text  # truncation-compat: prefix matched
    assert (await _stored_hash(owner_session, email)).startswith("$argon2id$")
    # Post-upgrade the FULL 100-byte password verifies (argon2, no truncation);
    # a same-prefix-different-tail password must now FAIL.
    r2 = await ac.post(f"{API}/auth/login", data={"username": email, "password": long_pw})
    assert r2.status_code == 200, r2.text
    r3 = await ac.post(f"{API}/auth/login", data={"username": email, "password": long_pw + "TAIL"})
    assert r3.status_code == 401


async def test_concurrent_legacy_logins_all_succeed(legacy_env, ac, owner_session):
    email = legacy_env["users"]["race"]
    results = await asyncio.gather(
        *[ac.post(f"{API}/auth/login", data={"username": email, "password": PW}) for _ in range(5)]
    )
    assert [r.status_code for r in results] == [200] * 5
    final = await _stored_hash(owner_session, email)
    assert final.startswith("$argon2id$") and verify_password(PW, final)


async def test_change_password_writes_argon2(legacy_env, ac, owner_session):
    email = legacy_env["users"]["chg"]
    tok = (await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})).json()[
        "access_token"
    ]
    r = await ac.post(
        f"{API}/auth/change-password",
        headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": PW, "new_password": "Fr3sh!Changed"},
    )
    assert r.status_code == 200, r.text
    assert (await _stored_hash(owner_session, email)).startswith("$argon2id$")


async def test_mfa_gated_login_still_upgrades(legacy_env, ac, owner_session, monkeypatch):
    """Admin accounts diverted to the setup-ticket path (no tokens issued)
    still migrate — the upgrade runs before the MFA gates."""
    monkeypatch.setattr(settings, "REQUIRE_ADMIN_MFA", True)
    email = legacy_env["users"]["mfa"]
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text
    assert r.json().get("requires_2fa_setup") is True
    assert "access_token" not in r.json()
    assert (await _stored_hash(owner_session, email)).startswith("$argon2id$")
