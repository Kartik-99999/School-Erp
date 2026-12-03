"""Fee-admin lifecycle tests (G15): heads -> structures -> bulk dues ->
offline payment -> receipts/dues lists -> receipt HTML/PDF -> structure delete.
DB-backed; exercises the finance endpoints end to end as School Admin."""

import uuid
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "F33!AdminPass"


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
        pytest.skip("DB not reachable for fee-admin tests")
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
async def fin(owner_session):
    """School + admin + class/section/year + one Active student in that class."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"F {suf}", "s": f"fee-{suf}"},
        )
    ).scalar()
    role = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    admin = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": school, "e": f"fa-{suf}@x.com", "p": get_password_hash(PW), "r": role},
        )
    ).scalar()
    ay = (
        await s.execute(
            text(
                "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
                " VALUES (:s, 'FA', '2026-04-01', '2027-03-31', TRUE) RETURNING id"
            ),
            {"s": school},
        )
    ).scalar()
    cls = (
        await s.execute(
            text("INSERT INTO classes (school_id, name) VALUES (:s, 'V') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    p = (
        await s.execute(
            text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": school}
        )
    ).scalar()
    stu = (
        await s.execute(
            text(
                "INSERT INTO students (school_id, parent_id, admission_number, first_name,"
                " last_name, dob, status, current_class_id) VALUES (:s, :p, :a, 'F', 'S',"
                " '2015-01-01', 'Active', :c) RETURNING id"
            ),
            {"s": school, "p": p, "a": f"FEE-{suf}", "c": cls},
        )
    ).scalar()
    await s.commit()
    try:
        yield {
            "school": str(school),
            "email": f"fa-{suf}@x.com",
            "ay": str(ay),
            "class": str(cls),
            "student": str(stu),
        }
    finally:
        await s.execute(text("DELETE FROM fee_payments WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_receipts WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_schedules WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_structures WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM fee_heads WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM classes WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM refresh_tokens WHERE user_id = :u"), {"u": admin})
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": admin})
        await s.execute(text("DELETE FROM roles WHERE id = :r"), {"r": role})
        await s.execute(text("DELETE FROM academic_years WHERE id = :a"), {"a": ay})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def _admin(ac, fin):
    r = await ac.post(f"{API}/auth/login", data={"username": fin["email"], "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_full_fee_lifecycle(fin, ac, owner_session):
    h = await _admin(ac, fin)
    # 0. Fee types catalog (legacy setup view over heads).
    r = await ac.post(
        f"{API}/fees/types", headers=h, json={"name": "Transport", "default_amount": 100.0}
    )
    assert r.status_code == 200, r.text
    types = (await ac.get(f"{API}/fees/types", headers=h)).json()["data"]
    assert [t["name"] for t in types] == ["Transport"]
    # 1. Fee head + structure (Decimal amounts end to end).
    r = await ac.post(f"{API}/fees/heads", headers=h, json={"name": "Tuition"})
    assert r.status_code == 200, r.text
    head = r.json()["data"]["id"]
    heads = (await ac.get(f"{API}/fees/heads", headers=h)).json()["data"]
    assert {x["name"] for x in heads} >= {"Tuition"}
    r = await ac.post(
        f"{API}/fees/structures",
        headers=h,
        json={
            "academic_year_id": fin["ay"],
            "class_id": fin["class"],
            "fee_head_id": head,
            "amount": "199.99",
            "frequency": "Monthly",
        },
    )
    assert r.status_code == 200, r.text
    struct = r.json()["data"]["id"]
    assert r.json()["data"]["amount"] == "199.99"
    # Structure upsert: re-saving updates instead of duplicating.
    r = await ac.post(
        f"{API}/fees/structures",
        headers=h,
        json={
            "academic_year_id": fin["ay"],
            "class_id": fin["class"],
            "fee_head_id": head,
            "amount": "249.99",
            "frequency": "Monthly",
        },
    )
    assert r.status_code == 200 and r.json()["data"]["id"] == struct
    structs = (await ac.get(f"{API}/fees/structures", headers=h)).json()["data"]
    assert len(structs) == 1
    by_class = (await ac.get(f"{API}/fees/structures?class_id={fin['class']}", headers=h)).json()[
        "data"
    ]
    assert len(by_class) == 1
    by_year = (
        await ac.get(f"{API}/fees/structures?academic_year_id={fin["ay"]}", headers=h)
    ).json()["data"]
    assert len(by_year) == 1
    # Concession catalog + assignment.
    r = await ac.post(
        f"{API}/fees/concessions",
        headers=h,
        json={"name": "Sibling", "type": "Percentage", "value": "10.00"},
    )
    assert r.status_code == 200, r.text
    conc = r.json()["data"]["id"]
    r = await ac.post(
        f"{API}/fees/concessions/assign",
        headers=h,
        json={
            "student_id": fin["student"],
            "concession_id": conc,
            "academic_year_id": fin["ay"],
        },
    )
    assert r.status_code == 200, r.text
    r = await ac.put(f"{API}/fees/structures/{struct}", headers=h, json={"amount": "249.99"})
    assert r.status_code == 200, r.text
    # 2. Bulk dues generation for the class.
    r = await ac.post(
        f"{API}/fees/dues/generate",
        headers=h,
        json={"class_id": fin["class"], "academic_year_id": fin["ay"], "due_date": "2026-05-10"},
    )
    assert r.status_code == 200, r.text
    assert "1 due" in r.json()["message"]
    # Re-generating skips already-billed pairs.
    r = await ac.post(
        f"{API}/fees/dues/generate",
        headers=h,
        json={"class_id": fin["class"], "academic_year_id": fin["ay"], "due_date": "2026-05-10"},
    )
    assert "0 due" in r.json()["message"]
    # 3. Dues list shows the schedule (incl. filtered variants).
    dues = (await ac.get(f"{API}/fees/dues", headers=h)).json()["data"]
    assert len(dues) == 1
    sched = dues[0]["id"]
    assert Decimal(dues[0]["net_due_amount"]) == Decimal("224.99")  # 10% sibling concession
    assert (await ac.get(f"{API}/fees/dues?student_id={fin['student']}", headers=h)).json()["data"]
    assert (await ac.get(f"{API}/fees/dues?status=Pending", headers=h)).json()["data"]
    assert (await ac.get(f"{API}/fees/dues?class_id={fin['class']}", headers=h)).json()["data"]
    # Overpaying is rejected (allocations exceed dues).
    r = await ac.post(
        f"{API}/fees/payments/offline",
        headers=h,
        json={
            "student_id": fin["student"],
            "payment_mode": "Cash",
            "allocations": [{"fee_schedule_id": sched, "amount": "999.99"}],
        },
    )
    assert r.status_code == 400, r.text
    # H3: negative allocations are rejected (schema 422) and dues are untouched.
    r = await ac.post(
        f"{API}/fees/payments/offline",
        headers=h,
        json={
            "student_id": fin["student"],
            "payment_mode": "Cash",
            "allocations": [{"fee_schedule_id": sched, "amount": "-10.00"}],
        },
    )
    assert r.status_code == 422, r.text
    dues = (await ac.get(f"{API}/fees/dues", headers=h)).json()["data"]
    assert Decimal(dues[0]["amount_paid"]) == Decimal("0")
    # 4. Offline cash payment settles it exactly.
    r = await ac.post(
        f"{API}/fees/payments/offline",
        headers=h,
        json={
            "student_id": fin["student"],
            "payment_mode": "Cash",
            "transaction_reference": "cash-1",
            "allocations": [{"fee_schedule_id": sched, "amount": "224.99"}],
        },
    )
    assert r.status_code == 200, r.text
    receipt_no = r.json()["data"]["receipt_number"]
    # 5. Receipts list + HTML + PDF all render.
    mine = (await ac.get(f"{API}/fees/receipts?student_id={fin['student']}", headers=h)).json()[
        "data"
    ]
    assert len(mine) >= 1
    receipts = (await ac.get(f"{API}/fees/receipts", headers=h)).json()["data"]
    assert [x["receipt_number"] for x in receipts] == [receipt_no]
    rid = receipts[0]["id"]
    r = await ac.get(f"{API}/fees/receipts/{rid}/html", headers=h)
    assert r.status_code == 200 and receipt_no in r.text
    r = await ac.get(f"{API}/fees/receipts/{rid}/pdf", headers=h)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    # 6. Structure delete is audited and gone.
    r = await ac.delete(f"{API}/fees/structures/{struct}", headers=h)
    assert r.status_code == 200, r.text
    assert (await ac.get(f"{API}/fees/structures", headers=h)).json()["data"] == []
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE action = 'fee.structure.deleted'")
        )
    ).scalar()
    assert n >= 1


async def test_process_payment_rejects_negative_server_side(fin, ac, owner_session):
    """H3 defense-in-depth: even past schema validation (model_construct),
    the shared pipeline refuses zero/negative allocations."""
    from uuid import UUID

    import pytest as _pt

    from app.crud.crud_fees import crud_fee_payment
    from app.schemas.fees import OfflinePaymentCreate, PaymentAllocation

    h = await _admin(ac, fin)
    r = await ac.post(f"{API}/fees/heads", headers=h, json={"name": "Direct"})
    head = r.json()["data"]["id"]
    r = await ac.post(
        f"{API}/fees/structures",
        headers=h,
        json={
            "fee_head_id": head,
            "class_id": fin["class"],
            "academic_year_id": fin["ay"],
            "amount": "100.00",
            "frequency": "One-time",
        },
    )
    assert r.status_code == 200, r.text
    await ac.post(
        f"{API}/fees/dues/generate",
        headers=h,
        json={"class_id": fin["class"], "academic_year_id": fin["ay"], "due_date": "2026-05-10"},
    )
    sched = (await ac.get(f"{API}/fees/dues", headers=h)).json()["data"][0]["id"]
    bad = OfflinePaymentCreate.model_construct(
        student_id=UUID(fin["student"]),
        payment_mode="Cash",
        allocations=[
            PaymentAllocation.model_construct(fee_schedule_id=UUID(sched), amount=Decimal("-1.00"))
        ],
    )
    with _pt.raises(ValueError, match="positive"):
        await crud_fee_payment.process_payment(owner_session, UUID(fin["school"]), bad, None)
    await owner_session.rollback()


async def test_concurrent_dues_generation_bills_once(fin, ac):
    """L5: two concurrent bulk-generates bill each (student, structure, date)
    exactly once (prefetch skip + ON CONFLICT DO NOTHING backstop)."""
    import asyncio

    h = await _admin(ac, fin)
    r = await ac.post(f"{API}/fees/heads", headers=h, json={"name": "Race"})
    head = r.json()["data"]["id"]
    r = await ac.post(
        f"{API}/fees/structures",
        headers=h,
        json={
            "fee_head_id": head,
            "class_id": fin["class"],
            "academic_year_id": fin["ay"],
            "amount": "50.00",
            "frequency": "One-time",
        },
    )
    assert r.status_code == 200, r.text
    body = {
        "class_id": fin["class"],
        "academic_year_id": fin["ay"],
        "due_date": "2026-07-01",
    }

    async def gen():
        return await ac.post(f"{API}/fees/dues/generate", headers=h, json=body)

    r1, r2 = await asyncio.gather(gen(), gen())
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    dues = (await ac.get(f"{API}/fees/dues", headers=h)).json()["data"]
    assert len(dues) == 1
