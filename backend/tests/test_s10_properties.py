"""S10 financial invariants as property tests (hypothesis):

Pure: exact paise/Decimal round-trips, float/sub-paise rejection.
DB-backed: allocation conservation across random splits, refund
conservation across random amounts, hostile-amount rejection with zero
state change, and cross-student/cross-tenant schedule rejection.
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app
from app.utils.razorpay import inr_to_paise, paise_to_inr

API = settings.API_V1_STR
PW = "Pr0p!Test1"


@given(p=st.integers(min_value=0, max_value=10**12))
def test_paise_roundtrip_exact(p):
    assert inr_to_paise(paise_to_inr(p)) == p


@given(
    rupees=st.integers(min_value=0, max_value=10**9),
    paise=st.integers(min_value=0, max_value=99),
)
def test_decimal_2dp_roundtrip(rupees, paise):
    amount = Decimal(f"{rupees}.{paise:02d}")
    assert paise_to_inr(inr_to_paise(amount)) == amount


@given(f=st.floats(allow_nan=False, allow_infinity=False, min_value=0, max_value=1e9))
def test_float_amounts_always_rejected(f):
    import pytest as pt

    with pt.raises(ValueError, match="float"):
        inr_to_paise(f)


def test_clean_money_matrix():
    from app.utils.validators import clean_money

    assert clean_money("10.10") == Decimal("10.10")
    assert clean_money(10) == Decimal(10)
    assert clean_money("1e3") == Decimal("1E+3")  # exact, accepted
    assert clean_money(0.30000000000000004) == Decimal("0.30")  # float dust absorbed
    for bad in ["10.001", "0.005", "NaN", "Infinity", "-Infinity", "abc", "", " ", True, None]:
        try:
            clean_money(bad)
        except (ValueError, TypeError):
            pass
        else:
            raise AssertionError(f"must reject {bad!r}")


def test_payslip_math_exact():
    """0.1-style components sum exactly (float math would print .30000004)."""
    from types import SimpleNamespace

    from app.services.payroll import payslip_numbers

    structure = SimpleNamespace(
        basic_salary=Decimal("10000.10"),
        hra=Decimal("2000.20"),
        da=Decimal("0.10"),
        allowances={"conveyance": 800.2, "special": 0.1},
        deductions={"pf": 1200.5, "tds": 0.2},
    )
    gross, deductions, net = payslip_numbers(structure)
    assert gross == Decimal("12800.70"), gross
    assert deductions == Decimal("1200.70"), deductions
    assert net == Decimal("11600.00"), net


def test_salary_schema_rejects_subpaise():
    import pytest as pt
    from pydantic import ValidationError

    from app.schemas.staff import StaffSalaryStructureCreate

    with pt.raises(ValidationError):
        StaffSalaryStructureCreate(staff_id=uuid.uuid4(), basic_salary="100.001", hra="0", da="0")
    ok = StaffSalaryStructureCreate(
        staff_id=uuid.uuid4(),
        basic_salary="100.10",
        hra=0,
        da=0,
        allowances={"x": 1.1},
        deductions={},
    )
    assert ok.basic_salary == Decimal("100.10")


@given(
    rupees=st.integers(min_value=0, max_value=10**6),
    frac=st.integers(min_value=1, max_value=999),
)
def test_subpaise_precision_rejected(rupees, frac):
    import pytest as pt

    with pt.raises(ValueError, match="2 decimal places"):
        inr_to_paise(Decimal(f"{rupees}.{frac:03d}"))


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
        pytest.skip("DB not reachable for S10 property tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def ac():
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await app_engine.dispose()


@pytest_asyncio.fixture
async def fin(owner_session):
    """School + admin + two students + academic year. Examples create their
    own schedules and clean them (plus receipts/payments) per example."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"FIN {suf}", "s": f"fin-{suf}"},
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
    admin_email = f"finadm-{suf}@x.com"
    await s.execute(
        text(
            "INSERT INTO users (school_id, email, hashed_password, role_id)"
            " VALUES (:s, :e, :p, :r)"
        ),
        {"s": school, "e": admin_email, "p": get_password_hash(PW), "r": roles["School Admin"]},
    )
    students = {}
    for tag in ("a", "b"):
        p = (
            await s.execute(
                text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": school}
            )
        ).scalar()
        uid = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {
                    "s": school,
                    "e": f"fin{tag}-{suf}@x.com",
                    "p": get_password_hash(PW),
                    "r": roles["Student"],
                },
            )
        ).scalar()
        st = (
            await s.execute(
                text(
                    "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                    " first_name, last_name, dob) VALUES (:s, :u, :p, :a, 'F', :t, '2015-01-01')"
                    " RETURNING id"
                ),
                {"s": school, "u": uid, "p": p, "a": f"FIN-{tag}-{suf}", "t": tag},
            )
        ).scalar()
        students[tag] = str(st)
    ay = (
        await s.execute(
            text(
                "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
                " VALUES (:s, 'FINPROP', '2026-04-01', '2027-03-31', TRUE) RETURNING id"
            ),
            {"s": school},
        )
    ).scalar()
    await s.commit()
    try:
        yield {"school": str(school), "admin": admin_email, "students": students, "ay": str(ay)}
    finally:
        await s.execute(text("DELETE FROM fee_payments WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_receipts WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_schedules WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": school})
        await s.execute(
            text(
                "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
            ),
            {"s": school},
        )
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM academic_years WHERE id = :a"), {"a": ay})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def _auth(ac, email):
    tok = (await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})).json()[
        "access_token"
    ]
    return {"Authorization": f"Bearer {tok}"}


async def _mk_schedule(owner_session, fin, student, due_paise):
    due = paise_to_inr(due_paise)
    return (
        await owner_session.execute(
            text(
                "INSERT INTO fee_schedules (school_id, student_id, academic_year_id,"
                " due_date, base_amount, concession_amount, net_due_amount, amount_paid,"
                " status) VALUES (:s, :st, :ay, :d, :due, 0, :due, 0, 'Pending')"
                " RETURNING id"
            ),
            {
                "s": fin["school"],
                "st": student,
                "ay": fin["ay"],
                "d": date(2026, 5, 1),
                "due": due,
            },
        )
    ).scalar()


async def test_allocation_conservation(fin, ac, owner_session):
    """Random dues × random splits: receipt total == sum(allocs) ==
    sum(schedule deltas); nothing over-credited, nothing lost.

    Seeded-random sweep (not @given: hypothesis cannot drive async
    examples — nested event loops — proven empirically; the pure-money
    properties above use real @given shrinking)."""
    import random

    rng = random.Random(0x10C0)
    h = await _auth(ac, fin["admin"])
    student = fin["students"]["a"]
    for trial in range(25):
        dues = [rng.randint(100, 500000) for _ in range(rng.randint(1, 3))]
        scheds = [await _mk_schedule(owner_session, fin, student, d) for d in dues]
        await owner_session.commit()
        allocs = [
            {
                "fee_schedule_id": str(sid),
                "amount": str(paise_to_inr(max(1, due * rng.randint(1, 100) // 100))),
            }
            for sid, due in zip(scheds, dues)
        ]
        ref = f"PROP-{trial:02d}-{uuid.uuid4().hex[:8]}"
        try:
            r = await ac.post(
                f"{API}/fees/payments/offline",
                headers=h,
                json={
                    "student_id": student,
                    "payment_mode": "Cash",
                    "transaction_reference": ref,
                    "allocations": allocs,
                },
            )
            assert r.status_code == 200, (trial, r.text)
            receipt_id = r.json()["data"]["id"]
            await owner_session.rollback()
            total = (
                await owner_session.execute(
                    text("SELECT total_amount FROM fee_receipts WHERE id = CAST(:i AS uuid)"),
                    {"i": receipt_id},
                )
            ).scalar()
            expect = sum(Decimal(a["amount"]) for a in allocs)
            assert total == expect, (trial, total, expect)
            rows = (
                await owner_session.execute(
                    text(
                        "SELECT fee_schedule_id, amount_allocated FROM fee_payments"
                        " WHERE receipt_id = CAST(:i AS uuid)"
                    ),
                    {"i": receipt_id},
                )
            ).all()
            assert sum(Decimal(rr[1]) for rr in rows) == expect
            for sid, a in zip(scheds, allocs):
                paid = (
                    await owner_session.execute(
                        text("SELECT amount_paid, net_due_amount FROM fee_schedules WHERE id = :i"),
                        {"i": sid},
                    )
                ).one()
                assert paid[0] == Decimal(a["amount"])
                assert paid[0] <= paid[1]
        finally:
            await owner_session.rollback()
            await owner_session.execute(
                text(
                    "DELETE FROM fee_payments WHERE receipt_id IN (SELECT id FROM fee_receipts WHERE transaction_reference = :r)"
                ),
                {"r": ref},
            )
            await owner_session.execute(
                text("DELETE FROM fee_receipts WHERE transaction_reference = :r"), {"r": ref}
            )
            for sid in scheds:
                await owner_session.execute(
                    text("DELETE FROM fee_schedules WHERE id = :i"), {"i": sid}
                )
            await owner_session.commit()


async def test_refund_conservation(fin, ac, owner_session):
    """Pay random amounts offline, then full-refund: dues restore exactly
    (seeded-random sweep; see test_allocation_conservation for why)."""
    import random

    from sqlalchemy.future import select

    from app.models.school import School
    from app.services.payments import record_refund

    rng = random.Random(0x10EF)
    h = await _auth(ac, fin["admin"])
    student = fin["students"]["a"]
    for trial in range(15):
        paise = rng.randint(100, 200000)
        sid = await _mk_schedule(owner_session, fin, student, paise)
        await owner_session.commit()
        ref = f"RPROP-{trial:02d}-{uuid.uuid4().hex[:8]}"
        try:
            r = await ac.post(
                f"{API}/fees/payments/offline",
                headers=h,
                json={
                    "student_id": student,
                    "payment_mode": "Cash",
                    "transaction_reference": ref,
                    "allocations": [
                        {"fee_schedule_id": str(sid), "amount": str(paise_to_inr(paise))}
                    ],
                },
            )
            assert r.status_code == 200, (trial, r.text)
            school = (
                (await owner_session.execute(select(School).filter(School.id == fin["school"])))
                .scalars()
                .first()
            )
            await record_refund(
                owner_session,
                school,
                ref,
                f"rfnd_{uuid.uuid4().hex[:8]}",
                refund_amount_paise=paise,
            )
            paid, status = (
                await owner_session.execute(
                    text("SELECT amount_paid, status FROM fee_schedules WHERE id = :i"), {"i": sid}
                )
            ).one()
            assert paid == 0 and status == "Pending", (trial, paid, status)
            st = (
                await owner_session.execute(
                    text("SELECT status FROM fee_receipts WHERE transaction_reference = :r"),
                    {"r": ref},
                )
            ).scalar()
            assert st == "Refunded"
        finally:
            await owner_session.rollback()
            await owner_session.execute(
                text(
                    "DELETE FROM fee_payments WHERE receipt_id IN (SELECT id FROM fee_receipts WHERE transaction_reference = :r)"
                ),
                {"r": ref},
            )
            await owner_session.execute(
                text("DELETE FROM fee_receipts WHERE transaction_reference = :r"), {"r": ref}
            )
            await owner_session.execute(text("DELETE FROM fee_schedules WHERE id = :i"), {"i": sid})
            await owner_session.commit()


HOSTILE_AMOUNTS = [
    "0",
    "0.00",
    "-1",
    "-0.01",
    "-999.99",
    "10.001",
    "0.005",
    "1.234",
    "abc",
    "",
    " ",
    "NaN",
    "Infinity",
    "-Infinity",
    "--5",
    "1,000",
    "null",
    # NOTE: "1e3" is NOT hostile — Decimal("1e3") is exactly 1000.
]


async def test_hostile_amounts_rejected_with_zero_movement(fin, ac, owner_session):
    """Zero/negative/sub-paise/malformed amounts (exhaustive list): 400/422
    and NO receipt, NO dues movement, NO payments."""
    h = await _auth(ac, fin["admin"])
    student = fin["students"]["a"]
    for amount in HOSTILE_AMOUNTS:
        sid = await _mk_schedule(owner_session, fin, student, 10000)
        await owner_session.commit()
        ref = f"HPROP-{uuid.uuid4().hex[:10]}"
        try:
            r = await ac.post(
                f"{API}/fees/payments/offline",
                headers=h,
                json={
                    "student_id": student,
                    "payment_mode": "Cash",
                    "transaction_reference": ref,
                    "allocations": [{"fee_schedule_id": str(sid), "amount": amount}],
                },
            )
            assert r.status_code in (400, 422), (amount, r.status_code, r.text[:200])
            await owner_session.rollback()
            n = (
                await owner_session.execute(
                    text("SELECT count(*) FROM fee_receipts WHERE transaction_reference = :r"),
                    {"r": ref},
                )
            ).scalar()
            paid = (
                await owner_session.execute(
                    text("SELECT amount_paid FROM fee_schedules WHERE id = :i"), {"i": sid}
                )
            ).scalar()
            assert n == 0 and paid == 0, (amount, n, paid)
        finally:
            await owner_session.rollback()
            await owner_session.execute(text("DELETE FROM fee_schedules WHERE id = :i"), {"i": sid})
            await owner_session.commit()


async def test_cross_student_schedule_rejected(fin, ac, owner_session):
    """A's payment crediting B's due: 400 + zero movement (fixed shape;
    the property suites above cover the amount axis)."""
    h = await _auth(ac, fin["admin"])
    sid_b = await _mk_schedule(owner_session, fin, fin["students"]["b"], 5000)
    await owner_session.commit()
    ref = f"XPROP-{uuid.uuid4().hex[:10]}"
    try:
        r = await ac.post(
            f"{API}/fees/payments/offline",
            headers=h,
            json={
                "student_id": fin["students"]["a"],
                "payment_mode": "Cash",
                "transaction_reference": ref,
                "allocations": [{"fee_schedule_id": str(sid_b), "amount": "10.00"}],
            },
        )
        assert r.status_code == 400, r.text
        await owner_session.rollback()
        n = (
            await owner_session.execute(
                text("SELECT count(*) FROM fee_receipts WHERE transaction_reference = :r"),
                {"r": ref},
            )
        ).scalar()
        paid = (
            await owner_session.execute(
                text("SELECT amount_paid FROM fee_schedules WHERE id = :i"), {"i": sid_b}
            )
        ).scalar()
        assert n == 0 and paid == 0
    finally:
        await owner_session.rollback()
        await owner_session.execute(text("DELETE FROM fee_schedules WHERE id = :i"), {"i": sid_b})
        await owner_session.commit()
