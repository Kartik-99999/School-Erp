"""Tenant data export assembly (S12).

Extracted verbatim from the export endpoint so the synchronous API path
and the async ``tenant_export`` worker handler share one implementation —
and one field allowlist (see _export_row: allowlists are what keep secrets
out of the export even as models gain columns).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fees import FeeReceipt, FeeSchedule
from app.models.school import School
from app.models.staff import Staff
from app.models.students import Parent, Student, StudentMedical
from app.models.users import Role, User


def _export_row(obj: Any, fields: list) -> dict:
    """Serialize an ORM row through an explicit allowlist (never __dict__ —
    allowlists are what keep password hashes, TOTP secrets, and integration
    secrets out of the export even as models gain columns)."""
    out = {}
    for f in fields:
        v = getattr(obj, f, None)
        if isinstance(v, uuid.UUID):
            v = str(v)
        elif isinstance(v, (datetime, date)):
            v = v.isoformat()
        elif isinstance(v, Decimal):
            v = str(v)
        out[f] = v
    return out


async def assemble_tenant_export(db: AsyncSession, school_id: str) -> dict:
    """The school's own core records as JSON-able dicts. Secrets are NEVER
    included; encrypted PII is included decrypted (data portability)."""
    sid = UUID(school_id)

    async def _all(model, order_col=None):
        q = select(model).filter(model.school_id == sid)
        if order_col is not None:
            q = q.order_by(order_col)
        return (await db.execute(q)).scalars().all()

    school = (await db.execute(select(School).filter(School.id == sid))).scalars().first()
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    data = {
        "school": _export_row(
            school,
            [
                "id",
                "name",
                "subdomain",
                "logo_url",
                "address",
                "contact_email",
                "contact_phone",
                "board_affiliation",
                "grading_system",
                "status",
                "razorpay_key_id",
                "razorpay_enabled",
                "whatsapp_enabled",
                "bank_name",
                "bank_account_number",
                "bank_ifsc",
                "bank_branch",
                "bank_account_holder",
                "bank_upi_id",
                "created_at",
            ],
        ),
        "roles": [_export_row(r, ["id", "name"]) for r in await _all(Role, Role.name)],
        "users": [
            _export_row(
                u,
                [
                    "id",
                    "email",
                    "role_id",
                    "is_active",
                    "is_deleted",
                    "last_login",
                    "active_academic_year_id",
                    "created_at",
                ],
            )
            for u in await _all(User, User.email)
        ],
        "parents": [
            _export_row(
                p,
                [
                    "id",
                    "user_id",
                    "father_name",
                    "father_phone",
                    "father_email",
                    "father_occupation",
                    "mother_name",
                    "mother_phone",
                    "mother_email",
                    "mother_occupation",
                    "guardian_name",
                    "guardian_phone",
                    "guardian_email",
                    "guardian_relation",
                    "father_aadhaar",
                    "mother_aadhaar",
                    "guardian_aadhaar",
                    "primary_contact_email",
                    "address",
                    "created_at",
                ],
            )
            for p in await _all(Parent)
        ],
        "students": [
            _export_row(
                st,
                [
                    "id",
                    "user_id",
                    "parent_id",
                    "admission_number",
                    "roll_number",
                    "date_of_joining",
                    "first_name",
                    "last_name",
                    "dob",
                    "gender",
                    "blood_group",
                    "nationality",
                    "religion",
                    "category",
                    "mother_tongue",
                    "apaar_id",
                    "aadhaar_no",
                    "pen_number",
                    "photo_url",
                    "current_class_id",
                    "current_section_id",
                    "academic_year_id",
                    "status",
                    "created_at",
                ],
            )
            for st in await _all(Student)
        ],
        "student_medical": [
            _export_row(
                m,
                [
                    "id",
                    "student_id",
                    "allergies",
                    "chronic_conditions",
                    "doctor_name",
                    "doctor_phone",
                    "updated_at",
                ],
            )
            for m in await _all(StudentMedical)
        ],
        "staff": [
            _export_row(
                s,
                [
                    "id",
                    "user_id",
                    "first_name",
                    "last_name",
                    "employee_id",
                    "designation",
                    "department",
                    "dob",
                    "gender",
                    "date_of_joining",
                    "phone",
                    "address",
                    "photo_url",
                    "qualification",
                    "experience_years",
                    "created_at",
                ],
            )
            for s in await _all(Staff)
        ],
        "fee_schedules": [
            _export_row(
                fs,
                [
                    "id",
                    "student_id",
                    "fee_structure_id",
                    "academic_year_id",
                    "due_date",
                    "base_amount",
                    "concession_amount",
                    "net_due_amount",
                    "amount_paid",
                    "status",
                    "label",
                ],
            )
            for fs in await _all(FeeSchedule)
        ],
        "fee_receipts": [
            _export_row(
                fr,
                [
                    "id",
                    "student_id",
                    "receipt_number",
                    "total_amount",
                    "payment_mode",
                    "transaction_reference",
                    "payment_date",
                    "status",
                    "remarks",
                ],
            )
            for fr in await _all(FeeReceipt)
        ],
    }
    return data
