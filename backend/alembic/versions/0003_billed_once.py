"""Billed-once index for bulk dues + M5 lookup-function convergence (L5/M5).

Revision ID: 0003_billed_once
Revises: 0002_refresh_tokens
Create Date: 2026-12-04

L5: bulk dues generation deduped in Python only, so a concurrent
double-submit billed every student twice. Adds partial unique index
``uq_fee_schedule_billed_once`` on
(school_id, student_id, fee_structure_id, due_date) for structure-bound
dues (ad-hoc dues carry a NULL structure and are covered by the
same-label idempotency in ``create_adhoc_due`` instead); the generator
now inserts with ON CONFLICT DO NOTHING against it.

Brownfield guard: if duplicate (student, structure, due date) rows
already exist, the index build would fail — this revision detects that
FIRST and aborts with the exact cleanup query instead of half-applying.

M5: re-runs ``enable_rls.py`` (idempotent) to converge the
``app_auth_lookup`` ambiguity guard (CREATE OR REPLACE) on databases
that already stamped an earlier revision.
"""

import os
import subprocess
import sys

revision = "0003_billed_once"
down_revision = "0002_refresh_tokens"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

FIND_DUPES = """
SELECT school_id, student_id, fee_structure_id, due_date, count(*)
FROM public.fee_schedules
WHERE fee_structure_id IS NOT NULL
GROUP BY 1, 2, 3, 4 HAVING count(*) > 1
LIMIT 5
"""

MAKE_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_fee_schedule_billed_once
ON public.fee_schedules (school_id, student_id, fee_structure_id, due_date)
WHERE fee_structure_id IS NOT NULL
"""


def _run(*args: str) -> None:
    # Steps run as subprocesses (Alembic invokes upgrade() synchronously while
    # the steps are async scripts with their own engines — same pattern as
    # 0001_baseline, since asyncio.run() cannot nest inside the async env).
    subprocess.run([sys.executable, *args], cwd=BACKEND_DIR, check=True)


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
    dupes = _db(FIND_DUPES)
    if dupes != "[]":
        raise RuntimeError(
            "0003_billed_once ABORTED: duplicate structure-bound dues exist "
            f"(sample: {dupes}). De-duplicate first, keeping one row per "
            "(school_id, student_id, fee_structure_id, due_date) — e.g. "
            "DELETE FROM fee_schedules a USING fee_schedules b WHERE "
            "a.ctid < b.ctid AND a.school_id = b.school_id AND "
            "a.student_id = b.student_id AND a.fee_structure_id = "
            "b.fee_structure_id AND a.due_date = b.due_date AND "
            "a.fee_structure_id IS NOT NULL AND a.amount_paid = 0 AND "
            "b.amount_paid = 0 — then re-run the upgrade."
        )
    _db(MAKE_INDEX)
    _run("enable_rls.py")


def downgrade() -> None:
    _db("DROP INDEX IF EXISTS public.uq_fee_schedule_billed_once")
