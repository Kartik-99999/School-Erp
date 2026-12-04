import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.core.limiter import limiter
from app.core.security import aget_password_hash, validate_password_policy
from app.crud.crud_audit import record_audit
from app.db import preauth
from app.models.fees import FeeReceipt, FeeSchedule
from app.models.school import School
from app.models.setup import AcademicYear
from app.models.staff import Staff
from app.models.students import Parent, Student, StudentMedical
from app.models.users import Role, User
from app.schemas.base import APIResponse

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
        validate_password_policy(payload.admin_password)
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


def _export_row(obj: Any, fields: list) -> dict:
    """Serialize an ORM row through an explicit allowlist (never __dict__ —
    allowlists are what keep password hashes, TOTP secrets, and integration
    secrets out of the export even as models gain columns)."""
    out = {}
    for f in fields:
        v = getattr(obj, f, None)
        if isinstance(v, uuid.UUID):
            v = str(v)
        elif isinstance(v, (datetime, date)):
            v = v.isoformat()
        elif isinstance(v, Decimal):
            v = str(v)
        out[f] = v
    return out


@router.get(
    "/export",
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
@limiter.limit("10/hour")
async def export_tenant_data(
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Tenant data export (data portability / account closure): the school's
    own core records as JSON. Secrets are NEVER included (password hashes,
    TOTP/recovery secrets, refresh/reset tokens, Razorpay key/webhook
    secrets); encrypted PII (Aadhaar/APAAR/PEN) IS included decrypted, since
    that is the tenant's own data being ported. Every export is audited
    (counts only, no PII in the trail)."""
    sid = UUID(school_id)

    async def _all(model, order_col=None):
        q = select(model).filter(model.school_id == sid)
        if order_col is not None:
            q = q.order_by(order_col)
        return (await db.execute(q)).scalars().all()

    school = (await db.execute(select(School).filter(School.id == sid))).scalars().first()
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    data = {
        "school": _export_row(
            school,
            [
                "id",
                "name",
                "subdomain",
                "logo_url",
                "address",
                "contact_email",
                "contact_phone",
                "board_affiliation",
                "grading_system",
                "status",
                "razorpay_key_id",
                "razorpay_enabled",
                "whatsapp_enabled",
                "bank_name",
                "bank_account_number",
                "bank_ifsc",
                "bank_branch",
                "bank_account_holder",
                "bank_upi_id",
                "created_at",
            ],
        ),
        "roles": [_export_row(r, ["id", "name"]) for r in await _all(Role, Role.name)],
        "users": [
            _export_row(
                u,
                [
                    "id",
                    "email",
                    "role_id",
                    "is_active",
                    "is_deleted",
                    "last_login",
                    "active_academic_year_id",
                    "created_at",
                ],
            )
            for u in await _all(User, User.email)
        ],
        "parents": [
            _export_row(
                p,
                [
                    "id",
                    "user_id",
                    "father_name",
                    "father_phone",
                    "father_email",
                    "father_occupation",
                    "mother_name",
                    "mother_phone",
                    "mother_email",
                    "mother_occupation",
                    "guardian_name",
                    "guardian_phone",
                    "guardian_email",
                    "guardian_relation",
                    "father_aadhaar",
                    "mother_aadhaar",
                    "guardian_aadhaar",
                    "primary_contact_email",
                    "address",
                    "created_at",
                ],
            )
            for p in await _all(Parent)
        ],
        "students": [
            _export_row(
                st,
                [
                    "id",
                    "user_id",
                    "parent_id",
                    "admission_number",
                    "roll_number",
                    "date_of_joining",
                    "first_name",
                    "last_name",
                    "dob",
                    "gender",
                    "blood_group",
                    "nationality",
                    "religion",
                    "category",
                    "mother_tongue",
                    "apaar_id",
                    "aadhaar_no",
                    "pen_number",
                    "photo_url",
                    "current_class_id",
                    "current_section_id",
                    "academic_year_id",
                    "status",
                    "created_at",
                ],
            )
            for st in await _all(Student)
        ],
        "student_medical": [
            _export_row(
                m,
                [
                    "id",
                    "student_id",
                    "allergies",
                    "chronic_conditions",
                    "doctor_name",
                    "doctor_phone",
                    "updated_at",
                ],
            )
            for m in await _all(StudentMedical)
        ],
        "staff": [
            _export_row(
                s,
                [
                    "id",
                    "user_id",
                    "first_name",
                    "last_name",
                    "employee_id",
                    "designation",
                    "department",
                    "dob",
                    "gender",
                    "date_of_joining",
                    "phone",
                    "address",
                    "photo_url",
                    "qualification",
                    "experience_years",
                    "created_at",
                ],
            )
            for s in await _all(Staff)
        ],
        "fee_schedules": [
            _export_row(
                fs,
                [
                    "id",
                    "student_id",
                    "fee_structure_id",
                    "academic_year_id",
                    "due_date",
                    "base_amount",
                    "concession_amount",
                    "net_due_amount",
                    "amount_paid",
                    "status",
                    "label",
                ],
            )
            for fs in await _all(FeeSchedule)
        ],
        "fee_receipts": [
            _export_row(
                fr,
                [
                    "id",
                    "student_id",
                    "receipt_number",
                    "total_amount",
                    "payment_mode",
                    "transaction_reference",
                    "payment_date",
                    "status",
                    "remarks",
                ],
            )
            for fr in await _all(FeeReceipt)
        ],
    }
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
