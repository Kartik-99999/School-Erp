from typing import Any, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.schemas.base import APIResponse
from app.schemas.exams import (
    ExamCreate,
    ExamResponse,
    ExamScheduleCreate,
    ExamScheduleResponse,
    ExamTypeCreate,
    ExamTypeResponse,
    GradeScaleCreate,
    GradeScaleResponse,
    ResultResponse,
    StudentMarkBulkCreate,
    StudentMarkResponse,
)
from app.services import exams as exams_service
from app.utils.cloudinary import MAX_CSV_BYTES, read_bounded_upload

router = APIRouter()


# --- SETUP (Grade Scales & Types) ---
@router.post(
    "/grades",
    response_model=APIResponse[GradeScaleResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_grade_scale(
    scale_in: GradeScaleCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    scale = await exams_service.create_grade_scale(db, school_id, scale_in)
    return APIResponse(success=True, data=scale)


@router.get("/grades", response_model=APIResponse[List[GradeScaleResponse]])
async def get_grade_scales(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    scales = await exams_service.list_grade_scales(db, school_id)
    return APIResponse(success=True, data=scales)


@router.post(
    "/types",
    response_model=APIResponse[ExamTypeResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_exam_type(
    type_in: ExamTypeCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    ex_type = await exams_service.create_exam_type(db, school_id, type_in)
    return APIResponse(success=True, data=ex_type)


@router.get("/types", response_model=APIResponse[List[ExamTypeResponse]])
async def get_exam_types(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    types = await exams_service.list_exam_types(db, school_id)
    return APIResponse(success=True, data=types)


# --- EXAMS & SCHEDULES ---
@router.post(
    "/",
    response_model=APIResponse[ExamResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_exam(
    exam_in: ExamCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    exam = await exams_service.create_exam(db, school_id, exam_in)
    return APIResponse(success=True, data=exam)


@router.get("/", response_model=APIResponse[List[ExamResponse]])
async def get_exams(
    class_id: Optional[UUID] = None,
    academic_year_id: Optional[UUID] = None,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    exams = await exams_service.list_exams(db, school_id, class_id, academic_year_id)
    return APIResponse(success=True, data=exams)


@router.post(
    "/schedules",
    response_model=APIResponse[ExamScheduleResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def create_exam_schedule(
    schedule_in: ExamScheduleCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    schedule = await exams_service.create_exam_schedule(db, school_id, schedule_in)
    return APIResponse(success=True, data=schedule)


@router.get("/{exam_id}/schedules", response_model=APIResponse[List[ExamScheduleResponse]])
async def get_exam_schedules(
    exam_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    schedules = await exams_service.list_exam_schedules(db, exam_id)
    return APIResponse(success=True, data=schedules)


# --- MARKS ENTRY ---
@router.get(
    "/schedules/{schedule_id}/marks",
    response_model=APIResponse[List[StudentMarkResponse]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def get_student_marks(
    schedule_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    marks = await exams_service.list_student_marks(db, schedule_id)
    return APIResponse(success=True, data=marks)


@router.post(
    "/marks/bulk",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def bulk_enter_marks(
    marks_in: StudentMarkBulkCreate,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    await exams_service.save_marks_bulk(db, school_id, marks_in)
    return APIResponse(success=True, message="Marks successfully saved.")


@router.post(
    "/schedules/{schedule_id}/marks/import",
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def import_marks_csv(
    schedule_id: UUID,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    content = await read_bounded_upload(file, MAX_CSV_BYTES)
    await exams_service.import_marks_csv(db, school_id, schedule_id, content)
    return APIResponse(success=True, message="Marks imported successfully")


# --- RESULTS PROCESSING ---
@router.post(
    "/{exam_id}/process",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def process_exam_results(
    exam_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    await exams_service.process_exam_results(db, school_id, exam_id)
    return APIResponse(success=True, message="Results processed and published successfully.")


@router.get(
    "/{exam_id}/results",
    response_model=APIResponse[List[ResultResponse]],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def get_results(
    exam_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    results = await exams_service.list_results(db, exam_id)
    return APIResponse(success=True, data=results)


@router.get(
    "/{exam_id}/report-card/{student_id}",
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def generate_report_card(
    exam_id: UUID,
    student_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    pdf_bytes, filename = await exams_service.build_report_card(db, exam_id, student_id)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/student/me/results", response_model=APIResponse[List[ResultResponse]])
async def get_my_results(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    results = await exams_service.get_my_results(db, token_data)
    return APIResponse(success=True, data=results)
