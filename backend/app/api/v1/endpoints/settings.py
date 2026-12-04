from typing import Annotated, Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, BeforeValidator, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.core.limiter import limiter
from app.crud.crud_audit import record_audit
from app.models.school import School
from app.schemas.base import APIResponse
from app.schemas.super_admin import SchoolResponse, SchoolSettingsUpdate
from app.utils.cloudinary import (
    ALLOWED_IMAGE_EXTENSIONS,
    MAX_IMAGE_BYTES,
    destroy_public_asset,
    read_bounded_upload,
    upload_file,
    validate_upload,
)
from app.utils.validators import clean_bank_account, clean_external_url, clean_ifsc

router = APIRouter()


@router.get("/me", response_model=APIResponse[SchoolResponse])
async def get_my_school_settings(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    """Get the current school's settings"""
    school = await db.execute(select(School).filter(School.id == UUID(school_id)))
    school = school.scalars().first()
    if not school:
        raise HTTPException(status_code=404, detail="School not found")

    return APIResponse(success=True, data=school)


@router.put(
    "/me",
    response_model=APIResponse[SchoolResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def update_my_school_settings(
    school_in: SchoolSettingsUpdate,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Update the current school's editable settings."""
    school_res = await db.execute(select(School).filter(School.id == UUID(school_id)))
    school = school_res.scalars().first()
    if not school:
        raise HTTPException(status_code=404, detail="School not found")

    # Apply every field the client actually sent.
    update_data = school_in.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(school, field, value)

    db.add(school)
    await record_audit(
        db,
        action="school.settings_updated",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="School",
        entity_id=school.id,
        summary=f"School settings updated ({', '.join(sorted(update_data)) or 'no fields'})",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    await db.refresh(school)

    return APIResponse(success=True, data=school, message="Settings updated successfully")


# Raster only: SVG is XML and can carry scripts — the login page renders the
# logo in <img> (no execution), but a directly-opened SVG URL would run them
# in a trusted origin (S01-M7).
LOGO_EXTS = ALLOWED_IMAGE_EXTENSIONS - {".svg"}
LOGO_MAX_BYTES = MAX_IMAGE_BYTES


@router.post(
    "/logo",
    response_model=APIResponse[SchoolResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
@limiter.limit("20/minute")
async def upload_school_logo(
    request: Request,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Upload/replace the school's logo. Stored on Cloudinary; the secure URL is saved to
    ``logo_url`` and shown on the school's login screen and portal. Logos stay
    PUBLIC (the login page shows them unauthenticated) and render in ``<img>``
    tags, where SVG cannot execute scripts."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided.")
    content = await read_bounded_upload(file, LOGO_MAX_BYTES)
    _, _, content = validate_upload(
        file.filename, content, allowed_exts=LOGO_EXTS, max_bytes=LOGO_MAX_BYTES
    )

    school = (
        (await db.execute(select(School).filter(School.id == UUID(school_id)))).scalars().first()
    )
    if not school:
        raise HTTPException(status_code=404, detail="School not found")

    old_logo_url = school.logo_url
    school.logo_url = upload_file(content, folder=f"school_erp/{school_id}/branding")
    db.add(school)
    await record_audit(
        db,
        action="school.logo_updated",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="School",
        entity_id=school.id,
        summary="School logo updated",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    await db.refresh(school)
    if old_logo_url and old_logo_url != school.logo_url:
        destroy_public_asset(old_logo_url)  # best-effort; replaced either way
    return APIResponse(success=True, data=school, message="Logo updated.")


class PaymentGatewayStatus(BaseModel):
    enabled: bool
    key_id: Optional[str] = None
    has_key_secret: bool
    has_webhook_secret: bool
    configured: bool


class PaymentGatewayUpdate(BaseModel):
    key_id: Optional[str] = None
    key_secret: Optional[str] = None  # write-only — omit/blank to keep the stored value
    webhook_secret: Optional[str] = None  # write-only
    enabled: Optional[bool] = None


def _gateway_status(school: School) -> PaymentGatewayStatus:
    has_key = bool(school.razorpay_key_secret)
    has_wh = bool(school.razorpay_webhook_secret)
    return PaymentGatewayStatus(
        enabled=bool(school.razorpay_enabled),
        key_id=school.razorpay_key_id,
        has_key_secret=has_key,
        has_webhook_secret=has_wh,
        configured=bool(school.razorpay_enabled and school.razorpay_key_id and has_key and has_wh),
    )


@router.get(
    "/payment-gateway",
    response_model=APIResponse[PaymentGatewayStatus],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def get_payment_gateway(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    """Per-school Razorpay status. Secrets are NEVER returned — only whether they are set."""
    school = (
        (await db.execute(select(School).filter(School.id == UUID(school_id)))).scalars().first()
    )
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    return APIResponse(success=True, data=_gateway_status(school))


@router.put(
    "/payment-gateway",
    response_model=APIResponse[PaymentGatewayStatus],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def update_payment_gateway(
    payload: PaymentGatewayUpdate,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Set the school's own Razorpay credentials. ``key_secret`` / ``webhook_secret`` are
    write-only (only overwritten when a non-empty value is sent) and stored encrypted at rest."""
    school = (
        (await db.execute(select(School).filter(School.id == UUID(school_id)))).scalars().first()
    )
    if not school:
        raise HTTPException(status_code=404, detail="School not found")

    if payload.key_id is not None:
        school.razorpay_key_id = payload.key_id.strip() or None
    if payload.key_secret:
        school.razorpay_key_secret = payload.key_secret.strip()
    if payload.webhook_secret:
        school.razorpay_webhook_secret = payload.webhook_secret.strip()
    if payload.enabled is not None:
        school.razorpay_enabled = payload.enabled

    db.add(school)
    # Never log secret VALUES — only which credentials changed.
    changed = [
        n
        for n, v in (
            ("key_id", payload.key_id),
            ("key_secret", payload.key_secret),
            ("webhook_secret", payload.webhook_secret),
        )
        if v
    ]
    await record_audit(
        db,
        action="school.gateway_updated",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="School",
        entity_id=school.id,
        summary=f"Razorpay gateway updated ({', '.join(changed) or 'flags only'}; "
        f"enabled={bool(payload.enabled)})",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    await db.refresh(school)
    return APIResponse(
        success=True, data=_gateway_status(school), message="Payment gateway updated."
    )


# Validated, normalizing fee-option field types (raise ValueError -> HTTP 422 on bad input).
ExternalUrl = Annotated[
    Optional[str],
    BeforeValidator(lambda v: clean_external_url(v, what="payment URL")),
]
BankAccount = Annotated[Optional[str], BeforeValidator(clean_bank_account)]
IfscCode = Annotated[Optional[str], BeforeValidator(clean_ifsc)]


class FeeOptionsUpdate(BaseModel):
    external_payment_enabled: Optional[bool] = None
    external_payment_url: ExternalUrl = None
    bank_transfer_enabled: Optional[bool] = None
    bank_name: Optional[str] = None
    bank_account_number: BankAccount = None
    bank_ifsc: IfscCode = None
    bank_branch: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_upi_id: Optional[str] = None


class FeeOptionsResponse(BaseModel):
    external_payment_enabled: bool
    external_payment_url: Optional[str] = None
    bank_transfer_enabled: bool
    bank_name: Optional[str] = None
    bank_account_number: Optional[str] = None
    bank_ifsc: Optional[str] = None
    bank_branch: Optional[str] = None
    bank_account_holder: Optional[str] = None
    bank_upi_id: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)


@router.get(
    "/fee-options",
    response_model=APIResponse[FeeOptionsResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def get_fee_options(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    """The school's display/redirect fee options (external URL + bank transfer). Unlike the
    Razorpay payment-gateway endpoint, these are NON-secret and returned as-is."""
    school = (
        (await db.execute(select(School).filter(School.id == UUID(school_id)))).scalars().first()
    )
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    return APIResponse(success=True, data=FeeOptionsResponse.model_validate(school))


@router.put(
    "/fee-options",
    response_model=APIResponse[FeeOptionsResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def update_fee_options(
    payload: FeeOptionsUpdate,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Configure the external payment URL + bank-transfer details and their enable flags.
    A bad IFSC / account number / URL is rejected with 422 (see app/utils/validators.py)."""
    school = (
        (await db.execute(select(School).filter(School.id == UUID(school_id)))).scalars().first()
    )
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    sent = payload.model_dump(exclude_unset=True)
    for field, value in sent.items():
        setattr(school, field, value)
    db.add(school)
    # Log field NAMES only — never bank account numbers / URLs.
    await record_audit(
        db,
        action="school.fee_options_updated",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="School",
        entity_id=school.id,
        summary=f"Fee collection options updated ({', '.join(sorted(sent)) or 'no fields'})",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    await db.refresh(school)
    return APIResponse(
        success=True,
        data=FeeOptionsResponse.model_validate(school),
        message="Fee options updated.",
    )
