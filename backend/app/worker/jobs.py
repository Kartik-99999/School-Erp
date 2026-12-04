"""Job registry + handlers (G11).

A handler is ``async def handler(db, job) -> dict`` where ``db`` is already
scoped to the job's school (the worker sets the tenant context after
claiming) and the return value is stored as the job result. Handlers must be
idempotent-safe: a crash between the side effect and complete() means the job
runs again (at-least-once). Raise to fail the attempt (bounded retries).
"""

import logging
from typing import Awaitable, Callable, Dict

import anyio.to_thread
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.utils.email import send_email
from app.utils.twilio import send_whatsapp_if_enabled

logger = logging.getLogger(__name__)

Handler = Callable[[AsyncSession, dict], Awaitable[dict]]
HANDLERS: Dict[str, Handler] = {}


def register(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


@register("broadcast_fanout")
async def broadcast_fanout(db: AsyncSession, job: dict) -> dict:
    """Send one broadcast's messages, then resolve its MessageLog.

    Payload: {recipients, channel, subject, message_content, log_id}.
    Fixes the old BackgroundTasks path, which left the log stuck at
    'Processing' forever: the log now resolves to Sent / Partial / Failed.
    The senders are sync network I/O, so each runs in a worker thread.
    """
    p = job["payload"]
    recipients = p["recipients"]
    channel = p["channel"]
    subject = p.get("subject") or "School Notice"
    content = p["message_content"]

    school = None
    if channel == "WhatsApp":
        row = (
            await db.execute(
                text("SELECT whatsapp_enabled FROM schools WHERE id = :s"),
                {"s": str(job["school_id"])},
            )
        ).scalar()
        # send_whatsapp_if_enabled only reads .whatsapp_enabled; a lightweight
        # row keeps the handler free of ORM session pitfalls across threads.
        from types import SimpleNamespace

        school = SimpleNamespace(whatsapp_enabled=bool(row))

    sent = 0
    for r in recipients:
        if channel == "WhatsApp":
            ok = await anyio.to_thread.run_sync(send_whatsapp_if_enabled, school, r, content)
        elif channel == "Email":
            ok = await anyio.to_thread.run_sync(send_email, r, subject, content)
        else:
            ok = False
        sent += 1 if ok else 0

    status = "Sent" if sent == len(recipients) else ("Partial" if sent else "Failed")
    await db.execute(
        text("UPDATE messages_log SET status = :st WHERE id = :i"),
        {"st": status, "i": str(p["log_id"])},
    )
    await db.commit()
    logger.info("broadcast %s: %d/%d sent (%s)", p["log_id"], sent, len(recipients), status)
    return {"sent": sent, "total": len(recipients), "status": status}
