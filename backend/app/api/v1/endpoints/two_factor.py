"""Two-factor auth (TOTP) endpoints.

Enrollment/management (authenticated, under /auth/2fa):
  GET    /status   -> is 2FA enabled / pending, recovery codes left
  POST   /setup    -> (re)generate an unconfirmed secret + provisioning URI (QR)
  POST   /enable   -> confirm a code, switch 2FA on, return one-time recovery codes
  POST   /disable  -> turn 2FA off (requires the account password)

Login step-2 (public, holds the short-lived MFA token from /auth/login):
  POST   /verify   -> exchange mfa_token + a TOTP/recovery code for access+refresh tokens

Refresh/reset/2FA tables carry no school_id; their RLS policies scope rows to the
token owner's tenant (via users) with a Super-Admin bypass. Step-2 resolves the
verified MFA subject's context through a SECURITY DEFINER lookup, then scopes
the session before reading secrets. Available to any authenticated user;
primarily intended for admin/staff accounts.
"""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.api.v1.endpoints.auth import _issue_login_tokens, _scope_preauthed_session
from app.core import twofa
from app.core.config import settings
from app.core.jwt import verify_mfa_setup_token_payload, verify_mfa_token_payload
from app.core.limiter import limiter
from app.core.security import averify_password
from app.crud.crud_audit import record_audit
from app.db import preauth
from app.models.two_factor import TwoFactorRecoveryCode, TwoFactorSecret
from app.models.users import User
from app.schemas.two_factor import (
    TwoFactorAdminResetRequest,
    TwoFactorDisableRequest,
    TwoFactorEnableRequest,
    TwoFactorEnableResponse,
    TwoFactorSetupResponse,
    TwoFactorStatusResponse,
    TwoFactorVerifyLoginRequest,
)

router = APIRouter()


async def _get_secret(db: AsyncSession, user_id) -> TwoFactorSecret:
    return (
        (await db.execute(select(TwoFactorSecret).filter(TwoFactorSecret.user_id == user_id)))
        .scalars()
        .first()
    )


async def _enrollment_user(request: Request, db: AsyncSession = Depends(deps.get_db)) -> User:
    """Identity for /setup + /enable: an access token (normal enrollment) OR an
    MFA credential (REQUIRE_ADMIN_MFA first-enrollment — the token proves a
    password verification happened seconds ago, and enrollment still requires
    confirming a TOTP code). Anything else is 401."""
    from app.api.v1.endpoints.auth import _scope_preauthed_session

    raw = (request.headers.get("authorization") or "").strip()
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()
    if not raw:
        raise HTTPException(status_code=401, detail="Not authenticated")
    setup_ticket = None
    try:
        token_data = await deps.get_current_user_token_data(db, raw)
    except HTTPException:
        token_data = None
    if token_data is not None:
        await deps.set_tenant_context_or_bypass(db, token_data)
    else:
        # Setup tickets ONLY (mfa_setup purpose): a login-challenge token must
        # not enroll, just as a setup ticket must not verify (S01 auth-F1).
        mfa = verify_mfa_setup_token_payload(raw)
        if not mfa or not mfa.get("sub"):
            raise HTTPException(status_code=401, detail="Not authenticated")
        try:
            user_uuid = UUID(str(mfa["sub"]))
        except (ValueError, TypeError):
            raise HTTPException(status_code=401, detail="Not authenticated")
        ctx = await preauth.user_context(db, user_uuid)
        if not ctx or ctx["is_deleted"] or not ctx["is_active"]:
            raise HTTPException(status_code=401, detail="Not authenticated")
        if (mfa.get("school_id") or None) != (str(ctx["school_id"]) if ctx["school_id"] else None):
            # Tenant move between ticket issuance and enrollment.
            raise HTTPException(status_code=401, detail="Not authenticated")
        try:
            await _scope_preauthed_session(db, ctx["school_id"], ctx["role_name"] or "Student")
        except HTTPException:
            raise HTTPException(status_code=401, detail="Not authenticated")
        token_data = deps.TokenData(
            user_id=str(user_uuid), school_id=ctx["school_id"], role=ctx["role_name"]
        )
        setup_ticket = mfa
    try:
        user_uuid = UUID(str(token_data.user_id))
    except (ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = (await db.execute(select(User).filter(User.id == user_uuid))).scalars().first()
    if not user or not user.is_active or user.is_deleted:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if setup_ticket is not None:
        # G01: a setup ticket is only valid while NOTHING about the account
        # changed since step 1 — a password reset, role change, or MFA state
        # change in between (all tv-bumping) kills the ticket. Same generic
        # message (the caller must log in fresh); pre-binding tickets (no
        # tv/role claims) fail here too.
        live_role = token_data.role or "Student"
        if (
            setup_ticket.get("tv") != (user.token_version or 0)
            or setup_ticket.get("role") != live_role
        ):
            raise HTTPException(status_code=401, detail="Not authenticated")
    return user


async def _unused_recovery_count(db: AsyncSession, user_id) -> int:
    return (
        await db.execute(
            select(func.count())
            .select_from(TwoFactorRecoveryCode)
            .filter(
                TwoFactorRecoveryCode.user_id == user_id,
                TwoFactorRecoveryCode.used_at.is_(None),
            )
        )
    ).scalar() or 0


@router.get("/status", response_model=TwoFactorStatusResponse)
async def two_factor_status(
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    tfa = await _get_secret(db, current_user.id)
    enabled = bool(tfa and tfa.is_enabled)
    return TwoFactorStatusResponse(
        enabled=enabled,
        pending=bool(tfa and not tfa.is_enabled),
        recovery_codes_remaining=(
            await _unused_recovery_count(db, current_user.id) if enabled else 0
        ),
    )


@router.post("/setup", response_model=TwoFactorSetupResponse)
@limiter.limit("10/minute")
async def two_factor_setup(
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(_enrollment_user),
) -> Any:
    """Begin enrollment: (re)generate an UNCONFIRMED TOTP secret and return the
    otpauth:// provisioning URI for QR display. Inactive until /enable confirms a code."""
    tfa = await _get_secret(db, current_user.id)
    if tfa and tfa.is_enabled:
        raise HTTPException(
            status_code=409, detail="2FA is already enabled. Disable it before re-enrolling."
        )

    secret = twofa.generate_secret()
    if tfa:
        tfa.secret = secret
        tfa.is_enabled = False
        tfa.confirmed_at = None
        db.add(tfa)
    else:
        db.add(TwoFactorSecret(user_id=current_user.id, secret=secret, is_enabled=False))
    await db.commit()

    return TwoFactorSetupResponse(
        secret=secret,
        provisioning_uri=twofa.provisioning_uri(secret, current_user.email),
        issuer=settings.TOTP_ISSUER,
        account_name=current_user.email,
    )


@router.post("/enable", response_model=TwoFactorEnableResponse)
@limiter.limit("10/minute")
async def two_factor_enable(
    payload: TwoFactorEnableRequest,
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(_enrollment_user),
) -> Any:
    """Confirm enrollment: verify a code against the pending secret, switch 2FA on, and
    issue one-time recovery codes (returned once; only their hashes are stored)."""
    tfa = await _get_secret(db, current_user.id)
    if not tfa:
        raise HTTPException(status_code=400, detail="Start enrollment at /auth/2fa/setup first.")
    if tfa.is_enabled:
        raise HTTPException(status_code=409, detail="2FA is already enabled.")
    if not twofa.verify_totp(tfa.secret, payload.code):
        raise HTTPException(status_code=400, detail="Invalid or expired code.")

    tfa.is_enabled = True
    tfa.confirmed_at = datetime.now(timezone.utc)
    # Seed the replay guard with the enrollment code's step: the code that
    # proved possession can't then be replayed at the first challenged login.
    tfa.last_used_step = twofa.totp_matched_step(tfa.secret, payload.code)
    db.add(tfa)

    # Replace any prior recovery codes with a fresh set.
    await db.execute(
        delete(TwoFactorRecoveryCode).where(TwoFactorRecoveryCode.user_id == current_user.id)
    )
    codes = twofa.generate_recovery_codes()
    for c in codes:
        db.add(
            TwoFactorRecoveryCode(user_id=current_user.id, code_hash=twofa.hash_recovery_code(c))
        )

    await record_audit(
        db,
        action="auth.2fa_enabled",
        school_id=current_user.school_id,
        actor_user_id=current_user.id,
        actor_email=current_user.email,
        entity_type="User",
        entity_id=current_user.id,
        summary=f"2FA (TOTP) enabled for {current_user.email}",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return TwoFactorEnableResponse(enabled=True, recovery_codes=codes)


@router.post("/disable")
@limiter.limit("10/minute")
async def two_factor_disable(
    payload: TwoFactorDisableRequest,
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_active_user),
) -> Any:
    """Turn 2FA off. Requires the account password (re-auth) so a hijacked but
    unprivileged session can't silently strip the second factor. Idempotent."""
    if not await averify_password(payload.password, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect password.")

    tfa = await _get_secret(db, current_user.id)
    was_enabled = bool(tfa and tfa.is_enabled)

    await db.execute(
        delete(TwoFactorRecoveryCode).where(TwoFactorRecoveryCode.user_id == current_user.id)
    )
    await db.execute(delete(TwoFactorSecret).where(TwoFactorSecret.user_id == current_user.id))
    if was_enabled:
        # Stripping the second factor re-opens the account to password-only
        # auth: kill every other session (the caller re-logs in).
        from app.api.v1.endpoints.auth import _bump_token_version, _revoke_user_refresh_tokens

        _bump_token_version(current_user)
        db.add(current_user)
        await _revoke_user_refresh_tokens(db, current_user.id)
    if was_enabled:
        await record_audit(
            db,
            action="auth.2fa_disabled",
            school_id=current_user.school_id,
            actor_user_id=current_user.id,
            actor_email=current_user.email,
            entity_type="User",
            entity_id=current_user.id,
            summary=f"2FA (TOTP) disabled for {current_user.email}",
            ip_address=request.client.host if request.client else None,
        )
    await db.commit()
    return {"success": True, "message": "2FA disabled." if was_enabled else "2FA was not enabled."}


@router.post("/admin-reset")
@limiter.limit("10/minute")
async def two_factor_admin_reset(
    payload: TwoFactorAdminResetRequest,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context_or_bypass),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Controlled account recovery (S07 anti-lockout): de-enroll another
    user's 2FA when they lose their authenticator AND recovery codes.

    Same hierarchy as admin password reset: a School Admin may reset
    non-admin accounts in their own school (never a peer admin); only a
    Super Admin may reset administrators. The requester re-authenticates
    with their own password, the target's sessions all die (tv bump +
    refresh revoke), and the reset is audit-logged with both identities.
    """
    if token_data.role not in ("School Admin", "Super Admin"):
        raise HTTPException(status_code=403, detail="Not authorized to reset 2FA.")
    try:
        target_uuid = UUID(str(payload.user_id))
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="Invalid user id.")
    requester = (
        (await db.execute(select(User).filter(User.id == UUID(token_data.user_id))))
        .scalars()
        .first()
    )
    if not requester or not await averify_password(payload.password, requester.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect password.")
    target_query = select(User).filter(User.id == target_uuid)
    if token_data.role == "School Admin":
        target_query = target_query.filter(User.school_id == UUID(token_data.school_id))
    target = (await db.execute(target_query)).scalars().first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found in your school.")
    if token_data.role == "School Admin" and str(target.id) != token_data.user_id:
        from app.models.users import Role

        target_role = (
            (await db.execute(select(Role).filter(Role.id == target.role_id))).scalars().first()
        )
        if target_role and target_role.name in ("School Admin", "Super Admin"):
            raise HTTPException(
                status_code=403,
                detail="Only a Super Admin can reset another administrator's 2FA.",
            )
    await db.execute(
        delete(TwoFactorRecoveryCode).where(TwoFactorRecoveryCode.user_id == target.id)
    )
    await db.execute(delete(TwoFactorSecret).where(TwoFactorSecret.user_id == target.id))
    from app.api.v1.endpoints.auth import _bump_token_version, _revoke_user_refresh_tokens

    _bump_token_version(target)
    db.add(target)
    await _revoke_user_refresh_tokens(db, target.id)
    await record_audit(
        db,
        action="auth.2fa_admin_reset",
        school_id=target.school_id,
        actor_user_id=UUID(token_data.user_id),
        actor_email=requester.email,
        actor_role=token_data.role,
        entity_type="User",
        entity_id=target.id,
        summary=f"2FA reset for {target.email} by {requester.email}",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return {"success": True, "message": "2FA has been reset for the account."}


@router.post("/verify")
@limiter.limit("10/minute")
async def two_factor_verify_login(
    payload: TwoFactorVerifyLoginRequest,
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Login step 2: exchange the MFA challenge token plus a TOTP (or single-use
    recovery) code for real access + refresh tokens."""
    invalid_session = HTTPException(
        status_code=401, detail="Invalid or expired MFA session. Please sign in again."
    )
    mfa = verify_mfa_token_payload(payload.mfa_token)
    if not mfa or not mfa.get("sub"):
        raise invalid_session
    try:
        user_uuid = UUID(str(mfa["sub"]))
    except (ValueError, TypeError):
        raise invalid_session

    # Resolve the verified subject's CURRENT context (strict RLS hides users
    # without it) and scope the session before reading any secrets.
    ctx = await preauth.user_context(db, user_uuid)
    if not ctx or ctx["is_deleted"] or not ctx["is_active"]:
        raise invalid_session
    if (mfa.get("school_id") or None) != (str(ctx["school_id"]) if ctx["school_id"] else None):
        # Account moved tenants (or was re-provisioned) between step 1 and step 2.
        raise invalid_session
    role_name = ctx["role_name"] or "Student"
    try:
        await _scope_preauthed_session(db, ctx["school_id"], role_name)
    except HTTPException:
        raise invalid_session

    user = (
        (await db.execute(select(User).filter(User.id == user_uuid, User.is_deleted == False)))
        .scalars()
        .first()
    )
    if not user or not user.is_active:
        raise invalid_session

    # G01 lifecycle binding: the ticket pins the step-1 session generation
    # and role. ANY drift since (password reset/change, role/school change,
    # deactivation, MFA disable/re-enroll — all bump tv via app code or the
    # 0005 trigger) kills the half-open flow: the client must authenticate
    # fresh. Same generic message — no state-change oracle. Pre-binding
    # tickets (no tv/role claims) fail here too (fail closed).
    if mfa.get("tv") != (user.token_version or 0) or mfa.get("role") != role_name:
        raise invalid_session

    # Row-locked: concurrent verifications serialize here so a TOTP step or
    # recovery code can't be consumed twice (S07 single-use). The lock also
    # orders us against a concurrent /disable (whose DELETE waits): either
    # it lands first and the branch below rejects, or we commit first and
    # its tv bump kills the token we just issued. No TOCTOU either way.
    tfa = (
        (
            await db.execute(
                select(TwoFactorSecret).filter(TwoFactorSecret.user_id == user.id).with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if not tfa or not tfa.is_enabled:
        # G02 fail-closed: 2FA was disabled between step 1 and step 2 (or
        # admin-reset). The old code issued full tokens here with NO code
        # check — a phished password + a concurrently-reset second factor
        # meant account takeover. Legit unenrolled users never hold
        # challenge tokens (they take the no-2FA or setup path), so
        # reaching this branch always means mid-flow state change: force a
        # fresh login instead of minting tokens.
        raise invalid_session

    code = (payload.code or "").strip()
    used_recovery = False
    step = twofa.totp_matched_step(tfa.secret, code)
    if step is not None and (tfa.last_used_step is None or step > tfa.last_used_step):
        tfa.last_used_step = step
        db.add(tfa)  # persisted by the commit inside _issue_login_tokens
    elif step is None:
        # Not a valid TOTP — fall back to a single-use recovery code.
        rc = (
            (
                await db.execute(
                    select(TwoFactorRecoveryCode)
                    .filter(
                        TwoFactorRecoveryCode.user_id == user.id,
                        TwoFactorRecoveryCode.code_hash == twofa.hash_recovery_code(code),
                        TwoFactorRecoveryCode.used_at.is_(None),
                    )
                    .with_for_update()
                )
            )
            .scalars()
            .first()
        )
        if not rc:
            raise HTTPException(status_code=400, detail="Invalid 2FA code.")
        rc.used_at = datetime.now(timezone.utc)
        db.add(rc)  # persisted by the commit inside _issue_login_tokens
        used_recovery = True
    else:
        # Valid code, already-consumed step: an intercepted replay. Same
        # generic message as an invalid code (no validity oracle).
        raise HTTPException(status_code=400, detail="Invalid 2FA code.")

    tokens = await _issue_login_tokens(db, user, request, role_name)
    if used_recovery:
        tokens["recovery_code_used"] = True
    return tokens
