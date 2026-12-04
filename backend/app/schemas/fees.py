from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, List, Optional
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.utils.validators import clean_money, clean_money_float

# Exact-money field for every client-supplied amount (S10): finite Decimal,
# max 2dp, float-dust tolerant. Imported by sibling schema modules.
Money = Annotated[Decimal, BeforeValidator(clean_money)]

# Same validation, float storage (for JSON columns, which cannot hold
# Decimal): always read back through Decimal(str(v)) — see clean_money_float.
MoneyFloat = Annotated[float, BeforeValidator(clean_money_float)]


# Concessions
class FeeConcessionBase(BaseModel):
    name: str
    type: str  # 'Percentage' or 'Fixed'
    value: Money


class FeeConcessionCreate(FeeConcessionBase):
    pass


class FeeConcessionResponse(FeeConcessionBase):
    id: UUID
    model_config = ConfigDict(from_attributes=True)


class StudentFeeConcessionBase(BaseModel):
    student_id: UUID
    concession_id: UUID


class StudentFeeConcessionCreate(StudentFeeConcessionBase):
    academic_year_id: UUID


class StudentFeeConcessionResponse(StudentFeeConcessionBase):
    id: UUID
    model_config = ConfigDict(from_attributes=True)


# Schedules (Dues)
class FeeScheduleBase(BaseModel):
    student_id: UUID
    fee_structure_id: Optional[UUID] = None
    label: Optional[str] = None
    academic_year_id: UUID
    due_date: date
    base_amount: Money
    concession_amount: Money = Decimal("0")
    net_due_amount: Money
    amount_paid: Money = Decimal("0")
    status: str = "Pending"
    late_fine_applied: Money = Decimal("0")


class FeeScheduleCreate(FeeScheduleBase):
    pass


class FeeScheduleResponse(FeeScheduleBase):
    id: UUID
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class BulkGenerateDuesRequest(BaseModel):
    academic_year_id: UUID
    class_id: UUID
    due_date: date


# Payments & Receipts
class PaymentAllocation(BaseModel):
    fee_schedule_id: UUID
    # Strictly positive: a zero/negative allocation would print a ₹0 receipt
    # or (worse) un-credit dues via amount_paid arithmetic. The shared
    # pipeline re-checks this server-side (defense in depth).
    amount: Money = Field(gt=0)


class OfflinePaymentCreate(BaseModel):
    student_id: UUID
    payment_mode: str
    transaction_reference: Optional[str] = None
    remarks: Optional[str] = None
    allocations: List[PaymentAllocation] = Field(min_length=1)


class FeePaymentResponse(BaseModel):
    id: UUID
    fee_schedule_id: UUID
    amount_allocated: Decimal
    model_config = ConfigDict(from_attributes=True)


class FeeReceiptResponse(BaseModel):
    id: UUID
    student_id: UUID
    receipt_number: str
    total_amount: Decimal
    payment_mode: str
    transaction_reference: Optional[str]
    payment_date: datetime
    status: str
    allocations: List[FeePaymentResponse] = []
    model_config = ConfigDict(from_attributes=True)
