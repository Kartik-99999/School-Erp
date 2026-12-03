"""Converge refresh_tokens DDL + RLS policy (H2).

Revision ID: 0002_refresh_tokens
Revises: 0001_baseline
Create Date: 2026-12-04

The ``refresh_tokens`` table had ORM + RLS + app code but no DDL anywhere, so
a fresh bring-up crashed in ``enable_rls.py`` (ALTER TABLE on a missing
relation) and login/refresh crashed on first use. Existing databases only
worked because the table had been created out-of-band — possibly without its
user-scoped RLS policy.

This revision converges both cases by re-running the two idempotent steps:
``create_feature_tables.py`` (now creates ``refresh_tokens`` with
``checkfirst=True``) and ``enable_rls.py`` (installs the missing policy).
"""

import os
import subprocess
import sys

revision = "0002_refresh_tokens"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _run(*args: str) -> None:
    subprocess.run([sys.executable, *args], cwd=BACKEND_DIR, check=True)


def upgrade() -> None:
    _run("create_feature_tables.py")
    _run("enable_rls.py")


def downgrade() -> None:
    from app.core.config import settings

    if settings.require_rls:
        raise RuntimeError("Refusing to drop refresh_tokens outside development.")
    _run(
        "-c",
        "import asyncio\n"
        "from sqlalchemy import text\n"
        "from sqlalchemy.ext.asyncio import create_async_engine\n"
        "from app.core.config import settings as s\n"
        "async def go():\n"
        "    e = create_async_engine(s.async_database_uri)\n"
        "    async with e.begin() as c:\n"
        "        await c.execute(text('DROP TABLE IF EXISTS public.refresh_tokens'))\n"
        "    await e.dispose()\n"
        "asyncio.run(go())\n",
    )
