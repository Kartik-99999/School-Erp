import hashlib
import json
import logging
from datetime import date
from typing import Any, List, Optional
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.core.limiter import limiter
from app.crud.crud_audit import record_audit
from app.crud.crud_staff import crud_attendance_staff, crud_staff, crud_staff_document
from app.models.staff import Staff
from app.schemas.base import APIResponse
from app.schemas.staff import (
    AttendanceBulkMark,
    AttendanceStaffCreate,
    AttendanceStaffResponse,
    StaffCreate,
    StaffDocumentCreate,
    StaffDocumentResponse,
    StaffResponse,
)
from app.utils.cloudinary import (
    MAX_CSV_BYTES,
    MAX_DOC_BYTES,
    destroy_asset,
    read_bounded_upload,
    require_moderation_clear,
    signed_download_url,
    upload_private,
    validate_upload,
)

router = APIRouter()

logger = logging.getLogger(__name__)

# Staff directory reads are staff-only (bank/phone/address/DOB must never reach
# student/parent portals). Teachers get a trimmed directory (names + role info);
# admins/accountants (payroll) see full records.
STAFF_READ_ROLES = ["School Admin", "Super Admin", "Teacher", "Accountant"]
_TEACHER_HIDDEN = (
    "dob",
    "phone",
    "address",
    "bank_account_no",
    "bank_ifsc",
    "bank_name",
)


def _directory_view(staff, role: str):
    if role != "Teacher":
        return staff
    trimmed = []
    for s in staff if isinstance(staff, list) else [staff]:
        resp = StaffResponse.model_validate(s)
        trimmed.append(resp.model_copy(update={f: None for f in _TEACHER_HIDDEN}))
    return trimmed if isinstance(staff, list) else trimmed[0]


import io

import pandas as pd

from app.schemas.students import BulkImportResult


@router.post(
    "/bulk-import",
    response_model=APIResponse[BulkImportResult],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def bulk_import_staff(
    request: Request,
    file: UploadFile = File(...),
    background: bool = False,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    content = await read_bounded_upload(file, MAX_CSV_BYTES)
    try:
        df = pd.read_csv(io.BytesIO(content))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid CSV format")

    if background:
        from app.worker.jobs import CSV_ASYNC_PAYLOAD_MAX_BYTES, MAX_CSV_ASYNC_ROWS
        from app.worker.queue import enqueue

        if len(df) > MAX_CSV_ASYNC_ROWS:
            raise HTTPException(
                status_code=400,
                detail=f"CSV exceeds {MAX_CSV_ASYNC_ROWS} rows; split the file.",
            )
        records = json.loads(df.to_json(orient="records", date_format="iso"))
        job_id, _ = await enqueue(
            db,
            school_id=UUID(school_id),
            kind="csv_import",
            payload={"target": "staff", "rows": records, "filename": file.filename},
            idempotency_key=f"csv:{school_id}:{file.filename}:{len(df)}:{hashlib.sha256(content).hexdigest()[:16]}",
            payload_max_bytes=CSV_ASYNC_PAYLOAD_MAX_BYTES,
        )
        await record_audit(
            db,
            action="staff.import_queued",
            school_id=UUID(school_id),
            actor_user_id=UUID(token_data.user_id),
            actor_role=token_data.role,
            entity_type="BackgroundJob",
            entity_id=job_id,
            summary=f"Async staff CSV import queued ({len(df)} rows)",
            ip_address=request.client.host if request.client else None,
        )
        await db.commit()
        return JSONResponse(
            status_code=202,
            content={"success": True, "data": {"job_id": str(job_id)}, "message": "Import queued"},
        )

    from app.services.staff import import_staff_rows

    success_count, errors = await import_staff_rows(db, school_id, df)

    return APIResponse(
        success=True,
        data=BulkImportResult(success_count=success_count, failed_count=len(errors), errors=errors),
        message="Bulk import processed",
    )


@router.get("/me", response_model=APIResponse[StaffResponse])
async def get_my_staff_profile(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """The caller's own staff record (for teacher self-service pages).
    Defined before /{id} so 'me' is never captured as an id."""
    staff_res = await db.execute(
        select(Staff).filter(
            Staff.school_id == UUID(school_id),
            Staff.user_id == UUID(token_data.user_id),
        )
    )
    staff = staff_res.scalars().first()
    if not staff:
        raise HTTPException(status_code=404, detail="Staff profile not found for this user")
    return APIResponse(success=True, data=staff)


@router.get(
    "/",
    response_model=APIResponse[List[StaffResponse]],
    dependencies=[Depends(deps.require_roles(STAFF_READ_ROLES))],
)
async def read_staff(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
    department: Optional[str] = None,
    role: Optional[str] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
) -> Any:
    query = select(crud_staff.model).filter(crud_staff.model.school_id == UUID(school_id))
    if department:
        query = query.filter(crud_staff.model.department == department)
    # Filter by user role if role param is provided
    if role:
        from app.models.users import Role, User

        query = (
            query.join(User, crud_staff.model.user_id == User.id)
            .join(Role, User.role_id == Role.id)
            .filter(Role.name == role)
        )

    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    staff = result.scalars().all()
    return APIResponse(success=True, data=_directory_view(staff, token_data.role))


@router.post(
    "/",
    response_model=APIResponse[StaffResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_staff(
    *,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    staff_in: StaffCreate,
) -> Any:
    try:
        staff = await crud_staff.create_with_user(db=db, obj_in=staff_in, school_id=school_id)
        raw_password = getattr(staff, "generated_password", None)

        return APIResponse(
            success=True,
            data=staff,
            message=f"Staff created successfully. Temp Password: {raw_password}",
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Creating staff member failed")
        raise HTTPException(status_code=400, detail="Could not create the staff member.")


@router.get(
    "/{id}",
    response_model=APIResponse[StaffResponse],
    dependencies=[Depends(deps.require_roles(STAFF_READ_ROLES))],
)
async def get_staff_profile(
    id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    staff = await crud_staff.get(db, id=id, school_id=school_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")
    return APIResponse(success=True, data=_directory_view(staff, token_data.role))


@router.post(
    "/{id}/documents",
    response_model=APIResponse[StaffDocumentResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
@limiter.limit("20/minute")
async def upload_staff_document(
    id: UUID,
    request: Request,
    document_type: str = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    staff = await crud_staff.get(db, id=id, school_id=school_id)
    if not staff:
        raise HTTPException(status_code=404, detail="Staff not found")

    content = await read_bounded_upload(file, MAX_DOC_BYTES)
    _, _, content = validate_upload(file.filename, content)
    storage_key, url = upload_private(content, folder=f"school_{school_id}/staff")

    doc_in = StaffDocumentCreate(
        staff_id=id, document_type=document_type, document_url=url, storage_key=storage_key
    )
    doc = await crud_staff_document.create(db, obj_in=doc_in, school_id=school_id)
    return APIResponse(success=True, data=doc, message="Document uploaded successfully")


@router.get(
    "/{id}/documents/{doc_id}/download",
    response_model=APIResponse[dict],
    dependencies=[Depends(deps.require_roles(STAFF_READ_ROLES))],
)
@limiter.limit("60/minute")
async def download_staff_document(
    id: UUID,
    doc_id: UUID,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Mint a short-lived signed download URL for a private staff document
    (staff-only). Legacy public-URL rows return their stored URL."""
    from app.models.staff import StaffDocument

    doc = (
        (
            await db.execute(
                select(StaffDocument).filter(
                    StaffDocument.id == doc_id,
                    StaffDocument.staff_id == id,
                    StaffDocument.school_id == UUID(school_id),
                )
            )
        )
        .scalars()
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    await record_audit(
        db,
        action="staff.document_downloaded",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="StaffDocument",
        entity_id=doc.id,
        summary=f"Staff document {doc.document_type} downloaded",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    if doc.storage_key:
        await require_moderation_clear(doc.storage_key)
        return APIResponse(
            success=True,
            data={"download_url": signed_download_url(doc.storage_key), "expires_in": 300},
        )
    return APIResponse(success=True, data={"download_url": doc.document_url, "expires_in": None})


@router.delete(
    "/{id}/documents/{doc_id}",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def delete_staff_document(
    id: UUID,
    doc_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    """Delete a staff document row and its private asset (S09 retention:
    staff files were previously unremovable)."""
    from app.models.staff import StaffDocument

    doc = (
        (
            await db.execute(
                select(StaffDocument).filter(
                    StaffDocument.id == doc_id,
                    StaffDocument.staff_id == id,
                    StaffDocument.school_id == UUID(school_id),
                )
            )
        )
        .scalars()
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    storage_key = doc.storage_key
    await db.delete(doc)
    await db.commit()
    if storage_key:
        destroy_asset(storage_key)  # best-effort; row is gone either way
    return APIResponse(success=True, message="Document deleted")


@router.post(
    "/attendance/bulk-mark",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin", "Teacher"]))],
)
async def mark_bulk_attendance(
    *,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    req: AttendanceBulkMark,
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    for rec in req.attendance_records:
        rec_in = AttendanceStaffCreate(
            staff_id=rec.staff_id,
            date=req.date,
            status=rec.status,
            remarks=rec.remarks,
            marked_by=UUID(token_data.user_id),
        )
        await crud_attendance_staff.create(db, obj_in=rec_in, school_id=school_id)
    return APIResponse(
        success=True, message=f"Attendance marked for {len(req.attendance_records)} staff members"
    )


@router.get(
    "/attendance/daily",
    response_model=APIResponse[List[AttendanceStaffResponse]],
    dependencies=[Depends(deps.require_roles(STAFF_READ_ROLES))],
)
async def get_daily_attendance(
    date: date,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    query = select(crud_attendance_staff.model).filter(
        crud_attendance_staff.model.school_id == UUID(school_id),
        crud_attendance_staff.model.date == date,
    )
    result = await db.execute(query)
    records = result.scalars().all()
    return APIResponse(success=True, data=records)
