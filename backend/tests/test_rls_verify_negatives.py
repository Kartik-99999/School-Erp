"""rls_verify.py negative tests (F3): weakened policies must fail the gate.

Disposable database ``rlsneg_verify`` (dropped after): ``alembic upgrade
head`` + the real ``enable_rls.py`` installer run via subprocess — the same
commands CI and deploy use. Each test weakens exactly one thing as the
owner, asserts ``verify_rls_enforced`` (app role) raises, then restores the
canonical policy from the installer's own constants and asserts the gate
passes again (proving restore/convergence, not just failure).

The smuggled-tautology and vacuous-OR variants additionally assert the OLD
substring-only check would have PASSED them — negative controls proving the
hole this closes, not just the new behavior.
"""

import os
import subprocess
import sys
import uuid
from contextlib import asynccontextmanager
from urllib.parse import quote_plus

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.db.rls_verify import verify_rls_enforced

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)
DB = "rlsneg_verify"
APP_ROLE = settings.APP_DB_USER or "educore_app"
APP_PW = settings.APP_DB_PASSWORD or "educore_app"

_OWNER_PW = quote_plus(settings.POSTGRES_PASSWORD or "")
OWNER_URI = (
    f"postgresql+asyncpg://{settings.POSTGRES_USER or 'postgres'}"
    f"{':' + _OWNER_PW if _OWNER_PW else ''}@"
    f"{settings.POSTGRES_SERVER or 'localhost'}:{settings.POSTGRES_PORT or 5432}/{DB}"
)
APP_URI = (
    f"postgresql+asyncpg://{APP_ROLE}:{quote_plus(APP_PW)}@"
    f"{settings.POSTGRES_SERVER or 'localhost'}:{settings.POSTGRES_PORT or 5432}/{DB}"
)


def _psql_env():
    env = dict(os.environ)
    env.update(
        {
            "PGHOST": settings.POSTGRES_SERVER or "localhost",
            "PGPORT": str(settings.POSTGRES_PORT or 5432),
            "PGUSER": settings.POSTGRES_USER or "postgres",
            "PGPASSWORD": settings.POSTGRES_PASSWORD or "",
        }
    )
    return env


def _psql(dbname, sql):
    return subprocess.run(
        ["psql", "-d", dbname, "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True,
        text=True,
        env=_psql_env(),
        check=False,
    )


def _old_substring_ok(qual: str, check: str) -> bool:
    """The pre-F3 check: pass iff all magic substrings are present."""
    return (
        "school_id" in qual
        and "app.current_tenant" in qual
        and "app.bypass_rls" in qual
        and "school_id" in check
    )


@asynccontextmanager
async def _engine(uri):
    eng = create_async_engine(uri)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture(scope="module")
def negdb():
    """Disposable RLS-installed database (sync setup: zero event-loop
    scope issues). Skips only when the cluster itself is unreachable; an
    unreachable app role AFTER install is a loud failure, not a skip."""
    if _psql("postgres", "SELECT 1").returncode != 0:
        pytest.skip("Postgres unreachable for rls_verify negative tests")
    assert _psql("postgres", f"DROP DATABASE IF EXISTS {DB}").returncode == 0
    assert _psql("postgres", f"CREATE DATABASE {DB}").returncode == 0
    env = dict(os.environ, POSTGRES_DB=DB, PYTHONPATH=".")
    alembic = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
    )
    assert alembic.returncode == 0, alembic.stderr[-1500:]
    install = subprocess.run(
        [sys.executable, "enable_rls.py"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
    )
    assert install.returncode == 0, install.stderr[-1500:] + install.stdout[-500:]
    yield {"owner": OWNER_URI, "app": APP_URI}
    assert _psql("postgres", f"DROP DATABASE IF EXISTS {DB}").returncode == 0


async def _set_policy(owner_uri, table, using, check=None):
    wc = f" WITH CHECK ({check})" if check is not None else ""
    async with _engine(owner_uri) as eng:
        async with eng.begin() as conn:
            await conn.execute(text(f'DROP POLICY IF EXISTS tenant_isolation ON public."{table}"'))
            await conn.execute(
                text(f'CREATE POLICY tenant_isolation ON public."{table}" ' f"USING ({using}){wc}")
            )


async def _restore(negdb, table):
    """Reinstall the canonical policy from the installer's own constants."""
    import enable_rls

    if table == "schools":
        pred = enable_rls.SCHOOL_PREDICATE
    elif table in enable_rls.USER_SCOPED_TABLES:
        pred = enable_rls._user_scoped_predicate(table)
    else:
        pred = enable_rls.STRICT_PREDICATE
    await _set_policy(negdb["owner"], table, pred, pred)


async def _expect_fail(app_uri, match):
    with pytest.raises(RuntimeError, match=match):
        async with _engine(app_uri) as eng:
            await verify_rls_enforced(eng)


async def _expect_pass(app_uri):
    async with _engine(app_uri) as eng:
        await verify_rls_enforced(eng)  # must not raise


async def test_positive_control_fresh_install_passes(negdb):
    await _expect_pass(negdb["app"])


async def test_using_true_fails(negdb):
    await _set_policy(negdb["owner"], "students", "true", "true")
    try:
        await _expect_fail(negdb["app"], "not the canonical strict form")
    finally:
        await _restore(negdb, "students")
    await _expect_pass(negdb["app"])


async def test_literal_smuggled_tautology_fails(negdb):
    taut = (
        "'school_id app.current_tenant app.bypass_rls' "
        "= 'school_id app.current_tenant app.bypass_rls'"
    )
    assert _old_substring_ok(taut, taut) is True  # old check was blind here
    await _set_policy(negdb["owner"], "students", taut, taut)
    try:
        await _expect_fail(negdb["app"], "not the canonical strict form")
    finally:
        await _restore(negdb, "students")
    await _expect_pass(negdb["app"])


async def test_vacuous_or_fails(negdb):
    vacuous = (
        "school_id IS NOT NULL "
        "OR current_setting('app.current_tenant', true) IS NOT NULL "
        "OR current_setting('app.bypass_rls', true) <> 'zzz-never'"
    )
    assert _old_substring_ok(vacuous, vacuous) is True  # old check was blind here
    await _set_policy(negdb["owner"], "students", vacuous, vacuous)
    try:
        await _expect_fail(negdb["app"], "not the canonical strict form")
    finally:
        await _restore(negdb, "students")
    await _expect_pass(negdb["app"])


async def test_with_check_true_fails(negdb):
    import enable_rls

    await _set_policy(negdb["owner"], "students", enable_rls.STRICT_PREDICATE, "true")
    try:
        await _expect_fail(negdb["app"], "not the canonical strict form")
    finally:
        await _restore(negdb, "students")
    await _expect_pass(negdb["app"])


async def test_extra_policy_fails(negdb):
    async with _engine(negdb["owner"]) as eng:
        async with eng.begin() as conn:
            await conn.execute(text('CREATE POLICY open_all ON public."students" USING (true)'))
    try:
        await _expect_fail(negdb["app"], "unexpected extra policies")
    finally:
        async with _engine(negdb["owner"]) as eng:
            async with eng.begin() as conn:
                await conn.execute(text('DROP POLICY IF EXISTS open_all ON public."students"'))
    await _expect_pass(negdb["app"])


async def test_dropped_policy_fails(negdb):
    async with _engine(negdb["owner"]) as eng:
        async with eng.begin() as conn:
            await conn.execute(text('DROP POLICY tenant_isolation ON public."students"'))
    try:
        await _expect_fail(negdb["app"], "without an RLS policy")
    finally:
        await _restore(negdb, "students")
    await _expect_pass(negdb["app"])


async def test_rls_disabled_fails(negdb):
    async with _engine(negdb["owner"]) as eng:
        async with eng.begin() as conn:
            await conn.execute(text("ALTER TABLE public.students DISABLE ROW LEVEL SECURITY"))
    try:
        await _expect_fail(negdb["app"], "without an RLS policy")
    finally:
        async with _engine(negdb["owner"]) as eng:
            async with eng.begin() as conn:
                await conn.execute(text("ALTER TABLE public.students ENABLE ROW LEVEL SECURITY"))
    await _expect_pass(negdb["app"])


async def test_token_table_using_true_fails(negdb):
    await _set_policy(negdb["owner"], "refresh_tokens", "true", "true")
    try:
        await _expect_fail(negdb["app"], r"refresh_tokens\.tenant_isolation")
    finally:
        await _restore(negdb, "refresh_tokens")
    await _expect_pass(negdb["app"])


async def test_schools_using_true_fails(negdb):
    await _set_policy(negdb["owner"], "schools", "true", "true")
    try:
        await _expect_fail(negdb["app"], r"schools\.tenant_isolation")
    finally:
        await _restore(negdb, "schools")
    await _expect_pass(negdb["app"])


async def test_behavioral_probe_catches_cross_tenant_leak(negdb):
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    async with _engine(negdb["owner"]) as eng:
        async with eng.begin() as conn:
            for suf in (a, b):
                await conn.execute(
                    text("INSERT INTO public.schools (name, subdomain) " "VALUES (:n, :s)"),
                    {"n": f"Neg {suf[:8]}", "s": f"neg-{suf[:8]}"},
                )
    await _expect_pass(negdb["app"])  # probe live: 2 rows, 0 visible
    await _set_policy(negdb["owner"], "schools", "true", "true")
    try:
        # Canonical check fires first on this weakening; the probe is the
        # backstop — prove it independently by asserting visibility directly.
        async with _engine(negdb["app"]) as eng:
            async with eng.connect() as conn:
                await conn.execute(text("RESET app.bypass_rls"))
                await conn.execute(
                    text("SELECT set_config('app.current_tenant', :t, false)"),
                    {"t": str(uuid.uuid4())},
                )
                try:
                    n = (await conn.execute(text("SELECT count(*) FROM public.schools"))).scalar()
                    assert n == 2, f"weakened schools should leak both rows, saw {n}"
                finally:
                    await conn.execute(text("RESET app.current_tenant"))
                    await conn.execute(text("RESET app.bypass_rls"))
        await _expect_fail(negdb["app"], "canonical form")
    finally:
        await _restore(negdb, "schools")
    await _expect_pass(negdb["app"])
