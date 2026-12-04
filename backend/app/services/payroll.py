"""Payroll domain service (G10).

Moved out of ``app/api/v1/endpoints/payroll.py`` so the HTTP layer stays thin
(auth, validation, response shaping) while salary structures, payslip math +
PDFs, batch ZIP assembly, and payroll processing live here. The payslip
gross/deduction/net math (previously duplicated between the single and batch
paths) is shared through one helper. Behavior is unchanged.
"""

import io
import logging
import zipfile
from decimal import Decimal
from typing import List, Tuple
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

import app.utils.pdf as pdf_module
from app.crud.crud_staff import crud_staff, crud_staff_salary
from app.schemas.staff import StaffSalaryStructureCreate

logger = logging.getLogger(__name__)


async def list_payroll_employees(db: AsyncSession, school_id: str) -> List[dict]:
    staff_list = await crud_staff.get_multi(db, skip=0, limit=1000, school_id=school_id)
    result = []
    for staff in staff_list:
        structure = await crud_staff_salary.get_by_staff(
            db, staff_id=staff.id, school_id=UUID(school_id)
        )
        result.append({"staff": staff, "structure": structure})
    return result


async def get_salary_structure(db: AsyncSession, school_id: str, staff_id: UUID):
    structure = await crud_staff_salary.get_by_staff(
        db, staff_id=staff_id, school_id=UUID(school_id)
    )
    if not structure:
        raise HTTPException(status_code=404, detail="Salary structure not found")
    return structure


async def create_salary_structure(
    db: AsyncSession, school_id: str, structure_in: StaffSalaryStructureCreate
):
    # Check if exists
    existing = await crud_staff_salary.get_by_staff(
        db, staff_id=structure_in.staff_id, school_id=UUID(school_id)
    )
    if existing:
        raise HTTPException(
            status_code=400, detail="Salary structure already exists. Use update instead."
        )
    return await crud_staff_salary.create(db, obj_in=structure_in, school_id=school_id)


def payslip_numbers(structure) -> Tuple[Decimal, Decimal, Decimal]:
    """(gross_earnings, total_deductions, net_payable) for one salary structure.

    Exact Decimal arithmetic (S10): NUMERIC columns already yield Decimals;
    the JSON allowances/deductions recover exactly via str() because input
    validation guarantees ≤2dp values (see clean_money_float). Never float.
    """

    def _dec(v) -> Decimal:
        return v if isinstance(v, Decimal) else Decimal(str(v))

    gross = (
        _dec(structure.basic_salary)
        + _dec(structure.hra)
        + _dec(structure.da)
        + sum((_dec(v) for v in (structure.allowances or {}).values()), Decimal("0"))
    )
    deductions = sum((_dec(v) for v in (structure.deductions or {}).values()), Decimal("0"))
    return gross, deductions, gross - deductions


# Registered here (was: endpoint module import time) so the PDF template travels
# with the domain logic that renders it.
pdf_module.TEMPLATES["payslip.html"] = """
<html>
<head>
    <style>
        body { font-family: Arial, sans-serif; padding: 20px; }
        .header { text-align: center; border-bottom: 2px solid #000; padding-bottom: 10px; margin-bottom: 20px; }
        .details { margin-bottom: 20px; }
        table { width: 100%; border-collapse: collapse; margin-bottom: 20px; }
        th, td { border: 1px solid #ddd; padding: 8px; text-align: left; }
        th { background-color: #f2f2f2; }
        .total { font-weight: bold; }
    </style>
</head>
<body>
    <div class="header">
        <h2>PAYSLIP</h2>
        <p>Month: {{ month }} | Year: {{ year }}</p>
    </div>
    <div class="details">
        <p><strong>Name:</strong> {{ staff.first_name }} {{ staff.last_name }}</p>
        <p><strong>Employee ID:</strong> {{ staff.employee_id }}</p>
        <p><strong>Designation:</strong> {{ staff.designation }}</p>
    </div>
    <table>
        <tr>
            <th>Earnings</th>
            <th>Amount (INR)</th>
            <th>Deductions</th>
            <th>Amount (INR)</th>
        </tr>
        <tr>
            <td>Basic Salary</td>
            <td>{{ structure.basic_salary }}</td>
            <td>PF</td>
            <td>{{ structure.deductions.get('PF', 0) }}</td>
        </tr>
        <tr>
            <td>HRA</td>
            <td>{{ structure.hra }}</td>
            <td>TDS</td>
            <td>{{ structure.deductions.get('TDS', 0) }}</td>
        </tr>
        <tr>
            <td>DA</td>
            <td>{{ structure.da }}</td>
            <td>Other</td>
            <td>{{ structure.deductions.get('Other', 0) }}</td>
        </tr>
        <tr class="total">
            <td>Gross Earnings</td>
            <td>{{ gross_earnings }}</td>
            <td>Total Deductions</td>
            <td>{{ total_deductions }}</td>
        </tr>
    </table>
    <h3 style="text-align: right;">Net Payable: INR {{ net_payable }}</h3>
</body>
</html>
"""


async def build_payslip(
    db: AsyncSession, school_id: str, staff_id: UUID, month: str, year: str
) -> Tuple[bytes, str]:
    """Render one payslip PDF. Returns (pdf_bytes, filename)."""
    staff = await crud_staff.get(db, id=staff_id, school_id=school_id)
    structure = await crud_staff_salary.get_by_staff(
        db, staff_id=staff_id, school_id=UUID(school_id)
    )

    if not staff or not structure:
        raise HTTPException(status_code=404, detail="Staff or Salary Structure not found")

    gross, deductions, net = payslip_numbers(structure)
    context = {
        "staff": staff,
        "structure": structure,
        "month": month,
        "year": year,
        "gross_earnings": gross,
        "total_deductions": deductions,
        "net_payable": net,
    }

    pdf_bytes = pdf_module.generate_pdf("payslip.html", context)
    logger.info("Payslip generated for staff %s (%s %s)", staff_id, month, year)
    return pdf_bytes, f"payslip_{staff.employee_id}_{month}_{year}.pdf"


def process_payroll_message(month: str, year: str) -> str:
    # Mock endpoint for processing payroll
    return f"Payroll processed for {month} {year}"


async def build_payslip_batch(
    db: AsyncSession, school_id: str, month: str, year: str
) -> Tuple[bytes, str]:
    """Render payslips for all structured staff into a ZIP. Returns (zip_bytes, filename)."""
    staff_list = await crud_staff.get_multi(db, skip=0, limit=10000, school_id=school_id)

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "a", zipfile.ZIP_DEFLATED, False) as zip_file:
        for staff in staff_list:
            structure = await crud_staff_salary.get_by_staff(
                db, staff_id=staff.id, school_id=UUID(school_id)
            )
            if structure:
                gross, deductions, net = payslip_numbers(structure)
                context = {
                    "staff": staff,
                    "structure": structure,
                    "month": month,
                    "year": year,
                    "gross_earnings": gross,
                    "total_deductions": deductions,
                    "net_payable": net,
                }

                pdf_bytes = pdf_module.generate_pdf("payslip.html", context)
                filename = f"payslip_{staff.employee_id or staff.id}_{month}_{year}.pdf"
                zip_file.writestr(filename, pdf_bytes)

    return zip_buffer.getvalue(), f"payslips_{month}_{year}.zip"
