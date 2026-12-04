"""Background jobs queue table (G11).

Revision ID: 0004_background_jobs
Revises: 0003_billed_once
Create Date: 2026-12-04

Creates ``public.background_jobs`` — a Postgres-backed durable queue (PG
SKIP LOCKED fits the existing stack with zero new services, and works
uniformly in dev/CI/deploy, unlike the deploy-only Redis). Columns:

- school_id: tenant scope (also makes enable_rls.py auto-cover the table
  with the strict tenant_isolation policy on re-run below).
- kind / payload: job type + JSON args; handlers live in app/worker/jobs.py.
- idempotency_key: UNIQUE per school — double-enqueue returns the same job.
- status: queued | running | done | failed.
- attempts / max_attempts / run_at: bounded retries with backoff (retry
  re-queues with run_at in the future; attempts past max -> failed).
- locked_by / locked_at: claim ownership; stale running claims (worker died)
  are reclaimable after the timeout in app/worker/queue.py.
- last_error / result: failure detail / handler output (JSON).

Idempotent (IF NOT EXISTS) + converges RLS via enable_rls.py like 0003.
"""

import os
import subprocess
import sys

revision = "0004_background_jobs"
down_revision = "0003_billed_once"
branch_labels = None
depends_on = None

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MAKE_TABLE = """
CREATE TABLE IF NOT EXISTS public.background_jobs (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    school_id UUID NOT NULL,
    kind VARCHAR(64) NOT NULL,
    payload JSONB NOT NULL DEFAULT '{}',
    idempotency_key VARCHAR(128) NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    attempts INT NOT NULL DEFAULT 0,
    max_attempts INT NOT NULL DEFAULT 5,
    run_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_by VARCHAR(64),
    locked_at TIMESTAMPTZ,
    last_error TEXT,
    result JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

MAKE_IDEM_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS uq_background_jobs_idem
ON public.background_jobs (school_id, idempotency_key)
"""

MAKE_CLAIM_INDEX = """
CREATE INDEX IF NOT EXISTS ix_background_jobs_claim
ON public.background_jobs (status, run_at)
"""


def _run(*args: str) -> None:
    # Same standalone-subprocess pattern as 0003 (async env can't nest
    # asyncio.run(); each migration keeps its own helper).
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
    _db(MAKE_TABLE)
    _db(MAKE_IDEM_INDEX)
    _db(MAKE_CLAIM_INDEX)
    _run("enable_rls.py")


def downgrade() -> None:
    _db("DROP TABLE IF EXISTS public.background_jobs")
