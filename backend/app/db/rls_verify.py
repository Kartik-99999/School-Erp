"""Production startup verification for Row-Level Security.

``verify_rls_enforced`` fails closed when the app's own database connection
could bypass tenant isolation:

  * the role is a superuser / has BYPASSRLS, or owns the app tables (owners
    bypass non-forced RLS) — i.e. the app is (mis)configured with
    migration/owner credentials;
  * any ``school_id`` table lacks RLS or has no policy (drift: a migration
    added a table without re-running ``enable_rls.py``);
  * any policy's stored predicate isn't EXACTLY the installer's canonical
    form (whitespace-tolerant comparison — names AND substrings are never
    trusted: smuggled tautologies and vacuous ORs mention every magic
    string while permitting all rows);
  * a behavioral probe (bogus tenant, one table per predicate form) sees
    any row at all;
  * an unexpected table without ``school_id`` ships without RLS;
  * the pre-auth lookup functions are missing, weakened, or misconfigured.

Run at startup in production (see ``app.main`` lifespan); runnable as a script
for CI / deploy checks: ``PYTHONPATH=. ./venv/bin/python -m app.db.rls_verify``
(exit 0 = enforced, 1 = not enforced).
"""

import asyncio
import re
import sys
import uuid

from sqlalchemy import text

# Canonical policy predicates, EXACTLY as PostgreSQL 15 deparses the
# installer's expressions (enable_rls.py: STRICT_PREDICATE, SCHOOL_PREDICATE,
# _user_scoped_predicate, _BYPASS). Compared after whitespace normalization
# (single-line here vs. possible reflow in pg_policies) — token-level exact,
# whitespace-tolerant. Substring checks alone are INSUFFICIENT here: a stored
# tautology such as USING ('school_id app.current_tenant app.bypass_rls' =
# 'school_id app.current_tenant app.bypass_rls') contains every magic string
# while permitting all rows, as does a vacuous `... OR true`. Any deviation
# from these forms fails loudly. Regenerate from a fresh enable_rls.py install
# if the installer predicates ever change (both files version together).
_CTX = "(NULLIF(current_setting('app.current_tenant'::text, true), ''::text))::uuid"
_BYPASS_ONLY = "(current_setting('app.bypass_rls'::text, true) = 'on'::text)"
_STRICT_QUAL = f"((school_id = {_CTX}) OR {_BYPASS_ONLY})"
_SCHOOL_QUAL = f"((id = {_CTX}) OR {_BYPASS_ONLY})"
# Expected-predicate template: compared as DATA against pg_policies output,
# never executed. The {table} slot is filled only from _TOKEN_TABLES.
_TOKEN_QUAL_TEMPLATE = (
    f"({_BYPASS_ONLY} OR (EXISTS ( SELECT 1 FROM users u "  # nosec B608
    f"WHERE ((u.id = {{table}}.user_id) AND (u.school_id = {_CTX})))))"
)
_TOKEN_TABLES = (
    "refresh_tokens",
    "password_reset_tokens",
    "two_factor_secrets",
    "two_factor_recovery_codes",
)
_WS_RE = re.compile(r"\s+")


def _normalize_predicate(text_value: str | None) -> str:
    return _WS_RE.sub(" ", text_value or "").strip()


async def verify_rls_enforced(engine) -> None:
    """Raise ``RuntimeError`` if tenant isolation is not enforced on ``engine``."""
    async with engine.connect() as conn:
        # Canonical deparsed predicates below are PostgreSQL 15 output. The
        # deparser can reflow across major versions, so refuse to vouch on
        # anything else — loudly, not silently.
        version_num = int((await conn.execute(text("SHOW server_version_num"))).scalar() or 0)
        if version_num // 10000 != 15:
            raise RuntimeError(
                f"RLS check FAILED: canonical predicates are captured for "
                f"PostgreSQL 15, server reports version_num {version_num} — "
                f"re-capture _STRICT_QUAL/_SCHOOL_QUAL/_TOKEN_QUAL_TEMPLATE "
                f"on the new major before trusting this gate."
            )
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
        # Semantics, not names AND not substrings: the stored predicate must
        # be EXACTLY the installer's canonical form (whitespace-tolerant).
        # Substring checks would pass a smuggled tautology
        # (USING ('school_id ...' = 'school_id ...')) or a vacuous OR that
        # mentions every magic string while permitting all rows.
        rows = (
            await conn.execute(
                text(
                    "SELECT p.tablename, coalesce(p.qual, ''), "
                    "coalesce(p.with_check, '') FROM pg_policies p "
                    "JOIN information_schema.columns c ON c.table_name = p.tablename "
                    "  AND c.table_schema = 'public' AND c.column_name = 'school_id' "
                    "WHERE p.schemaname = 'public' AND p.policyname = 'tenant_isolation' "
                    "ORDER BY 1"
                )
            )
        ).all()
        want = _normalize_predicate(_STRICT_QUAL)
        weak = sorted(
            t
            for t, qual, check in rows
            if _normalize_predicate(qual) != want or _normalize_predicate(check) != want
        )
        if weak:
            raise RuntimeError(
                "RLS check FAILED: tenant_isolation predicate is not the "
                "canonical strict form on: "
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
        # Special-table predicate semantics, canonical-compared (same
        # rationale as above — no substring trust).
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
        want_school = _normalize_predicate(_SCHOOL_QUAL)
        want_bypass = _normalize_predicate(_BYPASS_ONLY)
        for table, policy, cmd, qual, check in sem:
            qn, cn = _normalize_predicate(qual), _normalize_predicate(check)
            if table == "schools":
                ok = qn == want_school and cn == want_school
            elif table in _TOKEN_TABLES:
                want_tok = _normalize_predicate(_TOKEN_QUAL_TEMPLATE.format(table=table))
                ok = qn == want_tok and cn == want_tok
            elif table == "subscription_plans":
                ok = (
                    policy == "plan_read"
                    and cmd == "SELECT"
                    and qn == "true"
                    or policy == "plan_admin_write"
                    and qn == want_bypass
                    and cn == want_bypass
                )
            else:  # pragma: no cover — query enumerates exactly these tables
                ok = False
            if not ok:
                raise RuntimeError(
                    f"RLS check FAILED: {table}.{policy} predicate is not the "
                    f"canonical form (qual={qual[:80]!r}) — re-run enable_rls.py."
                )
        # Behavioral proof, not just text: as the app role under a bogus
        # tenant, one table per predicate FORM (school_id / id-rooted /
        # EXISTS-scoped) must expose ZERO rows. This proves the enforcement
        # mechanism itself (settings wiring, RLS actually evaluated) beyond
        # the static form checks above; three tables bound the cost (a full
        # count(*) per table would seq-scan giants like audit_logs on every
        # boot). Read-only; vacuous on an empty database (the canonical
        # checks above carry the form guarantee there). Runs on a separate
        # connection; both settings are RESET in a finally so pooled
        # connections are never poisoned.
        bogus = str(uuid.uuid4())
        async with engine.connect() as probe:
            await probe.execute(text("RESET app.bypass_rls"))
            await probe.execute(
                text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": bogus},
            )
            try:
                # One hardcoded statement per probed table (identifiers
                # cannot be bind parameters, and interpolated text() trips
                # SAST gates — the fixed triple keeps it greppable).
                probes = (
                    ("schools", text('SELECT count(*) FROM public."schools"')),
                    ("students", text('SELECT count(*) FROM public."students"')),
                    (
                        "refresh_tokens",
                        text('SELECT count(*) FROM public."refresh_tokens"'),
                    ),
                )
                for t, stmt in probes:
                    n = (await probe.execute(stmt)).scalar()
                    if n:
                        raise RuntimeError(
                            f"RLS check FAILED: {n} row(s) of {t} visible "
                            f"to unmatched tenant {bogus} — policy not enforcing."
                        )
            finally:
                await probe.execute(text("RESET app.current_tenant"))
                await probe.execute(text("RESET app.bypass_rls"))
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
