"""Enable Postgres Row-Level Security for true multi-tenant isolation.

Run as the DB OWNER (postgres):
    cd backend && PYTHONPATH=. ./venv/bin/python enable_rls.py

Idempotent. Fail-closed: EVERY tenant-scoped table (any ``school_id`` column)
is visible/writable only when ``app.current_tenant`` matches, or when the
platform Super Admin's ``app.bypass_rls = 'on'`` is set. A request that forgets
to set tenant context sees NOTHING.

The pre-authentication paths (login, refresh, signup, password reset, public
school lookup, 2FA step-2) cannot set tenant context from a verified JWT yet,
so they resolve identity through narrow ``SECURITY DEFINER`` lookup functions
(owned by the migration owner, ``EXECUTE`` granted ONLY to the app role).
Direct table access without context is impossible for the app role.

Tables without ``school_id``:
  - schools: strict on ``id = app.current_tenant`` (+ bypass). Public reads go
    through ``app_school_public()`` (public fields only).
  - refresh_tokens / password_reset_tokens / two_factor_*: scoped to the
    token owner's tenant via an ``EXISTS`` check on users (+ bypass).
  - subscription_plans: platform catalog — SELECT open (name/price/features
    are public marketing data), writes bypass-only.
  - audit_logs: strict + the app role is REVOKED UPDATE/DELETE (append-only).

Also:
  2. Creates a non-owner login role (default ``educore_app``, NOBYPASSRLS) and
     grants it DML on all tables/sequences (plus default privileges for future
     tables). New school_id tables get NO policy until this script re-runs —
     the production startup check (app.main lifespan) fails closed on any
     policy-less tenant table, so drift is caught, not leaked.

Then set in backend/.env and restart the backend so the app connects as the
non-owner role -- RLS only applies to non-owners:
    APP_DB_USER=educore_app
    APP_DB_PASSWORD=<the password printed below>
Migrations keep using POSTGRES_USER (the owner).
"""

import asyncio
import re

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings

APP_ROLE = settings.APP_DB_USER or "educore_app"
APP_PASSWORD = settings.APP_DB_PASSWORD or "educore_app"

# Catalog-sourced identifiers are interpolated into DDL, so validate them defensively.
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

_CTX = "nullif(current_setting('app.current_tenant', true), '')::uuid"
_BYPASS = "current_setting('app.bypass_rls', true) = 'on'"

# Canonical strict predicate for school_id tables (+ audit_logs).
STRICT_PREDICATE = f"school_id = {_CTX} OR {_BYPASS}"
# schools is the tenant root: match on its own id.
SCHOOL_PREDICATE = f"id = {_CTX} OR {_BYPASS}"


def _user_scoped_predicate(table: str) -> str:
    """Predicate for user-keyed tables without school_id (refresh/reset/2FA
    tokens): reachable only when the token owner's school is the current
    tenant (or under Super-Admin bypass)."""
    return (
        f"{_BYPASS} OR EXISTS (SELECT 1 FROM public.users u "
        f"WHERE u.id = {table}.user_id AND u.school_id = {_CTX})"
    )


# Pre-authentication lookup functions. SECURITY DEFINER (they must read users
# rows across tenants before any context exists), owned by the migration owner,
# EXECUTE granted only to the app role. Each returns the minimum the caller
# needs; secrets (password hashes, TOTP secrets) never leave except to the
# code path that verifies the matching credential.
FUNCTIONS = {
    # Login step 1: resolve an email / admission number / employee id to the
    # user row (+ role name + 2FA state). Precedence matches the old ORM path:
    # email first, then admission number, then employee id.
    "app_auth_lookup": """
        CREATE OR REPLACE FUNCTION public.app_auth_lookup(p_identifier TEXT)
        RETURNS TABLE (user_id UUID, school_id UUID, email VARCHAR,
                       hashed_password VARCHAR, is_active BOOLEAN, is_deleted BOOLEAN,
                       role_id UUID, role_name VARCHAR, tfa_enabled BOOLEAN,
                       token_version INTEGER)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
          WITH candidates AS (
            SELECT usr.*, 0 AS rank FROM public.users usr
              WHERE usr.email = p_identifier AND usr.is_deleted = FALSE
            UNION ALL
            SELECT usr.*, 1 FROM public.students s
              JOIN public.users usr ON usr.id = s.user_id
              WHERE s.admission_number = p_identifier
                AND s.is_deleted = FALSE AND usr.is_deleted = FALSE
            UNION ALL
            SELECT usr.*, 2 FROM public.staff st
              JOIN public.users usr ON usr.id = st.user_id
              WHERE st.employee_id = p_identifier
                AND st.is_deleted = FALSE AND usr.is_deleted = FALSE
          ), u AS (SELECT * FROM candidates ORDER BY rank LIMIT 1),
          -- Admission numbers / employee ids are NOT globally unique, so the
          -- same identifier can match users in different schools. Email IS
          -- unique and always wins; otherwise multiple matches fail closed
          -- (no row) instead of logging into an arbitrary tenant.
          guard AS (
            SELECT EXISTS (SELECT 1 FROM candidates WHERE rank = 0) AS email_hit,
                   (SELECT count(DISTINCT id) FROM candidates WHERE rank >= 1)
                     AS non_email_n
          )
          SELECT u.id, u.school_id, u.email, u.hashed_password, u.is_active,
                 u.is_deleted, u.role_id, r.name, COALESCE(tf.is_enabled, FALSE),
                 COALESCE(u.token_version, 0)
          FROM u CROSS JOIN guard
          LEFT JOIN public.roles r ON r.id = u.role_id
          LEFT JOIN public.two_factor_secrets tf ON tf.user_id = u.id
          WHERE guard.email_hit OR guard.non_email_n <= 1
        $$""",
    # Refresh: resolve a presented token hash to the token row + owner context.
    "app_refresh_lookup": """
        CREATE OR REPLACE FUNCTION public.app_refresh_lookup(p_token_hash TEXT)
        RETURNS TABLE (token_id UUID, user_id UUID, school_id UUID, role_name VARCHAR,
                       email VARCHAR, is_active BOOLEAN, is_deleted BOOLEAN,
                       expires_at TIMESTAMPTZ, revoked_at TIMESTAMPTZ,
                       token_version INTEGER)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
          SELECT rt.id, u.id, u.school_id, r.name, u.email, u.is_active, u.is_deleted,
                 rt.expires_at, rt.revoked_at, COALESCE(u.token_version, 0)
          FROM public.refresh_tokens rt
          JOIN public.users u ON u.id = rt.user_id
          LEFT JOIN public.roles r ON r.id = u.role_id
          WHERE rt.token_hash = p_token_hash
        $$""",
    # Password-reset confirm: resolve a presented token hash to owner context.
    "app_reset_lookup": """
        CREATE OR REPLACE FUNCTION public.app_reset_lookup(p_token_hash TEXT)
        RETURNS TABLE (token_id UUID, user_id UUID, school_id UUID, role_name VARCHAR,
                       email VARCHAR, is_active BOOLEAN, is_deleted BOOLEAN,
                       expires_at TIMESTAMPTZ, used_at TIMESTAMPTZ)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
          SELECT prt.id, u.id, u.school_id, r.name, u.email, u.is_active, u.is_deleted,
                 prt.expires_at, prt.used_at
          FROM public.password_reset_tokens prt
          JOIN public.users u ON u.id = prt.user_id
          LEFT JOIN public.roles r ON r.id = u.role_id
          WHERE prt.token_hash = p_token_hash
        $$""",
    # 2FA step 2 (mfa JWT carries a verified user id, but no school): resolve
    # the context needed to scope the rest of the request.
    "app_user_context": """
        CREATE OR REPLACE FUNCTION public.app_user_context(p_user_id UUID)
        RETURNS TABLE (school_id UUID, role_name VARCHAR, email VARCHAR,
                       is_active BOOLEAN, is_deleted BOOLEAN, token_version INTEGER)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
          SELECT u.school_id, r.name, u.email, u.is_active, u.is_deleted,
                 COALESCE(u.token_version, 0)
          FROM public.users u
          LEFT JOIN public.roles r ON r.id = u.role_id
          WHERE u.id = p_user_id
        $$""",
    # Signup: global-email uniqueness check (users.email is globally unique).
    "app_email_taken": """
        CREATE OR REPLACE FUNCTION public.app_email_taken(p_email TEXT)
        RETURNS BOOLEAN
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
          SELECT EXISTS (SELECT 1 FROM public.users WHERE email = p_email)
        $$""",
    # Public school lookup (login page, public enquiry, forgot-password
    # scoping): public fields only, never secrets or Razorpay credentials.
    "app_school_public": """
        CREATE OR REPLACE FUNCTION public.app_school_public(p_subdomain TEXT)
        RETURNS TABLE (id UUID, name VARCHAR, logo_url TEXT, subdomain VARCHAR,
                       status VARCHAR, board_affiliation VARCHAR)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
          SELECT s.id, s.name, s.logo_url, s.subdomain, s.status, s.board_affiliation
          FROM public.schools s
          WHERE s.subdomain = p_subdomain AND s.is_deleted = FALSE
        $$""",
}

USER_SCOPED_TABLES = (
    "refresh_tokens",
    "password_reset_tokens",
    "two_factor_secrets",
    "two_factor_recovery_codes",
)


def _ident(name: str) -> str:
    if not _IDENT_RE.fullmatch(name):
        raise SystemExit(f"Unsafe SQL identifier from catalog: {name!r}")
    return name


async def _install_policy(
    conn, table: str, predicate: str, policy: str = "tenant_isolation", cmd: str = "ALL"
):
    await conn.execute(text(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY'))
    await conn.execute(text(f'ALTER TABLE public."{table}" NO FORCE ROW LEVEL SECURITY'))
    # Drop every existing policy so a stale permissive one can't OR-override us.
    existing = list(
        (
            await conn.execute(
                text(
                    "SELECT policyname FROM pg_policies "
                    "WHERE schemaname='public' AND tablename=:t"
                ),
                {"t": table},
            )
        ).scalars()
    )
    for p in existing:
        await conn.execute(text(f'DROP POLICY IF EXISTS "{_ident(p)}" ON public."{table}"'))
    if cmd == "ALL":
        await conn.execute(
            text(
                f'CREATE POLICY {policy} ON public."{table}" '
                f"USING ({predicate}) WITH CHECK ({predicate})"
            )
        )
    else:
        await conn.execute(
            text(f'CREATE POLICY {policy} ON public."{table}" FOR {cmd} USING ({predicate})')
        )


async def main():
    if not _IDENT_RE.fullmatch(APP_ROLE):
        raise SystemExit(f"Unsafe APP_DB_USER role name: {APP_ROLE!r}")
    pw = APP_PASSWORD.replace("'", "''")  # escape for the SQL string literal

    engine = create_async_engine(settings.async_database_uri)  # owner connection
    async with engine.begin() as conn:
        tables = list(
            (
                await conn.execute(
                    text(
                        "SELECT c.table_name "
                        "FROM information_schema.columns c "
                        "JOIN information_schema.tables tb "
                        "  ON tb.table_name = c.table_name AND tb.table_schema = c.table_schema "
                        "WHERE c.table_schema = 'public' AND c.column_name = 'school_id' "
                        "  AND tb.table_type = 'BASE TABLE' "
                        "ORDER BY c.table_name"
                    )
                )
            ).scalars()
        )

        for t in tables:
            _ident(t)
            await _install_policy(conn, t, STRICT_PREDICATE)

        # schools: the tenant root — strict on its own id.
        await _install_policy(conn, "schools", SCHOOL_PREDICATE)

        # User-keyed token tables: scoped to the token owner's tenant.
        for t in USER_SCOPED_TABLES:
            await _install_policy(conn, t, _user_scoped_predicate(t))

        # subscription_plans: public catalog — reads open, writes bypass-only.
        await conn.execute(text("ALTER TABLE public.subscription_plans ENABLE ROW LEVEL SECURITY"))
        await conn.execute(
            text("ALTER TABLE public.subscription_plans NO FORCE ROW LEVEL SECURITY")
        )
        for p in ("plan_read", "plan_admin_write", "tenant_isolation"):
            await conn.execute(text(f'DROP POLICY IF EXISTS "{p}" ON public.subscription_plans'))
        await conn.execute(
            text("CREATE POLICY plan_read ON public.subscription_plans FOR SELECT USING (true)")
        )
        await conn.execute(
            text(
                f"CREATE POLICY plan_admin_write ON public.subscription_plans "
                f"USING ({_BYPASS}) WITH CHECK ({_BYPASS})"
            )
        )

        # Non-owner application role. RLS applies to it; the owner still bypasses RLS.
        # Created BEFORE the grants below (GRANT to a nonexistent role fails).
        await conn.execute(
            text(
                f"DO $$ BEGIN "
                f"IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN "
                f"CREATE ROLE {APP_ROLE} LOGIN PASSWORD '{pw}' NOBYPASSRLS; "
                f"ELSE ALTER ROLE {APP_ROLE} NOBYPASSRLS; "
                f"END IF; END $$;"
            )
        )

        # Pre-auth lookup functions (SECURITY DEFINER, app role only). Dropped
        # first: CREATE OR REPLACE cannot change a return type, and lookups
        # legitimately gain columns (e.g. token_version).
        signatures = {
            "app_auth_lookup": "TEXT",
            "app_refresh_lookup": "TEXT",
            "app_reset_lookup": "TEXT",
            "app_user_context": "UUID",
            "app_email_taken": "TEXT",
            "app_school_public": "TEXT",
        }
        for name, ddl in FUNCTIONS.items():
            await conn.execute(text(f"DROP FUNCTION IF EXISTS public.{name}({signatures[name]})"))
            await conn.execute(text(ddl))
            await conn.execute(text(f"REVOKE ALL ON FUNCTION public.{name} FROM PUBLIC"))
            await conn.execute(text(f"GRANT EXECUTE ON FUNCTION public.{name} TO {APP_ROLE}"))
        for stmt in [
            f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {APP_ROLE}",
            f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}",
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE}",
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {APP_ROLE}",
            # audit_logs is append-only for the app: writes allowed, history immutable.
            f"REVOKE UPDATE, DELETE ON public.audit_logs FROM {APP_ROLE}",
        ]:
            await conn.execute(text(stmt))

    await engine.dispose()
    print(f"RLS enabled with STRICT tenant_isolation policy on {len(tables)} school_id tables.")
    print("  schools: strict on id. Token/2FA tables: user-tenant scoped.")
    print("  subscription_plans: SELECT open, writes bypass-only.")
    print(f"  {len(FUNCTIONS)} pre-auth lookup functions installed (app role only).")
    print("  audit_logs: app role revoked UPDATE/DELETE (append-only).")
    print(_next_steps_message(APP_ROLE))


def _next_steps_message(role: str) -> str:
    # The password itself is NEVER printed: this script runs in CI/deploy
    # where stdout lands in logs. The operator already has it (they set
    # APP_DB_PASSWORD) or must rotate it if it was the insecure default.
    return (
        f"App role '{role}' ready (NOBYPASSRLS). Now set in backend/.env and restart:\n"
        f"    APP_DB_USER={role}\n"
        "    APP_DB_PASSWORD=<the value you configured>"
    )


if __name__ == "__main__":
    asyncio.run(main())
