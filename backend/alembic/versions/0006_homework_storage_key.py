"""Persist homework submission storage keys (S01 crypto-H1).

Revision ID: 0006_homework_storage_key
Revises: 0005_session_invalidation
Create Date: 2026-12-04

``submit_homework`` uploaded PRIVATE Cloudinary assets but discarded the
returned storage key, persisting only the unsigned delivery-hint URL — so
signed downloads could never serve the file. Adds a nullable
``storage_key`` column; new uploads persist the key (the hint is no longer
stored), link-based submissions keep ``file_url`` with a NULL key.
"""

import os
import subprocess
import sys

revision = "0006_homework_storage_key"
down_revision = "0005_session_invalidation"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ADD_COLUMN = """
ALTER TABLE public.homework_submissions
ADD COLUMN IF NOT EXISTS storage_key TEXT
"""

DROP_COLUMN = """
ALTER TABLE public.homework_submissions
DROP COLUMN IF EXISTS storage_key
"""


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
    _db(ADD_COLUMN)


def downgrade() -> None:
    _db(DROP_COLUMN)
