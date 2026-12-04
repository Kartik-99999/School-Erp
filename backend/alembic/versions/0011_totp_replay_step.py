"""TOTP replay tracking (S07).

Revision ID: 0011_totp_replay_step
Revises: 0010_refresh_family_cap
Create Date: 2026-12-04

Adds ``two_factor_secrets.last_used_step`` (nullable): the 30-second TOTP
counter last accepted for the account. Verification accepts a code only
when its matched counter strictly exceeds the stored one, so an
intercepted code cannot be replayed inside the ±1-step window. NULL =
never verified (all existing rows start there — no backfill needed).
"""

import os
import subprocess
import sys

revision = "0011_totp_replay_step"
down_revision = "0010_refresh_family_cap"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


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
    _db(
        "ALTER TABLE public.two_factor_secrets ADD COLUMN IF NOT EXISTS last_used_step BIGINT"
    )


def downgrade() -> None:
    _db("ALTER TABLE public.two_factor_secrets DROP COLUMN IF EXISTS last_used_step")
