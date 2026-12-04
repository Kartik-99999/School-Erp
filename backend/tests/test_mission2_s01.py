"""Mission 2 / S01 differential-audit regression tests.

Each test pins one independently confirmed Mission 1 finding so it can never
silently regress. Pure unit tests (no DB) unless noted.
"""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app
from app.worker.worker import create_worker_engine

API = settings.API_V1_STR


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
        pytest.skip("DB not reachable for S01 endpoint regression tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def admin_no_totp(owner_session):
    """School Admin login without enrolled TOTP; cleaned up afterwards."""
    from app.core.security import get_password_hash
    from app.models.school import School
    from app.models.users import Role, User

    s = owner_session
    slug = f"s01-{uuid.uuid4().hex[:8]}"
    email = f"s01-{slug}@example.com"
    password = "Sup3rSecret!2"
    school = School(name=f"S01 {slug}", subdomain=slug, status="Trial")
    s.add(school)
    await s.flush()
    role = Role(school_id=school.id, name="School Admin", permissions={"all": True})
    s.add(role)
    await s.flush()
    user = User(
        school_id=school.id,
        email=email,
        hashed_password=get_password_hash(password),
        role_id=role.id,
        is_active=True,
    )
    s.add(user)
    await s.commit()
    yield {"email": email, "password": password, "sid": school.id, "rid": role.id, "uid": user.id}
    await s.execute(text("DELETE FROM audit_logs WHERE actor_email = :e"), {"e": email})
    await s.execute(text("DELETE FROM two_factor_secrets WHERE user_id = :i"), {"i": user.id})
    await s.execute(text("DELETE FROM users WHERE id = :i"), {"i": user.id})
    await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school.id})
    await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school.id})
    await s.commit()


async def test_role_change_kills_refresh_sessions(admin_no_totp):
    """S01 auth-F2 attack A: after a role change, the old refresh token must
    NOT mint new access tokens (the DB trigger revokes the family)."""
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            r = await ac.post(
                f"{API}/auth/login",
                data={"username": admin_no_totp["email"], "password": admin_no_totp["password"]},
            )
            assert r.status_code == 200, r.text
            refresh = r.json()["refresh_token"]
            # Operator re-roles the account directly in the DB.
            eng = create_async_engine(settings.async_database_uri)
            try:
                async with eng.begin() as c:
                    rid = (
                        await c.execute(
                            text(
                                "INSERT INTO roles (school_id, name) VALUES (:s, 'Teacher') RETURNING id"
                            ),
                            {"s": str(admin_no_totp["sid"])},
                        )
                    ).scalar()
                    await c.execute(
                        text("UPDATE users SET role_id = :r WHERE id = :u"),
                        {"r": str(rid), "u": str(admin_no_totp["uid"])},
                    )
            finally:
                await eng.dispose()
            r = await ac.post(f"{API}/auth/refresh", json={"refresh_token": refresh})
            assert r.status_code == 401, r.text
    finally:
        await app_engine.dispose()


async def test_deactivate_reactivate_does_not_resurrect_sessions(admin_no_totp):
    """S01 auth-F2 attack B: suspend-investigate-reactivate must NOT resurrect
    pre-suspension access or refresh tokens."""
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            r = await ac.post(
                f"{API}/auth/login",
                data={"username": admin_no_totp["email"], "password": admin_no_totp["password"]},
            )
            assert r.status_code == 200, r.text
            access, refresh = r.json()["access_token"], r.json()["refresh_token"]
            h = {"Authorization": f"Bearer {access}"}
            assert (await ac.get(f"{API}/academic-years/", headers=h)).status_code == 200
            eng = create_async_engine(settings.async_database_uri)
            try:
                async with eng.begin() as c:
                    await c.execute(
                        text("UPDATE users SET is_active = FALSE WHERE id = :u"),
                        {"u": str(admin_no_totp["uid"])},
                    )
            finally:
                await eng.dispose()
            assert (await ac.get(f"{API}/academic-years/", headers=h)).status_code == 401
            assert (
                await ac.post(f"{API}/auth/refresh", json={"refresh_token": refresh})
            ).status_code == 401
            # Reactivate: the old tokens must STAY dead.
            eng = create_async_engine(settings.async_database_uri)
            try:
                async with eng.begin() as c:
                    await c.execute(
                        text("UPDATE users SET is_active = TRUE WHERE id = :u"),
                        {"u": str(admin_no_totp["uid"])},
                    )
            finally:
                await eng.dispose()
            assert (await ac.get(f"{API}/academic-years/", headers=h)).status_code == 401
            assert (
                await ac.post(f"{API}/auth/refresh", json={"refresh_token": refresh})
            ).status_code == 401
    finally:
        await app_engine.dispose()


async def test_audit_failure_is_loud_but_nonfatal():
    """S01 crypto-H2: an audit write failure must not break the caller, but
    must never be silent either (error log + metric signal)."""
    from unittest.mock import MagicMock

    from app.core import metrics
    from app.crud.crud_audit import record_audit

    class BoomCM:
        async def __aenter__(self):
            raise RuntimeError("audit table gone")

        async def __aexit__(self, *a):
            return False

    db = MagicMock()
    db.begin_nested.return_value = BoomCM()
    before = metrics.snapshot()["signals"].get("audit_write_failed", 0)
    assert await record_audit(db, action="x.test") is None
    assert metrics.snapshot()["signals"].get("audit_write_failed", 0) == before + 1


async def test_bounded_upload_rejects_oversized_body():
    """S01 crypto-H3 (unit): reads stop one byte past the cap instead of
    buffering gigabytes."""
    import io

    import pytest
    from fastapi import HTTPException, UploadFile

    from app.utils.cloudinary import read_bounded_upload

    big = UploadFile(file=io.BytesIO(b"x" * 101), filename="a.csv")
    with pytest.raises(HTTPException) as ei:
        await read_bounded_upload(big, 100)
    assert ei.value.status_code == 400
    ok = UploadFile(file=io.BytesIO(b"x" * 100), filename="a.csv")
    assert await read_bounded_upload(ok, 100) == b"x" * 100


async def test_request_size_middleware_rejects_declared_giants():
    """S01 crypto-H3: bodies declaring over the global max are 413'd before
    any parsing; normal requests pass through untouched."""
    from starlette.requests import Request

    from app.main import MAX_REQUEST_BYTES, RequestSizeLimitMiddleware

    mw = RequestSizeLimitMiddleware(app=None)
    called = []

    async def call_next(request):
        called.append(True)
        from starlette.responses import JSONResponse

        return JSONResponse({"ok": True})

    giant = Request(
        {
            "type": "http",
            "method": "POST",
            "headers": [(b"content-length", str(MAX_REQUEST_BYTES + 1).encode())],
        }
    )
    r = await mw.dispatch(giant, call_next)
    assert r.status_code == 413
    assert called == []
    normal = Request({"type": "http", "method": "GET", "headers": [(b"content-length", b"12")]})
    r = await mw.dispatch(normal, call_next)
    assert r.status_code == 200 and called == [True]


async def test_csv_import_rejects_oversized_file(admin_no_totp):
    """S01 crypto-H3 (endpoint): a 6 MB CSV upload fails fast with 400."""
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            r = await ac.post(
                f"{API}/auth/login",
                data={"username": admin_no_totp["email"], "password": admin_no_totp["password"]},
            )
            assert r.status_code == 200, r.text
            h = {"Authorization": f"Bearer {r.json()['access_token']}"}
            big = b"first_name,last_name,dob\n" + b"A,B,2015-01-01\n" * 400_000
            assert len(big) > 5 * 1024 * 1024
            r = await ac.post(
                f"{API}/students/bulk-import",
                headers=h,
                files={"file": ("big.csv", big, "text/csv")},
            )
            assert r.status_code == 400, r.text
    finally:
        await app_engine.dispose()


async def test_request_id_sanitized():
    """S01-M8: hostile X-Request-ID values collapse to the safe charset
    (or a minted id) instead of flowing verbatim into audit rows/logs."""
    import re as _re

    from starlette.requests import Request

    from app.main import RequestIDMiddleware

    mw = RequestIDMiddleware(app=None)
    seen = []

    async def call_next(request):
        from app.crud.crud_audit import request_id_var

        seen.append(request_id_var.get())
        from starlette.responses import JSONResponse

        return JSONResponse({"ok": True})

    def req(h):
        return Request({"type": "http", "method": "GET", "headers": [(b"x-request-id", h)]})

    r = await mw.dispatch(req(b"abc-123_X.y"), call_next)
    assert r.status_code == 200 and seen[-1] == "abc-123_X.y"
    r = await mw.dispatch(req(b"a\n[fake] b\t\x00c"), call_next)
    assert r.status_code == 200
    assert seen[-1] == "a-fake-b-c"
    assert _re.fullmatch(r"[A-Za-z0-9._-]+", seen[-1])
    r = await mw.dispatch(req(b"!!!"), call_next)
    assert r.status_code == 200 and _re.fullmatch(r"[0-9a-f]{32}", seen[-1])


def test_logo_rejects_svg():
    """S01-M7: SVG (script-capable XML) is not an allowed logo format."""
    from app.api.v1.endpoints.settings import LOGO_EXTS

    assert ".svg" not in LOGO_EXTS
    assert {".png", ".jpg", ".jpeg", ".webp"} <= LOGO_EXTS


def test_duplicate_kid_fails_fast(monkeypatch):
    """S01-M1: reusing a kid across current/previous keys raises instead of
    silently dropping one generation."""
    import pytest
    from cryptography.fernet import Fernet

    from app.core.crypto import _keyring

    k1, k2 = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"v1:{k1}")
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", f"v1:{k2}")
    with pytest.raises(RuntimeError, match="share kid"):
        _keyring()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", f"v0:{k2}")
    assert sorted(_keyring()) == ["v0", "v1"]


def test_dev_plaintext_with_dollar_passes_through(monkeypatch):
    """S01-L2: with no keys configured (dev plaintext mode), legacy values
    containing '$' read back instead of raising."""
    from app.core.crypto import EncryptedString

    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", None)
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert EncryptedString().process_result_value("a$b", None) == "a$b"


async def test_audit_summary_strips_control_chars():
    """S01-M11: newlines/control chars in audit summaries are folded away so
    caller data can't forge audit-trail lines."""
    from unittest.mock import MagicMock

    from app.crud.crud_audit import record_audit

    class GoodCM:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    db = MagicMock()
    db.begin_nested.return_value = GoodCM()
    await record_audit(db, action="x.test", summary="A\n[fake] B\t\x00" + "z" * 3000)
    entry = db.add.call_args[0][0]
    assert "\n" not in entry.summary and "\t" not in entry.summary
    assert entry.summary.startswith("A [fake] B")
    assert len(entry.summary) == 2000


def test_magic_checks_reject_polyglots():
    """S01-L4: WebP needs the full RIFF....WEBP header, MP4 the ftyp box at
    any size, and txt/csv reject HTML openers."""
    import pytest
    from fastapi import HTTPException

    from app.utils.cloudinary import ALLOWED_RESOURCE_EXTENSIONS, validate_upload

    kw = {"allowed_exts": ALLOWED_RESOURCE_EXTENSIONS}
    from app.utils.cloudinary import _magic_ok

    assert _magic_ok(".webp", b"RIFF\x01\x02\x03\x04WEBPxx") is True
    assert _magic_ok(".webp", b"RIFF\x01\x02\x03\x04AVI xx") is False  # AVI, not WebP
    # ...and end-to-end the magic-passing fake still dies at the S09 Pillow gate.
    with pytest.raises(HTTPException):
        validate_upload("a.webp", b"RIFF\x01\x02\x03\x04WEBPxx", **kw)
    with pytest.raises(HTTPException):
        validate_upload("a.webp", b"RIFF\x01\x02\x03\x04AVI xx", **kw)  # AVI, not WebP
    assert validate_upload("a.mp4", b"\x00\x00\x01\x00ftypmp42", **kw)[1] == ".mp4"
    with pytest.raises(HTTPException):
        validate_upload("a.mp4", b"\x00\x00\x00\x18moovxxxx", **kw)
    assert validate_upload("a.txt", b"plain notes here")[1] == ".txt"
    with pytest.raises(HTTPException):
        validate_upload("a.txt", b"  <script>alert(1)</script>")
    with pytest.raises(HTTPException):
        validate_upload("a.csv", b"<html><body>x")  # case-insensitive below too
    with pytest.raises(HTTPException):
        validate_upload("a.csv", b"\xef\xbb\xbf<HTML>hi")


def test_external_url_cleaner_rejects_phishing_schemes():
    """S01-M5 (unit): javascript:/data:/scheme-less values rejected, http(s)
    accepted and trimmed."""
    import pytest

    from app.utils.validators import clean_external_url

    assert clean_external_url("  https://docs.example.com/x  ") == "https://docs.example.com/x"
    assert clean_external_url(None) is None
    assert clean_external_url("   ") is None
    for bad in (
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "data:text/html,<h1>x",
        "notaurl",
        "ftp://x/y",
        "//evil.test/x",
    ):
        with pytest.raises(ValueError):
            clean_external_url(bad)


async def test_resource_external_url_validated_at_endpoint(admin_no_totp, owner_session):
    """S01-M5 (endpoint): stored external URLs pass through the validator."""
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            r = await ac.post(
                f"{API}/auth/login",
                data={"username": admin_no_totp["email"], "password": admin_no_totp["password"]},
            )
            assert r.status_code == 200, r.text
            h = {"Authorization": f"Bearer {r.json()['access_token']}"}
            r = await ac.post(
                f"{API}/resources",
                headers=h,
                data={
                    "title": "X",
                    "category": "Circular",
                    "external_url": "javascript:alert(1)",
                },
            )
            assert r.status_code == 400, r.text
            r = await ac.post(
                f"{API}/resources",
                headers=h,
                data={
                    "title": "X",
                    "category": "Circular",
                    "external_url": "https://docs.example.com/x",
                },
            )
            assert r.status_code in (200, 201), r.text
    finally:
        await app_engine.dispose()
    await owner_session.execute(
        text("DELETE FROM resources WHERE school_id = :s"), {"s": str(admin_no_totp["sid"])}
    )
    await owner_session.commit()


def test_reencrypt_classify_matrix(monkeypatch):
    """S01-M2/L3 (unit): current-kid rows must trial-decrypt; corrupt ones
    (even with a matching prefix) fail; plaintext rewrites."""
    from cryptography.fernet import Fernet

    import reencrypt_pii

    k = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"v7:{k}")
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    good = f"v7${Fernet(k.encode()).encrypt(b'PII').decode()}"
    assert reencrypt_pii.classify_value(good, "v7$")[0] == "current"
    assert reencrypt_pii.classify_value("v7$garbage!!!", "v7$")[0] == "failed"
    kind, cipher = reencrypt_pii.classify_value("plaintext", "v7$")
    assert kind == "pending" and cipher.startswith("v7$")


async def test_reencrypt_apply_is_all_or_nothing(owner_session, monkeypatch):
    """S01-M2: one undecryptable row aborts the whole apply with ZERO writes
    (previously: partial commit + exit 1)."""
    import uuid

    from cryptography.fernet import Fernet

    import reencrypt_pii

    k = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"v7:{k}")
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    s = owner_session
    suf = uuid.uuid4().hex[:8]
    sid = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Trial') RETURNING id"
            ),
            {"n": f"RX {suf}", "s": f"rx-{suf}"},
        )
    ).scalar()

    async def mk(pen):
        return await s.execute(
            text(
                "INSERT INTO students (school_id, parent_id, admission_number,"
                " first_name, last_name, dob, pen_number)"
                " VALUES (:s, (SELECT id FROM parents WHERE school_id = :s LIMIT 1),"
                " :a, 'R', 'X', '2015-01-01', :p) RETURNING id"
            ),
            {"s": str(sid), "a": f"RX-{suf}-{uuid.uuid4().hex[:4]}", "p": pen},
        )

    await s.execute(text("INSERT INTO parents (school_id) VALUES (:s)"), {"s": str(sid)})
    good_id = (await mk("PLAINTEXT-PEN")).scalar()
    await mk("v9$garbage!!!")
    await s.commit()
    try:
        code = await reencrypt_pii.run_pass(s, True, "v7$", targets=[("students", "pen_number")])
        assert code == 1
        await s.rollback()  # drop the pass's reads; assert persisted state below
        kept = (
            await s.execute(
                text("SELECT pen_number FROM students WHERE id = :i"), {"i": str(good_id)}
            )
        ).scalar()
        assert kept == "PLAINTEXT-PEN"  # untouched: zero writes on abort
    finally:
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": str(sid)})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": str(sid)})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": str(sid)})
        await s.commit()


async def test_reencrypt_apply_rewrites_clean_set(owner_session, monkeypatch):
    """S01-M2 (positive): a fully convertible set rewrites and decrypts back."""
    import uuid

    from cryptography.fernet import Fernet

    import reencrypt_pii

    k = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"v7:{k}")
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    s = owner_session
    suf = uuid.uuid4().hex[:8]
    sid = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Trial') RETURNING id"
            ),
            {"n": f"RY {suf}", "s": f"ry-{suf}"},
        )
    ).scalar()
    await s.execute(text("INSERT INTO parents (school_id) VALUES (:s)"), {"s": str(sid)})
    rid = (
        await s.execute(
            text(
                "INSERT INTO students (school_id, parent_id, admission_number,"
                " first_name, last_name, dob, pen_number)"
                " VALUES (:s, (SELECT id FROM parents WHERE school_id = :s LIMIT 1),"
                " :a, 'R', 'Y', '2015-01-01', 'PLAINTEXT-PEN') RETURNING id"
            ),
            {"s": str(sid), "a": f"RY-{suf}"},
        )
    ).scalar()
    await s.commit()
    try:
        assert (
            await reencrypt_pii.run_pass(s, True, "v7$", targets=[("students", "pen_number")]) == 0
        )
        await s.commit()
        val = (
            await s.execute(text("SELECT pen_number FROM students WHERE id = :i"), {"i": str(rid)})
        ).scalar()
        assert val.startswith("v7$")
        payload = Fernet(k.encode()).decrypt(val.split("$", 1)[1].encode()).decode()
        assert payload == "CTX1:students.pen_number\x00PLAINTEXT-PEN"  # S08-L1 binding
        # ...and the ORM column reads it back as the bare value.
        from sqlalchemy.future import select

        from app.models.students import Student

        row = (await s.execute(select(Student).filter(Student.id == rid))).scalars().first()
        assert row.pen_number == "PLAINTEXT-PEN"
    finally:
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": str(sid)})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": str(sid)})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": str(sid)})
        await s.commit()


async def test_audit_hash_verifies_and_detects_tamper(monkeypatch):
    """S01-M6: new rows carry a keyed HMAC tag that verifies; any edit of a
    covered column fails verification; legacy plain hashes read as unknown."""
    from unittest.mock import AsyncMock, MagicMock

    from cryptography.fernet import Fernet

    from app.crud.crud_audit import record_audit, verify_content_hash

    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"v7:{Fernet.generate_key().decode()}")
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)

    class GoodCM:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    db = MagicMock()
    db.begin_nested.return_value = GoodCM()
    db.flush = AsyncMock()
    entry = await record_audit(
        db, action="x.test", summary="hello", ip_address="1.2.3.4", actor_role="Teacher"
    )
    assert entry.content_hash.startswith("h1$v7$")
    assert verify_content_hash(entry) is True
    entry.summary = "forged"
    assert verify_content_hash(entry) is False
    entry.summary = "hello"
    entry.ip_address = "9.9.9.9"
    assert verify_content_hash(entry) is False
    entry.ip_address = "1.2.3.4"
    assert verify_content_hash(entry) is True
    entry.content_hash = "ab" * 32  # legacy unkeyed row
    assert verify_content_hash(entry) is None


async def test_setup_ticket_cannot_verify_to_full_tokens(admin_no_totp, monkeypatch):
    """S01 auth-F1 (endpoint): with REQUIRE_ADMIN_MFA on, the setup ticket
    from login must NOT mint tokens at /verify — only /setup+/enable."""
    from app.db.session import engine as app_engine

    monkeypatch.setattr(settings, "REQUIRE_ADMIN_MFA", True)
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            r = await ac.post(
                f"{API}/auth/login",
                data={"username": admin_no_totp["email"], "password": admin_no_totp["password"]},
            )
            assert r.status_code == 200, r.text
            body = r.json()
            assert body.get("requires_2fa_setup") is True
            assert "access_token" not in body
            ticket = body["mfa_token"]
            # The bypass: replay the setup ticket at /verify with any code.
            r = await ac.post(
                f"{API}/auth/2fa/verify", json={"mfa_token": ticket, "code": "000000"}
            )
            assert r.status_code == 401, r.text
            # The legitimate path still works: the ticket opens /setup.
            r = await ac.post(
                f"{API}/auth/2fa/setup", headers={"Authorization": f"Bearer {ticket}"}
            )
            assert r.status_code == 200, r.text
            assert r.json()["provisioning_uri"].startswith("otpauth://")
    finally:
        await app_engine.dispose()


def test_worker_engine_uses_app_role_when_configured(monkeypatch):
    """S01 RLS-F1: the worker must connect as the non-owner app role (RLS
    enforced), never as the DB owner (which bypasses every policy)."""
    monkeypatch.setattr(settings, "APP_DB_USER", "approle")
    monkeypatch.setattr(settings, "APP_DB_PASSWORD", "s3cret")
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    eng = create_worker_engine()
    try:
        assert eng.url.username == "approle"
    finally:
        eng.dispose()


def test_worker_engine_refuses_owner_in_production(monkeypatch):
    """S01 RLS-F1: with no app role configured in production, worker startup
    must fail fast instead of running unisolated as the owner."""
    monkeypatch.setattr(settings, "APP_DB_USER", None)
    monkeypatch.setattr(settings, "APP_DB_PASSWORD", None)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    with pytest.raises(RuntimeError, match="APP_DB_USER"):
        create_worker_engine()


def test_enable_rls_next_steps_never_prints_password():
    """S01 RLS-F6a: enable_rls.py output lands in CI/deploy logs, so the
    follow-up instructions must not contain the role password."""
    import enable_rls

    msg = enable_rls._next_steps_message("approle")
    assert "approle" in msg
    assert "educore_app" not in msg  # the historical default password
    assert "<the value you configured>" in msg


def test_mfa_token_purposes_do_not_cross():
    """S01 auth-F1 (unit): a setup ticket is not a challenge token and vice
    versa — each verifier accepts only its own purpose."""
    from app.core.jwt import (
        create_mfa_token,
        verify_mfa_setup_token_payload,
        verify_mfa_token_payload,
    )

    challenge = create_mfa_token("user-1", "school-1", token_version=0, role="Teacher")
    ticket = create_mfa_token("user-1", "school-1", for_setup=True, token_version=0, role="Teacher")
    assert verify_mfa_token_payload(challenge)["sub"] == "user-1"
    assert verify_mfa_setup_token_payload(ticket)["sub"] == "user-1"
    assert verify_mfa_token_payload(ticket) is None
    assert verify_mfa_setup_token_payload(challenge) is None
