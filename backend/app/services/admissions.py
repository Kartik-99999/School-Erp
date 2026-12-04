"""Admissions domain service (G10).

Moved out of ``app/api/v1/endpoints/admissions.py`` so the HTTP layer stays thin
(auth, validation, response shaping) while enquiry CRUD, stage transitions, and
the enquiry-to-student conversion (with its academic-year/class resolution and
atomic commit) live here. Behavior is unchanged.
"""

import logging
from datetime import date
from typing import List, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import deps
from app.crud.crud_admissions import crud_enquiry
from app.crud.crud_audit import record_audit
from app.crud.crud_student import crud_student
from app.db import preauth
from app.models.setup import AcademicYear, ClassModel
from app.models.users import User
from app.schemas.admissions import EnquiryCreate, EnquiryPublicCreate, EnquiryUpdate
from app.schemas.students import ParentCreate, StudentCreate

logger = logging.getLogger(__name__)


async def submit_public_enquiry(
    db: AsyncSession, school_slug: str, enquiry_in: EnquiryPublicCreate
):
    """Public (unauthenticated) enquiry intake.

    Resolves the school through the SECURITY DEFINER lookup (strict RLS hides
    the schools table), then scopes this request to it so the
    admissions_enquiries policy permits the insert. The slug only ever scopes
    this request's own insert — nothing is read back.
    """
    school = await preauth.school_public(db, school_slug)
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    await deps.apply_tenant_context(db, school["id"])

    enquiry_data = EnquiryCreate(**enquiry_in.model_dump(), stage="Enquiry Received")
    return await crud_enquiry.create(db, obj_in=enquiry_data, school_id=school["id"])


async def list_enquiries(
    db: AsyncSession, school_id: str, stage: Optional[str], skip: int, limit: int
) -> List:
    return await crud_enquiry.get_multi_by_stage(
        db, school_id=UUID(school_id), stage=stage, skip=skip, limit=limit
    )


async def create_enquiry(db: AsyncSession, school_id: str, enquiry_in: EnquiryPublicCreate):
    enquiry_data = EnquiryCreate(**enquiry_in.model_dump(), stage="New")
    return await crud_enquiry.create(db, obj_in=enquiry_data, school_id=UUID(school_id))


async def get_school_enquiry(db: AsyncSession, school_id: str, id: UUID):
    """Fetch one enquiry, 404 unless it belongs to the caller's school."""
    enquiry = await crud_enquiry.get(db, id=id)
    if not enquiry or str(enquiry.school_id) != school_id:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    return enquiry


async def update_enquiry_stage(db: AsyncSession, school_id: str, id: UUID, stage: str):
    enquiry = await get_school_enquiry(db, school_id, id)
    return await crud_enquiry.update(db, db_obj=enquiry, obj_in=EnquiryUpdate(stage=stage))


async def convert_enquiry_to_student(
    db: AsyncSession, school_id: str, id: UUID, current_user: User
) -> dict:
    """Convert an enquiry into a student + parent + login, atomically.

    Creates the student WITHOUT committing, marks the enquiry Admitted, then
    commits both together — so a failure can't leave a half-converted enquiry
    (which would let a retry create a duplicate student). Returns the response
    payload (status, student_id, admission_number).
    """
    enquiry = await get_school_enquiry(db, school_id, id)

    if enquiry.stage == "Admitted":
        raise HTTPException(status_code=400, detail="This enquiry has already been admitted.")

    school_uuid = UUID(school_id)

    # An active academic year is required to generate an admission number.
    ay_res = await db.execute(
        select(AcademicYear).filter(
            AcademicYear.school_id == school_uuid,
            AcademicYear.is_active == True,
        )
    )
    academic_year = ay_res.scalars().first()
    if not academic_year:
        raise HTTPException(
            status_code=400,
            detail="No active academic year is set. Please configure one before admitting students.",
        )

    # Best-effort: resolve the class from the name captured on the enquiry.
    current_class_id = None
    if enquiry.admission_for_class:
        cls_res = await db.execute(
            select(ClassModel).filter(
                ClassModel.school_id == school_uuid,
                ClassModel.name.ilike(enquiry.admission_for_class.strip()),
            )
        )
        cls = cls_res.scalars().first()
        if cls:
            current_class_id = cls.id

    # Split the captured full name into first/last.
    name_parts = (enquiry.student_name or "").strip().split()
    first_name = name_parts[0] if name_parts else "Student"
    last_name = " ".join(name_parts[1:]) if len(name_parts) > 1 else "-"

    student_in = StudentCreate(
        first_name=first_name,
        last_name=last_name,
        dob=date(2000, 1, 1),  # placeholder; admin completes DOB after admission
        current_class_id=current_class_id,
        academic_year_id=academic_year.id,
        status="Active",
        parent=ParentCreate(
            father_name=enquiry.parent_name,
            father_phone=enquiry.contact_number,
            primary_contact_email=enquiry.email,
        ),
    )

    try:
        student = await crud_student.create_with_parent_and_user(
            db, obj_in=student_in, school_id=school_id, commit=False
        )
        enquiry.stage = "Admitted"
        db.add(enquiry)
        await record_audit(
            db,
            action="admission.enquiry.converted",
            school_id=school_uuid,
            actor_user_id=current_user.id,
            actor_email=current_user.email,
            entity_type="Student",
            entity_id=student.id,
            summary=f"Enquiry {id} converted to student {student.admission_number}",
        )
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=400, detail=f"Could not convert enquiry: {e}")

    logger.info("Enquiry %s converted to student %s", id, student.admission_number)
    return {
        "status": "converted",
        "student_id": str(student.id),
        "admission_number": student.admission_number,
    }
