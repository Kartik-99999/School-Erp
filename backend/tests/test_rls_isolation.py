"""DB-backed Row-Level-Security isolation tests (strict fail-closed).

Unlike the rest of the suite (which runs WITHOUT a database), these require a local
Postgres AND the non-owner ``educore_app`` role + strict ``tenant_isolation``
policies that ``backend/enable_rls.py`` installs. They auto-skip when that role
isn't reachable, so the default DB-less `pytest` run is unaffected.

Proves at the database layer:
  * missing tenant context exposes NOTHING (fail closed) — incl. the former
    permissive identity tables (users/roles/students/staff/audit_logs);
  * cross-tenant read / write / update / delete are all blocked;
  * the Super-Admin bypass still sees everything;
  * pre-auth lookup functions work without context (login/signup/reset path);
  * token tables are scoped to the token owner's tenant;
  * audit_logs is append-only for the app role;
  * schools is strict on its own id; subscription_plans is read-open/write-closed.
"""

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings

APP_ROLE = settings.APP_DB_USER or "educore_app"
APP_PW = settings.APP_DB_PASSWORD or "educore_app"
APP_URI = (
    f"postgresql+asyncpg://{APP_ROLE}:{APP_PW}@{settings.POSTGRES_SERVER}:"
    f"{settings.POSTGRES_PORT}/{settings.POSTGRES_DB}"
)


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


async def _set_ctx(conn, tenant: str = "", bypass: str = ""):
    await conn.execute(text("SELECT set_config('app.current_tenant', :t, true)"), {"t": tenant})
    await conn.execute(text("SELECT set_config('app.bypass_rls', :b, true)"), {"b": bypass})


@pytest_asyncio.fixture
async def tenants():
    """Create two throwaway tenants (schools + roles + users + students) as the
    owner; yield a dict of ids; clean up."""
    if not await _reachable(APP_URI):
        pytest.skip(f"RLS role {APP_ROLE!r} not reachable — run enable_rls.py on a local DB")
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    ra, rb = str(uuid.uuid4()), str(uuid.uuid4())
    ua, ub = str(uuid.uuid4()), str(uuid.uuid4())
    pa, pb = str(uuid.uuid4()), str(uuid.uuid4())
    suf = uuid.uuid4().hex[:8]
    owner = create_async_engine(settings.async_database_uri)
    async with owner.begin() as c:
        for sid, slug in ((a, f"rlspy-a-{suf}"), (b, f"rlspy-b-{suf}")):
            await c.execute(
                text(
                    "INSERT INTO schools (id, name, subdomain, status) "
                    "VALUES (CAST(:id AS uuid), :n, :s, 'Trial')"
                ),
                {"id": sid, "n": f"RLSpy {slug}", "s": slug},
            )
        await c.execute(
            text(
                "INSERT INTO roles (id, school_id, name) VALUES "
                "(CAST(:ra AS uuid), CAST(:a AS uuid), 'RLSPY-ROLE'), "
                "(CAST(:rb AS uuid), CAST(:b AS uuid), 'RLSPY-ROLE')"
            ),
            {"ra": ra, "rb": rb, "a": a, "b": b},
        )
        await c.execute(
            text(
                "INSERT INTO users (id, school_id, email, hashed_password, role_id) VALUES "
                "(CAST(:ua AS uuid), CAST(:a AS uuid), :ea, 'hash', CAST(:ra AS uuid)), "
                "(CAST(:ub AS uuid), CAST(:b AS uuid), :eb, 'hash', CAST(:rb AS uuid))"
            ),
            {
                "ua": ua,
                "ub": ub,
                "a": a,
                "b": b,
                "ra": ra,
                "rb": rb,
                "ea": f"rlspy-a-{suf}@x.com",
                "eb": f"rlspy-b-{suf}@x.com",
            },
        )
        await c.execute(
            text(
                "INSERT INTO parents (id, school_id) VALUES "
                "(CAST(:pa AS uuid), CAST(:a AS uuid)), "
                "(CAST(:pb AS uuid), CAST(:b AS uuid))"
            ),
            {"pa": pa, "pb": pb, "a": a, "b": b},
        )
        await c.execute(
            text(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob) VALUES "
                "(CAST(:a AS uuid), CAST(:ua AS uuid), CAST(:pa AS uuid), :aa, 'Spy', 'A', '2015-01-01'), "
                "(CAST(:b AS uuid), CAST(:ub AS uuid), CAST(:pb AS uuid), :ab, 'Spy', 'B', '2015-01-01')"
            ),
            {
                "a": a,
                "b": b,
                "ua": ua,
                "ub": ub,
                "pa": pa,
                "pb": pb,
                "aa": f"RLSPY-A-{suf}",
                "ab": f"RLSPY-B-{suf}",
            },
        )
    data = {"a": a, "b": b, "ua": ua, "ub": ub, "ra": ra, "rb": rb, "suf": suf}
    try:
        yield data
    finally:
        async with owner.begin() as c:
            await c.execute(text("DELETE FROM students WHERE admission_number LIKE 'RLSPY-%'"))
            await c.execute(
                text("DELETE FROM parents WHERE id IN (CAST(:pa AS uuid), CAST(:pb AS uuid))"),
                {"pa": pa, "pb": pb},
            )
            await c.execute(text("DELETE FROM users WHERE email LIKE 'rlspy-%@x.com'"))
            await c.execute(text("DELETE FROM roles WHERE name = 'RLSPY-ROLE'"))
            await c.execute(text("DELETE FROM schools WHERE subdomain LIKE 'rlspy-%'"))
            await c.execute(text("DELETE FROM audit_logs WHERE action = 'rlspy-probe'"))
        await owner.dispose()


async def _app_conn():
    eng = create_async_engine(APP_URI)
    conn = await eng.connect()
    return eng, conn


async def test_missing_context_exposes_nothing(tenants):
    """Fail closed: with no tenant context and no bypass, every sensitive table
    (incl. former permissive identity tables) shows zero rows."""
    eng, c = await _app_conn()
    try:
        for table, where in (
            ("users", f"email LIKE 'rlspy-%{tenants['suf']}@x.com'"),
            ("roles", "name = 'RLSPY-ROLE'"),
            ("students", "admission_number LIKE 'RLSPY-%'"),
            ("schools", "subdomain LIKE 'rlspy-%'"),
            ("audit_logs", "action = 'rlspy-probe'"),
            ("refresh_tokens", "token_hash LIKE 'rlspy-%'"),
        ):
            async with c.begin():
                await _set_ctx(c, "")
                n = (await c.execute(text(f"SELECT count(*) FROM {table} WHERE {where}"))).scalar()
            assert n == 0, f"{table} leaked {n} rows with no context"
    finally:
        await c.close()
        await eng.dispose()


async def test_tenant_sees_only_own_rows(tenants):
    a, suf = tenants["a"], tenants["suf"]
    eng, c = await _app_conn()
    try:
        async with c.begin():
            await _set_ctx(c, a)
            emails = (
                (
                    await c.execute(
                        text("SELECT email FROM users WHERE email LIKE 'rlspy-%@x.com' ORDER BY 1")
                    )
                )
                .scalars()
                .all()
            )
            admns = (
                (
                    await c.execute(
                        text(
                            "SELECT admission_number FROM students WHERE admission_number LIKE 'RLSPY-%'"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert emails == [f"rlspy-a-{suf}@x.com"]
        assert admns == [f"RLSPY-A-{suf}"]
    finally:
        await c.close()
        await eng.dispose()


async def test_cross_tenant_write_update_delete_blocked(tenants):
    a, b, suf = tenants["a"], tenants["b"], tenants["suf"]
    owner = create_async_engine(settings.async_database_uri)
    eng, c = await _app_conn()
    try:
        # Resolve B's parent id as the owner so the evil INSERT satisfies every
        # constraint EXCEPT the RLS WITH CHECK (which must reject it).
        async with owner.connect() as oc:
            pb = (
                await oc.execute(
                    text("SELECT id FROM parents WHERE school_id = CAST(:s AS uuid) LIMIT 1"),
                    {"s": b},
                )
            ).scalar()
        # Cross-tenant INSERT is rejected (WITH CHECK).
        with pytest.raises(Exception):
            async with c.begin():
                await _set_ctx(c, a)
                await c.execute(
                    text(
                        "INSERT INTO students (school_id, admission_number, first_name,"
                        " last_name, dob, parent_id) VALUES "
                        "(CAST(:s AS uuid), 'RLSPY-EVIL', 'E', 'Vil', '2015-01-01', :p)"
                    ),
                    {"s": b, "p": pb},
                )
        # Cross-tenant UPDATE matches zero rows (USING filters them out).
        async with c.begin():
            await _set_ctx(c, a)
            await c.execute(
                text("UPDATE users SET email = 'rlspy-hacked@x.com' WHERE email = :e"),
                {"e": f"rlspy-b-{suf}@x.com"},
            )
        async with owner.connect() as oc:
            n = (
                await oc.execute(
                    text("SELECT count(*) FROM users WHERE email = 'rlspy-hacked@x.com'")
                )
            ).scalar()
        assert n == 0
        # Cross-tenant DELETE matches zero rows.
        async with c.begin():
            await _set_ctx(c, a)
            await c.execute(
                text("DELETE FROM users WHERE email = :e"), {"e": f"rlspy-b-{suf}@x.com"}
            )
        async with owner.connect() as oc:
            n = (
                await oc.execute(
                    text("SELECT count(*) FROM users WHERE email = :e"),
                    {"e": f"rlspy-b-{suf}@x.com"},
                )
            ).scalar()
        assert n == 1
    finally:
        await c.close()
        await eng.dispose()
        await owner.dispose()


async def test_bypass_sees_everything(tenants):
    eng, c = await _app_conn()
    try:
        async with c.begin():
            await _set_ctx(c, "", "on")
            n = (
                await c.execute(text("SELECT count(*) FROM users WHERE email LIKE 'rlspy-%@x.com'"))
            ).scalar()
        assert n == 2
    finally:
        await c.close()
        await eng.dispose()


async def test_preauth_lookups_work_without_context(tenants):
    a, ua, suf = tenants["a"], tenants["ua"], tenants["suf"]
    eng, c = await _app_conn()
    try:
        async with c.begin():
            await _set_ctx(c, "")  # explicitly no context
            row = (
                (
                    await c.execute(
                        text("SELECT * FROM public.app_auth_lookup(:e)"),
                        {"e": f"rlspy-a-{suf}@x.com"},
                    )
                )
                .mappings()
                .first()
            )
            assert row is not None and str(row["user_id"]) == ua and str(row["school_id"]) == a
            adm = (
                await c.execute(
                    text("SELECT user_id FROM public.app_auth_lookup(:x)"),
                    {"x": f"RLSPY-A-{suf}"},
                )
            ).scalar()
            assert str(adm) == ua
            sch = (
                await c.execute(
                    text("SELECT id FROM public.app_school_public(:s)"), {"s": f"rlspy-a-{suf}"}
                )
            ).scalar()
            assert str(sch) == a
            taken, free = (
                await c.execute(
                    text("SELECT public.app_email_taken(:t), public.app_email_taken(:f)"),
                    {"t": f"rlspy-a-{suf}@x.com", "f": f"rlspy-nobody-{suf}@x.com"},
                )
            ).first()
            assert (taken, free) == (True, False)
    finally:
        await c.close()
        await eng.dispose()


async def test_token_tables_scoped_to_owner_tenant(tenants):
    a, b, ua = tenants["a"], tenants["b"], tenants["ua"]
    eng, c = await _app_conn()
    try:
        h = f"rlspy-{tenants['suf']}"
        async with c.begin():
            await _set_ctx(c, a)
            await c.execute(
                text(
                    "INSERT INTO refresh_tokens (user_id, token_hash, expires_at,"
                    " family_expires_at) VALUES "
                    "(CAST(:u AS uuid), :h, now() + interval '1 day',"
                    " now() + interval '30 days')"
                ),
                {"u": ua, "h": h},
            )
        # Owner's tenant sees it; the other tenant doesn't.
        async with c.begin():
            await _set_ctx(c, a)
            n_a = (
                await c.execute(
                    text("SELECT count(*) FROM refresh_tokens WHERE token_hash = :h"), {"h": h}
                )
            ).scalar()
        async with c.begin():
            await _set_ctx(c, b)
            n_b = (
                await c.execute(
                    text("SELECT count(*) FROM refresh_tokens WHERE token_hash = :h"), {"h": h}
                )
            ).scalar()
        assert (n_a, n_b) == (1, 0)
        # The lookup function resolves it without context (refresh path).
        async with c.begin():
            await _set_ctx(c, "")
            found = (
                await c.execute(text("SELECT user_id FROM public.app_refresh_lookup(:h)"), {"h": h})
            ).scalar()
        assert str(found) == ua
    finally:
        await c.close()
        await eng.dispose()


async def test_audit_logs_append_only(tenants):
    a = tenants["a"]
    eng, c = await _app_conn()
    try:
        async with c.begin():
            await _set_ctx(c, a)
            await c.execute(
                text(
                    "INSERT INTO audit_logs (school_id, action) VALUES (CAST(:s AS uuid), 'rlspy-probe')"
                ),
                {"s": a},
            )
        with pytest.raises(Exception):
            async with c.begin():
                await _set_ctx(c, a)
                await c.execute(
                    text("UPDATE audit_logs SET action = 'x' WHERE action = 'rlspy-probe'")
                )
        with pytest.raises(Exception):
            async with c.begin():
                await _set_ctx(c, a)
                await c.execute(text("DELETE FROM audit_logs WHERE action = 'rlspy-probe'"))
    finally:
        await c.close()
        await eng.dispose()


async def test_schools_strict_and_plans_read_open(tenants):
    a = tenants["a"]
    eng, c = await _app_conn()
    try:
        # schools: no context -> nothing; own context -> own row only.
        async with c.begin():
            await _set_ctx(c, "")
            n0 = (
                await c.execute(text("SELECT count(*) FROM schools WHERE subdomain LIKE 'rlspy-%'"))
            ).scalar()
        async with c.begin():
            await _set_ctx(c, a)
            subs = (
                (
                    await c.execute(
                        text("SELECT subdomain FROM schools WHERE subdomain LIKE 'rlspy-%'")
                    )
                )
                .scalars()
                .all()
            )
        assert n0 == 0
        assert subs == [f"rlspy-a-{tenants['suf']}"]
        # subscription_plans: SELECT open (public catalog), INSERT denied without bypass.
        async with c.begin():
            await _set_ctx(c, "")
            await c.execute(text("SELECT count(*) FROM subscription_plans"))
        with pytest.raises(Exception):
            async with c.begin():
                await _set_ctx(c, "")
                await c.execute(
                    text(
                        "INSERT INTO subscription_plans (name, price_monthly, price_annual)"
                        " VALUES ('RLSPY', 1, 1)"
                    )
                )
    finally:
        await c.close()
        await eng.dispose()
