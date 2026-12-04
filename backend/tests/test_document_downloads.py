"""Document-delivery tests (G06): private uploads, signed downloads with
ownership checks, validation, and asset cleanup. DB-backed; Cloudinary's
network calls are monkeypatched, URL signing is real offline HMAC."""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.jwt import create_access_token
from app.main import app

API = settings.API_V1_STR
PDF = b"%PDF-1.4 fake-pdf-bytes"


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
        pytest.skip("DB not reachable for document-delivery tests")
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
async def docs(owner_session):
    """School + admin/teacher/student/parent + 2 students + private & legacy docs."""
    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"DOC {suf}", "s": f"doc-{suf}"},
        )
    ).scalar()
    roles = {}
    for rname in ("School Admin", "Teacher", "Student", "Parent"):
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
                    " VALUES (:s, :e, 'x', :r) RETURNING id"
                ),
                {"s": school, "e": f"{tag}-{suf}@x.com", "r": roles[role]},
            )
        ).scalar()

    u_admin, u_teach = await user("da", "School Admin"), await user("dt", "Teacher")
    u_s1, u_s2 = await user("ds1", "Student"), await user("ds2", "Student")
    u_p1 = await user("dp1", "Parent")
    p1 = (
        await s.execute(
            text("INSERT INTO parents (school_id, user_id) VALUES (:s, :u) RETURNING id"),
            {"s": school, "u": u_p1},
        )
    ).scalar()
    p2 = (
        await s.execute(
            text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": school}
        )
    ).scalar()

    async def student(tag, uid, pid):
        return (
            await s.execute(
                text(
                    "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                    " first_name, last_name, dob) VALUES (:s, :u, :p, :a, 'D', :t, '2015-01-01')"
                    " RETURNING id"
                ),
                {"s": school, "u": uid, "p": pid, "a": f"DOC-{tag}-{suf}", "t": tag},
            )
        ).scalar()

    s1, s2 = await student("One", u_s1, p1), await student("Two", u_s2, p2)
    staff = (
        await s.execute(
            text(
                "INSERT INTO staff (school_id, user_id, first_name, last_name)"
                " VALUES (:s, :u, 'D', 'T') RETURNING id"
            ),
            {"s": school, "u": u_teach},
        )
    ).scalar()
    priv = (
        await s.execute(
            text(
                "INSERT INTO student_documents (school_id, student_id, document_type,"
                " document_url, storage_key) VALUES (:s, :st, 'ID Proof',"
                " 'https://res.cloudinary.com/x/private/hint', 'sch/priv1.pdf') RETURNING id"
            ),
            {"s": school, "st": s1},
        )
    ).scalar()
    legacy = (
        await s.execute(
            text(
                "INSERT INTO student_documents (school_id, student_id, document_type,"
                " document_url) VALUES (:s, :st, 'Report', 'https://cdn.test/old.pdf')"
                " RETURNING id"
            ),
            {"s": school, "st": s1},
        )
    ).scalar()
    sdoc = (
        await s.execute(
            text(
                "INSERT INTO staff_documents (school_id, staff_id, document_type,"
                " document_url, storage_key) VALUES (:s, :st, 'Resume',"
                " 'https://res.cloudinary.com/x/private/hint2', 'sch/staff1.pdf')"
                " RETURNING id"
            ),
            {"s": school, "st": staff},
        )
    ).scalar()
    await s.commit()
    data = {
        "school": str(school),
        "s1": str(s1),
        "s2": str(s2),
        "staff": str(staff),
        "priv": str(priv),
        "legacy": str(legacy),
        "sdoc": str(sdoc),
    }

    def hdr(uid, role):
        return {
            "Authorization": f"Bearer {create_access_token(subject=str(uid), role=role, school_id=str(school))}"
        }

    data["H"] = {
        "admin": hdr(u_admin, "School Admin"),
        "teacher": hdr(u_teach, "Teacher"),
        "s1": hdr(u_s1, "Student"),
        "s2": hdr(u_s2, "Student"),
        "p1": hdr(u_p1, "Parent"),
    }
    try:
        yield data
    finally:
        await s.execute(text("DELETE FROM student_documents WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM staff_documents WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM staff WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def test_private_download_ownership_and_signed_url(docs, ac):
    H = docs["H"]
    base = f"{API}/students/{docs['s1']}/documents/{docs['priv']}/download"
    r = await ac.get(base, headers=H["s1"])
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert body["expires_in"] == 300
    assert "priv1" in body["download_url"] and "signature=" in body["download_url"]
    assert body["download_url"] != "https://res.cloudinary.com/x/private/hint"
    # Peer student and unrelated parent are refused; admin/teacher/parent pass.
    assert (await ac.get(base, headers=H["s2"])).status_code == 403
    assert (await ac.get(base, headers=H["p1"])).status_code == 200
    assert (await ac.get(base, headers=H["teacher"])).status_code == 200
    assert (await ac.get(base, headers=H["admin"])).status_code == 200


async def test_legacy_download_returns_stored_url(docs, ac):
    H = docs["H"]
    r = await ac.get(
        f"{API}/students/{docs['s1']}/documents/{docs['legacy']}/download", headers=H["s1"]
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"download_url": "https://cdn.test/old.pdf", "expires_in": None}


async def test_staff_download_gated(docs, ac):
    H = docs["H"]
    base = f"{API}/staff/{docs['staff']}/documents/{docs['sdoc']}/download"
    assert (await ac.get(base, headers=H["s1"])).status_code == 403
    r = await ac.get(base, headers=H["teacher"])
    assert r.status_code == 200, r.text
    assert (
        "staff1" in r.json()["data"]["download_url"]
        and "signature=" in r.json()["data"]["download_url"]
    )


async def test_upload_validation_and_private_storage(docs, ac, monkeypatch):
    import app.api.v1.endpoints.students as stmod

    calls = {}

    def fake_private(content, folder):
        calls["folder"] = folder
        return ("sch/new1.pdf", "https://res.cloudinary.com/x/private/new1")

    monkeypatch.setattr(stmod, "upload_private", fake_private)
    H = docs["H"]
    url = f"{API}/students/{docs['s1']}/documents"
    # Rejected before any storage call: bad type, empty, oversized.
    for files, status in (
        ({"file": ("evil.exe", b"MZ", "application/octet-stream")}, 400),
        ({"file": ("empty.pdf", b"", "application/pdf")}, 400),
        ({"file": ("big.pdf", b"%PDF" + b"x" * (16 * 1024 * 1024), "application/pdf")}, 400),
    ):
        r = await ac.post(url, headers=H["admin"], data={"document_type": "ID"}, files=files)
        assert r.status_code == status, (files, r.text)
    assert calls == {}
    # Valid PDF uploads privately and the list exposes a signed download URL.
    r = await ac.post(
        url,
        headers=H["admin"],
        data={"document_type": "ID Proof"},
        files={"file": ("id.pdf", PDF, "application/pdf")},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["download_url"] != "https://res.cloudinary.com/x/private/new1"
    assert calls["folder"] == f"school_{docs['school']}/students"
    rows = (await ac.get(f"{API}/students/{docs['s1']}/documents", headers=H["s1"])).json()["data"]
    mine = [d for d in rows if d["id"] == r.json()["data"]["id"]][0]
    assert "new1" in mine["download_url"] and "signature=" in mine["download_url"]


async def test_delete_destroys_asset(docs, ac, monkeypatch):
    import app.api.v1.endpoints.students as stmod

    destroyed = []
    monkeypatch.setattr(stmod, "destroy_asset", lambda key: destroyed.append(key) or True)
    H = docs["H"]
    r = await ac.delete(f"{API}/students/{docs['s1']}/documents/{docs['priv']}", headers=H["admin"])
    assert r.status_code == 200, r.text
    assert destroyed == ["sch/priv1.pdf"]
