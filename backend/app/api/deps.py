from typing import Optional
from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.jwt import JWTError, decode_token
from app.db.session import get_db
from app.models.users import User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_STR}/auth/login")


class TokenData:
    def __init__(self, user_id: str, school_id: Optional[str], role: str):
        self.user_id = user_id
        self.school_id = school_id
        self.role = role


async def get_current_user_token_data(
    db: AsyncSession = Depends(get_db), token: str = Depends(oauth2_scheme)
) -> TokenData:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_token(token)  # signature + purpose + issuer + audience
        user_id: str = payload.get("sub")
        school_id: Optional[str] = payload.get("school_id")
        role: str = payload.get("role")
        token_version: int = payload.get("tv", 0) or 0
        if user_id is None or role is None:
            raise credentials_exception
        user_uuid = UUID(user_id)
    except (JWTError, ValueError, TypeError):
        raise credentials_exception
    # Live session validation: the token's claims must still match the account.
    # Deactivation, deletion, role change, school move, or a session bump
    # (password change/reset) invalidates outstanding tokens on the NEXT request
    # instead of letting them linger until expiry. Resolved through the narrow
    # SECURITY DEFINER lookup (this runs before any tenant context exists, and
    # strict RLS hides the users table until then).
    from app.db import preauth

    ctx = await preauth.user_context(db, user_uuid)
    if not ctx or not ctx["is_active"] or ctx["is_deleted"]:
        raise credentials_exception
    if (ctx["role_name"] or "Student") != role:
        raise credentials_exception  # role changed since issuance — re-login
    if (str(ctx["school_id"]) if ctx["school_id"] else None) != school_id:
        raise credentials_exception  # tenant changed since issuance — re-login
    if int(ctx.get("token_version") or 0) != int(token_version):
        raise credentials_exception  # session bumped (password change/reset) — re-login
    return TokenData(user_id=user_id, school_id=school_id, role=role)


async def get_current_tenant_id(
    token_data: TokenData = Depends(get_current_user_token_data),
) -> str:
    if not token_data.school_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="No tenant assigned to this user"
        )
    return token_data.school_id


# Alias kept for endpoints that resolve the tenant without activating RLS context.
async def get_user_school_id(token_data: TokenData = Depends(get_current_user_token_data)) -> str:
    if not token_data.school_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="No tenant assigned to this user"
        )
    return token_data.school_id


async def set_tenant_context_or_bypass(
    db: AsyncSession = Depends(get_db),
    token_data: TokenData = Depends(get_current_user_token_data),
):
    """RLS scoping for endpoints that serve BOTH tenant users and the platform
    Super Admin (e.g. admin password reset, 2FA management).

    Tenant tokens scope to their school; Super-Admin tokens (no school) set the
    request-scoped bypass. Anything else is rejected — a tenant endpoint must
    never run query code with no RLS context at all.
    """
    if token_data.school_id:
        return await apply_tenant_context(db, token_data.school_id)
    if token_data.role == "Super Admin":
        return await apply_bypass_context(db)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail="No tenant assigned to this user"
    )


async def get_current_active_user(
    db: AsyncSession = Depends(set_tenant_context_or_bypass),
    token_data: TokenData = Depends(get_current_user_token_data),
) -> User:
    # Defense-in-depth: get_current_user_token_data (a required upstream Depends)
    # already validated the UUID, liveness, role, school, and token version via
    # the narrow pre-auth lookup, so these guards cannot fire through any real
    # request — they exist only to fail closed if this Depends is ever wired
    # without the token-data predecessor.
    try:
        user_uuid = UUID(token_data.user_id)
    except (ValueError, TypeError):  # pragma: no cover — UUID checked upstream
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid user identity"
        )
    result = await db.execute(select(User).filter(User.id == user_uuid))
    user = result.scalars().first()
    if not user:  # pragma: no cover — liveness checked upstream
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if not user.is_active or user.is_deleted:  # pragma: no cover — ditto
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Inactive user")
    return user


def require_roles(allowed_roles: list[str]):
    def role_checker(token_data: TokenData = Depends(get_current_user_token_data)):
        if token_data.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Operation not permitted for your role.",
            )
        return token_data

    return role_checker


STAFF_ROLES = ("School Admin", "Super Admin", "Teacher", "Accountant")


async def resolve_own_student_ids(db: AsyncSession, token_data: TokenData) -> Optional[set]:
    """Object-level scope for list endpoints: a Student resolves to their own
    student id, a Parent to their children's ids; staff roles return None
    (no extra filter — tenant-bounded staff access). Central so every list
    applies identical Student/Parent scoping."""
    from app.models.students import Parent, Student

    if token_data.role == "Student":
        res = await db.execute(
            select(Student.id).filter(Student.user_id == UUID(token_data.user_id))
        )
        return set(res.scalars().all())
    if token_data.role == "Parent":
        parent = (
            (await db.execute(select(Parent).filter(Parent.user_id == UUID(token_data.user_id))))
            .scalars()
            .first()
        )
        if not parent:
            return set()
        res = await db.execute(select(Student.id).filter(Student.parent_id == parent.id))
        return set(res.scalars().all())
    return None


async def apply_tenant_context(db: AsyncSession, school_id) -> AsyncSession:
    """Activate a tenant's RLS context on the DB session from a SERVER-DERIVED
    school id (verified JWT claim, newly inserted school, or HMAC-verified
    webhook path — never raw client input).

    Sets ``app.current_tenant`` for the current transaction (and clears any bypass
    flag, so a tenant request can never inherit a Super-Admin bypass). The value is
    also stashed on ``session.info`` so the ``after_begin`` listener in
    ``app.db.session`` re-applies it to every later transaction in this request
    (the app commits mid-request, e.g. the ORM refresh after an insert, which would
    otherwise run with no context and hit the fail-closed policy). Validated as a
    UUID because that listener embeds it as a SQL literal.
    """
    from sqlalchemy import text

    try:
        tenant = str(UUID(str(school_id)))
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid tenant identifier"
        )

    db.info["rls_tenant"] = tenant
    db.info.pop("rls_bypass", None)
    await db.execute(
        text(
            "SELECT set_config('app.current_tenant', :tenant, true), "
            "set_config('app.bypass_rls', '', true)"
        ),
        {"tenant": tenant},
    )
    return db


async def apply_bypass_context(db: AsyncSession) -> AsyncSession:
    """Set the request-scoped Super-Admin RLS bypass. Call ONLY after verifying
    a platform Super-Admin credential (access JWT role claim, or a refresh/MFA
    token whose resolved role is Super Admin). Clears any tenant context so the
    two can never mix. ``SET LOCAL`` dies with the transaction; ``session.info``
    re-applies it per-transaction within this request only.
    """
    from sqlalchemy import text

    db.info["rls_bypass"] = True
    db.info.pop("rls_tenant", None)
    await db.execute(text("SELECT set_config('app.bypass_rls', 'on', true)"))
    return db


async def set_tenant_context(
    db: AsyncSession = Depends(get_db), school_id: str = Depends(get_current_tenant_id)
):
    """Dependency version of :func:`apply_tenant_context` for tenant-only
    endpoints (403 when the token carries no school)."""
    return await apply_tenant_context(db, school_id)
