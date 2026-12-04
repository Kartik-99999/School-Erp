"""Pre-authentication database lookups through SECURITY DEFINER functions.

The app role can no longer read identity tables (users/roles/students/staff)
without tenant context (strict fail-closed RLS), but login, refresh, signup,
password reset, public school lookup and 2FA step-2 must resolve identity
BEFORE any verified context exists. These helpers call the narrow
``app_*`` lookup functions installed by ``backend/enable_rls.py`` — each
returns only what its caller needs.

Every caller MUST still verify the presented credential (password, token
hash, MFA JWT) and then scope the session via
``app.api.deps.apply_tenant_context`` (tenant) or ``apply_bypass_context``
(verified platform Super Admin only) before touching tenant tables.
"""

from typing import Any, Mapping, Optional
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def _one(db: AsyncSession, sql: str, params: dict) -> Optional[Mapping[str, Any]]:
    row = (await db.execute(text(sql), params)).mappings().first()
    return dict(row) if row else None


async def auth_lookup(db: AsyncSession, identifier: str) -> Optional[dict]:
    """Resolve a login identifier (email / admission number / employee id) to
    the user row + role name + 2FA state. Returns None when unknown."""
    return await _one(
        db, "SELECT * FROM public.app_auth_lookup(:identifier)", {"identifier": identifier}
    )


async def refresh_lookup(db: AsyncSession, token_hash: str) -> Optional[dict]:
    """Resolve a presented refresh-token hash to the token row + owner context."""
    return await _one(db, "SELECT * FROM public.app_refresh_lookup(:h)", {"h": token_hash})


async def reset_lookup(db: AsyncSession, token_hash: str) -> Optional[dict]:
    """Resolve a presented password-reset hash to the token row + owner context."""
    return await _one(db, "SELECT * FROM public.app_reset_lookup(:h)", {"h": token_hash})


async def user_context(db: AsyncSession, user_id: UUID) -> Optional[dict]:
    """Resolve context (school/role/status) for a verified user id (2FA step-2)."""
    return await _one(db, "SELECT * FROM public.app_user_context(:u)", {"u": user_id})


async def email_taken(db: AsyncSession, email: str) -> bool:
    """Global email-uniqueness check for signup (users.email is unique)."""
    row = await _one(db, "SELECT public.app_email_taken(:e) AS taken", {"e": email})
    return bool(row and row["taken"])


async def school_public(db: AsyncSession, subdomain: str) -> Optional[dict]:
    """Resolve a subdomain to PUBLIC school fields (never secrets)."""
    return await _one(db, "SELECT * FROM public.app_school_public(:s)", {"s": subdomain})
