from typing import Any, List
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.schemas.base import APIResponse
from app.schemas.staff import (
    PayrollEmployeeResponse,
    StaffSalaryStructureCreate,
    StaffSalaryStructureResponse,
)
from app.services import payroll as payroll_service

router = APIRouter()


@router.get(
    "/employees",
    response_model=APIResponse[List[PayrollEmployeeResponse]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Accountant"]))],
)
async def get_payroll_employees(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    result = await payroll_service.list_payroll_employees(db, school_id)
    return APIResponse(success=True, data=result)


@router.get(
    "/structure/{staff_id}",
    response_model=APIResponse[StaffSalaryStructureResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Accountant"]))],
)
async def get_salary_structure(
    staff_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    structure = await payroll_service.get_salary_structure(db, school_id, staff_id)
    return APIResponse(success=True, data=structure)


@router.post(
    "/structure",
    response_model=APIResponse[StaffSalaryStructureResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Accountant"]))],
)
async def create_salary_structure(
    structure_in: StaffSalaryStructureCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    structure = await payroll_service.create_salary_structure(db, school_id, structure_in)
    return APIResponse(success=True, data=structure)


@router.get(
    "/payslip/{staff_id}",
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Accountant"]))],
)
async def generate_payslip(
    staff_id: UUID,
    month: str,
    year: str,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    pdf_bytes, filename = await payroll_service.build_payslip(db, school_id, staff_id, month, year)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


class PayrollProcessRequest(BaseModel):
    month: str
    year: str


@router.post(
    "/process",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Accountant"]))],
)
async def process_payroll(
    req: PayrollProcessRequest,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    return APIResponse(
        success=True, message=payroll_service.process_payroll_message(req.month, req.year)
    )


@router.get(
    "/payslip/batch/download",
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Accountant"]))],
)
async def batch_generate_payslips(
    month: str,
    year: str,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    zip_bytes, filename = await payroll_service.build_payslip_batch(db, school_id, month, year)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
