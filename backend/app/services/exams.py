"""Examinations domain service (G10).

Moved out of ``app/api/v1/endpoints/exams.py`` so the HTTP layer stays thin
(auth, validation, response shaping) while grade scales, exam types, exams,
schedules, marks entry (bulk + CSV import), results processing, report-card
assembly, and self-service result lookup live here. Behavior is unchanged.
"""

import io
import logging
from typing import List, Optional, Tuple
from uuid import UUID

import pandas as pd
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

import app.utils.pdf as pdf_module
from app.api import deps
from app.crud.crud_exams import (
    crud_exam,
    crud_exam_schedule,
    crud_exam_type,
    crud_grade_scale,
    crud_result,
    crud_student_mark,
)
from app.models.exams import Exam, ExamSchedule, Result, StudentMark
from app.models.setup import ClassModel, Subject
from app.models.students import Student
from app.schemas.exams import (
    ExamCreate,
    ExamScheduleCreate,
    ExamTypeCreate,
    GradeScaleCreate,
    StudentMarkBulkCreate,
)

logger = logging.getLogger(__name__)


# --- SETUP (Grade Scales & Types) ---
async def create_grade_scale(db: AsyncSession, school_id: str, scale_in: GradeScaleCreate):
    return await crud_grade_scale.create(db, obj_in=scale_in, school_id=school_id)


async def list_grade_scales(db: AsyncSession, school_id: str):
    return await crud_grade_scale.get_multi(db, school_id=school_id)


async def create_exam_type(db: AsyncSession, school_id: str, type_in: ExamTypeCreate):
    return await crud_exam_type.create(db, obj_in=type_in, school_id=school_id)


async def list_exam_types(db: AsyncSession, school_id: str):
    return await crud_exam_type.get_multi(db, school_id=school_id)


# --- EXAMS & SCHEDULES ---
async def create_exam(db: AsyncSession, school_id: str, exam_in: ExamCreate):
    return await crud_exam.create(db, obj_in=exam_in, school_id=school_id)


async def list_exams(
    db: AsyncSession,
    school_id: str,
    class_id: Optional[UUID] = None,
    academic_year_id: Optional[UUID] = None,
) -> List:
    query = select(Exam).filter(Exam.school_id == UUID(school_id))
    if class_id:
        query = query.filter(Exam.class_id == class_id)
    if academic_year_id:
        query = query.filter(Exam.academic_year_id == academic_year_id)
    return (await db.execute(query)).scalars().all()


async def create_exam_schedule(db: AsyncSession, school_id: str, schedule_in: ExamScheduleCreate):
    return await crud_exam_schedule.create(db, obj_in=schedule_in, school_id=school_id)


async def list_exam_schedules(db: AsyncSession, exam_id: UUID) -> List:
    query = select(ExamSchedule).filter(ExamSchedule.exam_id == exam_id)
    return (await db.execute(query)).scalars().all()


# --- MARKS ENTRY ---
async def list_student_marks(db: AsyncSession, schedule_id: UUID) -> List:
    query = select(StudentMark).filter(StudentMark.exam_schedule_id == schedule_id)
    return (await db.execute(query)).scalars().all()


async def save_marks_bulk(
    db: AsyncSession, school_id: str, marks_in: StudentMarkBulkCreate
) -> None:
    try:
        await crud_student_mark.bulk_upsert(
            db, UUID(school_id), marks_in.exam_schedule_id, marks_in
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Saving exam marks failed")
        raise HTTPException(status_code=400, detail="Could not save marks.")


async def import_marks_csv(
    db: AsyncSession, school_id: str, schedule_id: UUID, content: bytes
) -> None:
    try:
        df = pd.read_csv(io.BytesIO(content))
        marks_list = []
        for _, row in df.iterrows():
            marks_list.append(
                {
                    "student_id": UUID(row["student_id"]),
                    "marks_obtained": float(row["marks"]) if pd.notna(row["marks"]) else None,
                    "is_absent": str(row.get("is_absent", "false")).lower() == "true",
                    "remarks": row.get("remarks"),
                }
            )

        marks_in = StudentMarkBulkCreate(exam_schedule_id=schedule_id, marks=marks_list)
        await crud_student_mark.bulk_upsert(db, UUID(school_id), schedule_id, marks_in)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Marks CSV import failed")
        raise HTTPException(
            status_code=400,
            detail="Could not import marks from the file. Check the format and try again.",
        )


# --- RESULTS PROCESSING ---
async def process_exam_results(db: AsyncSession, school_id: str, exam_id: UUID) -> None:
    try:
        await crud_result.process_results(db, UUID(school_id), exam_id)
    except HTTPException:
        raise
    except Exception:
        logger.exception("Processing exam results failed")
        raise HTTPException(status_code=400, detail="Could not process results.")


async def list_results(db: AsyncSession, exam_id: UUID) -> List:
    query = select(Result).filter(Result.exam_id == exam_id).order_by(Result.rank)
    return (await db.execute(query)).scalars().all()


# --- REPORT CARD ---
# Registered here (was: endpoint module import time) so the PDF template travels
# with the domain logic that renders it.
pdf_module.TEMPLATES["report_card.html"] = """
<html>
<head>
    <style>
        body { font-family: Arial, sans-serif; padding: 20px; }
        .header { text-align: center; border-bottom: 2px solid #000; padding-bottom: 10px; margin-bottom: 20px; }
        .details { margin-bottom: 20px; }
        table { width: 100%; border-collapse: collapse; margin-bottom: 20px; }
        th, td { border: 1px solid #ddd; padding: 8px; text-align: center; }
        th { background-color: #f2f2f2; }
        .subject { text-align: left; }
        .summary { display: flex; justify-content: space-between; border-top: 2px solid #000; padding-top: 10px; }
    </style>
</head>
<body>
    <div class="header">
        <h2>REPORT CARD</h2>
        <h3>{{ exam.name }}</h3>
    </div>
    <div class="details">
        <p><strong>Name:</strong> {{ student.first_name }} {{ student.last_name }}</p>
        <p><strong>Admission No:</strong> {{ student.admission_number }}</p>
        <p><strong>Class:</strong> {{ class_name }}</p>
    </div>
    <table>
        <tr>
            <th class="subject">Subject</th>
            <th>Max Marks</th>
            <th>Passing Marks</th>
            <th>Marks Obtained</th>
        </tr>
        {% for m in marks %}
        <tr>
            <td class="subject">{{ m.subject_name }}</td>
            <td>{{ m.max_marks }}</td>
            <td>{{ m.passing_marks }}</td>
            <td>{{ m.obtained if not m.is_absent else 'ABSENT' }}</td>
        </tr>
        {% endfor %}
    </table>
    <div class="summary">
        <div>
            <p><strong>Total Marks:</strong> {{ result.obtained_marks }} / {{ result.total_marks }}</p>
            <p><strong>Percentage:</strong> {{ result.percentage }}%</p>
        </div>
        <div>
            <p><strong>Grade:</strong> {{ result.grade }}</p>
            <p><strong>Result:</strong> {{ result.status }}</p>
            <p><strong>Rank:</strong> {{ result.rank }}</p>
        </div>
    </div>
</body>
</html>
"""


async def build_report_card(db: AsyncSession, exam_id: UUID, student_id: UUID) -> Tuple[bytes, str]:
    """Assemble report-card data and render the PDF. Returns (pdf_bytes, filename)."""
    exam = (await db.execute(select(Exam).filter(Exam.id == exam_id))).scalars().first()
    student = (await db.execute(select(Student).filter(Student.id == student_id))).scalars().first()
    cls = (
        (await db.execute(select(ClassModel).filter(ClassModel.id == exam.class_id)))
        .scalars()
        .first()
    )
    result = (
        (
            await db.execute(
                select(Result).filter(Result.exam_id == exam_id, Result.student_id == student_id)
            )
        )
        .scalars()
        .first()
    )

    if not result:
        raise HTTPException(status_code=404, detail="Result not found or not published.")

    schedules = (
        (await db.execute(select(ExamSchedule).filter(ExamSchedule.exam_id == exam_id)))
        .scalars()
        .all()
    )
    marks = (
        (
            await db.execute(
                select(StudentMark).filter(
                    StudentMark.student_id == student_id,
                    StudentMark.exam_schedule_id.in_([s.id for s in schedules]),
                )
            )
        )
        .scalars()
        .all()
    )
    subjects = (await db.execute(select(Subject))).scalars().all()

    subject_map = {s.id: s.name for s in subjects}

    marks_data = []
    for s in schedules:
        m = next((m for m in marks if m.exam_schedule_id == s.id), None)
        marks_data.append(
            {
                "subject_name": subject_map.get(s.subject_id, "Unknown"),
                "max_marks": s.max_marks,
                "passing_marks": s.passing_marks,
                "obtained": m.marks_obtained if m else "-",
                "is_absent": m.is_absent if m else False,
            }
        )

    context = {
        "exam": exam,
        "student": student,
        "class_name": cls.name if cls else "",
        "result": result,
        "marks": marks_data,
    }

    pdf_bytes = pdf_module.generate_pdf("report_card.html", context)
    filename = f"report_card_{student.admission_number}_{exam.name}.pdf"
    return pdf_bytes, filename


async def get_my_results(db: AsyncSession, token_data: deps.TokenData) -> List:
    student_res = await db.execute(
        select(Student).filter(Student.user_id == UUID(token_data.user_id))
    )
    student = student_res.scalars().first()
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")

    query = select(Result).filter(Result.student_id == student.id)
    return (await db.execute(query)).scalars().all()
