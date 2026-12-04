"""Payment-correctness acceptance tests (G08): exact money, concurrent
settlement, refunds, failed payments, and reconciliation. DB-backed; the
Razorpay SDK is fully mocked (no production payments possible)."""

import asyncio
import json
import uuid
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "Pay!Correct1"


async def _reachable(uri: str) -> bool:
    eng = create_async_engine(uri)
    try:
        async with eng.connect() as c:
            await c.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
    finally:
        await eng.dispose()


@pytest_asyncio.fixture
async def owner_session():
    uri = settings.async_database_uri
    if not await _reachable(uri):
        pytest.skip("DB not reachable for payment-correctness tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def ac():
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=True
    ) as client:
        yield client
    await app_engine.dispose()


@pytest_asyncio.fixture
async def pay(owner_session):
    """School (Razorpay-configured) + admin + 2 students + one 199.99 due each."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, razorpay_enabled, razorpay_key_id,"
                " razorpay_key_secret, razorpay_webhook_secret)"
                " VALUES (:n, :s, TRUE, 'rzp_test_x', 'testsecret', 'whsecret') RETURNING id"
            ),
            {"n": f"PAY {suf}", "s": f"pay-{suf}"},
        )
    ).scalar()
    roles = {}
    for rname in ("School Admin", "Student"):
        roles[rname] = (
            await s.execute(
                text("INSERT INTO roles (school_id, name) VALUES (:s, :n) RETURNING id"),
                {"s": school, "n": rname},
            )
        ).scalar()

    async def user(tag, role):
        return (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {
                    "s": school,
                    "e": f"{tag}-{suf}@x.com",
                    "p": get_password_hash(PW),
                    "r": roles[role],
                },
            )
        ).scalar()

    await user("pa", "School Admin")
    u_s1, u_s2 = await user("ps1", "Student"), await user("ps2", "Student")
    ay = (
        await s.execute(
            text(
                "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
                " VALUES (:s, 'PAY', '2026-04-01', '2027-03-31', TRUE) RETURNING id"
            ),
            {"s": school},
        )
    ).scalar()
    students, schedules = {}, {}
    for tag, uid in (("s1", u_s1), ("s2", u_s2)):
        p = (
            await s.execute(
                text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": school}
            )
        ).scalar()
        st = (
            await s.execute(
                text(
                    "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                    " first_name, last_name, dob) VALUES (:s, :u, :p, :a, 'P', :t, '2015-01-01')"
                    " RETURNING id"
                ),
                {"s": school, "u": uid, "p": p, "a": f"PAY-{tag}-{suf}", "t": tag},
            )
        ).scalar()
        sch = (
            await s.execute(
                text(
                    "INSERT INTO fee_schedules (school_id, student_id, academic_year_id,"
                    " due_date, base_amount, concession_amount, net_due_amount, amount_paid,"
                    " status) VALUES (:s, :st, :ay, :d, 199.99, 0, 199.99, 0, 'Pending')"
                    " RETURNING id"
                ),
                {"s": school, "st": st, "ay": ay, "d": date(2026, 5, 1)},
            )
        ).scalar()
        students[tag], schedules[tag] = str(st), str(sch)
    await s.commit()
    try:
        yield {
            "school": str(school),
            "sub": f"pay-{suf}",
            "admin": f"pa-{suf}@x.com",
            "s1": f"ps1-{suf}@x.com",
            "s2": f"ps2-{suf}@x.com",
            "students": students,
            "schedules": schedules,
        }
    finally:
        await s.execute(text("DELETE FROM fee_payments WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM payment_intents WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_receipts WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_schedules WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(
            text(
                "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
            ),
            {"s": school},
        )
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM academic_years WHERE id = :a"), {"a": ay})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


def _mock_rzp(
    monkeypatch,
    *,
    order_id="order_1",
    notes=None,
    payment_status="captured",
    payment_amount=19999,
    order_status="paid",
    payments=None,
    sig_valid=True,
):
    client = MagicMock()
    client.utility.verify_webhook_signature = (
        MagicMock(return_value=None)
        if sig_valid
        else MagicMock(side_effect=Exception("bad signature"))
    )
    client.utility.verify_payment_signature = MagicMock(return_value=None)
    client.order.fetch = MagicMock(
        return_value={"id": order_id, "notes": notes or {}, "status": order_status}
    )
    client.order.create = MagicMock(return_value={"id": order_id, "status": "created"})
    client.order.payments = MagicMock(
        return_value={"items": payments if payments is not None else []}
    )
    client.payment.fetch = MagicMock(
        # Real payment.fetch always includes order_id + currency; required by
        # the order-binding (S01-PAY-F7) and currency (S01-PAY-F10) checks.
        return_value={
            "status": payment_status,
            "amount": payment_amount,
            "order_id": order_id,
            "currency": "INR",
        }
    )
    monkeypatch.setattr("app.api.v1.endpoints.fees.get_client", lambda k, s: client)
    monkeypatch.setattr("app.services.payments.get_client", lambda k, s: client)
    return client


async def _login(ac, email):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _notes(pay, tag="s1"):
    return {
        "school_id": pay["school"],
        "student_id": pay["students"][tag],
        "intent": json.dumps([{"fee_schedule_id": pay["schedules"][tag], "amount": "199.99"}]),
    }


def _captured_event(order_id, payment_id, paise):
    return {
        "event": "payment.captured",
        "payload": {
            "payment": {"entity": {"id": payment_id, "order_id": order_id, "amount": paise}}
        },
    }


async def _receipt_count(owner_session, payment_id):
    await owner_session.rollback()
    return (
        await owner_session.execute(
            text("SELECT count(*) FROM fee_receipts WHERE transaction_reference = :p"),
            {"p": payment_id},
        )
    ).scalar()


async def test_exact_money_settlement(pay, ac, owner_session, monkeypatch):
    # 199.99 INR (19999 paise — the classic float trap: 19.999*1000-style
    # truncation) settles to the exact paise, no float anywhere.
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text
    row = (
        (
            await owner_session.execute(
                text("SELECT total_amount FROM fee_receipts WHERE transaction_reference = :p"),
                {"p": pid},
            )
        )
        .mappings()
        .first()
    )
    assert Decimal(row["total_amount"]) == Decimal("199.99")
    sched = (
        (
            await owner_session.execute(
                text("SELECT amount_paid, status FROM fee_schedules WHERE id = CAST(:i AS uuid)"),
                {"i": pay["schedules"]["s1"]},
            )
        )
        .mappings()
        .first()
    )
    assert Decimal(sched["amount_paid"]) == Decimal("199.99") and sched["status"] == "Paid"


async def test_concurrent_webhook_and_verify_single_receipt(pay, ac, owner_session, monkeypatch):
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    h = await _login(ac, pay["s1"])
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    hook = ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    browser = ac.post(
        f"{API}/fees/payments/online/verify",
        headers=h,
        json={
            "razorpay_order_id": "order_1",
            "razorpay_payment_id": pid,
            "razorpay_signature": "sig",
        },
    )
    r1, r2 = await asyncio.gather(hook, browser)
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    assert await _receipt_count(owner_session, pid) == 1


async def test_unauthorized_payment_attempts_fail(pay, ac, owner_session, monkeypatch):
    _mock_rzp(monkeypatch, notes=_notes(pay))
    h2 = await _login(ac, pay["s2"])
    # Student 2 cannot initiate for student 1's dues...
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h2,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 403, r.text
    # ...and anonymous callers can't verify or reconcile.
    assert (
        await ac.post(
            f"{API}/fees/payments/online/verify",
            json={"razorpay_order_id": "o", "razorpay_payment_id": "p", "razorpay_signature": "s"},
        )
    ).status_code == 401
    assert (await ac.post(f"{API}/fees/payments/online/reconcile")).status_code == 401


async def test_verify_enforces_order_ownership(pay, ac, owner_session, monkeypatch):
    """S01-PAY-F6: a student can verify only their own order — student 2
    presenting student 1's valid triple gets 403, not a receipt."""
    _mock_rzp(monkeypatch, notes=_notes(pay, "s1"), payment_amount=19999)
    h1 = await _login(ac, pay["s1"])
    h2 = await _login(ac, pay["s2"])
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    triple = {
        "razorpay_order_id": "order_1",
        "razorpay_payment_id": pid,
        "razorpay_signature": "sig",
    }
    r = await ac.post(f"{API}/fees/payments/online/verify", headers=h2, json=triple)
    assert r.status_code == 403, r.text
    assert await _receipt_count(owner_session, pid) == 0
    r = await ac.post(f"{API}/fees/payments/online/verify", headers=h1, json=triple)
    assert r.status_code == 200, r.text
    assert await _receipt_count(owner_session, pid) == 1


async def test_settle_rejects_payment_bound_to_another_order(pay, ac, owner_session, monkeypatch):
    """S01-PAY-F7: a captured payment whose order_id differs from the order
    being settled is rejected loudly (400) instead of settling the dues."""
    client = _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    client.payment.fetch = MagicMock(
        return_value={
            "status": "captured",
            "amount": 19999,
            "order_id": "order_OTHER",
            "currency": "INR",
        }
    )
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 400, r.text
    assert "does not belong to this order" in r.text
    assert await _receipt_count(owner_session, pid) == 0


async def test_get_captured_paise_currency_matrix():
    """S01-PAY-F10 unit matrix: INR settles, explicit non-INR is a permanent
    400, missing currency is an unverifiable 502."""
    from fastapi import HTTPException

    from app.utils import razorpay as rz

    async def run(payment):
        client = MagicMock()
        client.payment.fetch = MagicMock(return_value=payment)
        return await rz.get_captured_paise(client, "pay_x", expected_order_id="order_1")

    assert (
        await run({"status": "captured", "amount": 19999, "order_id": "order_1", "currency": "INR"})
        == 19999
    )
    try:
        await run({"status": "captured", "amount": 19999, "order_id": "order_1", "currency": "USD"})
    except HTTPException as e:
        assert e.status_code == 400 and "USD" in e.detail
    else:
        raise AssertionError("non-INR payment must be rejected")
    try:
        await run({"status": "captured", "amount": 19999, "order_id": "order_1"})
    except HTTPException as e:
        assert e.status_code == 502
    else:
        raise AssertionError("currency-less payment must be unverifiable")


async def test_settle_rejects_non_inr_payment(pay, ac, owner_session, monkeypatch):
    """S01-PAY-F10: a captured non-INR payment never settles INR dues."""
    client = _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    client.payment.fetch = MagicMock(
        return_value={
            "status": "captured",
            "amount": 19999,
            "order_id": "order_1",
            "currency": "USD",
        }
    )
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 400, r.text
    assert "not INR" in r.text
    assert await _receipt_count(owner_session, pid) == 0


async def test_settle_surplus_captured_flagged_in_audit(pay, ac, owner_session, monkeypatch):
    """S01-PAY-F3: captured > allocated books the allocation and flags the
    surplus in the audit summary instead of losing it."""
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=25000)
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 25000)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text
    assert await _receipt_count(owner_session, pid) == 1
    await owner_session.rollback()
    summary = (
        await owner_session.execute(
            text(
                "SELECT summary FROM audit_logs WHERE school_id = CAST(:s AS uuid)"
                " AND action = 'fee.online_payment.recorded' ORDER BY created_at DESC LIMIT 1"
            ),
            {"s": pay["school"]},
        )
    ).scalar()
    assert "SURPLUS" in summary and "25000p" in summary and "19999p" in summary, summary


async def test_reconcile_flags_multiple_captured(pay, ac, owner_session, monkeypatch):
    """S01-PAY-F5: two captured payments for one order settle once and raise a
    multiple_captured audit flag for the unbooked extra."""
    h = await _login(ac, pay["admin"])
    pid1, pid2 = f"pay_{uuid.uuid4().hex[:10]}", f"pay_{uuid.uuid4().hex[:10]}"
    _mock_rzp(
        monkeypatch,
        notes=_notes(pay),
        payment_amount=19999,
        payments=[
            {"id": pid1, "status": "captured", "amount": 19999},
            {"id": pid2, "status": "captured", "amount": 19999},
        ],
    )
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    await owner_session.execute(
        text(
            "UPDATE payment_intents SET created_at = now() - interval '1 hour'"
            " WHERE razorpay_order_id = 'order_1'"
        )
    )
    await owner_session.commit()
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["settled"]) == 1
    assert await _receipt_count(owner_session, pid1) == 1
    assert await _receipt_count(owner_session, pid2) == 0
    await owner_session.rollback()
    n = (
        await owner_session.execute(
            text(
                "SELECT count(*) FROM audit_logs WHERE school_id = CAST(:s AS uuid)"
                " AND action = 'fee.reconcile.multiple_captured'"
            ),
            {"s": pay["school"]},
        )
    ).scalar()
    assert n == 1, "double-charge must leave exactly one audit flag"


async def test_refund_reverses_dues_idempotently(pay, ac, owner_session, monkeypatch):
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text
    # Full refund (19999p == receipt total) reverses dues.
    refund_body = json.dumps(
        {
            "event": "refund.processed",
            "payload": {"refund": {"entity": {"id": "rf_1", "payment_id": pid, "amount": 19999}}},
        }
    )
    url = f"{API}/fees/payments/online/webhook/{pay['school']}"
    assert (
        await ac.post(url, content=refund_body, headers={"X-Razorpay-Signature": "ok"})
    ).status_code == 200
    assert (
        await ac.post(url, content=refund_body, headers={"X-Razorpay-Signature": "ok"})
    ).status_code == 200
    await owner_session.rollback()
    st = (
        await owner_session.execute(
            text("SELECT status FROM fee_receipts WHERE transaction_reference = :p"), {"p": pid}
        )
    ).scalar()
    sched = (
        (
            await owner_session.execute(
                text("SELECT amount_paid, status FROM fee_schedules WHERE id = CAST(:i AS uuid)"),
                {"i": pay["schedules"]["s1"]},
            )
        )
        .mappings()
        .first()
    )
    assert st == "Refunded"
    assert Decimal(sched["amount_paid"]) == Decimal("0") and sched["status"] == "Pending"


async def test_concurrent_refunds_reverse_dues_once(pay, ac, owner_session, monkeypatch):
    """S01-PAY-F4: two simultaneous refund events for one payment reverse the
    dues exactly once (receipt row-locked; the loser no-ops).

    Drives record_refund directly on separate engines: same-process HTTP
    pairs were observed to serialize end-to-end (no overlap), which cannot
    exercise the race."""
    from app.models.school import School
    from app.services.payments import record_refund

    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text

    async def one():
        eng = create_async_engine(settings.async_database_uri)
        S = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
        async with S() as s:
            school = await s.get(School, pay["school"])
            await record_refund(s, school, pid, "rf_1", 19999)
        await eng.dispose()

    await asyncio.gather(one(), one())
    await owner_session.rollback()
    sched = (
        (
            await owner_session.execute(
                text("SELECT amount_paid, status FROM fee_schedules WHERE id = CAST(:i AS uuid)"),
                {"i": pay["schedules"]["s1"]},
            )
        )
        .mappings()
        .first()
    )
    # Settled 199.99 then reversed exactly once: back to 0/Pending, never negative.
    assert Decimal(sched["amount_paid"]) == Decimal("0") and sched["status"] == "Pending"
    # The loser must no-op BEFORE writing: exactly one reversal audit row.
    n = (
        await owner_session.execute(
            text(
                "SELECT count(*) FROM audit_logs a JOIN fee_receipts r"
                " ON r.id = CAST(a.entity_id AS uuid)"
                " WHERE a.action = 'fee.refund.recorded' AND r.transaction_reference = :p"
            ),
            {"p": pid},
        )
    ).scalar()
    assert n == 1


async def test_refund_created_ignored_and_partial_leaves_dues(pay, ac, owner_session, monkeypatch):
    """M3: refund.created never reverses (money hasn't moved); a partial
    refund.processed is audit-logged for manual review, dues left intact."""
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    url = f"{API}/fees/payments/online/webhook/{pay['school']}"
    r = await ac.post(
        url,
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text
    r = await ac.post(
        url,
        content=json.dumps(
            {
                "event": "refund.created",
                "payload": {
                    "refund": {"entity": {"id": "rf_c", "payment_id": pid, "amount": 19999}}
                },
            }
        ),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200 and r.json()["status"] == "ignored", r.text
    r = await ac.post(
        url,
        content=json.dumps(
            {
                "event": "refund.processed",
                "payload": {"refund": {"entity": {"id": "rf_p", "payment_id": pid, "amount": 100}}},
            }
        ),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text
    await owner_session.rollback()
    row = (
        (
            await owner_session.execute(
                text(
                    "SELECT r.status, s.amount_paid FROM fee_receipts r"
                    " JOIN fee_schedules s ON s.id = CAST(:i AS uuid)"
                    " WHERE r.transaction_reference = :p"
                ),
                {"p": pid, "i": pay["schedules"]["s1"]},
            )
        )
        .mappings()
        .first()
    )
    assert row["status"] == "Success" and Decimal(row["amount_paid"]) == Decimal("199.99")
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE action = 'fee.refund.partial_skipped'"),
        )
    ).scalar()
    assert n == 1


async def test_failed_attempt_does_not_poison_retry(pay, ac, owner_session, monkeypatch):
    """M2: payment.failed is attempt-level — the payer's retry on the same
    order must still settle (captured money always settles). The failed
    attempt is audit-logged; the intent is never terminally failed by it."""
    h = await _login(ac, pay["admin"])
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    # Initiate through the API so a durable intent exists.
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["order"]["id"] == "order_1"
    url = f"{API}/fees/payments/online/webhook/{pay['school']}"
    failed = json.dumps(
        {
            "event": "payment.failed",
            "payload": {"payment": {"entity": {"id": "pay_f", "order_id": "order_1"}}},
        }
    )
    assert (
        await ac.post(url, content=failed, headers={"X-Razorpay-Signature": "ok"})
    ).status_code == 200
    # The retry's captured event settles normally — no stuck money.
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        url,
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text
    assert await _receipt_count(owner_session, pid) == 1
    await owner_session.rollback()
    st = (
        await owner_session.execute(
            text(
                "SELECT status FROM payment_intents WHERE school_id = CAST(:s AS uuid)"
                " AND razorpay_order_id = 'order_1'"
            ),
            {"s": pay["school"]},
        )
    ).scalar()
    assert st == "settled"
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE action = 'fee.payment.attempt_failed'"),
        )
    ).scalar()
    assert n == 1


async def test_webhook_ignored_garbage_and_missing_fields(pay, ac, monkeypatch):
    url = f"{API}/fees/payments/online/webhook/{pay['school']}"
    _mock_rzp(monkeypatch, notes=_notes(pay))
    # Unhandled event kinds are acked (no Razorpay retry storm).
    r = await ac.post(
        url,
        content=json.dumps({"event": "order.created", "payload": {}}),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200 and r.json()["status"] == "ignored", r.text
    # Garbage body.
    r = await ac.post(url, content="not-json{{", headers={"X-Razorpay-Signature": "ok"})
    assert r.status_code == 400, r.text
    # Missing order/payment fields (valid signature, empty entity).
    r = await ac.post(
        url,
        content=json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {}}}}),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 400, r.text


async def test_webhook_rejects_malformed_intents(pay, ac, owner_session, monkeypatch):
    url = f"{API}/fees/payments/online/webhook/{pay['school']}"
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    # Order notes missing the intent.
    _mock_rzp(monkeypatch, notes={"school_id": pay["school"]}, payment_amount=19999)
    r = await ac.post(
        url,
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 400, r.text
    # Order notes stamped for a DIFFERENT school.
    other = str(uuid.uuid4())
    _mock_rzp(
        monkeypatch,
        notes={"school_id": other, "student_id": pay["students"]["s1"], "intent": "[]"},
        payment_amount=19999,
    )
    r = await ac.post(
        url,
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 400, r.text
    assert await _receipt_count(owner_session, pid) == 0


async def test_initiate_failure_marks_intent_failed(pay, ac, owner_session, monkeypatch):
    from unittest.mock import MagicMock

    h = await _login(ac, pay["s1"])
    client = MagicMock()
    client.order.create = MagicMock(side_effect=Exception("gateway down"))
    monkeypatch.setattr("app.api.v1.endpoints.fees.get_client", lambda k, s: client)
    monkeypatch.setattr("app.services.payments.get_client", lambda k, s: client)
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 502, r.text
    await owner_session.rollback()
    st = (
        await owner_session.execute(
            text(
                "SELECT status FROM payment_intents WHERE school_id = CAST(:s AS uuid)"
                " ORDER BY created_at DESC LIMIT 1"
            ),
            {"s": pay["school"]},
        )
    ).scalar()
    assert st == "failed"


async def test_verify_signature_mismatch_and_refund_unknown(pay, ac, owner_session, monkeypatch):
    from unittest.mock import MagicMock

    client = MagicMock()
    client.utility.verify_payment_signature = MagicMock(side_effect=Exception("bad"))
    monkeypatch.setattr("app.api.v1.endpoints.fees.get_client", lambda k, s: client)
    monkeypatch.setattr("app.services.payments.get_client", lambda k, s: client)
    h = await _login(ac, pay["s1"])
    r = await ac.post(
        f"{API}/fees/payments/online/verify",
        headers=h,
        json={"razorpay_order_id": "o", "razorpay_payment_id": "p", "razorpay_signature": "bad"},
    )
    assert r.status_code == 400, r.text
    # Refund for an unknown payment: acknowledged, nothing reversed.
    _mock_rzp(monkeypatch, notes=_notes(pay))
    body = json.dumps(
        {
            "event": "refund.processed",
            "payload": {"refund": {"entity": {"id": "rf_x", "payment_id": "pay_unknown"}}},
        }
    )
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=body,
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text


async def test_initiate_validates_allocations(pay, ac, monkeypatch):
    h = await _login(ac, pay["s1"])
    _mock_rzp(monkeypatch, notes=_notes(pay))
    base = {"student_id": pay["students"]["s1"]}
    # No allocations (schema-level 422).
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={**base, "amount": "199.99", "allocations": []},
    )
    assert r.status_code == 422, r.text
    # Negative amount / allocation (H3).
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            **base,
            "amount": "-5.00",
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "-5.00"}],
        },
    )
    assert r.status_code == 422, r.text
    # Unknown schedule id.
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            **base,
            "amount": "199.99",
            "allocations": [{"fee_schedule_id": str(uuid.uuid4()), "amount": "199.99"}],
        },
    )
    assert r.status_code == 400, r.text
    # Allocations must sum to the amount.
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            **base,
            "amount": "199.99",
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "1.00"}],
        },
    )
    assert r.status_code == 400, r.text
    # s1 may not initiate a payment against s2's dues.
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "student_id": pay["students"]["s2"],
            "amount": "199.99",
            "allocations": [{"fee_schedule_id": pay["schedules"]["s2"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 403, r.text


async def test_double_initiate_replays_same_order(pay, ac, owner_session, monkeypatch):
    """M6: retrying an identical initiate (double-click) replays the in-flight
    order instead of creating a duplicate — one gateway order, one intent."""
    h = await _login(ac, pay["s1"])
    client = _mock_rzp(monkeypatch, notes=_notes(pay))
    body = {
        "amount": "199.99",
        "student_id": pay["students"]["s1"],
        "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
    }
    r1 = await ac.post(f"{API}/fees/payments/online/initiate", headers=h, json=body)
    r2 = await ac.post(f"{API}/fees/payments/online/initiate", headers=h, json=body)
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    assert r1.json()["data"]["order"]["id"] == r2.json()["data"]["order"]["id"]
    assert client.order.create.call_count == 1
    await owner_session.rollback()
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM payment_intents WHERE school_id = CAST(:s AS uuid)"),
            {"s": pay["school"]},
        )
    ).scalar()
    assert n == 1


async def test_initiate_rejects_over_remaining_due(pay, ac, monkeypatch):
    """M6: initiating more than the schedule's remaining due fails fast at
    initiate time, not after capture."""
    admin = await _login(ac, pay["admin"])
    r = await ac.post(
        f"{API}/fees/payments/offline",
        headers=admin,
        json={
            "student_id": pay["students"]["s1"],
            "payment_mode": "Cash",
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "100.00"}],
        },
    )
    assert r.status_code == 200, r.text
    h = await _login(ac, pay["s1"])
    _mock_rzp(monkeypatch, notes=_notes(pay))
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 400, r.text


async def test_reconcile_handles_broken_and_orphan_intents(pay, ac, owner_session, monkeypatch):
    from unittest.mock import MagicMock

    h = await _login(ac, pay["admin"])
    # Orphan intent (never reached the gateway) -> expired, no gateway call.
    await owner_session.execute(
        text(
            "INSERT INTO payment_intents (school_id, student_id, amount_paise, allocations,"
            " status) VALUES (CAST(:s AS uuid), CAST(:st AS uuid), 1000,"
            " '[]', 'pending')"
        ),
        {"s": pay["school"], "st": pay["students"]["s1"]},
    )
    await owner_session.commit()
    client = MagicMock()
    client.order.create = MagicMock(return_value={"id": "order_9", "status": "created"})
    client.order.fetch = MagicMock(side_effect=Exception("gateway timeout"))
    monkeypatch.setattr("app.api.v1.endpoints.fees.get_client", lambda k, s: client)
    monkeypatch.setattr("app.services.payments.get_client", lambda k, s: client)
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    # Age both intents past the 15-minute reconcile cutoff.
    await owner_session.execute(
        text(
            "UPDATE payment_intents SET created_at = now() - interval '1 hour'"
            " WHERE school_id = CAST(:s AS uuid) AND status IN ('pending','created')"
        ),
        {"s": pay["school"]},
    )
    await owner_session.commit()
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert len(data["expired"]) == 1  # the orphan
    assert len(data["errors"]) == 1  # gateway timeout on order_9, run not aborted


async def test_reconcile_pending_and_expired(pay, ac, owner_session, monkeypatch):
    h = await _login(ac, pay["admin"])
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999, order_status="attempted")
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    # Unpaid + recent -> still pending; unpaid + ancient -> expired.
    await owner_session.execute(
        text(
            "UPDATE payment_intents SET created_at = now() - interval '1 hour'"
            " WHERE razorpay_order_id = 'order_1' AND school_id = CAST(:s AS uuid)"
        ),
        {"s": pay["school"]},
    )
    await owner_session.commit()
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["still_pending"]) == 1
    await owner_session.execute(
        text(
            "UPDATE payment_intents SET created_at = now() - interval '2 days'"
            " WHERE razorpay_order_id = 'order_1' AND school_id = CAST(:s AS uuid)"
        ),
        {"s": pay["school"]},
    )
    await owner_session.commit()
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert len(r.json()["data"]["expired"]) == 1


async def test_reconcile_failure_leaves_no_phantom_receipt(pay, ac, owner_session, monkeypatch):
    """H1: dues fully paid offline after initiate, then reconcile finds the
    order paid at the gateway. The settle must fail cleanly (errors entry) —
    no phantom receipt, no double-credited schedules."""
    h = await _login(ac, pay["admin"])
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    # Dues change under the intent: an offline payment clears the schedule.
    r = await ac.post(
        f"{API}/fees/payments/offline",
        headers=h,
        json={
            "student_id": pay["students"]["s1"],
            "payment_mode": "Cash",
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    await owner_session.execute(
        text(
            "UPDATE payment_intents SET created_at = now() - interval '1 hour'"
            " WHERE school_id = CAST(:s AS uuid)"
        ),
        {"s": pay["school"]},
    )
    await owner_session.commit()
    pid = "pay_phantom1"
    client = MagicMock()
    client.utility.verify_webhook_signature = MagicMock(return_value=None)
    client.order.fetch = MagicMock(
        return_value={"id": "order_1", "notes": _notes(pay), "status": "paid"}
    )
    client.order.payments = MagicMock(return_value={"items": [{"id": pid, "status": "captured"}]})
    # Full-fidelity mock (order_id + currency): without order_id the settle
    # fails at the F7 binding check and this test never exercises the
    # dues-changed savepoint path it exists for.
    client.payment.fetch = MagicMock(
        return_value={
            "status": "captured",
            "amount": 19999,
            "order_id": "order_1",
            "currency": "INR",
        }
    )
    monkeypatch.setattr("app.api.v1.endpoints.fees.get_client", lambda k, s: client)
    monkeypatch.setattr("app.services.payments.get_client", lambda k, s: client)
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert r.status_code == 200, r.text
    errors = r.json()["data"]["errors"]
    assert len(errors) == 1
    # Must fail at dues validation (past binding + currency), not earlier.
    assert "dues may have changed" in errors[0]["detail"], errors
    assert await _receipt_count(owner_session, pid) == 0
    await owner_session.rollback()
    paid = (
        await owner_session.execute(
            text("SELECT amount_paid FROM fee_schedules WHERE id = CAST(:i AS uuid)"),
            {"i": pay["schedules"]["s1"]},
        )
    ).scalar()
    assert paid == Decimal("199.99")  # offline payment only, settled once


async def test_reconcile_settles_missed_webhook(pay, ac, owner_session, monkeypatch):
    h = await _login(ac, pay["admin"])
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    _mock_rzp(
        monkeypatch,
        notes=_notes(pay),
        payment_amount=19999,
        payments=[{"id": pid, "status": "captured", "amount": 19999}],
    )
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    # Age the intent past the 15-minute window, then reconcile (no webhook ever came).
    await owner_session.execute(
        text(
            "UPDATE payment_intents SET created_at = now() - interval '1 hour' WHERE razorpay_order_id = 'order_1'"
        )
    )
    await owner_session.commit()
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["settled"]) == 1
    assert await _receipt_count(owner_session, pid) == 1
    # Second run finds nothing to do.
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert r.json()["data"]["settled"] == []


async def test_duplicate_receipt_reference_rejected_by_db(pay, owner_session):
    """S01 payments-F1: the DB unique backstop (0007) rejects a second receipt
    with the same (school_id, transaction_reference)."""
    import pytest
    from sqlalchemy.exc import IntegrityError

    s = owner_session
    base = {
        "s": pay["school"],
        "st": pay["students"]["s1"],
        "mode": "Razorpay",
        "ref": f"DUP-{uuid.uuid4().hex[:8]}",
    }
    await s.execute(
        text(
            "INSERT INTO fee_receipts (school_id, student_id, receipt_number,"
            " total_amount, payment_mode, transaction_reference)"
            " VALUES (:s, :st, :n, 199.99, :mode, :ref)"
        ),
        {**base, "n": f"RCPT-A-{uuid.uuid4().hex[:8]}"},
    )
    await s.commit()
    with pytest.raises(IntegrityError):
        await s.execute(
            text(
                "INSERT INTO fee_receipts (school_id, student_id, receipt_number,"
                " total_amount, payment_mode, transaction_reference)"
                " VALUES (:s, :st, :n, 199.99, :mode, :ref)"
            ),
            {**base, "n": f"RCPT-B-{uuid.uuid4().hex[:8]}"},
        )
        await s.commit()
    await s.rollback()


async def test_concurrent_adhoc_dues_bill_once(pay, owner_session):
    """S01 payments-F9: two concurrent identical ad-hoc dues yield one row —
    the loser of the unique-index race returns the winner's due."""
    from app.crud.crud_fees import create_adhoc_due

    # Same label for both racers: fix one label up front.
    label = f"RACE-{uuid.uuid4().hex[:8]}"

    async def attempt_fixed():
        eng = create_async_engine(settings.async_database_uri)
        S = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
        async with S() as s:
            due = await create_adhoc_due(s, pay["school"], pay["students"]["s1"], 500, label)
            await s.commit()
            return str(due.id)

    a, b = await asyncio.gather(attempt_fixed(), attempt_fixed())
    assert a == b
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM fee_schedules WHERE school_id = :s AND label = :l"),
            {"s": pay["school"], "l": label},
        )
    ).scalar()
    assert n == 1


async def test_webhook_malformed_and_empty_intent_400(pay, ac, owner_session, monkeypatch):
    """S17: corrupt or allocation-less order notes fail closed (400), with no
    receipt and no dues movement."""
    from unittest.mock import MagicMock

    client = _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    for bad_intent, pid in (
        ("not-json{{{", f"pay_{uuid.uuid4().hex[:10]}"),
        ("[]", f"pay_{uuid.uuid4().hex[:10]}"),
    ):
        client.order.fetch = MagicMock(
            return_value={
                "id": "order_1",
                "status": "paid",
                "notes": {"school": pay["school"], "intent": bad_intent},
            }
        )
        r = await ac.post(
            f"{API}/fees/payments/online/webhook/{pay['school']}",
            content=json.dumps(_captured_event("order_1", pid, 19999)),
            headers={"X-Razorpay-Signature": "ok"},
        )
        assert r.status_code == 400, (bad_intent, r.text)
        assert await _receipt_count(owner_session, pid) == 0


async def test_resettle_returns_existing_receipt(pay, ac, owner_session, monkeypatch):
    """S17: settling an already-settled intent returns the original receipt
    (idempotent) instead of crediting dues twice."""
    from sqlalchemy.future import select

    from app.models.school import School
    from app.services.payments import record_online_payment

    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 200, r.text
    first = (
        await owner_session.execute(
            text("SELECT id FROM fee_receipts WHERE transaction_reference = :p"), {"p": pid}
        )
    ).scalar()
    school = (
        (await owner_session.execute(select(School).filter(School.id == pay["school"])))
        .scalars()
        .first()
    )
    again = await record_online_payment(owner_session, school, "order_1", pid)
    assert str(again.id) == str(first)
    assert await _receipt_count(owner_session, pid) == 1
    paid = (
        await owner_session.execute(
            text("SELECT amount_paid FROM fee_schedules WHERE id = CAST(:i AS uuid)"),
            {"i": pay["schedules"]["s1"]},
        )
    ).scalar()
    assert paid == Decimal("199.99")  # credited once, not twice


async def test_offline_duplicate_reference_idempotent(pay, ac, owner_session):
    """S17: two concurrent offline posts with one transaction reference yield
    one receipt; the race loser receives the winner (200), not a 400 that a
    teller would retry into a double charge."""
    body = {
        "student_id": pay["students"]["s1"],
        "payment_mode": "Cash",
        "transaction_reference": f"DUP-{uuid.uuid4().hex[:8]}",
        "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
    }
    h = await _login(ac, pay["admin"])
    r1, r2 = await asyncio.gather(
        ac.post(f"{API}/fees/payments/offline", headers=h, json=body),
        ac.post(f"{API}/fees/payments/offline", headers=h, json=body),
    )
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert r1.json()["data"]["id"] == r2.json()["data"]["id"]
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM fee_receipts WHERE transaction_reference = :r"),
            {"r": body["transaction_reference"]},
        )
    ).scalar()
    assert n == 1
    paid = (
        await owner_session.execute(
            text("SELECT amount_paid FROM fee_schedules WHERE id = CAST(:i AS uuid)"),
            {"i": pay["schedules"]["s1"]},
        )
    ).scalar()
    assert paid == Decimal("199.99")


async def test_gateway_errors_map_to_502(pay, ac, owner_session, monkeypatch):
    """S17: Razorpay SDK failures surface as retriable 502s, never 500s."""
    from unittest.mock import MagicMock

    client = _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    pid = f"pay_{uuid.uuid4().hex[:10]}"
    client.order.fetch = MagicMock(side_effect=Exception("gateway down"))
    r = await ac.post(
        f"{API}/fees/payments/online/webhook/{pay['school']}",
        content=json.dumps(_captured_event("order_1", pid, 19999)),
        headers={"X-Razorpay-Signature": "ok"},
    )
    assert r.status_code == 502, r.text
    assert await _receipt_count(owner_session, pid) == 0


async def test_reconcile_marks_unpaid_intent_pending(pay, ac, owner_session, monkeypatch):
    """S17: an intent whose order never paid lands in still_pending (and an
    intent row that vanished mid-run lands in errors, not a crash)."""
    h = await _login(ac, pay["admin"])
    _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    r = await ac.post(
        f"{API}/fees/payments/online/initiate",
        headers=h,
        json={
            "amount": "199.99",
            "student_id": pay["students"]["s1"],
            "allocations": [{"fee_schedule_id": pay["schedules"]["s1"], "amount": "199.99"}],
        },
    )
    assert r.status_code == 200, r.text
    await owner_session.execute(
        text(
            "UPDATE payment_intents SET created_at = now() - interval '1 hour',"
            " razorpay_order_id = 'order_unpaid'"
            " WHERE razorpay_order_id = 'order_1'"
        )
    )
    await owner_session.commit()
    from unittest.mock import MagicMock

    client = _mock_rzp(monkeypatch, notes=_notes(pay), payment_amount=19999)
    client.order.fetch = MagicMock(return_value={"id": "order_unpaid", "status": "created"})
    r = await ac.post(f"{API}/fees/payments/online/reconcile", headers=h)
    assert r.status_code == 200, r.text
    assert len(r.json()["data"]["still_pending"]) == 1
    assert r.json()["data"]["settled"] == []
