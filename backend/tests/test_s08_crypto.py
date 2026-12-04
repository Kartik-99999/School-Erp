"""S08 crypto assurance: column-context binding (L1), rotation drill,
startup validation, and the transplant-safe reencrypt classifier."""

import uuid

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import reencrypt_pii
from app.core.config import settings
from app.core.crypto import BoundEncryptedString


def _keys(monkeypatch, current="v1", previous=None):
    ck = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"{current}:{ck}")
    if previous:
        pk = Fernet.generate_key().decode()
        monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", f"{previous}:{pk}")
        return ck, pk
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    return ck, None


def test_bound_roundtrip_and_legacy_acceptance(monkeypatch):
    _keys(monkeypatch)
    col = BoundEncryptedString("students.aadhaar_no")
    stored = col.process_bind_param("123456789012", None)
    assert stored.startswith("v1$")
    assert col.process_result_value(stored, None) == "123456789012"
    # Pre-binding ciphertext (no marker) keeps reading during transition.
    k = settings.PII_ENCRYPTION_KEY.split(":", 1)[1]
    legacy = f"v1${Fernet(k.encode()).encrypt(b'999988887777').decode()}"
    assert col.process_result_value(legacy, None) == "999988887777"


def test_transplant_rejected(monkeypatch):
    _keys(monkeypatch)
    src = BoundEncryptedString("students.aadhaar_no")
    dst = BoundEncryptedString("schools.bank_ifsc")
    stored = src.process_bind_param("123456789012", None)
    assert src.process_result_value(stored, None) == "123456789012"
    try:
        dst.process_result_value(stored, None)
    except ValueError as e:
        assert "context mismatch" in str(e)
    else:
        raise AssertionError("transplanted ciphertext must be rejected")


def test_same_column_row_move_reads_documented_boundary(monkeypatch):
    """F4 boundary pin: binding is COLUMN-level, not row-level. The same
    ciphertext read through the same column (as a row-swap would present
    it) decrypts fine — the type cannot see row identity. This is the
    deliberate, documented residual (see crypto.py): closing it needs a
    writer-who-cannot-read threat model we do not have. If this test ever
    fails, the boundary moved — update the docstring rationale with it."""
    _keys(monkeypatch)
    col = BoundEncryptedString("students.aadhaar_no")
    stored = col.process_bind_param("123456789012", None)
    same_column_elsewhere = BoundEncryptedString("students.aadhaar_no")
    assert same_column_elsewhere.process_result_value(stored, None) == "123456789012"


def test_classify_transplant_and_binding_upgrade(monkeypatch):
    _keys(monkeypatch)
    k = settings.PII_ENCRYPTION_KEY.split(":", 1)[1]
    ctx = "students.aadhaar_no"
    # Bound to the right column + current kid => current.
    good = BoundEncryptedString(ctx).process_bind_param("111122223333", None)
    assert reencrypt_pii.classify_value(good, "v1$", ctx)[0] == "current"
    # Bound elsewhere => failed (never auto-rebound).
    foreign = BoundEncryptedString("schools.bank_ifsc").process_bind_param("AAAA0001234", None)
    kind, reason = reencrypt_pii.classify_value(foreign, "v1$", ctx)
    assert kind == "failed" and "transplanted" in reason
    # Unbound current-kid => pending upgrade (converges to bound).
    legacy = f"v1${Fernet(k.encode()).encrypt(b'555566667777').decode()}"
    kind, cipher = reencrypt_pii.classify_value(legacy, "v1$", ctx)
    assert kind == "pending"
    assert reencrypt_pii.classify_value(cipher, "v1$", ctx)[0] == "current"


def test_startup_validation_matrix(monkeypatch):
    from app.core.crypto import validate_encryption_config

    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", None)
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    validate_encryption_config()  # warn-only off prod
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    try:
        validate_encryption_config()
    except RuntimeError as e:
        assert "PII_ENCRYPTION_KEY is required" in str(e)
    else:
        raise AssertionError("production without a key must fail fast")
    _keys(monkeypatch)
    validate_encryption_config()  # key set: passes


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
        pytest.skip("DB not reachable for S08 drill tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


async def test_rotation_drill_v1_to_v2(owner_session, monkeypatch):
    """S08 key rotation on disposable rows: v1 ciphertext -> v2 rewrite with
    previous-key fallback, then previous removed and reads still work."""
    from sqlalchemy.future import select

    from app.models.students import Student

    ck1, _ = _keys(monkeypatch, current="v1")
    s = owner_session
    suf = uuid.uuid4().hex[:8]
    sid = (
        await s.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Trial') RETURNING id"
            ),
            {"n": f"ROT {suf}", "s": f"rot-{suf}"},
        )
    ).scalar()
    await s.execute(text("INSERT INTO parents (school_id) VALUES (:s)"), {"s": str(sid)})
    aadhaar = "987698769876"
    rid = (
        await s.execute(
            text(
                "INSERT INTO students (school_id, parent_id, admission_number,"
                " first_name, last_name, dob, aadhaar_no)"
                " VALUES (:s, (SELECT id FROM parents WHERE school_id = :s LIMIT 1),"
                " :a, 'R', 'O', '2015-01-01', :v) RETURNING id"
            ),
            {
                "s": str(sid),
                "a": f"ROT-{suf}",
                "v": BoundEncryptedString("students.aadhaar_no").process_bind_param(aadhaar, None),
            },
        )
    ).scalar()
    await s.commit()
    try:
        # Rotate: v2 current, v1 previous. Reencrypt must rewrite to v2.
        ck2, _ = _keys(monkeypatch, current="v2", previous=None)
        monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"v2:{ck2}")
        monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", f"v1:{ck1}")
        assert (
            await reencrypt_pii.run_pass(s, True, "v2$", targets=[("students", "aadhaar_no")]) == 0
        )
        await s.commit()
        val = (
            await s.execute(text("SELECT aadhaar_no FROM students WHERE id = :i"), {"i": str(rid)})
        ).scalar()
        assert val.startswith("v2$")
        # Drop the previous key: v2 reads stand alone (rotation complete).
        monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
        row = (await s.execute(select(Student).filter(Student.id == rid))).scalars().first()
        assert row.aadhaar_no == aadhaar
    finally:
        await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": str(sid)})
        await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": str(sid)})
        await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": str(sid)})
        await s.commit()
