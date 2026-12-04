import hashlib
import logging
import re
from contextvars import ContextVar
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import inc as metrics_inc
from app.models.audit import AuditLog

logger = logging.getLogger(__name__)

# Current HTTP request's correlation id, set by RequestIDMiddleware (main.py).
# record_audit stamps it automatically so call sites don't thread it through.
request_id_var: ContextVar[Optional[str]] = ContextVar("request_id", default=None)


def _content_hash(school_id, actor_user_id, action, entity_type, entity_id, summary) -> str:
    canonical = "|".join(
        "" if v is None else str(v)
        for v in (school_id, actor_user_id, action, entity_type, entity_id, summary)
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def record_audit(
    db: AsyncSession,
    *,
    action: str,
    school_id=None,
    actor_user_id=None,
    actor_email: Optional[str] = None,
    actor_role: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id=None,
    summary: Optional[str] = None,
    ip_address: Optional[str] = None,
    request_id: Optional[str] = None,
) -> AuditLog:
    """Append an audit entry to the caller's transaction. Best-effort but LOUD:
    the write runs inside a SAVEPOINT and any failure (e.g. the audit table
    not yet created) is rolled back to that savepoint so auditing can never
    poison or break the business operation it accompanies — but the loss is
    always error-logged and counted in the ``audit_write_failed`` metric
    (alert on it; silent audit gaps are a security incident, S01-H2).
    Stores a sha256 of the canonical content for tamper-evidence, plus the
    request correlation id (from the middleware, unless overridden)."""
    if summary is not None:
        # Summaries embed caller data (document types, names): strip control
        # characters (log/audit-line injection) and cap length (S01-M11).
        summary = re.sub(r"[\x00-\x1f\x7f]+", " ", summary).strip()[:2000]
    entry = AuditLog(
        school_id=school_id,
        actor_user_id=actor_user_id,
        actor_email=actor_email,
        actor_role=actor_role,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        summary=summary,
        ip_address=ip_address,
        request_id=request_id if request_id is not None else request_id_var.get(),
        content_hash=_content_hash(
            school_id, actor_user_id, action, entity_type, entity_id, summary
        ),
    )
    try:
        async with db.begin_nested():
            db.add(entry)
            await db.flush()
        return entry
    except Exception:  # noqa: BLE001 — auditing must not break the caller
        logger.exception("audit write failed for action '%s' — TRAIL GAP", action)
        metrics_inc("audit_write_failed")
        return None
