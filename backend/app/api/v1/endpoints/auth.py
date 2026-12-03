import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.core.config import settings
from app.core.jwt import create_access_token, create_mfa_token
from app.core.limiter import limiter
from app.core.security import get_password_hash, verify_password
from app.crud.crud_audit import record_audit
from app.db import preauth
from app.models.auth_tokens import PasswordResetToken, RefreshToken
from app.models.users import User
from app.schemas.token import Token
from app.utils.email import send_email

RESET_TOKEN_TTL_MINUTES = 60


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _new_refresh_token(db: AsyncSession, user_id) -> str:
    """Issue a refresh token: return the raw token, persist only its sha256 hash."""
    raw = secrets.token_urlsafe(48)
    db.add(
        RefreshToken(
            user_id=user_id,
            token_hash=_hash_token(raw),
            expires_at=datetime.now(timezone.utc)
            + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS),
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

    access_token = create_access_token(subject=user.id, role=role_name, school_id=user.school_id)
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
    db: AsyncSession = Depends(deps.set_tenant_context_or_bypass),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    # Verify the requester is an Admin or Super Admin
    if token_data.role not in ["School Admin", "Super Admin"]:
        raise HTTPException(status_code=403, detail="Not authorized to reset passwords")

    user_query = select(User).filter(User.id == req.user_id)
    if token_data.role == "School Admin":
        user_query = user_query.filter(User.school_id == UUID(token_data.school_id))

    user_res = await db.execute(user_query)
    target_user = user_res.scalars().first()

    if not target_user:
        raise HTTPException(status_code=404, detail="User not found in your school")

    target_user.hashed_password = get_password_hash(req.new_password)
    db.add(target_user)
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
    """Authenticated self-service password change: verify the current password, enforce a
    minimum length, then store the new bcrypt hash."""
    if len(req.new_password) < 8:
        raise HTTPException(status_code=400, detail="New password must be at least 8 characters.")
    user = (
        (await db.execute(select(User).filter(User.id == UUID(token_data.user_id))))
        .scalars()
        .first()
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not verify_password(req.current_password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    if verify_password(req.new_password, user.hashed_password):
        raise HTTPException(
            status_code=400, detail="New password must be different from the current one."
        )
    user.hashed_password = get_password_hash(req.new_password)
    db.add(user)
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
    if not ident or not verify_password(form_data.password, ident["hashed_password"]):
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
            raise HTTPException(
                status_code=403,
                detail="This account isn't part of this school's app.",
            )

    # 2FA gate: if the account has confirmed TOTP, don't issue tokens yet. Return a
    # short-lived MFA challenge that the client exchanges (with a code) at
    # /auth/2fa/verify. Returning a JSONResponse bypasses the Token response_model.
    # (TOTP state came back with the identity lookup — no extra query needed.)
    if ident["tfa_enabled"]:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "requires_2fa": True,
                "mfa_token": create_mfa_token(ident["user_id"], ident["school_id"]),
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
    token (the presented one is revoked). 401 if unknown / expired / revoked."""
    token_hash = _hash_token(req.refresh_token.strip())
    rt = await preauth.refresh_lookup(db, token_hash)
    now = datetime.now(timezone.utc)
    expires_at = rt["expires_at"] if rt else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if not rt or rt["revoked_at"] is not None or expires_at < now:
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
    token_row.revoked_at = now
    db.add(token_row)
    new_refresh = await _new_refresh_token(db, rt["user_id"])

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
        subject=rt["user_id"], role=role_name, school_id=rt["school_id"]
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
    if not req.new_password or len(req.new_password) < 6:
        raise HTTPException(status_code=400, detail="Password must be at least 6 characters.")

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

    user = (await db.execute(select(User).filter(User.id == info["user_id"]))).scalars().first()
    if not user:
        raise HTTPException(status_code=400, detail="This reset link is invalid or has expired.")

    user.hashed_password = get_password_hash(req.new_password)
    reset.used_at = now
    db.add(user)
    db.add(reset)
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
