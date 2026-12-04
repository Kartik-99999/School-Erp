"""Startup RLS verifier semantics (S01 RLS-F2 / S05).

The production startup gate must verify actual security semantics, not names:
each test induces one drift on the shared test database, asserts the
verifier rejects it, and re-converges via ``enable_rls.main()`` so the suite
always ends in a clean state. Skipped when the app role is unreachable.
"""

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.db.rls_verify import verify_rls_enforced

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


@pytest_asyncio.fixture
async def app_engine():
    if not await _reachable(APP_URI):
        pytest.skip(f"RLS role {APP_ROLE!r} not reachable — run enable_rls.py on a local DB")
    eng = create_async_engine(APP_URI)
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def owner():
    eng = create_async_engine(settings.async_database_uri)
    yield eng
    await eng.dispose()


async def _reconverge():
    import enable_rls

    await enable_rls.main()


async def _exec(owner, sql):
    async with owner.begin() as c:
        await c.execute(text(sql))


async def test_verifier_passes_healthy_state(app_engine):
    await verify_rls_enforced(app_engine)


async def test_verifier_rejects_redefined_predicate(app_engine, owner):
    await _exec(owner, "DROP POLICY tenant_isolation ON students")
    await _exec(owner, "CREATE POLICY tenant_isolation ON students USING (true) WITH CHECK (true)")
    try:
        with pytest.raises(RuntimeError, match="not the canonical strict form"):
            await verify_rls_enforced(app_engine)
    finally:
        await _reconverge()


async def test_verifier_rejects_dropped_policy(app_engine, owner):
    await _exec(owner, "DROP POLICY tenant_isolation ON students")
    try:
        with pytest.raises(RuntimeError, match="without an RLS policy"):
            await verify_rls_enforced(app_engine)
    finally:
        await _reconverge()


async def test_verifier_rejects_dropped_plans_pair(app_engine, owner):
    await _exec(owner, "DROP POLICY plan_read ON subscription_plans")
    await _exec(owner, "DROP POLICY plan_admin_write ON subscription_plans")
    try:
        with pytest.raises(RuntimeError, match="subscription_plans"):
            await verify_rls_enforced(app_engine)
    finally:
        await _reconverge()


async def test_verifier_rejects_unguarded_new_table(app_engine, owner):
    await _exec(owner, "CREATE TABLE public.m2_canary(id uuid)")
    try:
        with pytest.raises(RuntimeError, match="m2_canary"):
            await verify_rls_enforced(app_engine)
    finally:
        await _exec(owner, "DROP TABLE public.m2_canary")


async def test_verifier_rejects_dropped_lookup_fn(app_engine, owner):
    await _exec(owner, "DROP FUNCTION public.app_auth_lookup(TEXT)")
    try:
        with pytest.raises(RuntimeError, match="pre-auth functions are"):
            await verify_rls_enforced(app_engine)
    finally:
        await _reconverge()


async def test_verifier_rejects_dummy_lookup_fn(app_engine, owner):
    await _exec(
        owner,
        "CREATE FUNCTION public.app_dummy() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$",
    )
    try:
        with pytest.raises(RuntimeError, match="pre-auth functions are"):
            await verify_rls_enforced(app_engine)
    finally:
        await _exec(owner, "DROP FUNCTION public.app_dummy()")


async def test_verifier_rejects_audit_write_grant(app_engine, owner):
    await _exec(owner, f"GRANT UPDATE, DELETE ON public.audit_logs TO {APP_ROLE}")
    try:
        with pytest.raises(RuntimeError, match="append-only violated"):
            await verify_rls_enforced(app_engine)
    finally:
        await _reconverge()


async def test_verifier_rejects_extra_policy(app_engine, owner):
    await _exec(owner, "CREATE POLICY extra_open ON students USING (true)")
    try:
        with pytest.raises(RuntimeError, match="unexpected extra policies"):
            await verify_rls_enforced(app_engine)
    finally:
        await _reconverge()
