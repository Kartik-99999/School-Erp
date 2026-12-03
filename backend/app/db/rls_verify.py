"""Production startup verification for Row-Level Security.

``verify_rls_enforced`` fails closed when the app's own database connection
could bypass tenant isolation:

  * the role is a superuser / has BYPASSRLS, or owns the app tables (owners
    bypass non-forced RLS) — i.e. the app is (mis)configured with
    migration/owner credentials;
  * any ``school_id`` table lacks RLS or has no policy (drift: a migration
    added a table without re-running ``enable_rls.py``);
  * the pre-auth lookup functions are missing.

Run at startup in production (see ``app.main`` lifespan); runnable as a script
for CI / deploy checks: ``PYTHONPATH=. ./venv/bin/python -m app.db.rls_verify``
(exit 0 = enforced, 1 = not enforced).
"""

import asyncio
import sys

from sqlalchemy import text


async def verify_rls_enforced(engine) -> None:
    """Raise ``RuntimeError`` if tenant isolation is not enforced on ``engine``."""
    async with engine.connect() as conn:
        role = (
            (
                await conn.execute(
                    text(
                        "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles "
                        "WHERE rolname = current_user"
                    )
                )
            )
            .mappings()
            .first()
        )
        if role is None:  # pragma: no cover — current_user always resolves
            raise RuntimeError("RLS check: could not resolve current_user")
        if role["rolsuper"] or role["rolbypassrls"]:
            raise RuntimeError(
                f"RLS check FAILED: app role {role['rolname']!r} is a superuser or has "
                "BYPASSRLS — configure a dedicated NOBYPASSRLS APP_DB_USER (see enable_rls.py)."
            )
        owned = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM pg_tables "
                    "WHERE schemaname = 'public' AND tableowner = current_user"
                )
            )
        ).scalar()
        if owned:
            raise RuntimeError(
                f"RLS check FAILED: app role {role['rolname']!r} owns {owned} table(s) — "
                "table owners bypass RLS. Run the app as the dedicated APP_DB_USER."
            )
        missing = (
            (
                await conn.execute(
                    text(
                        "SELECT c.table_name FROM information_schema.columns c "
                        "JOIN information_schema.tables tb ON tb.table_name = c.table_name "
                        "  AND tb.table_schema = c.table_schema "
                        "JOIN pg_class pc ON pc.relname = c.table_name "
                        "JOIN pg_namespace pn ON pn.oid = pc.relnamespace AND pn.nspname = 'public' "
                        "WHERE c.table_schema = 'public' AND c.column_name = 'school_id' "
                        "  AND tb.table_type = 'BASE TABLE' "
                        "  AND (NOT pc.relrowsecurity OR NOT EXISTS "
                        "    (SELECT 1 FROM pg_policies p "
                        "     WHERE p.schemaname = 'public' AND p.tablename = c.table_name)) "
                        "ORDER BY 1"
                    )
                )
            )
            .scalars()
            .all()
        )
        if missing:
            raise RuntimeError(
                "RLS check FAILED: tenant tables without an RLS policy: "
                + ", ".join(missing)
                + " — re-run enable_rls.py after migrations that add tables."
            )
        fns = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'public' AND p.proname LIKE 'app_%'"
                )
            )
        ).scalar()
        if not fns:
            raise RuntimeError(
                "RLS check FAILED: no app_* pre-auth lookup functions found — " "run enable_rls.py."
            )


async def verify_app_connection() -> None:
    """Verify RLS on a throwaway engine bound to the caller's event loop.

    Used by the startup lifespan: it never touches the serving pool, so the
    check can't poison pooled connections across event loops or hold serving
    pool slots at boot.
    """
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.config import settings

    engine = create_async_engine(settings.app_database_uri)
    try:
        await verify_rls_enforced(engine)
    finally:
        await engine.dispose()


async def _script_main() -> int:
    try:
        await verify_app_connection()
    except Exception as e:  # noqa: BLE001 — script reports and exits nonzero
        print(f"NOT ENFORCED: {e}")
        return 1
    print("RLS enforced.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_script_main()))
