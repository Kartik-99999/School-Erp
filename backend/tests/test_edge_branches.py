"""Dependency + session edge-branch tests (G15): tenant-less tokens, RLS
verify paths, Razorpay error paths, 2FA recovery/disable variants."""

import uuid
from datetime import date

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.jwt import create_access_token
from app.main import app

API = settings.API_V1_STR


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
        pytest.skip("DB not reachable for edge-branch tests")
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
async def edge(owner_session):
    """School + admin + a NULL-school Teacher (data anomaly for 403 paths)."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"E {suf}", "s": f"edge-{suf}"},
        )
    ).scalar()
    r_admin = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    r_teach = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (NULL, 'Teacher') RETURNING id"), {}
        )
    ).scalar()
    (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {
                "s": school,
                "e": f"ea-{suf}@x.com",
                "p": get_password_hash("Edge!Pass1"),
                "r": r_admin,
            },
        )
    ).scalar()
    # Anomalous: school-less non-admin (live validation passes it; scoping must 403).
    u_odd = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (NULL, :e, :p, :r) RETURNING id"
            ),
            {"e": f"odd-{suf}@x.com", "p": get_password_hash("Edge!Pass1"), "r": r_teach},
        )
    ).scalar()
    await s.commit()
    try:
        yield {"school": str(school), "admin": f"ea-{suf}@x.com", "odd": str(u_odd)}
    finally:
        await s.execute(
            text(
                "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE email LIKE :p)"
            ),
            {"p": f"%-{suf}@x.com"},
        )
        await s.execute(
            text(
                "DELETE FROM two_factor_secrets WHERE user_id IN (SELECT id FROM users WHERE email LIKE :p)"
            ),
            {"p": f"%-{suf}@x.com"},
        )
        await s.execute(
            text(
                "DELETE FROM two_factor_recovery_codes WHERE user_id IN (SELECT id FROM users WHERE email LIKE :p)"
            ),
            {"p": f"%-{suf}@x.com"},
        )
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM users WHERE email LIKE :p"), {"p": f"%-{suf}@x.com"})
        await s.execute(
            text("DELETE FROM roles WHERE id IN (:a, :t)"), {"a": r_admin, "t": r_teach}
        )
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def test_schoolless_nonadmin_rejected_before_queries(edge, ac):
    tok = create_access_token(subject=edge["odd"], role="Teacher", school_id=None)
    h = {"Authorization": f"Bearer {tok}"}
    # Live validation passes (matches the anomalous row); every scoping dep 403s.
    assert (await ac.get(f"{API}/academic-years", headers=h)).status_code == 403
    assert (await ac.get(f"{API}/students/me", headers=h)).status_code == 403
    r = await ac.post(
        f"{API}/auth/change-password",
        headers=h,
        json={"current_password": "x", "new_password": "N3w!Passwd"},
    )
    assert r.status_code == 403


async def test_rls_verify_owner_fails_app_passes():
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.db.rls_verify import verify_rls_enforced

    owner = create_async_engine(settings.async_database_uri)
    try:
        with pytest.raises(RuntimeError, match="superuser|owns"):
            await verify_rls_enforced(owner)
    finally:
        await owner.dispose()
    app_role = settings.APP_DB_USER or "educore_app"
    app_pw = settings.APP_DB_PASSWORD or "educore_app"
    uri = (
        f"postgresql+asyncpg://{app_role}:{app_pw}@{settings.POSTGRES_SERVER}:"
        f"{settings.POSTGRES_PORT}/{settings.POSTGRES_DB}"
    )
    eng = create_async_engine(uri)
    try:
        await verify_rls_enforced(eng)  # must not raise
    finally:
        await eng.dispose()


async def test_razorpay_error_paths(monkeypatch):
    from unittest.mock import MagicMock

    import pytest as pt
    from fastapi import HTTPException

    from app.utils import razorpay as rz

    client = MagicMock()
    client.utility.verify_payment_signature = MagicMock(side_effect=Exception("bad"))
    assert rz.verify_payment(client, "o", "p", "s") is False
    assert rz.verify_webhook_signature(client, b"{}", "", "sec") is False
    assert rz.verify_webhook_signature(client, b"{}", "sig", "") is False
    client.order.create = MagicMock(side_effect=Exception("down"))
    with pt.raises(HTTPException) as e:
        await rz.create_order(client, "10.00", receipt_id="r")
    assert e.value.status_code == 502
    client.order.fetch = MagicMock(side_effect=Exception("down"))
    with pt.raises(HTTPException):
        await rz.fetch_order(client, "o")
    client.payment.fetch = MagicMock(return_value={"status": "failed", "amount": 1})
    with pt.raises(HTTPException):
        await rz.get_captured_paise(client, "p")
    with pt.raises(ValueError, match="float"):
        rz.inr_to_paise(19.99)


async def test_2fa_recovery_disable_and_status(edge, ac, owner_session):
    from app.core import twofa

    r = await ac.post(
        f"{API}/auth/login", data={"username": edge["admin"], "password": "Edge!Pass1"}
    )
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await ac.get(f"{API}/auth/2fa/status", headers=h)).json()["enabled"] is False
    r = await ac.post(f"{API}/auth/2fa/setup", headers=h)
    secret = r.json()["secret"]
    assert r.json()["provisioning_uri"].startswith("otpauth://")
    # Wrong code rejected; provisioning data round-trips.
    assert (
        await ac.post(f"{API}/auth/2fa/enable", headers=h, json={"code": "000000"})
    ).status_code == 400
    r = await ac.post(
        f"{API}/auth/2fa/enable", headers=h, json={"code": twofa.current_code(secret)}
    )
    assert r.status_code == 200, r.text
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10
    # Step-2 via recovery code (single-use).
    r = await ac.post(
        f"{API}/auth/login", data={"username": edge["admin"], "password": "Edge!Pass1"}
    )
    mfa = r.json()["mfa_token"]
    r = await ac.post(f"{API}/auth/2fa/verify", json={"mfa_token": mfa, "code": codes[0]})
    assert r.status_code == 200 and r.json().get("recovery_code_used") is True, r.text
    r = await ac.post(
        f"{API}/auth/login", data={"username": edge["admin"], "password": "Edge!Pass1"}
    )
    r = await ac.post(
        f"{API}/auth/2fa/verify", json={"mfa_token": r.json()["mfa_token"], "code": codes[0]}
    )
    assert r.status_code == 400  # already consumed -> invalid code
    # Disable requires the password; then 2FA is fully off.
    assert (
        await ac.post(f"{API}/auth/2fa/disable", headers=h, json={"password": "wrong"})
    ).status_code == 400
    # NOTE: disable bumps tv (kills this token) — re-login afterwards.
    r = await ac.post(f"{API}/auth/2fa/disable", headers=h, json={"password": "Edge!Pass1"})
    assert r.status_code == 200, r.text
    r = await ac.post(
        f"{API}/auth/login", data={"username": edge["admin"], "password": "Edge!Pass1"}
    )
    assert r.json().get("access_token"), r.text


# --- Direct dependency unit tests (no HTTP) ---------------------------------

from unittest.mock import AsyncMock, MagicMock

import pytest as _pt
from fastapi import HTTPException


async def test_apply_tenant_and_bypass_context_mocked():
    from app.api import deps

    db = MagicMock()
    db.info = {}
    db.execute = AsyncMock()
    sid = str(uuid.uuid4())
    await deps.apply_tenant_context(db, sid)
    assert db.info["rls_tenant"] == sid and "rls_bypass" not in db.info
    assert db.execute.await_count == 1
    with _pt.raises(HTTPException) as e:
        await deps.apply_tenant_context(db, "not-a-uuid")
    assert e.value.status_code == 400
    # Bypass clears any tenant context; tenant clears any bypass.
    await deps.apply_bypass_context(db)
    assert db.info["rls_bypass"] is True and "rls_tenant" not in db.info
    assert db.execute.await_count == 2
    await deps.apply_tenant_context(db, sid)
    assert db.info["rls_tenant"] == sid and "rls_bypass" not in db.info


async def test_token_data_guards():
    from app.api import deps

    db = MagicMock()
    db.execute = AsyncMock()
    with _pt.raises(HTTPException) as e:
        await deps.get_current_user_token_data(db=db, token="bogus.jwt.token")
    assert e.value.status_code == 401
    # Signed token without a role claim is rejected before any DB lookup.
    from datetime import datetime, timedelta

    from app.core.jwt import _sign

    tok = _sign(
        {
            "sub": str(uuid.uuid4()),
            "purpose": "access",
            "iss": settings.JWT_ISSUER,
            "aud": settings.JWT_AUDIENCE,
            "exp": datetime.utcnow() + timedelta(minutes=5),
        }
    )
    with _pt.raises(HTTPException) as e:
        await deps.get_current_user_token_data(db=db, token=tok)
    assert e.value.status_code == 401 and db.execute.await_count == 0


async def test_resolve_own_parent_without_row(owner_session):
    """Parent login with no parents row resolves to the empty set (403 downstream)."""
    from app.api import deps
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"PR {suf}", "s": f"pr-{suf}"},
        )
    ).scalar()
    role = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Parent') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    uid = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": school, "e": f"pr-{suf}@x.com", "p": get_password_hash("X!x12345"), "r": role},
        )
    ).scalar()
    await s.commit()
    try:
        td = deps.TokenData(user_id=str(uid), school_id=str(school), role="Parent")
        await deps.apply_tenant_context(s, str(school))
        assert await deps.resolve_own_student_ids(s, td) == set()
    finally:
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": uid})
        await s.execute(text("DELETE FROM roles WHERE id = :r"), {"r": role})
        await s.execute(text("DELETE FROM schools WHERE id = :x"), {"x": school})
        await s.commit()


async def test_create_adhoc_due_direct(owner_session):
    """Transport/hostel adhoc-due helper: valid row, zero/None, idempotent reuse."""
    from app.crud.crud_fees import create_adhoc_due

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"AD {suf}", "s": f"ad-{suf}"},
        )
    ).scalar()
    ay = (
        await s.execute(
            text(
                "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
                " VALUES (:s, 'AD', '2026-04-01', '2027-03-31', TRUE) RETURNING id"
            ),
            {"s": school},
        )
    ).scalar()
    r = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Student') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    u = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, 'x', :r) RETURNING id"
            ),
            {"s": school, "e": f"ad-{suf}@x.com", "r": r},
        )
    ).scalar()
    par = (
        await s.execute(
            text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": school}
        )
    ).scalar()
    st = (
        await s.execute(
            text(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob)"
                " VALUES (:s, :u, :p, :a, 'A', 'D', '2015-01-01') RETURNING id"
            ),
            {"s": school, "u": u, "p": par, "a": f"AD-{suf}"},
        )
    ).scalar()
    await s.commit()
    try:
        kw = dict(school_id=school, student_id=st)
        assert await create_adhoc_due(s, amount=0, label="zero", **kw) is None
        assert await create_adhoc_due(s, amount=None, label="none", **kw) is None
        due = await create_adhoc_due(
            s, amount=150.0, label="Bus fee", due_date=date(2026, 6, 1), **kw
        )
        assert due and float(due.net_due_amount) == 150.0
        await s.refresh(due)
        assert due.student_id == st
        # Same label + still unpaid -> reused, not double-billed.
        assert (await create_adhoc_due(s, amount=150.0, label="Bus fee", **kw)).id == due.id
        await s.execute(
            text("UPDATE academic_years SET is_active = FALSE WHERE id = :a"), {"a": ay}
        )
        await s.commit()
        assert await create_adhoc_due(s, amount=1, label="noyear", **kw) is None
    finally:
        await s.execute(text("DELETE FROM fee_schedules WHERE school_id = :x"), {"x": school})
        await s.execute(text("DELETE FROM students WHERE school_id = :x"), {"x": school})
        await s.execute(text("DELETE FROM parents WHERE school_id = :x"), {"x": school})
        await s.execute(text("DELETE FROM users WHERE school_id = :x"), {"x": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :x"), {"x": school})
        await s.execute(text("DELETE FROM academic_years WHERE id = :a"), {"a": ay})
        await s.execute(text("DELETE FROM schools WHERE id = :x"), {"x": school})
        await s.commit()


async def test_rls_verify_mocked(monkeypatch):
    """rls_verify branches: success + every RuntimeError path, scripted connection."""
    from app.db import rls_verify

    class Rows:
        def __init__(self, rows):
            self._rows = rows

        def mappings(self):
            return self

        def first(self):
            return self._rows[0] if self._rows else None

        def scalar(self):
            return self._rows[0] if self._rows else None

        def scalars(self):
            return self

        def all(self):
            return list(self._rows)

    def scripted(results):
        conn = AsyncMock()
        conn.execute = AsyncMock(side_effect=[Rows(r) for r in results])
        cm = AsyncMock()
        cm.__aenter__ = AsyncMock(return_value=conn)
        cm.__aexit__ = AsyncMock(return_value=False)
        eng = MagicMock()
        eng.connect = MagicMock(return_value=cm)
        return eng

    role_ok = [{"rolname": "app_user", "rolsuper": False, "rolbypassrls": False}]
    tio = ["tenant_isolation"]
    plans_ok = ["plan_admin_write", "plan_read"]
    strict = rls_verify._STRICT_QUAL
    school = rls_verify._SCHOOL_QUAL
    bypass = rls_verify._BYPASS_ONLY
    tok = lambda t: rls_verify._TOKEN_QUAL_TEMPLATE.format(table=t)  # noqa: E731
    sem_ok = [
        ("schools", "tenant_isolation", "ALL", school, school),
        ("refresh_tokens", "tenant_isolation", "ALL", tok("refresh_tokens"), tok("refresh_tokens")),
        (
            "password_reset_tokens",
            "tenant_isolation",
            "ALL",
            tok("password_reset_tokens"),
            tok("password_reset_tokens"),
        ),
        (
            "two_factor_secrets",
            "tenant_isolation",
            "ALL",
            tok("two_factor_secrets"),
            tok("two_factor_secrets"),
        ),
        (
            "two_factor_recovery_codes",
            "tenant_isolation",
            "ALL",
            tok("two_factor_recovery_codes"),
            tok("two_factor_recovery_codes"),
        ),
        ("subscription_plans", "plan_admin_write", "ALL", bypass, bypass),
        ("subscription_plans", "plan_read", "SELECT", "true", ""),
    ]
    fns_ok = [
        (n, True, "search_path=public, pg_temp", "postgres", "{app_user=X/postgres}")
        for n in (
            "app_auth_lookup",
            "app_refresh_lookup",
            "app_reset_lookup",
            "app_user_context",
            "app_email_taken",
            "app_school_public",
        )
    ]

    def healthy(*overrides):
        # Query order in verify_rls_enforced: version, role, owned, missing,
        # extra, weak-rows, stray, 6 policy sets (sorted: password_reset,
        # refresh, schools, plans, recovery, secrets), semantics, probe
        # (reset, set, 3 counts, reset, reset), relacl, owner, fns. The probe
        # reuses the same scripted connection (one side_effect list).
        seq = [
            ["150018"],
            role_ok,
            [0],
            [],
            [],
            [("students", strict, strict)],
            [],
            tio,
            tio,
            tio,
            plans_ok,
            tio,
            tio,
            sem_ok,
            [],
            [None],
            [0],
            [0],
            [0],
            [],
            [],
            ["{postgres=arwdDxt/postgres,app_user=ar/postgres}"],
            ["postgres"],
            fns_ok,
        ]
        for idx, val in overrides:
            seq[idx] = val
        return scripted(seq)

    await rls_verify.verify_rls_enforced(healthy())  # must not raise
    with _pt.raises(RuntimeError, match="PostgreSQL 15"):
        await rls_verify.verify_rls_enforced(healthy((0, ["140012"])))
    bad_role = healthy((1, [{"rolname": "postgres", "rolsuper": True, "rolbypassrls": False}]))
    with _pt.raises(RuntimeError, match="superuser"):
        await rls_verify.verify_rls_enforced(bad_role)
    with _pt.raises(RuntimeError, match="owns 3"):
        await rls_verify.verify_rls_enforced(healthy((2, [3])))
    with _pt.raises(RuntimeError, match="secrets"):
        await rls_verify.verify_rls_enforced(healthy((3, ["secrets"])))
    with _pt.raises(RuntimeError, match="wide_open"):
        await rls_verify.verify_rls_enforced(healthy((4, [("students", "wide_open")])))
    with _pt.raises(RuntimeError, match="canonical strict form"):
        await rls_verify.verify_rls_enforced(healthy((5, [("students", "true", "true")])))
    with _pt.raises(RuntimeError, match="canary_noschool"):
        await rls_verify.verify_rls_enforced(healthy((6, ["canary_noschool"])))
    with _pt.raises(RuntimeError, match="expected"):
        await rls_verify.verify_rls_enforced(healthy((10, ["plan_read", "oops"])))
    with _pt.raises(RuntimeError, match="visible to unmatched tenant"):
        await rls_verify.verify_rls_enforced(healthy((17, [2])))
    with _pt.raises(RuntimeError, match="append-only violated"):
        await rls_verify.verify_rls_enforced(
            healthy((21, ["{postgres=arwdDxt/postgres,app_user=arwd/postgres}"]))
        )
    with _pt.raises(RuntimeError, match="pre-auth"):
        await rls_verify.verify_rls_enforced(healthy((23, [])))
    with _pt.raises(RuntimeError, match="PUBLIC can EXECUTE"):
        names = [r[0] for r in fns_ok]
        bad_acl = [(n, True, "search_path=public, pg_temp", "postgres", "") for n in names]
        await rls_verify.verify_rls_enforced(healthy((23, bad_acl)))
    # Script entrypoint reports both outcomes.
    monkeypatch.setattr(
        rls_verify, "verify_app_connection", AsyncMock(side_effect=RuntimeError("bad"))
    )
    assert await rls_verify._script_main() == 1
    monkeypatch.setattr(rls_verify, "verify_app_connection", AsyncMock())
    assert await rls_verify._script_main() == 0


async def test_admin_cannot_reset_peer_admin_password(edge, ac, owner_session):
    """M4: a School Admin resetting a peer admin is a silent takeover — 403.
    Resetting a non-admin still works."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("SELECT id FROM schools WHERE subdomain = :s"),
            {"s": f"edge-{edge['school'][:8]}"},
        )
    ).scalar()
    if school is None:  # fall back: resolve via the admin's email domain tag
        school = (
            await s.execute(
                text("SELECT school_id FROM users WHERE email = :e"), {"e": edge["admin"]}
            )
        ).scalar()
    r_admin = (
        await s.execute(
            text("SELECT id FROM roles WHERE school_id = :s AND name = 'School Admin'"),
            {"s": school},
        )
    ).scalar()
    r_stu = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Student') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    peer = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {
                "s": school,
                "e": f"peer-{suf}@x.com",
                "p": get_password_hash("Peer!Pass1"),
                "r": r_admin,
            },
        )
    ).scalar()
    stu = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {
                "s": school,
                "e": f"stu-{suf}@x.com",
                "p": get_password_hash("Stu!Pass12"),
                "r": r_stu,
            },
        )
    ).scalar()
    await s.commit()
    try:
        r = await ac.post(
            f"{API}/auth/login",
            data={"username": edge["admin"], "password": "Edge!Pass1"},
        )
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        r = await ac.post(
            f"{API}/auth/reset-password",
            headers=h,
            json={
                "user_id": str(peer),
                "new_password": "N3w!PeerPass",
                "current_password": "Edge!Pass1",
            },
        )
        assert r.status_code == 403, r.text
        # Peer can still log in with the OLD password (untouched).
        r = await ac.post(
            f"{API}/auth/login",
            data={"username": f"peer-{suf}@x.com", "password": "Peer!Pass1"},
        )
        assert r.status_code == 200, r.text
        # Non-admin reset still works.
        r = await ac.post(
            f"{API}/auth/reset-password",
            headers=h,
            json={
                "user_id": str(stu),
                "new_password": "N3w!StuPass",
                "current_password": "Edge!Pass1",
            },
        )
        assert r.status_code == 200, r.text
        # S07: wrong requester password blocks the reset (step-up re-auth).
        r = await ac.post(
            f"{API}/auth/reset-password",
            headers=h,
            json={
                "user_id": str(stu),
                "new_password": "N3w!StuPass2",
                "current_password": "Wrong!Pass1",
            },
        )
        assert r.status_code == 400, r.text
    finally:
        await s.execute(
            text("DELETE FROM refresh_tokens WHERE user_id IN (:a, :b)"),
            {"a": peer, "b": stu},
        )
        await s.execute(text("DELETE FROM users WHERE id IN (:a, :b)"), {"a": peer, "b": stu})
        await s.execute(text("DELETE FROM roles WHERE id = :r"), {"r": r_stu})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.commit()


async def test_inr_to_paise_rejects_sub_paise():
    """L3: >2dp amounts raise instead of silently rounding."""
    from decimal import Decimal

    import pytest as _pt

    from app.utils import razorpay as rz

    assert rz.inr_to_paise("10.00") == 1000
    assert rz.inr_to_paise(Decimal("0.01")) == 1
    with _pt.raises(ValueError, match="2 decimal places"):
        rz.inr_to_paise("10.005")
    with _pt.raises(ValueError, match="2 decimal places"):
        rz.inr_to_paise(Decimal("1.234"))


async def test_ambiguous_admission_number_fails_closed(owner_session, ac):
    """M5: the same admission number in two schools must not log into an
    arbitrary tenant — admission-number login fails closed (401), while
    globally-unique emails keep working. A unique admission number logs in."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    schools, roles, users = [], [], []
    for i in range(2):
        sch = (
            await s.execute(
                text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
                {"n": f"M5 {suf}-{i}", "s": f"m5-{suf}-{i}"},
            )
        ).scalar()
        schools.append(sch)
        r = (
            await s.execute(
                text("INSERT INTO roles (school_id, name) VALUES (:s, 'Student') RETURNING id"),
                {"s": sch},
            )
        ).scalar()
        roles.append(r)
        u = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {"s": sch, "e": f"m5-{suf}-{i}@x.com", "p": get_password_hash("M5!Pass12"), "r": r},
            )
        ).scalar()
        users.append(u)
        par = (
            await s.execute(
                text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": sch}
            )
        ).scalar()
        await s.execute(
            text(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob)"
                " VALUES (:s, :u, :p, :a, 'M', 'F', '2015-01-01')"
            ),
            {"s": sch, "u": u, "p": par, "a": f"DUP-{suf}"},
        )
    await s.commit()
    try:
        # Ambiguous admission number: 401 for both schools' users.
        for _ in range(2):
            r = await ac.post(
                f"{API}/auth/login",
                data={"username": f"DUP-{suf}", "password": "M5!Pass12"},
            )
            assert r.status_code == 401, r.text
        # Emails are unambiguous and keep working.
        for i in range(2):
            r = await ac.post(
                f"{API}/auth/login",
                data={"username": f"m5-{suf}-{i}@x.com", "password": "M5!Pass12"},
            )
            assert r.status_code == 200, r.text
    finally:
        for sch in schools:
            await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": sch})
            await s.execute(
                text(
                    "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
                ),
                {"s": sch},
            )
            await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": sch})
        await s.commit()
