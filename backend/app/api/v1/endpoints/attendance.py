from datetime import date
from typing import Any, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.schemas.attendance import (
    AttendanceStudentBulkMark,
    AttendanceStudentResponse,
    AttendanceThresholdAlert,
)
from app.schemas.base import APIResponse
from app.schemas.staff import AttendanceBulkMark
from app.services import attendance as attendance_service

router = APIRouter()


@router.post(
    "/students/bulk",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def mark_student_attendance(
    *,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    req: AttendanceStudentBulkMark,
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    count = await attendance_service.mark_student_bulk(db, school_id, req, token_data)
    return APIResponse(
        success=True,
        message=f"Attendance marked successfully for {count} students.",
    )


@router.get(
    "/students/daily",
    response_model=APIResponse[List[AttendanceStudentResponse]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def get_daily_student_attendance(
    class_id: UUID,
    section_id: UUID,
    target_date: date,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    records = await attendance_service.daily_student_attendance(
        db, school_id, class_id, section_id, target_date
    )
    return APIResponse(success=True, data=records)


@router.get(
    "/students/threshold",
    response_model=APIResponse[List[AttendanceThresholdAlert]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def get_attendance_threshold(
    class_id: Optional[UUID] = None,
    threshold: float = 75.0,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    """
    Returns students whose attendance percentage is below the given threshold.
    """
    alerts = await attendance_service.threshold_alerts(db, school_id, class_id, threshold)
    return APIResponse(success=True, data=alerts)


@router.get(
    "/students/register/pdf",
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def generate_monthly_register(
    class_id: UUID,
    section_id: UUID,
    month: int,
    year: int,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    pdf_bytes, filename = await attendance_service.build_monthly_register(
        db, school_id, class_id, section_id, month, year
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# --- STAFF ATTENDANCE EXTENSIONS ---
# (Note: basic bulk mark is currently in staff.py, moving complex logic here for unification)


@router.post(
    "/staff/bulk",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def mark_staff_attendance(
    *,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    req: AttendanceBulkMark,
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    count = await attendance_service.mark_staff_bulk(db, school_id, req, token_data)
    return APIResponse(
        success=True,
        message=f"Staff attendance marked successfully for {count} members.",
    )
