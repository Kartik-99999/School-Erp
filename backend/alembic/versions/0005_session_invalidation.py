"""Session invalidation on account change (S01 auth-F2).

Revision ID: 0005_session_invalidation
Revises: 0004_background_jobs
Create Date: 2026-12-04

The JWT layer promises ``token_version`` is "bumped on password change/reset,
role change, and deactivation", but only the password flows bumped it: a role
or school change was silently absorbed by the next refresh (which mints from
LIVE claims), and deactivate-then-reactivate resurrected every unexpired
token. No API endpoint mutates role/school/active today, so the fix must hold
for direct operator changes too.

A trigger on users(is_active, role_id, school_id) bumps token_version (kills
outstanding access tokens, including across reactivation) and revokes live
refresh tokens whenever an account is deactivated, moved, or re-roled.
Ordinary updates (last_login, password — which bumps itself) don't fire it.
"""

import os
import subprocess
import sys

revision = "0005_session_invalidation"
down_revision = "0004_background_jobs"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MAKE_FUNCTION = """
CREATE OR REPLACE FUNCTION public.enforce_session_invalidation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (OLD.is_active IS DISTINCT FROM NEW.is_active AND NOT NEW.is_active)
     OR (OLD.role_id IS DISTINCT FROM NEW.role_id)
     OR (OLD.school_id IS DISTINCT FROM NEW.school_id) THEN
    NEW.token_version := COALESCE(NEW.token_version, 0) + 1;
    UPDATE public.refresh_tokens SET revoked_at = now()
    WHERE user_id = NEW.id AND revoked_at IS NULL;
  END IF;
  RETURN NEW;
END $$;
"""

DROP_TRIGGER = "DROP TRIGGER IF EXISTS trg_users_session_invalidation ON public.users"

MAKE_TRIGGER = """
CREATE TRIGGER trg_users_session_invalidation
BEFORE UPDATE OF is_active, role_id, school_id ON public.users
FOR EACH ROW EXECUTE FUNCTION public.enforce_session_invalidation()
"""

DROP_FUNCTION = "DROP FUNCTION IF EXISTS public.enforce_session_invalidation()"


def _db(script: str) -> str:
    prog = "\n".join(
        [
            "import asyncio, sys",
            "sys.path.insert(0, '.')",
            "from sqlalchemy import text",
            "from sqlalchemy.ext.asyncio import create_async_engine",
            "from app.core.config import settings",
            "SQL = " + repr(script),
            "async def go():",
            "    e = create_async_engine(settings.async_database_uri)",
            "    async with e.begin() as c:",
            "        res = await c.execute(text(SQL))",
            "        rows = res.all() if res.returns_rows else []",
            "    await e.dispose()",
            "    print(repr(rows))",
            "asyncio.run(go())",
        ]
    )
    out = subprocess.run(
        [sys.executable, "-c", prog],
        cwd=BACKEND_DIR,
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip().splitlines()[-1]


def upgrade() -> None:
    _db(MAKE_FUNCTION)
    _db(DROP_TRIGGER)
    _db(MAKE_TRIGGER)


def downgrade() -> None:
    _db(DROP_TRIGGER)
    _db(DROP_FUNCTION)
