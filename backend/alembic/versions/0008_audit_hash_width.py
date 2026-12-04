"""Widen audit content_hash for keyed tags (S01-M6).

Revision ID: 0008_audit_hash_width
Revises: 0007_payment_idempotency
Create Date: 2026-12-04

Audit tamper tags change from bare sha256 hex (64 chars, forgeable by anyone
with row-write access) to ``h1$<kid>$<hex>`` HMAC-SHA256 keyed by the current
PII key generation over every content column. Widens
``audit_logs.content_hash`` to varchar(128); existing 64-hex rows keep
working and verify as legacy (unverifiable-by-design). Downgrade fails if
post-migration h1$ rows exist (67 chars > 64) — purge or accept forward-only.
"""

import os
import subprocess
import sys

revision = "0008_audit_hash_width"
down_revision = "0007_payment_idempotency"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

UP = "ALTER TABLE public.audit_logs ALTER COLUMN content_hash TYPE varchar(128)"
DOWN = "ALTER TABLE public.audit_logs ALTER COLUMN content_hash TYPE varchar(64)"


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
    _db(UP)


def downgrade() -> None:
    _db(DOWN)
