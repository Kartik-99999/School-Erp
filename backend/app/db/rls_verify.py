"""Production startup verification for Row-Level Security.

``verify_rls_enforced`` fails closed when the app's own database connection
could bypass tenant isolation:

  * the role is a superuser / has BYPASSRLS, or owns the app tables (owners
    bypass non-forced RLS) — i.e. the app is (mis)configured with
    migration/owner credentials;
  * any ``school_id`` table lacks RLS or has no policy (drift: a migration
    added a table without re-running ``enable_rls.py``);
  * any policy's actual predicate doesn't enforce tenant isolation (a
    redefined permissive ``tenant_isolation ... USING (true)`` must fail —
    names alone are never trusted);
  * an unexpected table without ``school_id`` ships without RLS;
  * the pre-auth lookup functions are missing, weakened, or misconfigured.

Run at startup in production (see ``app.main`` lifespan); runnable as a script
for CI / deploy checks: ``PYTHONPATH=. ./venv/bin/python -m app.db.rls_verify``
(exit 0 = enforced, 1 = not enforced).
"""

import asyncio
import re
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
        # Strictness, not just existence: a later-added permissive policy would
        # OR-override the strict one, so every school_id table must carry
        # EXACTLY the installer's policy set ({tenant_isolation}) — no extras.
        strict = (
            await conn.execute(
                text(
                    "SELECT p.tablename, p.policyname FROM pg_policies p "
                    "JOIN information_schema.columns c ON c.table_name = p.tablename "
                    "  AND c.table_schema = 'public' AND c.column_name = 'school_id' "
                    "WHERE p.schemaname = 'public' AND p.policyname <> 'tenant_isolation' "
                    "ORDER BY 1, 2"
                )
            )
        ).all()
        if strict:
            raise RuntimeError(
                "RLS check FAILED: unexpected extra policies (permissive drift — "
                "policies OR together, so any extra can override tenant_isolation): "
                + ", ".join(f"{t}.{p}" for t, p in strict)
                + " — re-run enable_rls.py to converge."
            )
        # Semantics, not names: a redefined `tenant_isolation ... USING (true)`
        # would pass every check above. The stored predicate must actually
        # reference the tenant column AND both RLS settings (fail-closed tenant
        # match OR explicit bypass).
        weak = (
            (
                await conn.execute(
                    text(
                        "SELECT p.tablename FROM pg_policies p "
                        "JOIN information_schema.columns c ON c.table_name = p.tablename "
                        "  AND c.table_schema = 'public' AND c.column_name = 'school_id' "
                        "WHERE p.schemaname = 'public' AND p.policyname = 'tenant_isolation' "
                        "  AND (coalesce(p.qual, '') NOT LIKE '%school_id%' "
                        "    OR coalesce(p.qual, '') NOT LIKE '%app.current_tenant%' "
                        "    OR coalesce(p.qual, '') NOT LIKE '%app.bypass_rls%' "
                        "    OR coalesce(p.with_check, '') NOT LIKE '%school_id%') "
                        "ORDER BY 1"
                    )
                )
            )
            .scalars()
            .all()
        )
        if weak:
            raise RuntimeError(
                "RLS check FAILED: tenant_isolation predicate weakened (must match "
                "school_id to app.current_tenant or app.bypass_rls) on: "
                + ", ".join(weak)
                + " — re-run enable_rls.py to converge."
            )
        # Tables without school_id: only the known set may exist unguarded.
        # Anything else (a future token/OTP-style table) must carry RLS +
        # at least one policy, or a migration ships an open table with a
        # green startup check. alembic_version is migration bookkeeping.
        stray = (
            (
                await conn.execute(
                    text(
                        "SELECT t.tablename FROM pg_tables t "
                        "JOIN pg_class pc ON pc.relname = t.tablename "
                        "JOIN pg_namespace pn ON pn.oid = pc.relnamespace "
                        "  AND pn.nspname = 'public' "
                        "WHERE t.schemaname = 'public' "
                        "  AND NOT EXISTS (SELECT 1 FROM information_schema.columns c "
                        "    WHERE c.table_schema = 'public' AND c.table_name = t.tablename "
                        "    AND c.column_name = 'school_id') "
                        "  AND (NOT pc.relrowsecurity OR NOT EXISTS "
                        "    (SELECT 1 FROM pg_policies p "
                        "     WHERE p.schemaname = 'public' AND p.tablename = t.tablename)) "
                        "ORDER BY 1"
                    )
                )
            )
            .scalars()
            .all()
        )
        stray = [t for t in stray if t != "alembic_version"]
        if stray:
            raise RuntimeError(
                "RLS check FAILED: tables without school_id and without RLS: "
                + ", ".join(stray)
                + " — add tenant scoping or an explicit exception in enable_rls.py."
            )
        # The known non-school tables must carry exactly their installer policy
        # sets (unconditional — an empty set means the policies were dropped).
        expected_sets = {
            "schools": ["tenant_isolation"],
            "refresh_tokens": ["tenant_isolation"],
            "password_reset_tokens": ["tenant_isolation"],
            "two_factor_secrets": ["tenant_isolation"],
            "two_factor_recovery_codes": ["tenant_isolation"],
            "subscription_plans": ["plan_admin_write", "plan_read"],
        }
        for table, want in sorted(expected_sets.items()):
            got = (
                (
                    await conn.execute(
                        text(
                            "SELECT policyname FROM pg_policies "
                            "WHERE schemaname = 'public' AND tablename = :t ORDER BY 1"
                        ),
                        {"t": table},
                    )
                )
                .scalars()
                .all()
            )
            if sorted(got) != want:
                raise RuntimeError(
                    f"RLS check FAILED: {table} policies are {sorted(got)}, "
                    f"expected {want} — re-run enable_rls.py to converge."
                )
        # Special-table predicate semantics: schools must match on id-to-tenant,
        # token tables on owner-tenant, plans read must stay open and plans
        # write bypass-only.
        sem = (
            await conn.execute(
                text(
                    "SELECT tablename, policyname, cmd, coalesce(qual, ''), "
                    "coalesce(with_check, '') FROM pg_policies "
                    "WHERE schemaname = 'public' AND ("
                    " (tablename = 'schools') "
                    " OR (tablename IN ('refresh_tokens', 'password_reset_tokens', "
                    "  'two_factor_secrets', 'two_factor_recovery_codes')) "
                    " OR (tablename = 'subscription_plans'))"
                )
            )
        ).all()
        for table, policy, cmd, qual, check in sem:
            ok = (
                table == "schools"
                and "app.current_tenant" in qual
                and "app.bypass_rls" in qual
                or table
                in (
                    "refresh_tokens",
                    "password_reset_tokens",
                    "two_factor_secrets",
                    "two_factor_recovery_codes",
                )
                and "app.bypass_rls" in qual
                and "EXISTS" in qual
                or table == "subscription_plans"
                and (
                    (policy == "plan_read" and cmd == "SELECT" and qual == "true")
                    or (policy == "plan_admin_write" and "app.bypass_rls" in qual)
                )
            )
            if not ok:
                raise RuntimeError(
                    f"RLS check FAILED: {table}.{policy} predicate weakened "
                    f"(qual={qual[:80]!r}) — re-run enable_rls.py to converge."
                )
        # audit_logs append-only: no non-owner role may hold UPDATE/DELETE.
        # Parsed from the ACL (role-name agnostic), so drift fails loudly.
        relacl = (
            await conn.execute(
                text("SELECT relacl::text FROM pg_class WHERE relname = 'audit_logs'")
            )
        ).scalar() or ""
        owner = (
            await conn.execute(
                text(
                    "SELECT tableowner FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename = 'audit_logs'"
                )
            )
        ).scalar()
        for entry in relacl.strip("{}").split(","):
            who, _, privs = entry.partition("=")
            privs = privs.split("/")[0]
            if who != owner and ("w" in privs or "d" in privs):
                raise RuntimeError(
                    f"RLS check FAILED: audit_logs grants UPDATE/DELETE to {who!r} "
                    f"({relacl}) — append-only violated. Re-run enable_rls.py."
                )
        # Pre-auth functions: exact names, SECURITY DEFINER, pinned search_path,
        # no PUBLIC execute, and not owned by the calling (app) role — a dummy
        # count would pass any one of these drifting.
        want_fns = {
            "app_auth_lookup",
            "app_refresh_lookup",
            "app_reset_lookup",
            "app_user_context",
            "app_email_taken",
            "app_school_public",
        }
        fns = (
            await conn.execute(
                text(
                    "SELECT p.proname, p.prosecdef, "
                    "  coalesce(p.proconfig::text, ''), "
                    "  pg_get_userbyid(p.proowner), "
                    "  coalesce(p.proacl::text, '') "
                    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'public' AND p.proname LIKE 'app_%'"
                )
            )
        ).all()
        got_names = {r[0] for r in fns}
        if got_names != want_fns:
            raise RuntimeError(
                f"RLS check FAILED: pre-auth functions are {sorted(got_names)}, "
                f"expected {sorted(want_fns)} — re-run enable_rls.py."
            )
        is_super = bool(role["rolsuper"])
        for name, secdef, proconfig, fnowner, acl in fns:
            problems = []
            if not secdef:
                problems.append("not SECURITY DEFINER")
            if "search_path=public, pg_temp" not in proconfig:
                problems.append(f"search_path drift ({proconfig!r})")
            if acl == "" or re.search(r"[{,]=X/", acl):
                # Empty ACL = PG default = PUBLIC has EXECUTE; otherwise an
                # entry with an EMPTY grantee (=X/...) means PUBLIC. A named
                # grant (role=X/...) is fine.
                problems.append("PUBLIC can EXECUTE")
            if not is_super and fnowner == role["rolname"]:
                problems.append(f"owned by app role {fnowner!r} (must be migration owner)")
            if problems:
                raise RuntimeError(
                    f"RLS check FAILED: function public.{name}: "
                    + "; ".join(problems)
                    + " — re-run enable_rls.py."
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
