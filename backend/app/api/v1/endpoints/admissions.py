from typing import Any, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.core.limiter import limiter
from app.models.users import User
from app.schemas.admissions import (
    EnquiryPublicCreate,
    EnquiryResponse,
)
from app.schemas.base import APIResponse
from app.services import admissions as admissions_service

router = APIRouter()


@router.post("/enquiry/public/{school_slug}", response_model=APIResponse[EnquiryResponse])
@limiter.limit("10/hour")
async def create_public_enquiry(
    request: Request,
    school_slug: str,
    enquiry_in: EnquiryPublicCreate,
    db: AsyncSession = Depends(deps.get_db),
) -> Any:
    enquiry = await admissions_service.submit_public_enquiry(db, school_slug, enquiry_in)
    return APIResponse(success=True, data=enquiry, message="Enquiry submitted successfully")


@router.get(
    "/enquiries",
    response_model=APIResponse[List[EnquiryResponse]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def read_enquiries(
    db: AsyncSession = Depends(deps.set_tenant_context),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
    stage: Optional[str] = None,
    current_user: User = Depends(deps.get_current_active_user),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    enquiries = await admissions_service.list_enquiries(db, school_id, stage, skip, limit)
    return APIResponse(success=True, data=enquiries)


@router.post(
    "/enquiries",
    response_model=APIResponse[EnquiryResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_internal_enquiry(
    enquiry_in: EnquiryPublicCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    current_user: User = Depends(deps.get_current_active_user),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    enquiry = await admissions_service.create_enquiry(db, school_id, enquiry_in)
    return APIResponse(success=True, data=enquiry, message="Enquiry created successfully")


@router.put(
    "/enquiries/{id}/stage",
    response_model=APIResponse[EnquiryResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def update_enquiry_stage(
    id: UUID,
    stage: str = Form(...),
    db: AsyncSession = Depends(deps.set_tenant_context),
    current_user: User = Depends(deps.get_current_active_user),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    enquiry = await admissions_service.update_enquiry_stage(db, school_id, id, stage)
    return APIResponse(success=True, data=enquiry, message="Stage updated")


@router.post(
    "/enquiries/{id}/convert",
    response_model=APIResponse[dict],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def convert_enquiry_to_student(
    id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    current_user: User = Depends(deps.get_current_active_user),
    school_id: str = Depends(deps.get_user_school_id),
) -> Any:
    data = await admissions_service.convert_enquiry_to_student(db, school_id, id, current_user)
    return APIResponse(
        success=True,
        data=data,
        message=f"Admitted as {data['admission_number']}. Complete DOB/section in the Students module.",
    )
