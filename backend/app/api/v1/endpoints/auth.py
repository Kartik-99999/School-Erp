import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.core.config import settings
from app.core.jwt import create_access_token, create_mfa_token
from app.core.limiter import limiter
from app.core.metrics import inc as metrics_inc
from app.core.security import (
    aget_password_hash,
    averify_password,
    needs_update,
    validate_password_acceptable,
)
from app.crud.crud_audit import record_audit
from app.db import preauth
from app.models.auth_tokens import PasswordResetToken, RefreshToken
from app.models.users import User
from app.schemas.token import Token
from app.utils.email import send_email

RESET_TOKEN_TTL_MINUTES = 60

# Refresh-reuse grace window: a rotated token replayed within this many seconds
# is treated as a benign concurrent refresh (plain 401); later replays are
# treated as token theft (whole family revoked + audited).
REUSE_GRACE_SECONDS = 30

# Fixed valid bcrypt hash (of a random secret nobody knows): login verifies the
# password against it when the identifier is unknown, so unknown-user and
# wrong-password responses cost the same ~100ms bcrypt — no timing oracle for
# account enumeration.
# Dummy hash for unknown users (G04): Argon2id with the EXACT production
# policy parameters (t=3, m=64MiB, p=4), hashing a random unknowable
# password — it performs identical work to a real verification and can
# never match. MUST track security._ph: if policy params change,
# regenerate this (a params mismatch re-opens the timing oracle, and the
# G04 timing test pins comparability). Legacy bcrypt accounts verify in
# bcrypt-time regardless — an accepted, shrinking residual (transparent
# upgrade converts them on every successful login).
_DUMMY_HASH = "$argon2id$v=19$m=65536,t=3,p=4$j7rmN1ofMbXaO06RL0BLlQ$8tzD9PMtreR7iEDmAYCS9isAFkkV8RIUjK4Bf3XA4zk"


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _check_password_policy(password: Optional[str]) -> str:
    """Central policy + breach screening as an HTTP 400 (see app.core.security)."""
    try:
        return await validate_password_acceptable(password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


async def _revoke_user_refresh_tokens(db: AsyncSession, user_id) -> None:
    """Revoke every outstanding refresh token for a user (password change/reset,
    2FA disable, reuse-detected theft). Committed by the caller."""
    from sqlalchemy import update

    await db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )


def _bump_token_version(user) -> None:
    """Invalidate outstanding access tokens at next use (live `tv` check)."""
    user.token_version = (user.token_version or 0) + 1


async def _bump_token_version_for_id(db: AsyncSession, user_id) -> None:
    """Same, when only the id is at hand (caller must have scoped the session)."""
    user = (await db.execute(select(User).filter(User.id == user_id))).scalars().first()
    if user:
        _bump_token_version(user)
        db.add(user)


async def _new_refresh_token(db: AsyncSession, user_id, family_expires_at=None) -> str:
    """Issue a refresh token: return the raw token, persist only its sha256 hash.
    New logins start a family capped at REFRESH_FAMILY_EXPIRE_DAYS; rotations
    inherit the presenting token's cap so sessions can't slide forever (S01-F6)."""
    raw = secrets.token_urlsafe(48)
    db.add(
        RefreshToken(
            user_id=user_id,
            token_hash=_hash_token(raw),
            expires_at=datetime.now(timezone.utc)
            + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
            family_expires_at=family_expires_at
            or (datetime.now(timezone.utc) + timedelta(days=settings.REFRESH_FAMILY_EXPIRE_DAYS)),
        )
    )
    await db.commit()
    return raw


async def _scope_preauthed_session(db: AsyncSession, school_id, role_name: str) -> None:
    """Scope a session after a credential was verified but no JWT exists yet
    (login / refresh / reset / 2FA step-2). Tenant users get their tenant
    context; the platform Super Admin gets the request-scoped bypass. Anything
    else (a school-less non-admin row is a data anomaly) is rejected — such a
    session must never run queries with no RLS context at all."""
    if school_id:
        await deps.apply_tenant_context(db, school_id)
    elif role_name == "Super Admin":
        await deps.apply_bypass_context(db)
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="No tenant assigned to this user"
        )


async def _issue_login_tokens(db: AsyncSession, user, request: Request, role_name: str) -> dict:
    """Build the full success payload for a verified login: resolve the subdomain,
    mint a short-lived access token plus a rotating refresh token, and best-effort
    record last_login + an audit row (bookkeeping must never block a valid login).

    Shared by /auth/login (no-2FA path) and /auth/2fa/verify (post-challenge).
    The caller scopes the session (tenant context or Super-Admin bypass) and
    passes the role name resolved during credential verification."""

    subdomain = None
    if user.school_id:
        from app.models.school import School

        school = (
            (await db.execute(select(School).filter(School.id == user.school_id))).scalars().first()
        )
        subdomain = school.subdomain if school else None

    access_token = create_access_token(
        subject=user.id,
        role=role_name,
        school_id=user.school_id,
        token_version=user.token_version or 0,
    )
    refresh_token = await _new_refresh_token(db, user.id)

    try:
        user.last_login = datetime.now(timezone.utc)
        db.add(user)
        await record_audit(
            db,
            action="auth.login",
            school_id=user.school_id,
            actor_user_id=user.id,
            actor_email=user.email,
            actor_role=role_name,
            entity_type="User",
            entity_id=user.id,
            summary=f"{user.email} signed in as {role_name}",
            ip_address=request.client.host if request.client else None,
        )
        await db.commit()
    except Exception as e:  # noqa: BLE001 — never fail login over bookkeeping
        await db.rollback()
        print(f"[login] post-auth bookkeeping skipped: {type(e).__name__}: {e}")

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user_id": str(user.id),
        "role": role_name,
        "school_id": str(user.school_id) if user.school_id else None,
        "subdomain": subdomain,
        "refresh_token": refresh_token,
        "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    }


class PasswordResetRequest(BaseModel):
    user_id: UUID
    new_password: str
    current_password: str  # requester's own password (S07 step-up re-auth)


class ForgotPasswordRequest(BaseModel):
    email: str
    subdomain: Optional[str] = None


class ResetPasswordConfirm(BaseModel):
    token: str
    new_password: str


class RefreshRequest(BaseModel):
    refresh_token: str


class LogoutRequest(BaseModel):
    refresh_token: str


router = APIRouter()


@router.post("/reset-password")
async def reset_password(
    req: PasswordResetRequest,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context_or_bypass),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    # Verify the requester is an Admin or Super Admin
    if token_data.role not in ["School Admin", "Super Admin"]:
        raise HTTPException(status_code=403, detail="Not authorized to reset passwords")
    # Step-up re-auth (S07): resetting a password is an account-takeover
    # primitive — a hijacked admin session alone must not wield it.
    requester = (
        (await db.execute(select(User).filter(User.id == UUID(token_data.user_id))))
        .scalars()
        .first()
    )
    if not requester or not await averify_password(req.current_password, requester.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect password.")
    await _check_password_policy(req.new_password)

    user_query = select(User).filter(User.id == req.user_id)
    if token_data.role == "School Admin":
        user_query = user_query.filter(User.school_id == UUID(token_data.school_id))

    user_res = await db.execute(user_query)
    target_user = user_res.scalars().first()

    if not target_user:
        raise HTTPException(status_code=404, detail="User not found in your school")

    # Role hierarchy: a School Admin may reset staff/student/parent passwords,
    # but never a peer admin's (that would be a silent account takeover: the
    # victim's sessions die and the attacker sets a known password). Only a
    # Super Admin may reset admin credentials. Self-reset stays allowed (the
    # actor already owns that session — no takeover).
    if token_data.role == "School Admin" and str(target_user.id) != token_data.user_id:
        from app.models.users import Role

        target_role = (
            (await db.execute(select(Role).filter(Role.id == target_user.role_id)))
            .scalars()
            .first()
        )
        if target_role and target_role.name in ("School Admin", "Super Admin"):
            raise HTTPException(
                status_code=403,
                detail="Only a Super Admin can reset another administrator's password.",
            )

    target_user.hashed_password = await aget_password_hash(req.new_password)
    # A new secret kills every existing session: outstanding access tokens die
    # at next use (tv bump) and refresh tokens are revoked now.
    _bump_token_version(target_user)
    db.add(target_user)
    await _revoke_user_refresh_tokens(db, target_user.id)
    await record_audit(
        db,
        action="auth.password_admin_reset",
        school_id=target_user.school_id,
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="User",
        entity_id=target_user.id,
        summary=f"Password administratively reset for {target_user.email}",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()

    return {"success": True, "message": "Password updated successfully"}


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
@limiter.limit("10/minute")
async def change_password(
    request: Request,
    req: ChangePasswordRequest,
    db: AsyncSession = Depends(deps.set_tenant_context_or_bypass),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Authenticated self-service password change: verify the current password,
    enforce the central policy, then store the new bcrypt hash. All other
    sessions are revoked (the caller's own access token dies at next use too —
    the client must re-login)."""
    await _check_password_policy(req.new_password)
    user = (
        (await db.execute(select(User).filter(User.id == UUID(token_data.user_id))))
        .scalars()
        .first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not await averify_password(req.current_password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    if await averify_password(req.new_password, user.hashed_password):
        raise HTTPException(
            status_code=400, detail="New password must be different from the current one."
        )
    user.hashed_password = await aget_password_hash(req.new_password)
    _bump_token_version(user)
    db.add(user)
    await _revoke_user_refresh_tokens(db, user.id)
    await record_audit(
        db,
        action="auth.password_changed",
        school_id=user.school_id,
        actor_user_id=user.id,
        actor_email=user.email,
        actor_role=token_data.role,
        entity_type="User",
        entity_id=user.id,
        summary=f"Password changed for {user.email}",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return {"success": True, "message": "Password changed successfully."}


@router.post("/login", response_model=Token)
@limiter.limit("10/minute")
async def login_access_token(
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
    form_data: OAuth2PasswordRequestForm = Depends(),
) -> Any:
    # Identity resolution runs through a SECURITY DEFINER lookup: the app role
    # can no longer scan users/students/staff without tenant context (strict
    # fail-closed RLS), and no verified context exists yet on the login path.
    ident = await preauth.auth_lookup(db, form_data.username)
    candidate = ident["hashed_password"] if ident else _DUMMY_HASH
    # G04: NO short-circuit — unknown users pay the full dummy-verify cost.
    # `if not ident or not await averify(...)` would skip hashing for
    # unknown accounts (~2ms vs ~100ms), a remotely measurable enumeration
    # oracle. Both paths below perform one policy-params Argon2id verify.
    password_ok = await averify_password(form_data.password, candidate)
    if not ident or not password_ok:
        metrics_inc("auth_login_failure")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    if not ident["is_active"]:
        raise HTTPException(status_code=400, detail="Inactive user")

    role_name = ident["role_name"] or "Student"
    # Password verified: scope every later query in this request to the user's
    # own tenant (or the Super-Admin bypass for platform accounts).
    await _scope_preauthed_session(db, ident["school_id"], role_name)

    # White-label apps send an X-School-Code header; reject accounts that belong to a
    # different school before any token (or MFA challenge) is issued.
    school_code = request.headers.get("x-school-code")
    if school_code:
        from app.models.school import School

        subdomain = None
        if ident["school_id"]:
            sch = (
                (await db.execute(select(School).filter(School.id == ident["school_id"])))
                .scalars()
                .first()
            )
            subdomain = sch.subdomain if sch else None
        if subdomain != school_code:
            # Generic 401 (identical to a wrong password): a distinct 403 here
            # would be a password oracle — 403 means "password correct, wrong
            # school", confirming guesses for a known email.
            metrics_inc("auth_login_failure")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
            )

    # Transparent hash upgrade (S04): the password is verified, so a legacy
    # bcrypt hash is re-hashed to Argon2id with the FULL password now — ahead
    # of the MFA gates, so TOTP-enrolled accounts migrate too (the upgrade
    # grants nothing; tokens still require the second factor). Nothing else
    # is staged yet, so this commit carries only the hash. Concurrent logins
    # racing here both write valid hashes of the same password (last wins).
    if needs_update(candidate):
        await db.execute(
            text("UPDATE users SET hashed_password = :h WHERE id = :i"),
            {"h": await aget_password_hash(form_data.password), "i": ident["user_id"]},
        )
        await db.commit()

    # 2FA gate: if the account has confirmed TOTP, don't issue tokens yet. Return a
    # short-lived MFA challenge that the client exchanges (with a code) at
    # /auth/2fa/verify. Returning a JSONResponse bypasses the Token response_model.
    # (TOTP state came back with the identity lookup — no extra query needed.)
    if ident["tfa_enabled"]:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "requires_2fa": True,
                # G01: pin the step-1 session generation + role; step-2
                # rejects on any drift (.get defaults fail closed: a missing
                # tv can never equal the live one).
                "mfa_token": create_mfa_token(
                    ident["user_id"],
                    ident["school_id"],
                    token_version=ident.get("token_version", 0) or 0,
                    role=role_name,
                ),
                "token_type": "mfa",
            },
        )
    # Privileged-account MFA: admins without enrolled TOTP can't get tokens —
    # the MFA credential doubles as a self-enrollment ticket at /auth/2fa/setup
    # (+ /enable), after which they log in through the normal challenge.
    if (
        settings.require_admin_mfa
        and role_name in ("School Admin", "Super Admin")
        and not ident["tfa_enabled"]
    ):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "requires_2fa_setup": True,
                "mfa_token": create_mfa_token(
                    ident["user_id"],
                    ident["school_id"],
                    for_setup=True,
                    token_version=ident.get("token_version", 0) or 0,
                    role=role_name,
                ),
                "token_type": "mfa",
            },
        )

    user = (
        (
            await db.execute(
                select(User).filter(User.id == ident["user_id"], User.is_deleted == False)
            )
        )
        .scalars()
        .first()
    )
    if not user or not user.is_active:
        # Deleted/deactivated between the lookup and issuance — fail closed.
        raise HTTPException(status_code=400, detail="Inactive user")
    return await _issue_login_tokens(db, user, request, role_name)


@router.post("/refresh", response_model=Token)
@limiter.limit("30/minute")
async def refresh_access_token(
    req: RefreshRequest,
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Exchange a valid refresh token for a new access token, rotating the refresh
    token (the presented one is revoked). 401 if unknown / expired / revoked.

    Reuse detection: presenting an already-rotated token signals either a
    benign concurrent refresh (within the grace window → plain 401) or a
    stolen token (outside it → the whole token family is revoked + audited).
    """
    token_hash = _hash_token(req.refresh_token.strip())
    rt = await preauth.refresh_lookup(db, token_hash)
    now = datetime.now(timezone.utc)
    expires_at = rt["expires_at"] if rt else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not rt or expires_at is None or expires_at < now:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
    if rt["revoked_at"] is not None:
        revoked_at = rt["revoked_at"]
        if revoked_at.tzinfo is None:
            revoked_at = revoked_at.replace(tzinfo=timezone.utc)
        if (now - revoked_at).total_seconds() > REUSE_GRACE_SECONDS:
            # Outside the race window: treat as theft — burn the family.
            role_name = rt["role_name"] or "Student"
            await _scope_preauthed_session(db, rt["school_id"], role_name)
            await _revoke_user_refresh_tokens(db, rt["user_id"])
            await _bump_token_version_for_id(db, rt["user_id"])
            await record_audit(
                db,
                action="auth.refresh_reuse_detected",
                school_id=rt["school_id"],
                actor_user_id=rt["user_id"],
                actor_email=rt["email"],
                actor_role=role_name,
                entity_type="RefreshToken",
                entity_id=rt["token_id"],
                summary=f"Refresh-token reuse detected for {rt['email']}; all sessions revoked",
                ip_address=request.client.host if request.client else None,
            )
            await db.commit()
            metrics_inc("auth_refresh_reuse_detected")
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
    if rt["is_deleted"] or not rt["is_active"]:
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    role_name = rt["role_name"] or "Student"
    await _scope_preauthed_session(db, rt["school_id"], role_name)

    # Re-resolve the token row under the derived RLS scope (proves the scope is
    # correct), lock it, then rotate: revoke the presented token and issue a
    # fresh one in a single commit.
    token_row = (
        (
            await db.execute(
                select(RefreshToken).filter(RefreshToken.id == rt["token_id"]).with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if not token_row or token_row.revoked_at is not None:
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
    if token_row.family_expires_at is not None and now > token_row.family_expires_at:
        raise HTTPException(status_code=401, detail="Session expired — please log in again.")
    token_row.revoked_at = now
    db.add(token_row)
    new_refresh = await _new_refresh_token(
        db, rt["user_id"], family_expires_at=token_row.family_expires_at
    )

    subdomain = None
    if rt["school_id"]:
        from app.models.school import School

        school = (
            (await db.execute(select(School).filter(School.id == rt["school_id"])))
            .scalars()
            .first()
        )
        subdomain = school.subdomain if school else None

    access_token = create_access_token(
        subject=rt["user_id"],
        role=role_name,
        school_id=rt["school_id"],
        token_version=rt["token_version"],
    )
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user_id": str(rt["user_id"]),
        "role": role_name,
        "school_id": str(rt["school_id"]) if rt["school_id"] else None,
        "subdomain": subdomain,
        "refresh_token": new_refresh,
        "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    }


@router.post("/logout")
@limiter.limit("30/minute")
async def logout(
    req: LogoutRequest,
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Revoke a refresh token (idempotent). The short-lived access token simply
    expires on its own."""
    token_hash = _hash_token(req.refresh_token.strip())
    rt = await preauth.refresh_lookup(db, token_hash)
    if rt and rt["revoked_at"] is None:
        role_name = rt["role_name"] or "Student"
        if rt["school_id"]:
            await deps.apply_tenant_context(db, rt["school_id"])
        elif role_name == "Super Admin":
            await deps.apply_bypass_context(db)
        else:
            return {"success": True}  # anomalous row: nothing scopeable to revoke
        token_row = (
            (await db.execute(select(RefreshToken).filter(RefreshToken.id == rt["token_id"])))
            .scalars()
            .first()
        )
        if token_row and token_row.revoked_at is None:
            token_row.revoked_at = datetime.now(timezone.utc)
            db.add(token_row)
            await db.commit()
    return {"success": True}


@router.post("/forgot-password")
@limiter.limit("5/minute")
async def forgot_password(
    req: ForgotPasswordRequest,
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Public: start a self-serve password reset. Always returns success — we
    never reveal whether an email exists. If it does, a single-use, 1-hour reset
    link is dispatched (currently via the mock email channel)."""
    email = (req.email or "").strip().lower()
    ident = None
    if email:
        ident = await preauth.auth_lookup(db, email)
        if ident and req.subdomain:
            # Scope to the tenant when a subdomain is supplied (defense in depth):
            # a reset is issued only if the account belongs to that school.
            school = await preauth.school_public(db, req.subdomain.strip().lower())
            if not school or str(ident["school_id"]) != str(school["id"]):
                ident = None

    if ident:
        role_name = ident["role_name"] or "Student"
        try:
            await _scope_preauthed_session(db, ident["school_id"], role_name)
        except HTTPException:
            ident = None  # anomalous school-less non-admin: stay silent (see below)
    if ident:
        raw_token = secrets.token_urlsafe(32)
        reset = PasswordResetToken(
            user_id=ident["user_id"],
            token_hash=_hash_token(raw_token),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=RESET_TOKEN_TTL_MINUTES),
        )
        db.add(reset)
        await record_audit(
            db,
            action="auth.password_reset_requested",
            school_id=ident["school_id"],
            actor_user_id=ident["user_id"],
            actor_email=ident["email"],
            entity_type="User",
            entity_id=ident["user_id"],
            summary=f"Password reset requested for {ident['email']}",
            ip_address=request.client.host if request.client else None,
        )
        await db.commit()
        sub = req.subdomain.strip().lower() if req.subdomain else None
        link = f"/reset-password?token={raw_token}" + (f"&subdomain={sub}" if sub else "")
        send_email(
            ident["email"],
            "Reset your Educore password",
            f"We received a request to reset your password. Use this link within "
            f"{RESET_TOKEN_TTL_MINUTES} minutes:\n{link}\n\nIf you didn't request this, ignore this email.",
        )

    return {
        "success": True,
        "message": "If an account exists for that email, a reset link has been sent.",
    }


@router.post("/reset-password/confirm")
@limiter.limit("10/minute")
async def reset_password_confirm(
    req: ResetPasswordConfirm,
    request: Request,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Public: complete a reset using the token from the email link."""
    await _check_password_policy(req.new_password)

    token_hash = _hash_token(req.token.strip())
    info = await preauth.reset_lookup(db, token_hash)

    now = datetime.now(timezone.utc)
    expires_at = info["expires_at"] if info else None
    # Postgres returns tz-aware datetimes; guard in case of naive storage.
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not info or info["used_at"] is not None or expires_at < now:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired.")

    await _scope_preauthed_session(db, info["school_id"], info["role_name"] or "Student")

    # Re-resolve under the derived scope and lock the token row so a racing
    # double-submit can't consume the single-use link twice.
    reset = (
        (
            await db.execute(
                select(PasswordResetToken)
                .filter(PasswordResetToken.id == info["token_id"])
                .with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if not reset or reset.used_at is not None:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired.")

    # Re-check expiry under the row lock (the pre-lock check above is stale by
    # the time we get here) and require a live account: a deactivated user's
    # link must not set a new password.
    now2 = datetime.now(timezone.utc)
    exp2 = reset.expires_at
    if exp2 is not None and exp2.tzinfo is None:
        exp2 = exp2.replace(tzinfo=timezone.utc)
    user = (await db.execute(select(User).filter(User.id == info["user_id"]))).scalars().first()
    if not user or exp2 < now2 or not user.is_active or user.is_deleted:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired.")

    user.hashed_password = await aget_password_hash(req.new_password)
    # Reset = possible account recovery: kill every existing session.
    _bump_token_version(user)
    reset.used_at = now
    # Completing a reset ends the whole recovery episode: burn every OTHER
    # outstanding link for this user, so an older emailed link can't reset
    # the password again afterwards (S01-AUTH-F3).
    from sqlalchemy import update

    await db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.id != reset.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.add(user)
    db.add(reset)
    await _revoke_user_refresh_tokens(db, user.id)
    await record_audit(
        db,
        action="auth.password_reset_completed",
        school_id=user.school_id,
        actor_user_id=user.id,
        actor_email=user.email,
        entity_type="User",
        entity_id=user.id,
        summary=f"Password reset completed for {user.email}",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return {"success": True, "message": "Your password has been reset. You can now sign in."}
