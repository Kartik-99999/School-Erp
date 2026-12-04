"""Job registry + handlers (G11).

A handler is ``async def handler(db, job) -> dict`` where ``db`` is already
scoped to the job's school (the worker sets the tenant context after
claiming) and the return value is stored as the job result. Handlers must be
idempotent-safe: a crash between the side effect and complete() means the job
runs again (at-least-once). Raise to fail the attempt (bounded retries).
"""

import json
import logging
import uuid
from typing import Awaitable, Callable, Dict

import anyio.to_thread
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.utils.email import send_email
from app.utils.twilio import send_whatsapp_if_enabled
from app.worker.queue import TerminalJobError, heartbeat

logger = logging.getLogger(__name__)

Handler = Callable[[AsyncSession, dict], Awaitable[dict]]
HANDLERS: Dict[str, Handler] = {}


def register(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


MAX_FANOUT_RECIPIENTS = 2000
_FANOUT_PROGRESS_EVERY = 25


@register("broadcast_fanout")
async def broadcast_fanout(db: AsyncSession, job: dict) -> dict:
    """Send one broadcast's messages, then resolve its MessageLog.

    Payload: {recipients, channel, subject, message_content, log_id}.
    Fixes the old BackgroundTasks path, which left the log stuck at
    'Processing' forever: the log now resolves to Sent / Partial / Failed.
    The senders are sync network I/O, so each runs in a worker thread.

    S12: crash-safe (progress persisted every 25 sends; a retry skips
    already-sent recipients instead of double-messaging), payload-validated
    (channel allowlist, recipient cap, log verified in-job-tenant), and
    heartbeated for long fan-outs.
    """
    p = job["payload"]
    if not isinstance(p, dict):
        raise TerminalJobError("broadcast payload must be an object")
    recipients = p.get("recipients")
    channel = p.get("channel")
    content = p.get("message_content")
    log_id = p.get("log_id")
    if not isinstance(recipients, list) or not recipients:
        raise TerminalJobError("broadcast needs a non-empty recipients list")
    # The log must exist in THIS job's school (defense in depth over RLS:
    # a corrupt payload fails loudly instead of updating a foreign row).
    # Verified FIRST so every later validation failure can still resolve it
    # (a broadcast log must never sit at 'Processing' forever).
    try:
        log_uuid = str(uuid.UUID(str(log_id)))
    except (ValueError, TypeError):
        raise TerminalJobError("broadcast needs a valid log_id")
    owner = (
        await db.execute(text("SELECT school_id FROM messages_log WHERE id = :i"), {"i": log_uuid})
    ).scalar()
    if owner is None or str(owner) != str(job["school_id"]):
        raise TerminalJobError("broadcast log not found in this school")

    async def _reject(reason: str):
        await db.execute(
            text("UPDATE messages_log SET status = 'Failed' WHERE id = :i"), {"i": log_uuid}
        )
        await db.commit()
        raise TerminalJobError(reason)

    if len(recipients) > MAX_FANOUT_RECIPIENTS:
        await _reject(f"broadcast exceeds {MAX_FANOUT_RECIPIENTS} recipients")
    if channel not in ("WhatsApp", "Email"):
        await _reject(f"unknown broadcast channel {channel!r}")
    if not isinstance(content, str) or not content.strip():
        await _reject("broadcast needs message_content")
    if not all(isinstance(r, str) and r.strip() for r in recipients):
        await _reject("recipients must be non-empty strings")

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

    subject = p.get("subject") or "School Notice"
    already = set(p.get("sent_to") or [])
    sent = len([r for r in recipients if r in already])
    for idx, r in enumerate(recipients):
        if r in already:
            continue
        if channel == "WhatsApp":
            ok = await anyio.to_thread.run_sync(send_whatsapp_if_enabled, school, r, content)
        else:
            ok = await anyio.to_thread.run_sync(send_email, r, subject, content)
        if ok:
            sent += 1
            already.add(r)
        if (idx + 1) % _FANOUT_PROGRESS_EVERY == 0:
            p["sent_to"] = sorted(already)
            await db.execute(
                text("UPDATE background_jobs SET payload = CAST(:p AS jsonb) WHERE id = :i"),
                {"p": json.dumps(p), "i": str(job["id"])},
            )
            await db.commit()
            await heartbeat(db, job["id"])

    status = "Sent" if sent == len(recipients) else ("Partial" if sent else "Failed")
    await db.execute(
        text("UPDATE messages_log SET status = :st WHERE id = :i"),
        {"st": status, "i": log_uuid},
    )
    await db.commit()
    logger.info("broadcast %s: %d/%d sent (%s)", log_uuid, sent, len(recipients), status)
    return {"sent": sent, "total": len(recipients), "status": status}


MAX_CSV_ASYNC_ROWS = 2000
_CSV_PROGRESS_EVERY = 100
CSV_ASYNC_PAYLOAD_MAX_BYTES = 2 * 1024 * 1024


@register("csv_import")
async def csv_import(db: AsyncSession, job: dict) -> dict:
    """Bulk CSV import off the request path (S12).

    Payload: {target: "students"|"staff", rows: [...], filename}.
    Rows share the sync endpoints' import functions, in 100-row chunks with
    progress commits + heartbeats. Crash-safe: completed row indexes persist
    in the payload, so a retry skips them instead of duplicating people
    (admission numbers are minted, not unique — reprocessing is NOT safe).
    """
    import pandas as pd

    from app.services.staff import import_staff_rows
    from app.services.students import import_csv_rows
    from app.worker.queue import heartbeat

    p = job["payload"]
    if not isinstance(p, dict):
        raise TerminalJobError("csv payload must be an object")
    target = p.get("target")
    rows = p.get("rows")
    if target not in ("students", "staff"):
        raise TerminalJobError(f"unknown csv target {target!r}")
    if not isinstance(rows, list) or not rows:
        raise TerminalJobError("csv payload needs a non-empty rows list")
    if len(rows) > MAX_CSV_ASYNC_ROWS:
        raise TerminalJobError(f"csv exceeds {MAX_CSV_ASYNC_ROWS} rows; split the file")
    if not all(isinstance(r, dict) for r in rows):
        raise TerminalJobError("csv rows must be objects")

    import_fn = import_csv_rows if target == "students" else import_staff_rows
    if target == "students":
        from sqlalchemy.future import select

        from app.models.setup import AcademicYear

        has_year = (
            await db.execute(
                select(AcademicYear.id).filter(
                    AcademicYear.school_id == job["school_id"],
                    AcademicYear.is_active == True,  # noqa: E712
                )
            )
        ).first()
        if not has_year:
            raise TerminalJobError("no active academic year for this school")
    done = set(p.get("done") or [])
    totals = p.get("totals") or {"success": 0, "errors": []}
    remaining = [i for i in range(len(rows)) if i not in done]
    df_all = pd.DataFrame(rows)
    for start in range(0, len(remaining), _CSV_PROGRESS_EVERY):
        chunk_idx = remaining[start : start + _CSV_PROGRESS_EVERY]
        chunk = df_all.iloc[chunk_idx]  # original index labels preserved
        ok, errs = await import_fn(db, str(job["school_id"]), chunk)
        totals["success"] += ok
        totals["errors"].extend(errs)
        done.update(chunk_idx)
        p["done"] = sorted(done)
        p["totals"] = totals
        await db.execute(
            text("UPDATE background_jobs SET payload = CAST(:p AS jsonb) WHERE id = :i"),
            {"p": json.dumps(p), "i": str(job["id"])},
        )
        await db.commit()
        await heartbeat(db, job["id"])

    from app.crud.crud_audit import record_audit

    await record_audit(
        db,
        action=f"{target}.imported_async",
        school_id=job["school_id"],
        entity_type="BackgroundJob",
        entity_id=job["id"],
        summary=(
            f"Async CSV import ({p.get('filename') or 'upload'}): "
            f"{totals['success']} admitted, {len(totals['errors'])} failed"
        ),
    )
    await db.commit()
    logger.info(
        "csv_import %s: %d ok, %d errors", job["id"], totals["success"], len(totals["errors"])
    )
    return {
        "success_count": totals["success"],
        "failed_count": len(totals["errors"]),
        "errors": totals["errors"],
    }


def _clean_month_year(month: str, year: str) -> tuple:
    """Validate payslip period selectors (they reach filenames + PDF text).
    Raises ValueError; the handler escalates to terminal, the endpoint to 400."""
    import calendar

    names = [m for m in calendar.month_name if m]
    m = (month or "").strip()
    if m.isdigit():
        if not 1 <= int(m) <= 12:
            raise ValueError(f"invalid month {month!r}")
        m = names[int(m) - 1]
    elif m not in names:
        raise ValueError(f"invalid month {month!r}")
    y = (year or "").strip()
    if not (y.isdigit() and 2000 <= int(y) <= 2100):
        raise ValueError(f"invalid year {year!r}")
    return m, y


async def _store_artifact(db: AsyncSession, job: dict, content: bytes, filename: str) -> str:
    """Persist a binary result as a private Cloudinary asset; destroy any
    asset a previous attempt left behind (retry-safe, no orphans)."""
    import anyio.to_thread

    from app.utils.cloudinary import destroy_asset, upload_private

    prev = (job.get("payload") or {}).get("artifact_key")
    key, _url = await anyio.to_thread.run_sync(
        upload_private, content, f"school_{job['school_id']}/job_artifacts"
    )
    if prev and prev != key:
        await anyio.to_thread.run_sync(destroy_asset, prev)
    await db.execute(
        text("UPDATE background_jobs SET payload = CAST(:p AS jsonb) WHERE id = :i"),
        {"p": json.dumps({**(job["payload"] or {}), "artifact_key": key}), "i": str(job["id"])},
    )
    await db.commit()
    return key


@register("payslip_batch")
async def payslip_batch(db: AsyncSession, job: dict) -> dict:
    """Build every structured staffer's payslip into a ZIP (S12: minutes of
    PDF rendering, off the request path). Payload: {month, year}.
    The ZIP is stored as a private asset; the result carries its key for
    GET /jobs/{id}/artifact. Retries rebuild (reads are side-effect free)
    and orphan-clean the previous attempt's asset."""
    from app.services.payroll import build_payslip_batch

    p = job["payload"]
    if not isinstance(p, dict):
        raise TerminalJobError("payslip payload must be an object")
    try:
        month, year = _clean_month_year(p.get("month"), p.get("year"))
    except ValueError as e:
        raise TerminalJobError(str(e))
    await heartbeat(db, job["id"])
    zip_bytes, filename = await build_payslip_batch(db, str(job["school_id"]), month, year)
    key = await _store_artifact(db, job, zip_bytes, filename)
    logger.info("payslip_batch %s: %d bytes -> %s", job["id"], len(zip_bytes), key)
    return {
        "storage_key": key,
        "filename": filename,
        "bytes": len(zip_bytes),
        "month": month,
        "year": year,
    }


@register("tenant_export")
async def tenant_export(db: AsyncSession, job: dict) -> dict:
    """Assemble the tenant data export off-request (S12). Small exports ride
    inline in the result; large ones (>256KB) become a private artifact."""
    from app.services.school_export import assemble_tenant_export

    data = await assemble_tenant_export(db, str(job["school_id"]))
    blob = json.dumps(data).encode("utf-8")
    counts = {k: (len(v) if isinstance(v, list) else 1) for k, v in data.items()}
    if len(blob) > 256 * 1024:
        key = await _store_artifact(db, job, blob, "tenant-export.json")
        logger.info("tenant_export %s: %d bytes -> %s", job["id"], len(blob), key)
        return {
            "storage_key": key,
            "filename": "tenant-export.json",
            "bytes": len(blob),
            "counts": counts,
        }
    return {"counts": counts, "data": data}


@register("reconcile_sweep")
async def reconcile_sweep(db: AsyncSession, job: dict) -> dict:
    """Run payment-intent reconciliation for one school (S12: scheduled via
    worker --reconcile, e.g. hourly cron). Payload: {school_id}. Reuses the
    endpoint's settle machinery (idempotent per intent)."""
    from uuid import UUID as _UUID

    from sqlalchemy.future import select

    from app.models.school import School
    from app.services.payments import reconcile_intents

    p = job["payload"]
    if not isinstance(p, dict) or not p.get("school_id"):
        raise TerminalJobError("reconcile payload needs school_id")
    if str(p["school_id"]) != str(job["school_id"]):
        raise TerminalJobError("reconcile school_id must match the job tenant")
    school = (
        (await db.execute(select(School).filter(School.id == _UUID(str(job["school_id"])))))
        .scalars()
        .first()
    )
    if not school or not school.razorpay_enabled:
        return {"skipped": "online payments not configured"}
    report = await reconcile_intents(db, school)
    await db.commit()
    summary = {k: len(v) for k, v in report.items()}
    logger.info("reconcile_sweep %s: %s", job["school_id"], summary)
    return summary
