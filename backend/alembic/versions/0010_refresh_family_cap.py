"""Absolute refresh-family lifetime (S01 auth-F6).

Revision ID: 0010_refresh_family_cap
Revises: 0009_bank_encryption
Create Date: 2026-12-04

Every rotation minted a fresh 8-day refresh token with no lineage, so an
attacker with one refresh token could slide forever. Adds
``family_expires_at``: set once at login (+30 days), inherited unchanged
across rotations, enforced at refresh (expired family = re-login).
Existing rows are backfilled from their own created_at + 30 days.
"""

import os
import subprocess
import sys

revision = "0010_refresh_family_cap"
down_revision = "0009_bank_encryption"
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
    _db("ALTER TABLE public.refresh_tokens ADD COLUMN IF NOT EXISTS family_expires_at TIMESTAMPTZ")
    _db(
        "UPDATE public.refresh_tokens SET family_expires_at = created_at + interval '30 days' "
        "WHERE family_expires_at IS NULL"
    )
    _db("ALTER TABLE public.refresh_tokens ALTER COLUMN family_expires_at SET NOT NULL")


def downgrade() -> None:
    _db("ALTER TABLE public.refresh_tokens DROP COLUMN IF EXISTS family_expires_at")
