import hashlib
import io
import json
import logging
from datetime import datetime
from typing import Any, List, Optional
from uuid import UUID

import pandas as pd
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
from fastapi.responses import JSONResponse, Response
from sqlalchemy import asc, desc, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.core.limiter import limiter
from app.crud.crud_audit import record_audit
from app.crud.crud_student import crud_student
from app.models.school import School
from app.models.setup import AcademicYear, ClassModel
from app.models.students import Parent, Student, StudentDocument, StudentMedical
from app.schemas.base import APIResponse
from app.schemas.students import (
    BulkImportResult,
    BulkPromoteRequest,
    StudentCreate,
    StudentPage,
    StudentProfileResponse,
    StudentResponse,
    StudentUpdate,
)
from app.services.students import (
    authorize_student_access,
    build_full_profile,
    import_csv_rows,
    promote_many,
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
from app.utils.masking import drop_masked_pii
from app.utils.pdf import generate_pdf
from app.utils.validators import clean_external_url

router = APIRouter()

logger = logging.getLogger(__name__)


@router.get("/", response_model=APIResponse[List[StudentResponse]])
async def read_students(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
    class_id: Optional[UUID] = None,
    section_id: Optional[UUID] = None,
    academic_year_id: Optional[UUID] = None,
    status: Optional[str] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
) -> Any:
    query = select(Student).filter(Student.school_id == UUID(school_id))

    if token_data.role == "Parent":
        parent_res = await db.execute(
            select(Parent).filter(Parent.user_id == UUID(token_data.user_id))
        )
        parent = parent_res.scalars().first()
        if not parent:
            return APIResponse(success=True, data=[])  # No children linked
        query = query.filter(Student.parent_id == parent.id)
    elif token_data.role == "Student":
        # A student may only list themselves — never enumerate peers.
        query = query.filter(Student.user_id == UUID(token_data.user_id))

    if class_id:
        query = query.filter(Student.current_class_id == class_id)
    if section_id:
        query = query.filter(Student.current_section_id == section_id)
    if academic_year_id:
        query = query.filter(Student.academic_year_id == academic_year_id)
    if status:
        query = query.filter(Student.status == status)

    query = query.offset(skip).limit(limit)
    result = await db.execute(query)
    students = result.scalars().all()

    return APIResponse(success=True, data=students)


@router.get("/paged", response_model=APIResponse[StudentPage])
async def read_students_paged(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
    search: Optional[str] = None,
    class_id: Optional[UUID] = None,
    section_id: Optional[UUID] = None,
    academic_year_id: Optional[UUID] = None,
    status: Optional[str] = None,
    sort_by: str = "name",
    sort_dir: str = "asc",
    skip: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=200),
) -> Any:
    """Server-side paginated/searchable/sortable student list. Returns the page
    plus the total count so the client can render pagination without fetching all
    rows."""
    limit = max(1, min(limit, 100))  # clamp page size
    filters = [Student.school_id == UUID(school_id)]

    if token_data.role == "Parent":
        parent = (
            (await db.execute(select(Parent).filter(Parent.user_id == UUID(token_data.user_id))))
            .scalars()
            .first()
        )
        if not parent:
            return APIResponse(
                success=True, data=StudentPage(items=[], total=0, skip=skip, limit=limit)
            )
        filters.append(Student.parent_id == parent.id)
    elif token_data.role == "Student":
        # A student may only list themselves — never enumerate peers.
        filters.append(Student.user_id == UUID(token_data.user_id))

    if class_id:
        filters.append(Student.current_class_id == class_id)
    if section_id:
        filters.append(Student.current_section_id == section_id)
    if academic_year_id:
        filters.append(Student.academic_year_id == academic_year_id)
    if status:
        filters.append(Student.status == status)
    if search:
        term = f"%{search.strip().lower()}%"
        filters.append(
            or_(
                func.lower(Student.first_name).like(term),
                func.lower(Student.last_name).like(term),
                func.lower(Student.admission_number).like(term),
            )
        )

    total = (await db.execute(select(func.count(Student.id)).filter(*filters))).scalar_one()

    sort_cols = {
        "name": Student.first_name,
        "admission_number": Student.admission_number,
        "status": Student.status,
        "created_at": Student.created_at,
    }
    col = sort_cols.get(sort_by, Student.first_name)
    order = desc(col) if sort_dir == "desc" else asc(col)

    rows = (
        (
            await db.execute(
                select(Student).filter(*filters).order_by(order).offset(skip).limit(limit)
            )
        )
        .scalars()
        .all()
    )

    return APIResponse(
        success=True, data=StudentPage(items=rows, total=total, skip=skip, limit=limit)
    )


@router.post(
    "/",
    response_model=APIResponse[StudentResponse],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def create_student(
    *,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
    student_in: StudentCreate,
) -> Any:
    try:
        student = await crud_student.create_with_parent_and_user(
            db=db, obj_in=student_in, school_id=school_id
        )
        await record_audit(
            db,
            action="student.created",
            school_id=UUID(school_id),
            actor_user_id=UUID(token_data.user_id),
            actor_role=token_data.role,
            entity_type="Student",
            entity_id=student.id,
            summary=f"Student {student.admission_number} admitted",
            ip_address=request.client.host if request.client else None,
        )
        await db.commit()
        return APIResponse(
            success=True,
            data=student,
            message="Student created successfully and credentials sent to parent.",
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Creating student failed")
        raise HTTPException(status_code=400, detail="Could not create the student.")


@router.get("/me", response_model=APIResponse[StudentProfileResponse])
async def get_my_student_profile(
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    # Find student by user_id
    student_res = await db.execute(
        select(Student).filter(Student.user_id == UUID(token_data.user_id))
    )
    student = student_res.scalars().first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found for this user")

    return APIResponse(success=True, data=await build_full_profile(db, student))


@router.get("/{id}", response_model=APIResponse[StudentProfileResponse])
async def get_student_profile(
    id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    student = await crud_student.get(db, id=id, school_id=school_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    await authorize_student_access(db, token_data, school_id, student)

    return APIResponse(success=True, data=await build_full_profile(db, student))


@router.put(
    "/{id}",
    response_model=APIResponse[StudentResponse],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def update_student(
    id: UUID,
    student_in: StudentUpdate,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Update a student plus the linked parent/guardian and medical record. Only
    fields actually sent are changed (exclude_unset)."""
    student = await crud_student.get(db, id=id, school_id=school_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    data = drop_masked_pii(student_in.model_dump(exclude_unset=True))
    parent_data = data.pop("parent", None)
    if parent_data:
        parent_data = drop_masked_pii(parent_data)
    medical_data = data.pop("medical", None)

    for k, v in data.items():
        setattr(student, k, v)
    db.add(student)

    if parent_data:
        parent = (
            (await db.execute(select(Parent).filter(Parent.id == student.parent_id)))
            .scalars()
            .first()
        )
        if parent:
            for k, v in parent_data.items():
                setattr(parent, k, v)
            db.add(parent)

    if medical_data:
        med = (
            (
                await db.execute(
                    select(StudentMedical).filter(StudentMedical.student_id == student.id)
                )
            )
            .scalars()
            .first()
        )
        if med:
            for k, v in medical_data.items():
                setattr(med, k, v)
        else:
            med = StudentMedical(school_id=UUID(school_id), student_id=student.id, **medical_data)
        db.add(med)

    changed = sorted(data.keys())
    if parent_data:
        changed.append("parent")
    if medical_data:
        changed.append("medical")
    await record_audit(
        db,
        action="student.updated",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="Student",
        entity_id=student.id,
        summary=f"Student {student.admission_number} updated ({', '.join(changed) or 'no fields'})",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    await db.refresh(student)
    return APIResponse(success=True, data=student, message="Student updated successfully")


@router.post(
    "/promote",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def promote_students(
    *,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
    req: BulkPromoteRequest,
) -> Any:
    await promote_many(db, school_id, req)
    await record_audit(
        db,
        action="student.promoted",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="Student",
        entity_id=None,
        summary=f"Promoted {len(req.student_ids)} students to class {req.next_class_id}",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return APIResponse(
        success=True, message=f"Promoted {len(req.student_ids)} students successfully"
    )


@router.post(
    "/bulk-import",
    response_model=APIResponse[BulkImportResult],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def bulk_import_students(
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
        # Large files escape request timeouts: rows ride the durable queue
        # (NaN-safe JSON records) and the client polls GET /jobs/{id}.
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
            payload={"target": "students", "rows": records, "filename": file.filename},
            idempotency_key=f"csv:{school_id}:{file.filename}:{len(df)}:{hashlib.sha256(content).hexdigest()[:16]}",
            payload_max_bytes=CSV_ASYNC_PAYLOAD_MAX_BYTES,
        )
        await record_audit(
            db,
            action="student.import_queued",
            school_id=UUID(school_id),
            actor_user_id=UUID(token_data.user_id),
            actor_role=token_data.role,
            entity_type="BackgroundJob",
            entity_id=job_id,
            summary=f"Async CSV import queued ({len(df)} rows)",
            ip_address=request.client.host if request.client else None,
        )
        await db.commit()
        return JSONResponse(
            status_code=202,
            content={"success": True, "data": {"job_id": str(job_id)}, "message": "Import queued"},
        )

    success_count, errors = await import_csv_rows(db, school_id, df)

    await record_audit(
        db,
        action="student.imported",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="Student",
        entity_id=None,
        summary=f"Bulk CSV import: {success_count} admitted, {len(errors)} failed",
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return APIResponse(
        success=True,
        data=BulkImportResult(success_count=success_count, failed_count=len(errors), errors=errors),
        message="Bulk import processed",
    )


@router.get("/{id}/certificates/{type}")
async def generate_student_certificate(
    id: UUID,
    type: str,  # "tc", "bonafide", "character"
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    # 1. Fetch data
    student = await crud_student.get(db, id=id, school_id=school_id)
    if not student:
        raise HTTPException(status_code=404)
    await authorize_student_access(db, token_data, school_id, student)

    parent = (
        (await db.execute(select(Parent).filter(Parent.id == student.parent_id))).scalars().first()
    )
    school = (
        (await db.execute(select(School).filter(School.id == UUID(school_id)))).scalars().first()
    )
    cls = (
        (await db.execute(select(ClassModel).filter(ClassModel.id == student.current_class_id)))
        .scalars()
        .first()
    )

    ay = (
        (await db.execute(select(AcademicYear).filter(AcademicYear.id == student.academic_year_id)))
        .scalars()
        .first()
    )

    context = {
        "student": student,
        "parent": parent,
        "school": school,
        "class_name": cls.name if cls else "N/A",
        "academic_year": ay.name if ay else "N/A",
        "issue_date": datetime.now().strftime("%d %B, %Y"),
    }

    # Map the requested certificate type to its template.
    template_map = {"bonafide": "bonafide.html", "tc": "tc.html", "transfer": "tc.html"}
    template = template_map.get((type or "").lower(), "tc.html")
    pdf_bytes = generate_pdf(template, context)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename={type}_{student.admission_number}.pdf"
        },
    )


# --- Student documents (digital locker) --------------------------------------
@router.get("/{id}/documents", response_model=APIResponse[List[dict]])
async def list_student_documents(
    id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    student = await crud_student.get(db, id=id, school_id=school_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    await authorize_student_access(db, token_data, school_id, student)
    rows = (
        (
            await db.execute(
                select(StudentDocument)
                .filter(
                    StudentDocument.student_id == id,
                    StudentDocument.school_id == UUID(school_id),
                )
                .order_by(StudentDocument.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return APIResponse(
        success=True,
        data=[
            {
                "id": str(d.id),
                "document_type": d.document_type,
                "document_url": d.document_url,
                # Private assets are fetched through the signed download URL
                # (short-lived); legacy rows expose their stored URL as-is.
                "download_url": (
                    signed_download_url(d.storage_key) if d.storage_key else d.document_url
                ),
                "created_at": str(d.created_at),
            }
            for d in rows
        ],
    )


@router.post(
    "/{id}/documents",
    response_model=APIResponse[dict],
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
@limiter.limit("20/minute")
async def add_student_document(
    id: UUID,
    request: Request,
    document_type: str = Form(...),
    file: Optional[UploadFile] = File(None),
    document_url: Optional[str] = Form(None),
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    """Attach a document to a student — either by uploading a file (validated,
    stored as a PRIVATE Cloudinary asset) or by referencing an already-hosted
    URL."""
    student = await crud_student.get(db, id=id, school_id=school_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    try:
        url = clean_external_url(document_url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    storage_key = None
    if file is not None and file.filename:
        content = await read_bounded_upload(file, MAX_DOC_BYTES)
        _, _, content = validate_upload(file.filename, content)
        storage_key, url = upload_private(content, folder=f"school_{school_id}/students")
    if not url:
        raise HTTPException(status_code=400, detail="Provide a file or a document URL.")

    doc = StudentDocument(
        school_id=UUID(school_id),
        student_id=id,
        document_type=document_type,
        document_url=url,
        storage_key=storage_key,
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)
    return APIResponse(
        success=True,
        data={
            "id": str(doc.id),
            "document_type": doc.document_type,
            "document_url": doc.document_url,
            "download_url": (
                signed_download_url(doc.storage_key) if doc.storage_key else doc.document_url
            ),
        },
        message="Document added",
    )


@router.delete(
    "/{id}/documents/{doc_id}",
    response_model=APIResponse,
    dependencies=[Depends(deps.require_roles(["School Admin", "Super Admin"]))],
)
async def delete_student_document(
    id: UUID,
    doc_id: UUID,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
) -> Any:
    doc = (
        (
            await db.execute(
                select(StudentDocument).filter(
                    StudentDocument.id == doc_id,
                    StudentDocument.student_id == id,
                    StudentDocument.school_id == UUID(school_id),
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


@router.get("/{id}/documents/{doc_id}/download", response_model=APIResponse[dict])
@limiter.limit("60/minute")
async def download_student_document(
    id: UUID,
    doc_id: UUID,
    request: Request,
    db: AsyncSession = Depends(deps.set_tenant_context),
    school_id: str = Depends(deps.get_current_tenant_id),
    token_data: deps.TokenData = Depends(deps.get_current_user_token_data),
) -> Any:
    """Mint a short-lived signed download URL for a private document, after
    tenant + ownership checks. Legacy public-URL rows return their stored URL."""
    student = await crud_student.get(db, id=id, school_id=school_id)
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")
    await authorize_student_access(db, token_data, school_id, student)
    doc = (
        (
            await db.execute(
                select(StudentDocument).filter(
                    StudentDocument.id == doc_id,
                    StudentDocument.student_id == id,
                    StudentDocument.school_id == UUID(school_id),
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
        action="student.document_downloaded",
        school_id=UUID(school_id),
        actor_user_id=UUID(token_data.user_id),
        actor_role=token_data.role,
        entity_type="StudentDocument",
        entity_id=doc.id,
        summary=f"{doc.document_type} downloaded for student {student.admission_number}",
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
