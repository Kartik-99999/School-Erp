"""Payments domain service (G10): online-payment settlement pipeline.

Moved verbatim out of ``app/api/v1/endpoints/fees.py`` so the HTTP layer stays
thin (auth, validation, response shaping) while money movement lives here and
is importable/testable without HTTP. Behavior is unchanged — the endpoints
call these same functions.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api import deps
from app.crud.crud_audit import record_audit
from app.crud.crud_fees import crud_fee_payment
from app.models.fees import FeePayment, FeeReceipt, FeeSchedule, PaymentIntent
from app.models.school import School
from app.schemas.fees import OfflinePaymentCreate, PaymentAllocation
from app.utils.razorpay import (
    fetch_order,
    fetch_order_payments,
    get_captured_paise,
    get_client,
    inr_to_paise,
)

logger = logging.getLogger(__name__)


async def load_school(db: AsyncSession, school_id) -> Optional[School]:
    return (await db.execute(select(School).filter(School.id == school_id))).scalars().first()


async def record_online_payment(
    db: AsyncSession, school: School, order_id: str, payment_id: str
) -> FeeReceipt:
    """Single source of truth for recording an online payment — shared by the browser
    `verify` callback and the async webhook. Uses the SCHOOL's own Razorpay client.

    1. Fetches the order (intent source of truth) and the payment (authoritative
       captured amount + status — only ``captured`` settles, never ``authorized``).
    2. Activates that tenant's RLS context manually (no JWT on the webhook path).
    3. Locks the durable payment-intent row (SELECT ... FOR UPDATE): a settled
       intent returns its receipt (idempotent), a failed one 400s. Orders that
       predate intents fall back to the order-notes flow.
    4. Caps allocations at the captured paise (exact integer math, never float),
       records via the shared pipeline, and marks the intent settled — with the
       DB unique receipt index as the final backstop against duplicates.
    """
    client = get_client(school.razorpay_key_id, school.razorpay_key_secret)
    order = await fetch_order(client, order_id)
    notes = order.get("notes") or {}
    school_raw = notes.get("school_id")
    student_raw = notes.get("student_id")
    intent_raw = notes.get("intent")
    if not (school_raw and student_raw and intent_raw):
        raise HTTPException(status_code=400, detail="Order is missing its payment intent.")
    # The order's notes were stamped at initiate — it must belong to THIS school.
    if school_raw != str(school.id):
        raise HTTPException(status_code=400, detail="Order does not belong to this school.")
    # Authoritative capture check: event payloads are hints; the payment fetch
    # is proof. Uncaptured (authorized/failed) payments raise here (502) and are
    # NEVER recorded as settled.
    captured_paise = await get_captured_paise(client, payment_id, expected_order_id=order_id)
    try:
        student_uuid = UUID(student_raw)
        allocations = [
            PaymentAllocation(
                fee_schedule_id=UUID(item["fee_schedule_id"]),
                amount=Decimal(str(item["amount"])),
            )
            for item in json.loads(intent_raw)
        ]
    except (ValueError, KeyError, TypeError, InvalidOperation):
        raise HTTPException(status_code=400, detail="Order payment intent is malformed.")
    if not allocations:
        raise HTTPException(status_code=400, detail="Order has no fee allocations.")

    # Activate the tenant's RLS context (manual — no JWT on the webhook path). The
    # after_begin hook re-applies it across process_payment's commit. Uses the
    # shared helper so a bypass flag can never linger on this session.
    await deps.apply_tenant_context(db, str(school.id))

    # Serialize the racing callbacks (browser + webhook) for THIS order with a
    # transaction-scoped advisory lock — released automatically at commit or
    # rollback, so it can never leak. The intent row lock below covers orders
    # with durable intents; this covers the legacy notes-only orders too, so
    # concurrent settlers queue instead of colliding on the unique receipt
    # index (whose loser's error translation is driver-fragile under races).
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
        {"key": f"settle:{school.id}:{order_id}"},
    )

    # Serialize the racing callbacks on the durable intent row.
    intent = (
        (
            await db.execute(
                select(PaymentIntent)
                .filter(
                    PaymentIntent.school_id == school.id,
                    PaymentIntent.razorpay_order_id == order_id,
                )
                .with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if intent is not None:
        if intent.status == "settled" and intent.receipt_id:
            settled = (
                (await db.execute(select(FeeReceipt).filter(FeeReceipt.id == intent.receipt_id)))
                .scalars()
                .first()
            )
            if settled:
                return settled
        if intent.status in ("failed", "expired", "cancelled"):
            raise HTTPException(status_code=400, detail="This payment intent is no longer payable.")

    # Fast-path idempotency: a given Razorpay payment is recorded at most once.
    # (The DB unique index is the race-proof backstop below.)
    existing = (
        (
            await db.execute(
                select(FeeReceipt).filter(
                    FeeReceipt.school_id == school.id,
                    FeeReceipt.transaction_reference == payment_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if existing:
        return existing

    # Never credit dues for more than the school actually captured (exact paise math).
    total_alloc_paise = sum((inr_to_paise(a.amount) for a in allocations), 0)
    if total_alloc_paise > captured_paise:
        raise HTTPException(
            status_code=400, detail="Allocated amount exceeds the captured payment."
        )

    payment_in = OfflinePaymentCreate(
        student_id=student_uuid,
        payment_mode="Razorpay",
        transaction_reference=payment_id,
        remarks="Online payment via Razorpay",
        allocations=allocations,
    )
    try:
        # process_payment re-validates each schedule (tenant + student + remaining due),
        # locks rows FOR UPDATE, and commits.
        receipt = await crud_fee_payment.process_payment(db, school.id, payment_in, None)
    except IntegrityError:
        # Lost the race with the other callback: the unique receipt index fired.
        # Roll back and return the winner's receipt (idempotent).
        await db.rollback()
        winner = (
            (
                await db.execute(
                    select(FeeReceipt).filter(
                        FeeReceipt.school_id == school.id,
                        FeeReceipt.transaction_reference == payment_id,
                    )
                )
            )
            .scalars()
            .first()
        )
        if winner:
            return winner
        raise HTTPException(status_code=500, detail="Temporary error processing the webhook.")
    except ValueError:
        logger.exception("Online payment intent rejected by process_payment")
        raise HTTPException(
            status_code=400, detail="Could not record the payment (dues may have changed)."
        )

    if intent is not None:
        intent.status = "settled"
        intent.receipt_id = receipt.id
        db.add(intent)
    surplus_note = ""
    if captured_paise > total_alloc_paise:
        # Captured more than allocated (shouldn't happen — the order amount
        # is fixed at initiate): dues book the allocation, and the surplus
        # is flagged for review instead of vanishing from the books.
        surplus_note = (
            f" — SURPLUS: captured {captured_paise}p exceeds allocated "
            f"{total_alloc_paise}p, held for review"
        )
    await record_audit(
        db,
        action="fee.online_payment.recorded",
        school_id=school.id,
        entity_type="FeeReceipt",
        entity_id=receipt.id,
        summary=(
            f"Online payment {receipt.total_amount} recorded "
            f"({receipt.receipt_number}, order {order_id}){surplus_note}"
        ),
    )
    await db.commit()
    return receipt


async def record_refund(
    db: AsyncSession,
    school: School,
    payment_id: str,
    refund_id: str,
    refund_amount_paise=None,
) -> None:
    """Reverse a settled receipt after a Razorpay refund: dues are un-credited
    (schedules locked FOR UPDATE, ordered for deadlock safety) and the receipt
    is marked Refunded. Idempotent — an already-refunded receipt is a no-op.
    Unknown payments are ignored (nothing of ours to reverse).

    Only a FULL refund reverses dues automatically: a partial (goodwill)
    refund must not reopen the whole balance, so it is audit-logged for
    manual adjustment instead. A missing amount is treated as unverifiable
    and likewise only logged — real Razorpay events always carry it.
    """
    if not payment_id:
        return
    # Row-locked: concurrent refund events for the same payment serialize here,
    # so the second sees status=Refunded and no-ops instead of double-reversing
    # the dues (S01-PAY-F4).
    receipt = (
        (
            await db.execute(
                select(FeeReceipt)
                .filter(
                    FeeReceipt.school_id == school.id,
                    FeeReceipt.transaction_reference == payment_id,
                )
                .with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if receipt is None or receipt.status == "Refunded":
        return
    try:
        refunded_paise = int(refund_amount_paise)
    except (TypeError, ValueError):
        refunded_paise = None
    if refunded_paise is None or refunded_paise < inr_to_paise(receipt.total_amount):
        await record_audit(
            db,
            action="fee.refund.partial_skipped",
            school_id=school.id,
            entity_type="FeeReceipt",
            entity_id=receipt.id,
            summary=(
                f"Refund {refund_id} ({refunded_paise}p) is partial/unverifiable for "
                f"receipt {receipt.receipt_number} — dues left intact for manual review"
            ),
        )
        await db.commit()
        return
    pays = (
        (
            await db.execute(
                select(FeePayment)
                .filter(FeePayment.receipt_id == receipt.id)
                .order_by(FeePayment.fee_schedule_id)
            )
        )
        .scalars()
        .all()
    )
    for pay in pays:
        sched = (
            (
                await db.execute(
                    select(FeeSchedule)
                    .filter(FeeSchedule.id == pay.fee_schedule_id)
                    .with_for_update()
                )
            )
            .scalars()
            .first()
        )
        if sched is None:
            continue
        sched.amount_paid = max(Decimal("0"), sched.amount_paid - pay.amount_allocated)
        sched.status = (
            "Paid"
            if sched.amount_paid >= sched.net_due_amount
            else ("Partial" if sched.amount_paid > 0 else "Pending")
        )
        db.add(sched)
    receipt.status = "Refunded"
    db.add(receipt)
    await record_audit(
        db,
        action="fee.refund.recorded",
        school_id=school.id,
        entity_type="FeeReceipt",
        entity_id=receipt.id,
        summary=f"Refund {refund_id} reversed receipt {receipt.receipt_number}",
    )
    await db.commit()


async def reconcile_intents(db: AsyncSession, school: School) -> dict:
    """Settle this school's stuck intents (one reconcile run's loop).

    Intents older than 15 minutes still pending/created (max 50, oldest
    first): paid-at-Razorpay orders settle through :func:`record_online_payment`
    (idempotent, each isolated in a SAVEPOINT so one bad intent can't poison
    the run); orders unpaid after 24h expire. Returns the per-intent outcome
    report (``settled`` / ``expired`` / ``still_pending`` / ``errors``); the
    caller owns the run audit row and the final commit for expiry flags.
    """
    client = get_client(school.razorpay_key_id, school.razorpay_key_secret)
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
    rows = (
        (
            await db.execute(
                select(PaymentIntent)
                .filter(
                    PaymentIntent.school_id == school.id,
                    PaymentIntent.status.in_(["pending", "created"]),
                    PaymentIntent.created_at < cutoff,
                )
                .order_by(PaymentIntent.created_at)
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    report = {"settled": [], "expired": [], "still_pending": [], "errors": []}
    for intent in rows:
        try:
            if not intent.razorpay_order_id:
                intent.status = "expired"
                db.add(intent)
                report["expired"].append(str(intent.id))
                continue
            order = await fetch_order(client, intent.razorpay_order_id)
            if order.get("status") == "paid":
                pays = await fetch_order_payments(client, intent.razorpay_order_id)
                captured_list = [p for p in pays if p.get("status") == "captured"]
                if not captured_list:
                    report["still_pending"].append(str(intent.id))
                    continue
                if len(captured_list) > 1:
                    # Double-charge at the gateway: only one payment settles
                    # these dues, so every extra capture is money collected
                    # but unbooked unless someone refunds it. Fail visible.
                    await record_audit(
                        db,
                        action="fee.reconcile.multiple_captured",
                        school_id=school.id,
                        entity_type="PaymentIntent",
                        entity_id=intent.id,
                        summary=(
                            f"Order {intent.razorpay_order_id} has "
                            f"{len(captured_list)} captured payments "
                            f"({', '.join(p.get('id', '?') for p in captured_list)}); "
                            "settling the first, others need manual refund"
                        ),
                    )
                captured = captured_list[0]
                # Isolate this settle in a SAVEPOINT: record_online_payment
                # flushes the receipt BEFORE every allocation validates, so a
                # mid-settle failure (e.g. dues changed since initiate) must
                # roll back THIS intent only. Without this, the loop's final
                # commit would persist a phantom receipt with partial
                # allocations. On success the recorder commits internally,
                # which releases the savepoint (hence the is_active guards).
                savepoint = await db.begin_nested()
                try:
                    receipt = await record_online_payment(
                        db, school, intent.razorpay_order_id, captured["id"]
                    )
                except Exception:
                    if savepoint.is_active:
                        await savepoint.rollback()
                    raise
                if savepoint.is_active:
                    await savepoint.commit()
                report["settled"].append(
                    {"intent": str(intent.id), "receipt": receipt.receipt_number}
                )
            elif intent.created_at < datetime.now(timezone.utc) - timedelta(hours=24):
                intent.status = "expired"
                db.add(intent)
                report["expired"].append(str(intent.id))
            else:
                report["still_pending"].append(str(intent.id))
        except HTTPException as e:
            report["errors"].append({"intent": str(intent.id), "detail": e.detail})
        except Exception as e:  # noqa: BLE001 — one bad row must not stop the run
            logger.exception("Reconciliation failed for intent %s", intent.id)
            report["errors"].append({"intent": str(intent.id), "detail": str(e)[:120]})
    return report
