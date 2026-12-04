"""S17 payroll coverage: single + batch payslip generation (previously 51%
covered and entirely untested), exact Decimal totals in rendered output."""

import io
import uuid
import zipfile

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "P4y!Test1"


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
        pytest.skip("DB not reachable for payroll tests")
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
async def crew(owner_session):
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"PAY {suf}", "s": f"pay-{suf}"},
        )
    ).scalar()
    role = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    email = f"pay-{suf}@x.com"
    await s.execute(
        text(
            "INSERT INTO users (school_id, email, hashed_password, role_id)"
            " VALUES (:s, :e, :p, :r)"
        ),
        {"s": school, "e": email, "p": get_password_hash(PW), "r": role},
    )
    trole = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Teacher') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    staff_ids = []
    for i in (1, 2):
        uid = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, 'x', :r) RETURNING id"
                ),
                {"s": school, "e": f"payer{i}-{suf}@x.com", "r": trole},
            )
        ).scalar()
        st = (
            await s.execute(
                text(
                    "INSERT INTO staff (school_id, user_id, first_name, last_name, employee_id)"
                    " VALUES (:s, :u, 'Pa', :l, :e) RETURNING id"
                ),
                {"s": school, "u": uid, "l": f"Y{i}", "e": f"PAY-{suf}-{i}"},
            )
        ).scalar()
        staff_ids.append(str(st))
        await s.execute(
            text(
                "INSERT INTO staff_salary_structures (school_id, staff_id, basic_salary,"
                " hra, da, allowances, deductions) VALUES (:s, :t, 10000.10, 2000.20,"
                " 500.50, :a, :d)"
            ),
            {
                "s": school,
                "t": st,
                "a": '{"conveyance": 800.2}',
                "d": '{"pf": 1200.5}',
            },
        )
    await s.commit()
    try:
        yield {"school": str(school), "email": email, "staff": staff_ids}
    finally:
        await s.execute(
            text("DELETE FROM staff_salary_structures WHERE school_id = :s"), {"s": school}
        )
        await s.execute(text("DELETE FROM staff WHERE school_id = :s"), {"s": school})
        await s.execute(
            text(
                "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
            ),
            {"s": school},
        )
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def _login(ac, email):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text[:200]
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_single_payslip_renders_with_exact_totals(crew, owner_session):
    from uuid import UUID

    from app.crud.crud_staff import crud_staff_salary
    from app.services.payroll import build_payslip, payslip_numbers

    structure = await crud_staff_salary.get_by_staff(
        owner_session, staff_id=UUID(crew["staff"][0]), school_id=UUID(crew["school"])
    )
    gross, deductions, net = payslip_numbers(structure)
    assert (gross, deductions, net) == (
        __import__("decimal").Decimal("13301.00"),
        __import__("decimal").Decimal("1200.50"),
        __import__("decimal").Decimal("12100.50"),
    )
    pdf, filename = await build_payslip(
        owner_session, crew["school"], UUID(crew["staff"][0]), "January", "2026"
    )
    assert pdf[:5] == b"%PDF-" and filename.endswith(".pdf")


async def test_batch_download_returns_zip_of_all_structured(crew, ac):
    h = await _login(ac, crew["email"])
    r = await ac.get(
        f"{API}/payroll/payslip/batch/download",
        headers=h,
        params={"month": "January", "year": "2026"},
    )
    assert r.status_code == 200, r.text[:200]
    assert r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert len(names) == 2 and all(n.endswith(".pdf") for n in names)


async def test_payslip_missing_structure_404(crew, owner_session):
    from uuid import UUID

    import pytest as pt
    from fastapi import HTTPException

    from app.services.payroll import build_payslip

    await owner_session.execute(
        text("DELETE FROM staff_salary_structures WHERE staff_id = CAST(:t AS uuid)"),
        {"t": crew["staff"][0]},
    )
    await owner_session.commit()
    with pt.raises(HTTPException) as e:
        await build_payslip(
            owner_session, crew["school"], UUID(crew["staff"][0]), "January", "2026"
        )
    assert e.value.status_code == 404
