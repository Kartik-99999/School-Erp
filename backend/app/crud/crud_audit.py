import hashlib
import logging
import re
from contextvars import ContextVar
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.metrics import inc as metrics_inc
from app.models.audit import AuditLog

logger = logging.getLogger(__name__)

# Current HTTP request's correlation id, set by RequestIDMiddleware (main.py).
# record_audit stamps it automatically so call sites don't thread it through.
request_id_var: ContextVar[Optional[str]] = ContextVar("request_id", default=None)


def _canonical_bytes(
    school_id,
    actor_user_id,
    actor_email,
    actor_role,
    action,
    entity_type,
    entity_id,
    summary,
    ip_address,
    request_id,
) -> bytes:
    return "|".join(
        "" if v is None else str(v)
        for v in (
            school_id,
            actor_user_id,
            actor_email,
            actor_role,
            action,
            entity_type,
            entity_id,
            summary,
            ip_address,
            request_id,
        )
    ).encode("utf-8")


def _key_bytes_for_kid(kid: str) -> Optional[bytes]:
    """Raw 32 key bytes for a kid from the configured settings (never from
    Fernet internals). None when the kid isn't configured (rotated away)."""
    import base64

    from app.core.crypto import parse_key_setting

    for setting in (settings.PII_ENCRYPTION_KEY, settings.PII_ENCRYPTION_KEY_PREVIOUS):
        if not setting:
            continue
        try:
            k, _ = parse_key_setting(setting, "PII_ENCRYPTION_KEY")
        except RuntimeError:
            continue
        if k == kid:
            b64 = setting.strip().split(":", 1)[-1].strip()
            return base64.urlsafe_b64decode(b64.encode())
    return None


def _content_hash(
    school_id,
    actor_user_id,
    actor_email,
    actor_role,
    action,
    entity_type,
    entity_id,
    summary,
    ip_address,
    request_id,
) -> str:
    """Tamper-evidence tag: ``h1$<kid>$<hex>`` HMAC-SHA256 over every
    content column, keyed by the current PII key generation (S01-M6). A
    plain SHA-256 anyone can recompute proves nothing; the HMAC (plus the
    DB-level append-only REVOKE) means silent edits fail verification.
    Falls back to the legacy plain hash only when no PII key is configured
    (dev); production always has keys (startup fail-fast)."""
    import hmac

    from app.core.crypto import parse_key_setting

    canonical = _canonical_bytes(
        school_id,
        actor_user_id,
        actor_email,
        actor_role,
        action,
        entity_type,
        entity_id,
        summary,
        ip_address,
        request_id,
    )
    if settings.PII_ENCRYPTION_KEY:
        kid, _ = parse_key_setting(settings.PII_ENCRYPTION_KEY, "PII_ENCRYPTION_KEY")
        raw = _key_bytes_for_kid(kid)
        if raw is not None:
            return f"h1${kid}$" + hmac.new(raw, canonical, hashlib.sha256).hexdigest()
    return hashlib.sha256(canonical).hexdigest()


def verify_content_hash(entry) -> Optional[bool]:
    """Verify a row's tag: True = intact, False = tampered, None = legacy
    unkeyed hash (unverifiable by design — pre-M6 rows)."""
    import hmac

    tag = entry.content_hash or ""
    if not tag.startswith("h1$"):
        return None
    try:
        _, kid, expect = tag.split("$", 2)
    except ValueError:
        return False
    raw = _key_bytes_for_kid(kid)
    if raw is None:
        return False
    canonical = _canonical_bytes(
        entry.school_id,
        entry.actor_user_id,
        entry.actor_email,
        entry.actor_role,
        entry.action,
        entry.entity_type,
        entry.entity_id,
        entry.summary,
        entry.ip_address,
        entry.request_id,
    )
    return hmac.compare_digest(hmac.new(raw, canonical, hashlib.sha256).hexdigest(), expect)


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
    rid = request_id if request_id is not None else request_id_var.get()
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
        request_id=rid,
        content_hash=_content_hash(
            school_id,
            actor_user_id,
            actor_email,
            actor_role,
            action,
            entity_type,
            entity_id,
            summary,
            ip_address,
            rid,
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
