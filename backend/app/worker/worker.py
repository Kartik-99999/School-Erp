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
from app.worker.queue import claim, complete, fail, set_tenant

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


def main(argv: list | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="ERPCore background worker (G11)")
    ap.add_argument("--once", action="store_true", help="process one job then exit")
    ap.add_argument("--poll", type=float, default=1.0, help="idle poll interval (s)")
    ap.add_argument("--jobs", type=int, default=None, help="stop after N jobs")
    args = ap.parse_args(argv)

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
