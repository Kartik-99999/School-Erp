from typing import Any, List
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.schemas.base import APIResponse
from app.schemas.setup import AcademicYearCreate, AcademicYearResponse
from app.services import academic_years as academic_years_service

router = APIRouter()


@router.get("/", response_model=APIResponse[List[AcademicYearResponse]])
async def read_academic_years(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
) -> Any:
    years = await academic_years_service.list_years(db, school_id, skip, limit)
    return APIResponse(success=True, data=years)


@router.post(
    "/",
    response_model=APIResponse[AcademicYearResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_academic_year(
    *,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    year_in: AcademicYearCreate,
) -> Any:
    year = await academic_years_service.create_year(db, school_id, year_in)
    return APIResponse(success=True, data=year, message="Academic Year created successfully")


class ActiveYearUpdate(BaseModel):
    academic_year_id: UUID


@router.get("/active", response_model=APIResponse)
async def get_active_academic_year(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """The user's selected active academic year (per-user setting), or null."""
    active = await academic_years_service.get_active_year_id(db, token_data)
    return APIResponse(success=True, data={"active_academic_year_id": active})


@router.put("/active", response_model=APIResponse)
async def set_active_academic_year(
    body: ActiveYearUpdate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Persist the user's active academic year. The year must belong to the caller's
    school (tenant-checked). Year-scoped reads can honor users.active_academic_year_id
    (or a ?academic_year_id= param)."""
    active = await academic_years_service.set_active_year_id(
        db, school_id, token_data, body.academic_year_id
    )
    return APIResponse(
        success=True,
        data={"active_academic_year_id": active},
        message="Active academic year updated.",
    )
