"""Cryptography assurance (G05): bound-column coverage, legacy migration
end to end, production binding enforcement, and rollback.

- Every BoundEncryptedString in the models must carry context == its own
  table.column AND appear in reencrypt TARGETS (both directions; 13 columns).
- Unbound ciphertext reads in dev/test but RAISES in production.
- A disposable database proves the migration: dry-run reports, transplant
  aborts with zero writes, clean apply converges, --unbind rolls back —
  with plaintext preserved at every step.
"""

import os
import subprocess
import sys
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import reencrypt_pii
from app.core.config import settings
from app.core.crypto import BoundEncryptedString
from app.models.base import Base as _Base


def _import_all_models():
    """Import every app.models module so every mapper registers — a future
    encrypted column in a new module must be discovered, never skipped."""
    import importlib
    import pkgutil

    import app.models

    for mod in pkgutil.iter_modules(app.models.__path__):
        importlib.import_module(f"app.models.{mod.name}")


BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = "cryptneg_verify"


def _keys(monkeypatch, current="v9"):
    ck = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", f"{current}:{ck}")
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    return ck


def test_bound_column_coverage_and_contexts():
    """All 13 sensitive columns bound to their own table.column; TARGETS
    covers exactly the bound set (a new encrypted column without a TARGET
    silently skips migration — this fails first)."""
    _import_all_models()
    found = {}
    for mapper in _Base.registry.mappers:
        table = mapper.local_table
        for col in table.columns:
            if isinstance(col.type, BoundEncryptedString):
                found[(table.name, col.name)] = col.type.context
    assert len(found) == 13, sorted(found)
    for (table, col), ctx in sorted(found.items()):
        assert ctx == f"{table}.{col}", f"context mismatch: {ctx!r} on {table}.{col}"
        assert (table, col) in reencrypt_pii.TARGETS, f"{table}.{col} missing from TARGETS"
    assert sorted(reencrypt_pii.TARGETS) == sorted(found), "TARGETS drift vs models"


def test_prod_rejects_unbound_ciphertext(monkeypatch):
    _keys(monkeypatch)
    col = BoundEncryptedString("schools.bank_ifsc")
    bound = col.process_bind_param("HDFC0001234", None)
    assert col.process_result_value(bound, None) == "HDFC0001234"
    k = settings.PII_ENCRYPTION_KEY.split(":", 1)[1]
    legacy = f"v9${Fernet(k.encode()).encrypt(b'HDFC0001234').decode()}"
    assert col.process_result_value(legacy, None) == "HDFC0001234"  # dev tolerant
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    assert col.process_result_value(bound, None) == "HDFC0001234"  # bound fine
    with pytest.raises(ValueError, match="Unbound ciphertext in production"):
        col.process_result_value(legacy, None)


def test_unbind_roundtrip_preserves_plaintext(monkeypatch):
    _keys(monkeypatch)
    ctx = "schools.bank_ifsc"
    bound = BoundEncryptedString(ctx).process_bind_param("HDFC0001234", None)
    kind, cipher = reencrypt_pii.classify_value(bound, "v9$", ctx, unbind=True)
    assert kind == "pending"
    # Unbound same-key ciphertext: pre-S08 code reads it as plain Fernet.
    assert BoundEncryptedString(ctx).process_result_value(cipher, None) == "HDFC0001234"
    # ...and re-binding converges back to current.
    kind2, cipher2 = reencrypt_pii.classify_value(cipher, "v9$", ctx)
    assert kind2 == "pending"
    assert reencrypt_pii.classify_value(cipher2, "v9$", ctx)[0] == "current"


def test_malformed_marker_fails_not_crashes(monkeypatch):
    _keys(monkeypatch)
    k = settings.PII_ENCRYPTION_KEY.split(":", 1)[1]
    bad = f"v9${Fernet(k.encode()).encrypt(b'CTX1:nosuchseparator').decode()}"
    kind, reason = reencrypt_pii.classify_value(bad, "v9$", "schools.bank_ifsc")
    assert kind == "failed" and "separator" in reason


def _psql_env():
    env = dict(os.environ)
    env.update(
        {
            "PGHOST": settings.POSTGRES_SERVER or "localhost",
            "PGPORT": str(settings.POSTGRES_PORT or 5432),
            "PGUSER": settings.POSTGRES_USER or "postgres",
            "PGPASSWORD": settings.POSTGRES_PASSWORD or "",
        }
    )
    return env


def _psql(dbname, sql):
    return subprocess.run(
        ["psql", "-d", dbname, "-v", "ON_ERROR_STOP=1", "-c", sql],
        capture_output=True,
        text=True,
        env=_psql_env(),
        check=False,
    )


@pytest.fixture(scope="module")
def cryptdb():
    if _psql("postgres", "SELECT 1").returncode != 0:
        pytest.skip("Postgres unreachable for crypto migration tests")
    assert _psql("postgres", f"DROP DATABASE IF EXISTS {DB}").returncode == 0
    assert _psql("postgres", f"CREATE DATABASE {DB}").returncode == 0
    env = dict(os.environ, POSTGRES_DB=DB, PYTHONPATH=".")
    alembic = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
    )
    assert alembic.returncode == 0, alembic.stderr[-1500:]
    uri = (
        f"postgresql+asyncpg://{settings.POSTGRES_USER or 'postgres'}"
        f"{':' + (settings.POSTGRES_PASSWORD or '') if settings.POSTGRES_PASSWORD else ''}@"
        f"{settings.POSTGRES_SERVER or 'localhost'}:{settings.POSTGRES_PORT or 5432}/{DB}"
    )
    yield uri
    assert _psql("postgres", f"DROP DATABASE IF EXISTS {DB}").returncode == 0


async def _seed_school(db, tag, ifsc):
    sch = (
        await db.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
            ),
            {"n": f"C {tag}", "s": f"c-{tag}"},
        )
    ).scalar()
    await db.execute(
        text("UPDATE public.schools SET bank_ifsc = :v WHERE id = :i"),
        {"v": ifsc, "i": str(sch)},
    )
    await db.commit()
    return sch


async def _read_ifsc(db, sch):
    return (
        await db.execute(
            text("SELECT bank_ifsc FROM public.schools WHERE id = :i"), {"i": str(sch)}
        )
    ).scalar()


async def test_migration_end_to_end(cryptdb, monkeypatch):
    """Disposable DB: dry-run reports, transplant aborts with ZERO writes,
    clean apply converges everything to bound-current, plaintext intact."""
    _keys(monkeypatch)
    ctx = "schools.bank_ifsc"
    col = BoundEncryptedString(ctx)
    k = settings.PII_ENCRYPTION_KEY.split(":", 1)[1]
    engine = create_async_engine(cryptdb)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with Session() as db:
            s_plain = await _seed_school(db, f"p{uuid.uuid4().hex[:6]}", "HDFC0001001")
            legacy_ct = f"v9${Fernet(k.encode()).encrypt(b'HDFC0001002').decode()}"
            s_unbound = await _seed_school(db, f"u{uuid.uuid4().hex[:6]}", legacy_ct)
            foreign = BoundEncryptedString("students.aadhaar_no").process_bind_param(
                "999988887777", None
            )
            s_trans = await _seed_school(db, f"t{uuid.uuid4().hex[:6]}", foreign)
            # Dry run: reports, writes nothing.
            assert await reencrypt_pii.run_pass(db, False, "v9$") == 0
            assert await _read_ifsc(db, s_plain) == "HDFC0001001"
            # Apply with a transplant present: ABORTS, zero writes.
            assert await reencrypt_pii.run_pass(db, True, "v9$") == 1
            assert await _read_ifsc(db, s_plain) == "HDFC0001001"
            assert await _read_ifsc(db, s_unbound) == legacy_ct
            # Resolve the transplant, re-run: converges.
            await db.execute(text("DELETE FROM public.schools WHERE id = :i"), {"i": str(s_trans)})
            await db.commit()
            assert await reencrypt_pii.run_pass(db, True, "v9$") == 0
            assert col.process_result_value(await _read_ifsc(db, s_plain), None) == "HDFC0001001"
            assert col.process_result_value(await _read_ifsc(db, s_unbound), None) == "HDFC0001002"
            # Second pass: everything current, idempotent.
            assert await reencrypt_pii.run_pass(db, True, "v9$") == 0
            # Rollback direction: unbind strips markers, plaintext intact.
            assert await reencrypt_pii.run_pass(db, True, "v9$", unbind=True) == 0
            raw = await _read_ifsc(db, s_plain)
            assert col.process_result_value(raw, None) == "HDFC0001001"
            assert "CTX1:" not in col.raw_plaintext(raw)
    finally:
        await engine.dispose()
