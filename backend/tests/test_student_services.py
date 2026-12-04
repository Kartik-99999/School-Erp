"""Student service tests (G10/G15): bulk promotion and CSV import run
through the extracted service module with identical behavior."""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app

API = settings.API_V1_STR
PW = "Svc!Pass12"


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
        pytest.skip("DB not reachable for student-service tests")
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
async def svc(owner_session):
    """School + admin + year + class A(section A1)/class B(section B1) + student in A."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"SV {suf}", "s": f"svc-{suf}"},
        )
    ).scalar()
    r_admin = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    r_stu = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Student') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": school, "e": f"sv-{suf}@x.com", "p": get_password_hash(PW), "r": r_admin},
        )
    ).scalar()
    ay = (
        await s.execute(
            text(
                "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
                " VALUES (:s, 'SV', '2026-04-01', '2027-03-31', TRUE) RETURNING id"
            ),
            {"s": school},
        )
    ).scalar()
    cls_a = (
        await s.execute(
            text("INSERT INTO classes (school_id, name) VALUES (:s, 'A') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    sec_a = (
        await s.execute(
            text(
                "INSERT INTO sections (school_id, class_id, name)"
                " VALUES (:s, :c, 'A1') RETURNING id"
            ),
            {"s": school, "c": cls_a},
        )
    ).scalar()
    cls_b = (
        await s.execute(
            text("INSERT INTO classes (school_id, name) VALUES (:s, 'B') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    sec_b = (
        await s.execute(
            text(
                "INSERT INTO sections (school_id, class_id, name)"
                " VALUES (:s, :c, 'B1') RETURNING id"
            ),
            {"s": school, "c": cls_b},
        )
    ).scalar()
    u = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": school, "e": f"s1-{suf}@x.com", "p": get_password_hash(PW), "r": r_stu},
        )
    ).scalar()
    par = (
        await s.execute(
            text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": school}
        )
    ).scalar()
    stu = (
        await s.execute(
            text(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob, current_class_id, current_section_id,"
                " academic_year_id) VALUES (:s, :u, :p, :a, 'S', 'V', '2015-01-01',"
                " :c, :sc, :ay) RETURNING id"
            ),
            {"s": school, "u": u, "p": par, "a": f"SV-{suf}", "c": cls_a, "sc": sec_a, "ay": ay},
        )
    ).scalar()
    await s.commit()
    try:
        yield {
            "school": school,
            "email": f"sv-{suf}@x.com",
            "ay": str(ay),
            "class_a": str(cls_a),
            "class_b": str(cls_b),
            "sec_b": str(sec_b),
            "student": str(stu),
            "suf": suf,
        }
    finally:
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": school})
        await s.execute(
            text(
                "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
            ),
            {"s": school},
        )
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM sections WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM classes WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM academic_years WHERE id = :a"), {"a": ay})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def _admin(ac, email):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_bulk_promote_moves_students(svc, ac, owner_session):
    h = await _admin(ac, svc["email"])
    r = await ac.post(
        f"{API}/students/promote",
        headers=h,
        json={
            "student_ids": [svc["student"]],
            "next_class_id": svc["class_b"],
            "next_section_id": svc["sec_b"],
            "academic_year_id": svc["ay"],
        },
    )
    assert r.status_code == 200, r.text
    await owner_session.rollback()
    row = (
        (
            await owner_session.execute(
                text(
                    "SELECT current_class_id, current_section_id FROM students WHERE id = CAST(:i AS uuid)"
                ),
                {"i": svc["student"]},
            )
        )
        .mappings()
        .first()
    )
    assert str(row["current_class_id"]) == svc["class_b"]
    assert str(row["current_section_id"]) == svc["sec_b"]


async def test_csv_import_admits_and_reports(svc, ac, owner_session):
    h = await _admin(ac, svc["email"])
    csv = (
        "first_name,last_name,dob,gender,class_name,section_name,father_name,father_phone\n"
        "Imp,Orted,2016-02-02,Female,B,B1,Fa Pa,99999\n"
        ",Broken,not-a-date,,,,,\n"
    )
    r = await ac.post(
        f"{API}/students/bulk-import",
        headers=h,
        files={"file": ("import.csv", csv.encode(), "text/csv")},
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["success_count"] == 1 and data["failed_count"] == 1
    assert data["errors"][0]["row"] == 3
    await owner_session.rollback()
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM students WHERE school_id = :s"), {"s": svc["school"]}
        )
    ).scalar()
    assert n == 2  # fixture student + the imported one


async def test_homework_file_submit_stores_real_upload(svc, ac, owner_session, monkeypatch):
    """G21: homework submit uploads the actual file (validated, private
    storage) instead of recording a mock URL; empty submits 400.

    S01-H1: file uploads persist the storage key (NOT the unsigned hint URL)
    and are served via signed download URLs with ownership checks."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = svc["suf"]
    sch = svc["school"]
    r_teach = (
        await s.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'Teacher') RETURNING id"),
            {"s": sch},
        )
    ).scalar()
    tu = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": sch, "e": f"t-{suf}@x.com", "p": get_password_hash(PW), "r": r_teach},
        )
    ).scalar()
    staff = (
        await s.execute(
            text(
                "INSERT INTO staff (school_id, user_id, first_name, last_name)"
                " VALUES (:s, :u, 'T', 'E') RETURNING id"
            ),
            {"s": sch, "u": tu},
        )
    ).scalar()
    subj = (
        await s.execute(
            text("INSERT INTO subjects (school_id, name) VALUES (:s, 'HwSub') RETURNING id"),
            {"s": sch},
        )
    ).scalar()
    hw = (
        await s.execute(
            text(
                "INSERT INTO homework (school_id, academic_year_id, class_id, section_id,"
                " subject_id, teacher_id, title, due_date)"
                " VALUES (:s, CAST(:ay AS uuid), CAST(:c AS uuid),"
                " (SELECT id FROM sections WHERE school_id = :s LIMIT 1),"
                " :sub, :t, 'HW1', '2026-06-01') RETURNING id"
            ),
            {"s": sch, "ay": svc["ay"], "c": svc["class_a"], "sub": subj, "t": staff},
        )
    ).scalar()
    await s.commit()
    try:
        # Student login for the fixture student.
        r = await ac.post(f"{API}/auth/login", data={"username": f"s1-{suf}@x.com", "password": PW})
        assert r.status_code == 200, r.text
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}
        import app.utils.cloudinary as cloud

        monkeypatch.setattr(
            cloud, "upload_private", lambda content, folder: ("k/hw.txt", "https://cdn/hw.txt")
        )
        # Real file upload path.
        r = await ac.post(
            f"{API}/academics/homework/{hw}/submit",
            headers=h,
            files={"file": ("hw.txt", b"my answers", "text/plain")},
        )
        assert r.status_code == 200, r.text
        await owner_session.rollback()
        row = (
            (
                await owner_session.execute(
                    text(
                        "SELECT id, file_url, storage_key FROM homework_submissions"
                        " WHERE homework_id = :w"
                    ),
                    {"w": hw},
                )
            )
            .mappings()
            .first()
        )
        assert row["storage_key"] == "k/hw.txt"
        assert row["file_url"] is None  # unsigned hint is never persisted
        # Owner downloads via a signed URL.
        monkeypatch.setattr(
            cloud, "signed_download_url", lambda key, expires_in=300: f"https://signed/{key}"
        )
        r = await ac.get(f"{API}/academics/homework/submissions/{row['id']}/download", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["data"] == {"download_url": "https://signed/k/hw.txt", "expires_in": 300}
        # Another student gets 403 on someone else's submission.
        from app.core.security import get_password_hash as _gph

        sch = svc["school"]
        ou = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, (SELECT id FROM roles WHERE school_id = :s AND name = 'Student'))"
                    " RETURNING id"
                ),
                {"s": sch, "e": f"s2-{suf}@x.com", "p": _gph(PW)},
            )
        ).scalar()
        op = (
            await s.execute(
                text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": sch}
            )
        ).scalar()
        await s.execute(
            text(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob) VALUES (:s, :u, :p, :a, 'O', 'T', '2015-01-01')"
            ),
            {"s": sch, "u": ou, "p": op, "a": f"OT-{suf}"},
        )
        await s.commit()
        try:
            r = await ac.post(
                f"{API}/auth/login", data={"username": f"s2-{suf}@x.com", "password": PW}
            )
            assert r.status_code == 200, r.text
            h2 = {"Authorization": f"Bearer {r.json()['access_token']}"}
            r = await ac.get(
                f"{API}/academics/homework/submissions/{row['id']}/download", headers=h2
            )
            assert r.status_code == 403, r.text
        finally:
            await s.execute(text("DELETE FROM students WHERE user_id = :u"), {"u": ou})
            await s.execute(text("DELETE FROM parents WHERE id = :p"), {"p": op})
            await s.execute(
                text(
                    "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE id = :u)"
                ),
                {"u": ou},
            )
            await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": ou})
            await s.commit()
        # Empty submit (no file, no URL) is rejected.
        r = await ac.post(f"{API}/academics/homework/{hw}/submit", headers=h, data={})
        assert r.status_code == 400, r.text
        # Link-based submit still works.
        r = await ac.post(
            f"{API}/academics/homework/{hw}/submit",
            headers=h,
            data={"file_url": "https://docs.example.com/hw"},
        )
        assert r.status_code == 200, r.text
    finally:
        await s.execute(text("DELETE FROM homework_submissions WHERE homework_id = :w"), {"w": hw})
        await s.execute(text("DELETE FROM homework WHERE id = :w"), {"w": hw})
        await s.execute(text("DELETE FROM subjects WHERE id = :b"), {"b": subj})
        await s.execute(text("DELETE FROM staff WHERE id = :t"), {"t": staff})
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": tu})
        await s.execute(text("DELETE FROM roles WHERE id = :r"), {"r": r_teach})
        await s.commit()
