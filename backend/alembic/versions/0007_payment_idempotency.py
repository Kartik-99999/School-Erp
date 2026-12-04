"""DB backstops for payment idempotency (S01 payments-F1/F9).

Revision ID: 0007_payment_idempotency
Revises: 0006_homework_storage_key
Create Date: 2026-12-04

- ``uq_fee_receipt_reference``: UNIQUE (school_id, transaction_reference)
  WHERE reference IS NOT NULL. ``record_online_payment`` already catches
  IntegrityError expecting this index (previously dead code); it is now the
  real final backstop behind the advisory lock + read-check.
- ``uq_fee_schedule_adhoc_label``: UNIQUE (school_id, student_id, label)
  WHERE fee_structure_id IS NULL AND status <> 'Paid'. Closes the
  check-then-insert race in ``create_adhoc_due`` (concurrent hostel/transport
  assignments double-billed the same label); paid-off labels may repeat.

Brownfield guards: each index build is preceded by a duplicate scan that
aborts with the exact cleanup query instead of half-applying.
"""

import os
import subprocess
import sys

revision = "0007_payment_idempotency"
down_revision = "0006_homework_storage_key"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FIND_DUP_REFS = """
SELECT school_id, transaction_reference, count(*)
FROM public.fee_receipts
WHERE transaction_reference IS NOT NULL
GROUP BY 1, 2 HAVING count(*) > 1
LIMIT 5
"""

MAKE_REF_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_fee_receipt_reference
ON public.fee_receipts (school_id, transaction_reference)
WHERE transaction_reference IS NOT NULL
"""

FIND_DUP_LABELS = """
SELECT school_id, student_id, label, count(*)
FROM public.fee_schedules
WHERE fee_structure_id IS NULL AND status <> 'Paid'
GROUP BY 1, 2, 3 HAVING count(*) > 1
LIMIT 5
"""

MAKE_LABEL_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_fee_schedule_adhoc_label
ON public.fee_schedules (school_id, student_id, label)
WHERE fee_structure_id IS NULL AND status <> 'Paid'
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
    dupes = _db(FIND_DUP_REFS)
    if dupes != "[]":
        raise RuntimeError(
            "0007 ABORTED: duplicate (school_id, transaction_reference) receipts exist "
            f"(sample: {dupes}). Void all but one receipt per reference, then re-run."
        )
    _db(MAKE_REF_INDEX)
    dupes = _db(FIND_DUP_LABELS)
    if dupes != "[]":
        raise RuntimeError(
            "0007 ABORTED: duplicate unpaid ad-hoc dues exist "
            f"(sample: {dupes}). Cancel all but one due per "
            "(school_id, student_id, label), then re-run."
        )
    _db(MAKE_LABEL_INDEX)


def downgrade() -> None:
    _db("DROP INDEX IF EXISTS public.uq_fee_receipt_reference")
    _db("DROP INDEX IF EXISTS public.uq_fee_schedule_adhoc_label")
