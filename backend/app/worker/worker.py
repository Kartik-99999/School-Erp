"""Worker daemon (G11): claim jobs and run handlers until stopped.

Loop per job: claim (bypass, cross-tenant) -> scope to the job's school ->
dispatch the registered handler -> complete / fail-with-backoff. Unknown
kinds fail permanently (no pointless retries). SIGINT/SIGTERM stop after the
current job; --once processes a single job (or nothing) and exits — used by
tests and smoke checks.

Run:  PYTHONPATH=. ./venv/bin/python -m app.worker.worker [--once] [--poll 1.0]
"""

import argparse
import asyncio
import logging
import signal
import socket
import sys
import traceback
import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.worker import jobs  # noqa: F401  (registers handlers)
from app.worker.jobs import HANDLERS
from app.worker.queue import TerminalJobError, claim, complete, fail, set_tenant

logger = logging.getLogger("app.worker")


async def run_one(db: AsyncSession, worker_id: str) -> bool:
    """Claim and process a single job. Returns True if a job was processed."""
    job = await claim(db, worker_id)
    if job is None:
        return False
    # Handlers run tenant-scoped, exactly like API requests.
    await set_tenant(db, job["school_id"])
    handler = HANDLERS.get(job["kind"])
    if handler is None:
        await fail(db, {**job, "attempts": job["max_attempts"]}, f"unknown job kind: {job['kind']}")
        return True
    try:
        result = await handler(db, job)
    except TerminalJobError as e:
        logger.warning("job %s (%s) terminally failed: %s", job["id"], job["kind"], e)
        await fail(db, job, f"terminal: {e}", terminal=True)
        return True
    except Exception as e:
        logger.exception("job %s (%s) raised", job["id"], job["kind"])
        await fail(db, job, f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
        return True
    await complete(db, job, result)
    return True


def create_worker_engine():
    """Worker DB engine. Uses the app-role connection (RLS enforced), never
    the owner URI (owners bypass RLS, which made the queue's tenant scoping
    theater). Inherits the production fail-fast: with no APP_DB_USER
    configured in production it raises instead of running unisolated."""
    # Same PgBouncer rule as app/db/session.py: under transaction pooling,
    # asyncpg's prepared-statement cache must be off (deploy sets
    # DB_PGBOUNCER=true and routes the worker through pgbouncer).
    connect_args: dict = {}
    if settings.DB_PGBOUNCER:
        connect_args["statement_cache_size"] = 0
    return create_async_engine(settings.app_database_uri, connect_args=connect_args)


async def run_loop(
    stop: asyncio.Event,
    worker_id: str,
    poll_interval: float = 1.0,
    stop_after: int | None = None,
    idle_exit: bool = False,
) -> int:
    """Main loop. Returns the number of jobs processed. idle_exit returns on
    the first empty poll (for --once smoke runs, which must not hang)."""
    engine = create_worker_engine()
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    processed = 0
    try:
        async with Session() as db:
            while not stop.is_set():
                try:
                    if await run_one(db, worker_id):
                        processed += 1
                        if stop_after is not None and processed >= stop_after:
                            return processed
                    elif idle_exit:
                        return processed
                    else:
                        await asyncio.sleep(poll_interval)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # The loop itself must never die: a poison claim/db blip
                    # backs off and retries instead of killing the worker.
                    logger.exception("worker loop error; backing off")
                    await asyncio.sleep(min(30.0, poll_interval * 5))
    finally:
        await engine.dispose()
    return processed


async def _purge_old_jobs(days: int) -> int:
    """Retention (S12): delete terminal jobs older than N days. Run from cron:
    ``python -m app.worker.worker --purge 30`` (default 30)."""
    from sqlalchemy import text

    from app.worker.queue import purge_old

    engine = create_worker_engine()
    try:
        Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        async with Session() as db:
            # Purge is cross-tenant by design; the worker role plus bypass
            # scoping keeps it inside the app-role grant (never owner).
            await db.execute(text("SELECT set_config('app.bypass_rls', 'on', true)"))
            n = await purge_old(db, days)
            logger.info("purged %d terminal jobs older than %d days", n, days)
            return n
    finally:
        await engine.dispose()


async def _enqueue_reconcile_sweep() -> int:
    """Scheduled reconciliation (S12): enqueue one reconcile_sweep job per
    Razorpay-enabled school. Run from cron (hourly):
    ``python -m app.worker.worker --reconcile``. Idempotency keys are hourly
    so overlapping cron ticks dedupe instead of double-sweeping."""
    from datetime import datetime, timezone

    from sqlalchemy import text

    from app.worker.queue import enqueue

    engine = create_worker_engine()
    try:
        Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        async with Session() as db:
            await db.execute(text("SELECT set_config('app.bypass_rls', 'on', true)"))
            schools = (
                await db.execute(
                    text(
                        "SELECT id FROM schools WHERE razorpay_enabled = TRUE AND status <> 'Archived'"
                    )
                )
            ).all()
            hour = datetime.now(timezone.utc).strftime("%Y%m%d%H")
            n = 0
            for (sid,) in schools:
                _, created = await enqueue(
                    db,
                    school_id=sid,
                    kind="reconcile_sweep",
                    payload={"school_id": str(sid)},
                    idempotency_key=f"reconcile:{sid}:{hour}",
                )
                n += 1 if created else 0
            logger.info("reconcile sweep: %d job(s) queued", n)
            return n
    finally:
        await engine.dispose()


def main(argv: list | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="ERPCore background worker (G11)")
    ap.add_argument("--once", action="store_true", help="process one job then exit")
    ap.add_argument("--poll", type=float, default=1.0, help="idle poll interval (s)")
    ap.add_argument("--jobs", type=int, default=None, help="stop after N jobs")
    ap.add_argument(
        "--purge",
        type=int,
        nargs="?",
        const=30,
        default=None,
        metavar="DAYS",
        help="delete terminal jobs older than DAYS (default 30) and exit",
    )
    ap.add_argument(
        "--reconcile",
        action="store_true",
        help="enqueue one reconcile_sweep per Razorpay school and exit",
    )
    args = ap.parse_args(argv)
    if args.purge is not None:
        asyncio.run(_purge_old_jobs(args.purge))
        return 0
    if args.reconcile:
        asyncio.run(_enqueue_reconcile_sweep())
        return 0

    worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
    stop = asyncio.Event()

    async def amain() -> int:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass  # no signal support (uvicorn-style envs, non-main threads)
        logger.info("worker %s starting (poll=%.1fs)", worker_id, args.poll)
        n = await run_loop(
            stop,
            worker_id,
            poll_interval=args.poll,
            stop_after=1 if args.once else args.jobs,
            idle_exit=args.once,
        )
        logger.info("worker %s stopped after %d jobs", worker_id, n)
        return 0

    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
