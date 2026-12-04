"""Durable Postgres-backed job queue (G11).

Zero new infrastructure: jobs live in ``public.background_jobs`` (Alembic
0004) and workers claim with SELECT ... FOR UPDATE SKIP LOCKED, so any
number of worker processes can run without double-execution.

Semantics:
- enqueue() is idempotent per (school_id, idempotency_key): a double submit
  returns the existing job instead of inserting a duplicate.
- claim() picks the oldest due queued job (or a stale running claim whose
  worker died), marks it running, and bumps attempts — atomically.
- complete() / fail() resolve a job; fail() with retry_at re-queues with
  backoff, otherwise the job is terminally failed (attempts stay for audit).
- Retention: purge_old() deletes terminal jobs older than N days.

RLS: the table carries the strict tenant_isolation policy. API requests
enqueue with their tenant context set; the worker claims with the bypass
flag (cross-tenant by design) and re-scopes to the job's school before
running the handler (see app/worker/worker.py).
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# A running claim older than this is assumed orphaned (worker died) and
# becomes reclaimable. Long handlers must heartbeat() well within it.
STALE_CLAIM_TIMEOUT = timedelta(minutes=10)

# Backoff between attempts: 2^attempt seconds, capped.
BACKOFF_CAP_SECONDS = 300

# Payload bounds (S12): the queue is not a file store. Default 64KB covers
# parameter-style jobs; row-embedding jobs (csv_import) raise it explicitly.
DEFAULT_PAYLOAD_MAX_BYTES = 64 * 1024

# Attempt bounds: at least one try, never an unbounded retry storm.
MIN_ATTEMPTS = 1
MAX_ATTEMPTS_LIMIT = 20

_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class TerminalJobError(Exception):
    """A handler failure that retries cannot heal (bad payload, missing
    preconditions): fail() marks the job terminal immediately instead of
    burning attempts on a guaranteed-identical outcome."""


def backoff_for_attempt(attempt: int) -> int:
    return min(2 ** max(0, attempt), BACKOFF_CAP_SECONDS)


async def enqueue(
    db: AsyncSession,
    *,
    school_id: UUID,
    kind: str,
    payload: dict,
    idempotency_key: str,
    max_attempts: int = 5,
    run_at: Optional[datetime] = None,
    payload_max_bytes: int = DEFAULT_PAYLOAD_MAX_BYTES,
) -> tuple:
    """Insert a job. Returns (job_id, created): when the idempotency key was
    already enqueued for this school, no row is inserted and the existing job's
    id is returned with created=False. Commits.

    S12 guards: kind shape (matches the DB column + handler registry
    convention), attempt bounds, payload size cap, non-empty idempotency
    key. Violations raise ValueError before any write.
    """
    import json

    if not _KIND_RE.fullmatch(kind or ""):
        raise ValueError(f"Invalid job kind {kind!r} (want ^[a-z][a-z0-9_]{{0,63}}$).")
    if not (MIN_ATTEMPTS <= int(max_attempts or 0) <= MAX_ATTEMPTS_LIMIT):
        raise ValueError(
            f"max_attempts must be {MIN_ATTEMPTS}..{MAX_ATTEMPTS_LIMIT}, got {max_attempts!r}."
        )
    if not idempotency_key or len(idempotency_key) > 128:
        raise ValueError("idempotency_key must be 1..128 chars.")
    blob = json.dumps(payload)
    if len(blob.encode("utf-8")) > payload_max_bytes:
        raise ValueError(
            f"Job payload exceeds {payload_max_bytes} bytes "
            f"({len(blob.encode('utf-8'))}); pass references, not bulk data."
        )

    row = (
        await db.execute(
            text(
                "INSERT INTO background_jobs (school_id, kind, payload,"
                " idempotency_key, max_attempts, run_at)"
                " VALUES (:s, :k, CAST(:p AS jsonb), :i, :m, COALESCE(:r, now()))"
                " ON CONFLICT (school_id, idempotency_key) DO NOTHING"
                " RETURNING id"
            ),
            {
                "s": str(school_id),
                "k": kind,
                "p": blob,
                "i": idempotency_key,
                "m": max_attempts,
                "r": run_at,
            },
        )
    ).scalar()
    created = row is not None
    if not created:
        row = (
            await db.execute(
                text(
                    "SELECT id FROM background_jobs"
                    " WHERE school_id = :s AND idempotency_key = :i"
                ),
                {"s": str(school_id), "i": idempotency_key},
            )
        ).scalar()
        logger.info("enqueue deduped: %s/%s -> %s", kind, idempotency_key, row)
    await db.commit()
    return row, created


async def claim(db: AsyncSession, worker_id: str) -> Optional[dict]:
    """Atomically claim the oldest due job. Returns the job row as a dict, or
    None when the queue is empty. Self-scoping: sets the bypass transaction-
    locally (the worker is cross-tenant by design), then commits — the commit
    clears it, so a pooled connection can never leak the bypass."""
    await set_bypass(db)
    row = (
        (
            await db.execute(
                text(
                    "UPDATE background_jobs SET status = 'running',"
                    " locked_by = :w, locked_at = now(), attempts = attempts + 1,"
                    " updated_at = now()"
                    " WHERE id = ("
                    "  SELECT id FROM background_jobs"
                    "  WHERE (status = 'queued' AND run_at <= now())"
                    "     OR (status = 'running' AND locked_at < now() - CAST(:stale AS interval))"
                    "  ORDER BY run_at, created_at LIMIT 1"
                    "  FOR UPDATE SKIP LOCKED"
                    " )"
                    " RETURNING id, school_id, kind, payload, idempotency_key,"
                    " attempts, max_attempts, locked_by"
                ),
                {"w": worker_id, "stale": STALE_CLAIM_TIMEOUT},
            )
        )
        .mappings()
        .first()
    )
    await db.commit()
    if row is None:
        return None
    job = dict(row)
    logger.info(
        "worker %s claimed %s job %s (attempt %d)",
        worker_id,
        job["kind"],
        job["id"],
        job["attempts"],
    )
    return job


async def complete(db: AsyncSession, job: dict, result: Optional[dict] = None) -> None:
    """Mark a job done with an optional JSON result. Self-scoping (the
    handler's commit cleared its tenant setting). Commits."""
    import json

    await set_tenant(db, job["school_id"])
    await db.execute(
        text(
            "UPDATE background_jobs SET status = 'done', result = CAST(:r AS jsonb),"
            " locked_by = NULL, updated_at = now() WHERE id = :i"
        ),
        {"i": str(job["id"]), "r": json.dumps(result or {})},
    )
    await db.commit()


async def fail(db: AsyncSession, job: dict, error: str, *, terminal: bool = False) -> str:
    """Resolve a failed attempt: re-queue with backoff while attempts remain,
    else mark terminally failed. Returns the new status. Self-scoping (see
    complete()). Commits. ``terminal=True`` (TerminalJobError) skips retries."""
    attempts, max_attempts = job["attempts"], job["max_attempts"]
    # Discard any partial handler writes first: the failure record must not
    # accidentally commit them.
    await db.rollback()
    await set_tenant(db, job["school_id"])
    if not terminal and attempts < max_attempts:
        delay = backoff_for_attempt(attempts)
        await db.execute(
            text(
                "UPDATE background_jobs SET status = 'queued',"
                " run_at = now() + make_interval(secs => :d),"
                " last_error = :e, locked_by = NULL, updated_at = now()"
                " WHERE id = :i"
            ),
            {"i": str(job["id"]), "e": error[:2000], "d": delay},
        )
        await db.commit()
        logger.warning("job %s failed (attempt %d), retry in %ds", job["id"], attempts, delay)
        return "queued"
    await db.execute(
        text(
            "UPDATE background_jobs SET status = 'failed', last_error = :e,"
            " locked_by = NULL, updated_at = now() WHERE id = :i"
        ),
        {"i": str(job["id"]), "e": error[:2000]},
    )
    await db.commit()
    logger.error("job %s terminally failed after %d attempts", job["id"], attempts)
    return "failed"


async def find_by_key(db: AsyncSession, school_id: UUID, idempotency_key: str) -> Optional[dict]:
    """Return the existing job for an idempotency key, if any."""
    row = (
        (
            await db.execute(
                text(
                    "SELECT * FROM background_jobs" " WHERE school_id = :s AND idempotency_key = :i"
                ),
                {"s": str(school_id), "i": idempotency_key},
            )
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


async def get_job(db: AsyncSession, job_id: UUID) -> Optional[dict]:
    row = (
        (await db.execute(text("SELECT * FROM background_jobs WHERE id = :i"), {"i": str(job_id)}))
        .mappings()
        .first()
    )
    return dict(row) if row else None


async def stats_by_status(db: AsyncSession, school_id: UUID) -> dict:
    rows = (
        await db.execute(
            text(
                "SELECT status, count(*) FROM background_jobs"
                " WHERE school_id = :s GROUP BY status"
            ),
            {"s": str(school_id)},
        )
    ).all()
    return {s: c for s, c in rows}


async def recent_jobs(db: AsyncSession, school_id: UUID, limit: int = 50) -> list:
    rows = (
        (
            await db.execute(
                text(
                    "SELECT id, kind, status, attempts, max_attempts, run_at,"
                    " last_error, created_at, updated_at"
                    " FROM background_jobs WHERE school_id = :s"
                    " ORDER BY created_at DESC LIMIT :l"
                ),
                {"s": str(school_id), "l": limit},
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


async def purge_old(db: AsyncSession, older_than_days: int = 30) -> int:
    """Delete terminal (done/failed) jobs older than N days. Returns count."""
    n = (
        await db.execute(
            text(
                "DELETE FROM background_jobs WHERE status IN ('done', 'failed')"
                " AND updated_at < now() - make_interval(days => :d)"
            ),
            {"d": older_than_days},
        )
    ).rowcount
    await db.commit()
    return n


async def set_tenant(db: AsyncSession, school_id: Any) -> None:
    """Scope the current transaction to one tenant (clears any bypass).
    Transaction-local: the next commit/rollback clears it, so pooled
    connections can never leak tenant context across jobs."""
    await db.execute(
        text(
            "SELECT set_config('app.current_tenant', :t, true),"
            " set_config('app.bypass_rls', '', true)"
        ),
        {"t": str(school_id)},
    )


async def set_bypass(db: AsyncSession) -> None:
    """Worker-only: cross-tenant visibility for claiming, transaction-local
    (cleared by the claim's own commit). Never called from request handlers
    (those use deps.apply_bypass_context after auth)."""
    await db.execute(text("SELECT set_config('app.bypass_rls', 'on', true)"))


async def heartbeat(db: AsyncSession, job_id: Any) -> None:
    """Renew a running claim (S12): long handlers call this periodically so a
    healthy-but-slow job is never mistaken for an orphaned worker and
    double-executed. Commits only the timestamp."""
    await db.execute(
        text("UPDATE background_jobs SET locked_at = now(), updated_at = now() WHERE id = :i"),
        {"i": str(job_id)},
    )
    await db.commit()
