"""S09 document security: Pillow image verification, EXIF stripping, SVG
hardening, public-asset cleanup, moderation quarantine, and the staff
document delete endpoint (previously missing)."""

import io
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app
from app.utils import cloudinary as cu

API = settings.API_V1_STR


def _png_with_exif() -> bytes:
    from PIL import Image

    img = Image.new("RGB", (8, 8), color="red")
    exif = Image.Exif()
    exif[271] = "TestMake"  # Make tag -> written into the eXIf chunk
    buf = io.BytesIO()
    img.save(buf, format="PNG", exif=exif)
    return buf.getvalue()


def _jpeg_with_exif() -> bytes:
    from PIL import Image

    img = Image.new("RGB", (8, 8), color="blue")
    exif = Image.Exif()
    exif[271] = "TestMake"
    exif[272] = "TestModel"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def test_validate_strips_exif_and_keeps_pixels():
    from PIL import Image

    for name, raw in (("a.png", _png_with_exif()), ("a.jpg", _jpeg_with_exif())):
        safe, ext, out = cu.validate_upload(name, raw, allowed_exts={".png", ".jpg"})
        assert ext == "." + name.rsplit(".", 1)[1]
        assert b"TestMake" not in out  # metadata gone...
        with Image.open(io.BytesIO(out)) as im:
            assert im.size == (8, 8)  # ...pixels intact
    assert b"eXIf" not in cu.validate_upload("a.png", _png_with_exif(), allowed_exts={".png"})[2]


def test_validate_rejects_corrupt_images():
    import pytest
    from fastapi import HTTPException

    good = _png_with_exif()
    with pytest.raises(HTTPException):
        cu.validate_upload("a.png", good[:40], allowed_exts={".png"})  # truncated
    with pytest.raises(HTTPException):
        cu.validate_upload("a.jpg", b"\xff\xd8\xff" + b"garbage" * 50, allowed_exts={".jpg"})


def test_gif_passes_through_byte_identical():
    from PIL import Image

    frames = [Image.new("RGB", (4, 4), color=c) for c in ("red", "green")]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], loop=0)
    raw = buf.getvalue()
    _, ext, out = cu.validate_upload("a.gif", raw, allowed_exts={".gif"})
    assert ext == ".gif" and out == raw  # frames preserved, no re-encode


def test_svg_hardening():
    import pytest
    from fastapi import HTTPException

    kw = {"allowed_exts": {".svg"}}
    ok = b'<svg xmlns="http://www.w3.org/2000/svg"><circle r="1"/></svg>'
    assert cu.validate_upload("a.svg", ok, **kw)[1] == ".svg"
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b'<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>'
    )
    with pytest.raises(HTTPException):
        cu.validate_upload("a.svg", evil, **kw)
    with pytest.raises(HTTPException):
        cu.validate_upload("a.svg", b"not xml at all", **kw)
    with pytest.raises(HTTPException):
        cu.validate_upload("a.svg", b"<html><body>x</body></html>", **kw)


def test_destroy_public_asset_parsing(monkeypatch):
    seen = []
    monkeypatch.setattr(
        cu.cloudinary.uploader,
        "destroy",
        lambda pid, **kw: seen.append((pid, kw)) or {"result": "ok"},
    )
    assert (
        cu.destroy_public_asset(
            "https://res.cloudinary.com/demo/image/upload/v1750/school_erp/s1/branding/logo.png"
        )
        is True
    )
    assert seen[0][0] == "school_erp/s1/branding/logo"
    assert seen[0][1].get("invalidate") is True
    assert cu.destroy_public_asset("https://res.cloudinary.com/d/image/upload/x.jpg?w=1") is True
    assert cu.destroy_public_asset("https://other-cdn.test/x.png") is False
    assert cu.destroy_public_asset("") is False
    assert cu.destroy_public_asset("not a url") is False


async def test_moderation_matrix(monkeypatch):
    import cloudinary.api

    calls = []

    def fake_resource(public_id, **kw):
        calls.append((public_id, kw.get("resource_type")))
        kind = fake_resource.mode
        if kind == "raise":
            raise Exception("boom")
        if kind == "raw_only" and kw.get("resource_type") == "image":
            raise Exception("not found here")
        return {"moderation": fake_resource.statuses}

    fake_resource.mode = "ok"
    fake_resource.statuses = [{"status": "approved"}]
    monkeypatch.setattr(cloudinary.api, "resource", fake_resource)
    monkeypatch.setattr(settings, "CLOUDINARY_MODERATION", "metadefender")

    assert await cu.moderation_verdict("doc_abc.pdf") == "approved"
    fake_resource.statuses = [{"status": "pending"}]
    assert await cu.moderation_verdict("doc_abc.pdf") == "pending"
    fake_resource.statuses = [{"status": "approved"}, {"status": "rejected"}]
    assert await cu.moderation_verdict("doc_abc.pdf") == "rejected"  # worst wins
    fake_resource.statuses = []
    assert await cu.moderation_verdict("doc_abc.pdf") == "unknown"
    fake_resource.mode = "raise"
    assert await cu.moderation_verdict("doc_abc.pdf") == "unknown"  # fail-open, logged
    # Falls through resource-type buckets to raw.
    fake_resource.mode = "raw_only"
    fake_resource.statuses = [{"status": "approved"}]
    assert await cu.moderation_verdict("doc_abc.pdf") == "approved"
    assert [c[1] for c in calls[-2:]] == ["image", "raw"]


async def test_quarantine_gate_inert_without_addon(monkeypatch):
    import cloudinary.api

    monkeypatch.setattr(settings, "CLOUDINARY_MODERATION", None)
    called = []
    monkeypatch.setattr(
        cloudinary.api, "resource", lambda *a, **k: called.append(1) or {"moderation": []}
    )
    await cu.require_moderation_clear("anything.pdf")  # must not raise...
    assert called == []  # ...and must not touch the network


async def test_quarantine_gate_blocks(monkeypatch):
    import pytest
    from fastapi import HTTPException

    async def fake_verdict(key):
        return fake_verdict.mode

    fake_verdict.mode = "rejected"
    monkeypatch.setattr(cu, "moderation_verdict", fake_verdict)
    monkeypatch.setattr(settings, "CLOUDINARY_MODERATION", "metadefender")
    with pytest.raises(HTTPException) as e:
        await cu.require_moderation_clear("x.pdf")
    assert e.value.status_code == 403
    fake_verdict.mode = "pending"
    with pytest.raises(HTTPException) as e:
        await cu.require_moderation_clear("x.pdf")
    assert e.value.status_code == 409
    fake_verdict.mode = "approved"
    await cu.require_moderation_clear("x.pdf")
    fake_verdict.mode = "unknown"
    await cu.require_moderation_clear("x.pdf")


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
        pytest.skip("DB not reachable for S09 endpoint tests")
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
async def doc(owner_session):
    """School + admin/teacher users, one staffer with one stored document."""
    from app.core.security import get_password_hash

    s = owner_session
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"DOC {suf}", "s": f"doc-{suf}"},
        )
    ).scalar()
    roles = {}
    for rname in ("School Admin", "Teacher"):
        roles[rname] = (
            await s.execute(
                text("INSERT INTO roles (school_id, name) VALUES (:s, :n) RETURNING id"),
                {"s": school, "n": rname},
            )
        ).scalar()
    users = {}
    for tag, role, pw in (("adm", "School Admin", "D0c!Admin"), ("tch", "Teacher", "D0c!Teach")):
        users[tag] = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {
                    "s": school,
                    "e": f"{tag}-{suf}@x.com",
                    "p": get_password_hash(pw),
                    "r": roles[role],
                },
            )
        ).scalar()
    staff = (
        await s.execute(
            text(
                "INSERT INTO staff (school_id, user_id, first_name, last_name, employee_id)"
                " VALUES (:s, :u, 'Do', 'Cument', :e) RETURNING id"
            ),
            {"s": school, "u": users["tch"], "e": f"DOC-{suf}"},
        )
    ).scalar()
    docrow = (
        await s.execute(
            text(
                "INSERT INTO staff_documents (school_id, staff_id, document_type,"
                " document_url, storage_key) VALUES (:s, :t, 'PAN Card',"
                " 'https://cdn.test/pan.pdf', :k) RETURNING id"
            ),
            {"s": school, "t": staff, "k": f"doc_{suf}.pdf"},
        )
    ).scalar()
    await s.commit()
    try:
        yield {
            "school": str(school),
            "adm": f"adm-{suf}@x.com",
            "tch": f"tch-{suf}@x.com",
            "staff": str(staff),
            "doc": str(docrow),
        }
    finally:
        await s.execute(
            text("DELETE FROM staff_documents WHERE staff_id = CAST(:t AS uuid)"), {"t": str(staff)}
        )
        await s.execute(text("DELETE FROM staff WHERE id = CAST(:t AS uuid)"), {"t": str(staff)})
        await s.execute(
            text("DELETE FROM refresh_tokens WHERE user_id IN (:a, :t)"),
            {"a": users["adm"], "t": users["tch"]},
        )
        await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
        await s.commit()


async def _login(ac, email, pw):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_staff_document_delete(doc, ac, owner_session, monkeypatch):
    import app.api.v1.endpoints.staff as staffmod

    destroyed = []
    monkeypatch.setattr(staffmod, "destroy_asset", lambda k: destroyed.append(k) or True)
    h_tch = await _login(ac, doc["tch"], "D0c!Teach")
    assert (
        await ac.delete(f"{API}/staff/{doc['staff']}/documents/{doc['doc']}", headers=h_tch)
    ).status_code == 403
    h_adm = await _login(ac, doc["adm"], "D0c!Admin")
    assert (
        await ac.delete(f"{API}/staff/{uuid.uuid4()}/documents/{doc['doc']}", headers=h_adm)
    ).status_code == 404
    r = await ac.delete(f"{API}/staff/{doc['staff']}/documents/{doc['doc']}", headers=h_adm)
    assert r.status_code == 200, r.text
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM staff_documents WHERE id = CAST(:d AS uuid)"),
            {"d": doc["doc"]},
        )
    ).scalar()
    assert n == 0 and destroyed and destroyed[0].endswith(".pdf")


async def test_logo_replace_strips_exif_and_cleans_old(doc, ac, owner_session, monkeypatch):
    import app.api.v1.endpoints.settings as settingsmod

    uploaded = []
    monkeypatch.setattr(
        settingsmod,
        "upload_file",
        lambda content, folder: uploaded.append(content)
        or "https://res.cloudinary.com/demo/image/upload/v1/school_erp/x/branding/newlogo.png",
    )
    destroyed = []
    monkeypatch.setattr(settingsmod, "destroy_public_asset", lambda u: destroyed.append(u) or True)
    await owner_session.execute(
        text("UPDATE schools SET logo_url = :u WHERE subdomain LIKE 'doc-%'"),
        {"u": "https://res.cloudinary.com/demo/image/upload/v0/school_erp/x/branding/oldlogo.png"},
    )
    await owner_session.commit()
    h_adm = await _login(ac, doc["adm"], "D0c!Admin")
    r = await ac.post(
        f"{API}/settings/logo",
        headers=h_adm,
        files={"file": ("logo.png", _png_with_exif(), "image/png")},
    )
    assert r.status_code == 200, r.text
    assert b"TestMake" not in uploaded[0]  # EXIF stripped before storage
    assert destroyed == [
        "https://res.cloudinary.com/demo/image/upload/v0/school_erp/x/branding/oldlogo.png"
    ]


async def test_quarantined_download_blocked(doc, ac, monkeypatch):
    import app.api.v1.endpoints.staff as staffmod

    async def fake_gate(key):
        from fastapi import HTTPException

        raise HTTPException(status_code=403, detail="flagged")

    monkeypatch.setattr(staffmod, "require_moderation_clear", fake_gate)
    monkeypatch.setattr(settings, "CLOUDINARY_MODERATION", "metadefender")
    h_tch = await _login(ac, doc["tch"], "D0c!Teach")
    r = await ac.get(f"{API}/staff/{doc['staff']}/documents/{doc['doc']}/download", headers=h_tch)
    assert r.status_code == 403, r.text
