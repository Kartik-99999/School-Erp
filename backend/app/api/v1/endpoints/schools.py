import re
import uuid
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.core.limiter import limiter
from app.core.security import aget_password_hash, validate_password_acceptable
from app.crud.crud_audit import record_audit
from app.db import preauth
from app.models.school import School
from app.models.setup import AcademicYear
from app.models.users import Role, User
from app.schemas.base import APIResponse
from app.services.school_export import assemble_tenant_export

router = APIRouter()

# Subdomains we never let a tenant claim (reserved for the platform).
RESERVED_SUBDOMAINS = {
    "www",
    "app",
    "api",
    "admin",
    "core",
    "mail",
    "static",
    "assets",
    "educore",
    "erpcore",
}
SUBDOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,48}[a-z0-9])$")
# Roles every new tenant starts with (School Admin gets full permissions).
DEFAULT_ROLES = ["School Admin", "Teacher", "Student", "Parent", "Accountant"]


class SchoolSignupRequest(BaseModel):
    school_name: str
    subdomain: str
    admin_name: str
    admin_email: str
    admin_password: str


@router.post("/signup")
@limiter.limit("5/hour")
async def signup_school(
    request: Request,
    payload: SchoolSignupRequest,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """Public self-serve onboarding: atomically provisions a tenant — the school,
    its default roles, and the first School Admin — in one transaction."""
    subdomain = (payload.subdomain or "").strip().lower()
    email = (payload.admin_email or "").strip().lower()

    # --- validation ---
    if not payload.school_name.strip():
        raise HTTPException(status_code=400, detail="School name is required.")
    if not SUBDOMAIN_RE.match(subdomain) or subdomain in RESERVED_SUBDOMAINS:
        raise HTTPException(
            status_code=400,
            detail="Subdomain must be 3–50 chars, lowercase letters/digits/hyphens, and not reserved.",
        )
    if "@" not in email:
        raise HTTPException(status_code=400, detail="A valid admin email is required.")
    try:
        await validate_password_acceptable(payload.admin_password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # --- uniqueness (subdomain is unique; user email is globally unique) ---
    # Lookups run through SECURITY DEFINER functions: strict fail-closed RLS
    # hides the schools/users tables until a context exists, and signup (public)
    # has none yet.
    if await preauth.school_public(db, subdomain=subdomain):
        raise HTTPException(status_code=409, detail="That subdomain is already taken.")
    if await preauth.email_taken(db, email):
        raise HTTPException(status_code=409, detail="An account with that email already exists.")

    try:
        # 1. School. The id is minted up front so the session can be scoped to
        # the new tenant BEFORE the insert — the strict schools policy only
        # permits inserting the school matching the current context.
        school = School(
            id=uuid.uuid4(),
            name=payload.school_name.strip(),
            subdomain=subdomain,
            status="Trial",
            contact_email=email,
        )
        await deps.apply_tenant_context(db, school.id)
        db.add(school)
        await db.flush()

        # 2. Seed default roles; keep the admin role to attach the first user.
        admin_role = None
        for role_name in DEFAULT_ROLES:
            perms = {"all": True} if role_name == "School Admin" else {}
            role = Role(school_id=school.id, name=role_name, permissions=perms)
            db.add(role)
            if role_name == "School Admin":
                admin_role = role
        await db.flush()  # populate admin_role.id

        # 3. First School Admin user
        admin_user = User(
            school_id=school.id,
            email=email,
            hashed_password=await aget_password_hash(payload.admin_password),
            role_id=admin_role.id,
        )
        db.add(admin_user)
        await db.flush()

        # 4. Seed a default active academic year (India Apr–Mar cycle) so the
        # admin can admit students immediately.
        today = date.today()
        start_year = today.year if today.month >= 4 else today.year - 1
        db.add(
            AcademicYear(
                school_id=school.id,
                name=f"{start_year}-{start_year + 1}",
                start_date=date(start_year, 4, 1),
                end_date=date(start_year + 1, 3, 31),
                is_active=True,
            )
        )

        await record_audit(
            db,
            action="school.signup",
            school_id=school.id,
            actor_user_id=admin_user.id,
            actor_email=email,
            actor_role="School Admin",
            entity_type="School",
            entity_id=school.id,
            summary=f"School '{school.name}' self-provisioned on subdomain '{subdomain}'",
        )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=f"Could not create school: {e}")

    return APIResponse(
        success=True,
        data={
            "subdomain": subdomain,
            "admin_email": email,
            "login_path": "/login",
        },
        message="School created. You can now sign in as the School Admin.",
    )


@router.get(
    "/export",
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
@limiter.limit("10/hour")
async def export_tenant_data(
    request: Request,
    background: bool = False,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Tenant data export (data portability / account closure): the school's
    own core records as JSON. Secrets are NEVER included (password hashes,
    TOTP/recovery secrets, refresh/reset tokens, Razorpay key/webhook
    secrets); encrypted PII (Aadhaar/APAAR/PEN) IS included decrypted, since
    that is the tenant's own data being ported. Every export is audited
    (counts only, no PII in the trail). ?background=1 queues a
    tenant_export job (202 + job id) for big tenants instead of building
    the JSON in-request."""
    if background:
        from app.worker.queue import enqueue

        job_id, _ = await enqueue(
            db,
            school_id=UUID(school_id),
            kind="tenant_export",
            payload={},
            idempotency_key=f"export:{school_id}:{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}",
        )
        await record_audit(
            db,
            action="school.data_export_queued",
            school_id=UUID(school_id),
            actor_user_id=UUID(token_data.user_id),
            actor_role=token_data.role,
            entity_type="BackgroundJob",
            entity_id=job_id,
            summary="Tenant data export queued",
            ip_address=request.client.host if request.client else None,
        )
        await db.commit()
        return JSONResponse(
            status_code=202,
            content={"success": True, "data": {"job_id": str(job_id)}, "message": "Export queued"},
        )
    data = await assemble_tenant_export(db, school_id)
    sid = UUID(school_id)
    await record_audit(
        db,
        action="school.data_exported",
        school_id=sid,
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="School",
        entity_id=sid,
        summary=(
            "Tenant data export: "
            + ", ".join(f"{k}={len(v) if isinstance(v, list) else 1}" for k, v in data.items())
        ),
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return APIResponse(success=True, data=data)


@router.get("/lookup/{subdomain}")
async def lookup_school(
    subdomain: str,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    """
    Public: resolve a tenant by its subdomain.

    Used by the login page to confirm a school exists before rendering its
    portal (and to show the school's name/logo). Returns 404 for unknown or
    deleted subdomains. No authentication — only non-sensitive public fields
    are returned.
    """
    school = await preauth.school_public(db, subdomain.strip().lower())
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    return APIResponse(
        success=True,
        data={
            "id": str(school["id"]),
            "name": school["name"],
            "logo_url": school["logo_url"],
            "subdomain": school["subdomain"],
            "status": school["status"],
            # Board (CBSE/ICSE/State) — public, non-sensitive; shown on the login page
            # so a school's portal identifies the institution, not just the domain.
            "board_affiliation": school["board_affiliation"],
        },
    )
