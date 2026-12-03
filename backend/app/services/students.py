"""Student-management domain service (G10).

Moved out of ``app/api/v1/endpoints/students.py`` so the HTTP layer stays thin
(auth, validation, response shaping) while ownership checks, profile assembly,
bulk promotion, and CSV import live here. Behavior is unchanged.
"""

import logging
from datetime import datetime
from uuid import UUID

import pandas as pd
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.crud.crud_student import crud_student
from app.models.setup import AcademicYear, ClassModel, Section
from app.models.students import Parent, Student, StudentMedical
from app.schemas.students import (
    BulkPromoteRequest,
    ParentResponse,
    StudentCreate,
    StudentMedicalResponse,
    StudentProfileResponse,
)

logger = logging.getLogger(__name__)


async def authorize_student_access(
    db: AsyncSession, token_data: deps.TokenData, school_id: str, student: Student
) -> None:
    """Ownership guard for a single student's profile / certificates / documents.

    Staff (School Admin / Super Admin / Teacher) may read any student in their school;
    a Parent only their own child; a Student only themselves; anyone else is 403.
    `student` is already school-scoped by the caller's crud_student.get(school_id=...),
    so this never crosses a tenant boundary.
    """
    role = token_data.role
    if role in ("School Admin", "Super Admin", "Teacher"):
        return
    if role == "Parent":
        parent = (
            (await db.execute(select(Parent).filter(Parent.user_id == UUID(token_data.user_id))))
            .scalars()
            .first()
        )
        if parent and student.parent_id == parent.id:
            return
        raise HTTPException(status_code=403, detail="You can only view your own child's records.")
    if role == "Student" and student.user_id and str(student.user_id) == token_data.user_id:
        return
    raise HTTPException(status_code=403, detail="Not authorized to view this student.")


def _cell(row, key):
    """Read a CSV cell as a trimmed string, treating blanks/NaN as None."""
    v = row.get(key)
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    return s or None


async def build_full_profile(db: AsyncSession, student: Student) -> StudentProfileResponse:
    # Fetch Parent
    parent_result = await db.execute(select(Parent).filter(Parent.id == student.parent_id))
    parent = parent_result.scalars().first()

    # Fetch Medical
    medical_result = await db.execute(
        select(StudentMedical).filter(StudentMedical.student_id == student.id)
    )
    medical = medical_result.scalars().first()

    # Fetch Class & Section names
    class_name, section_name = None, None
    if student.current_class_id:
        cls_res = await db.execute(
            select(ClassModel).filter(ClassModel.id == student.current_class_id)
        )
        cls = cls_res.scalars().first()
        if cls:
            class_name = cls.name
    if student.current_section_id:
        sec_res = await db.execute(select(Section).filter(Section.id == student.current_section_id))
        sec = sec_res.scalars().first()
        if sec:
            section_name = sec.name

    profile_data = StudentProfileResponse.model_validate(student)
    if parent:
        profile_data.parent = ParentResponse.model_validate(parent)
    if medical:
        profile_data.medical = StudentMedicalResponse.model_validate(medical)
    profile_data.class_name = class_name
    profile_data.section_name = section_name

    return profile_data


async def promote_many(db: AsyncSession, school_id: str, req: BulkPromoteRequest) -> int:
    """Move a batch of students to their next class/section/year. Returns the
    number actually found and updated (unknown ids are skipped). The caller
    owns the audit row and the commit."""
    updated = 0
    for s_id in req.student_ids:
        st = await crud_student.get(db, id=s_id, school_id=school_id)
        if st:
            st.current_class_id = req.next_class_id
            st.current_section_id = req.next_section_id
            st.academic_year_id = req.academic_year_id
            db.add(st)
            updated += 1
    return updated


async def import_csv_rows(db: AsyncSession, school_id: str, df: "pd.DataFrame") -> tuple:
    """Import parsed CSV rows (parent + student + user per row), creating
    classes/sections on demand. Per-row failures roll back that row only and
    are collected (never abort the batch). Returns (success_count, errors);
    the caller owns the audit row and the final commit."""
    year_res = await db.execute(
        select(AcademicYear).filter(
            AcademicYear.school_id == UUID(school_id), AcademicYear.is_active == True
        )
    )
    active_year = year_res.scalars().first()
    if not active_year:
        raise HTTPException(status_code=400, detail="No active academic year found")

    success_count = 0
    errors = []
    for index, row in df.iterrows():
        try:
            parent_in = {
                "father_name": _cell(row, "father_name"),
                "father_phone": _cell(row, "father_phone"),
                "father_email": _cell(row, "father_email"),
                "father_occupation": _cell(row, "father_occupation"),
                "mother_name": _cell(row, "mother_name"),
                "mother_phone": _cell(row, "mother_phone"),
                "mother_email": _cell(row, "mother_email"),
                "guardian_name": _cell(row, "guardian_name"),
                "guardian_phone": _cell(row, "guardian_phone"),
                "guardian_relation": _cell(row, "guardian_relation"),
                "address": _cell(row, "address"),
                "primary_contact_email": (
                    _cell(row, "parent_email")
                    or _cell(row, "father_email")
                    or _cell(row, "mother_email")
                ),
            }

            class_name = row.get("class_name")
            section_name = row.get("section_name")

            class_id = None
            if class_name and pd.notna(class_name):
                cls_res = await db.execute(
                    select(ClassModel).filter(
                        ClassModel.school_id == UUID(school_id), ClassModel.name == str(class_name)
                    )
                )
                cls_obj = cls_res.scalars().first()
                if not cls_obj:
                    cls_obj = ClassModel(school_id=UUID(school_id), name=str(class_name))
                    db.add(cls_obj)
                    await db.commit()
                    await db.refresh(cls_obj)
                class_id = cls_obj.id

            section_id = None
            if class_id and section_name and pd.notna(section_name):
                sec_res = await db.execute(
                    select(Section).filter(
                        Section.school_id == UUID(school_id),
                        Section.class_id == class_id,
                        Section.name == str(section_name),
                    )
                )
                sec_obj = sec_res.scalars().first()
                if not sec_obj:
                    sec_obj = Section(
                        school_id=UUID(school_id), class_id=class_id, name=str(section_name)
                    )
                    db.add(sec_obj)
                    await db.commit()
                    await db.refresh(sec_obj)
                section_id = sec_obj.id

            doj = _cell(row, "date_of_joining")
            student_in = StudentCreate(
                first_name=row["first_name"],
                last_name=row["last_name"],
                dob=datetime.strptime(str(row["dob"]), "%Y-%m-%d").date(),
                date_of_joining=(datetime.strptime(doj, "%Y-%m-%d").date() if doj else None),
                gender=_cell(row, "gender"),
                blood_group=_cell(row, "blood_group"),
                nationality=_cell(row, "nationality") or "Indian",
                religion=_cell(row, "religion"),
                category=_cell(row, "category"),
                mother_tongue=_cell(row, "mother_tongue"),
                apaar_id=_cell(row, "apaar_id"),
                aadhaar_no=_cell(row, "aadhaar_no"),
                pen_number=_cell(row, "pen_number"),
                academic_year_id=active_year.id,
                current_class_id=class_id,
                current_section_id=section_id,
                parent=parent_in,
            )
            await crud_student.create_with_parent_and_user(
                db=db, obj_in=student_in, school_id=school_id
            )
            success_count += 1
        except Exception:
            await db.rollback()
            logger.exception("Bulk import row %s failed", index + 2)
            errors.append(
                {
                    "row": index + 2,
                    "error": "Row could not be imported (duplicate or invalid data).",
                }
            )
    return success_count, errors
