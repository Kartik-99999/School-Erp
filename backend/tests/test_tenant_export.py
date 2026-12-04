"""Tenant data-export tests (G20): own-tenant JSON portability, secret
exclusion, per-export audit, role gate, and cross-tenant isolation."""

import json
import uuid
from datetime import date

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "Exp0rt!Pass"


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
        pytest.skip("DB not reachable for export tests")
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
async def two(owner_session):
    """Two schools; school A has an admin, a student user, and one student
    with an encrypted Aadhaar; school B has just an admin (isolation canary)."""
    from app.core.security import get_password_hash
    from app.models.students import Student

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    out = {}

    async def school(tag, with_student):
        sch = (
            await s.execute(
                text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
                {"n": f"EX {suf}-{tag}", "s": f"ex-{suf}-{tag}"},
            )
        ).scalar()
        r_admin = (
            await s.execute(
                text(
                    "INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"
                ),
                {"s": sch},
            )
        ).scalar()
        (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {"s": sch, "e": f"exa-{suf}-{tag}@x.com", "p": get_password_hash(PW), "r": r_admin},
            )
        ).scalar()
        d = {"school": sch, "admin": f"exa-{suf}-{tag}@x.com"}
        if with_student:
            r_stu = (
                await s.execute(
                    text("INSERT INTO roles (school_id, name) VALUES (:s, 'Student') RETURNING id"),
                    {"s": sch},
                )
            ).scalar()
            u = (
                await s.execute(
                    text(
                        "INSERT INTO users (school_id, email, hashed_password, role_id)"
                        " VALUES (:s, :e, :p, :r) RETURNING id"
                    ),
                    {"s": sch, "e": f"exs-{suf}@x.com", "p": get_password_hash(PW), "r": r_stu},
                )
            ).scalar()
            par = (
                await s.execute(
                    text(
                        "INSERT INTO parents (school_id, father_aadhaar) VALUES (:s, :f)"
                        " RETURNING id"
                    ),
                    {"s": sch, "f": "4321-8765-0987"},
                )
            ).scalar()
            st = Student(
                school_id=sch,
                user_id=u,
                parent_id=par,
                admission_number=f"EX-{suf}",
                first_name="Ex",
                last_name="Port",
                dob=date(2015, 1, 1),
                aadhaar_no="1234-5678-9012",
            )
            s.add(st)
            await s.flush()
            d.update({"student_user": f"exs-{suf}@x.com", "student": str(st.id)})
        return d

    out["a"] = await school("a", True)
    out["b"] = await school("b", False)
    await s.commit()
    try:
        yield out
    finally:
        for tag in ("a", "b"):
            sch = out[tag]["school"]
            await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": sch})
            await s.execute(
                text(
                    "DELETE FROM refresh_tokens WHERE user_id IN "
                    "(SELECT id FROM users WHERE school_id = :s)"
                ),
                {"s": sch},
            )
            await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": sch})
            await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": sch})
        await s.commit()


async def _login(ac, email):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_export_shape_secrets_and_audit(two, ac, owner_session):
    h = await _login(ac, two["a"]["admin"])
    r = await ac.get(f"{API}/schools/export", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert set(data) == {
        "school",
        "roles",
        "users",
        "parents",
        "students",
        "student_medical",
        "staff",
        "fee_schedules",
        "fee_receipts",
    }
    assert len(data["students"]) == 1
    assert data["students"][0]["aadhaar_no"] == "1234-5678-9012"  # ported decrypted
    assert data["parents"][0]["father_aadhaar"] == "4321-8765-0987"  # S08: same rule
    assert len(data["users"]) == 2
    # No secrets anywhere in the payload.
    blob = json.dumps(data)
    for banned in (
        "hashed_password",
        "razorpay_key_secret",
        "webhook_secret",
        "totp",
        "recovery_code",
        "refresh_token",
        "token_version",
    ):
        assert banned not in blob
    # Cross-tenant isolation: school B's admin is absent.
    assert two["b"]["admin"] not in blob
    # Audited with counts, no PII.
    await owner_session.rollback()
    row = (
        (
            await owner_session.execute(
                text(
                    "SELECT action, summary FROM audit_logs WHERE school_id = :s"
                    " AND action = 'school.data_exported'"
                ),
                {"s": two["a"]["school"]},
            )
        )
        .mappings()
        .first()
    )
    assert row and "students=1" in row["summary"] and "1234" not in row["summary"]


async def test_export_forbidden_for_student(two, ac):
    h = await _login(ac, two["a"]["student_user"])
    r = await ac.get(f"{API}/schools/export", headers=h)
    assert r.status_code == 403, r.text
