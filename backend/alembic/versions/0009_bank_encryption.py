"""Widen school bank columns for at-rest encryption (S01-M10).

Revision ID: 0009_bank_encryption
Revises: 0008_audit_hash_width
Create Date: 2026-12-04

Bank account number, IFSC, holder, and UPI id move from short varchars to
``EncryptedString`` (Text): Fernet ciphertext (~100+ chars) cannot fit
varchar(34/11). Widening is behavior-preserving for existing plaintext,
which ``reencrypt_pii.py`` then converts (TARGETS extended).
"""

import os
import subprocess
import sys

revision = "0009_bank_encryption"
down_revision = "0008_audit_hash_width"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

COLS = ["bank_account_number", "bank_ifsc", "bank_account_holder", "bank_upi_id"]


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
    for col in COLS:
        _db(f"ALTER TABLE public.schools ALTER COLUMN {col} TYPE text")


def downgrade() -> None:
    # Best-effort: fails if ciphertext (100+ chars) is present — decrypt or
    # accept forward-only. Original widths restored otherwise.
    for col, width in [
        ("bank_account_number", 34),
        ("bank_ifsc", 11),
        ("bank_account_holder", 255),
        ("bank_upi_id", 255),
    ]:
        _db(f"ALTER TABLE public.schools ALTER COLUMN {col} TYPE varchar({width})")
