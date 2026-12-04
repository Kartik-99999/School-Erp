"""Staff domain service (S12): bulk CSV row import.

Extracted verbatim from the bulk-import endpoint so the synchronous API
path and the async ``csv_import`` worker handler share one implementation.
"""

import logging
from datetime import datetime

import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession

from app.crud.crud_staff import crud_staff
from app.schemas.staff import StaffCreate

logger = logging.getLogger(__name__)


async def import_staff_rows(db: AsyncSession, school_id: str, df: "pd.DataFrame") -> tuple:
    """Import parsed staff CSV rows. Per-row failures are collected (never
    abort the batch). Returns (success_count, errors)."""
    success_count = 0
    errors = []

    for index, row in df.iterrows():
        try:
            staff_in = StaffCreate(
                first_name=row["first_name"],
                last_name=row["last_name"],
                employee_id=str(row.get("employee_id", "")),
                designation=str(row.get("designation", "")),
                department=str(row.get("department", "")),
                dob=(
                    datetime.strptime(row["dob"], "%Y-%m-%d").date()
                    if pd.notnull(row.get("dob"))
                    else None
                ),
                gender=str(row.get("gender", "")),
                phone=str(row.get("phone", "")),
                email=str(row["email"]),
                role_name=str(row.get("role_name", "Teacher")),
            )
            await crud_staff.create_with_user(db=db, obj_in=staff_in, school_id=school_id)
            success_count += 1
        except Exception:
            logger.exception("Bulk import row %s failed", index + 2)
            errors.append(
                {
                    "row": index + 2,
                    "error": "Row could not be imported (duplicate or invalid data).",
                }
            )
    return success_count, errors
