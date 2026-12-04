"""S12 background jobs: queue guards, crash-safe fanout, csv/payslip/export
handlers, artifact downloads, retention + reconcile CLIs."""

import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app
from app.worker.queue import (
    enqueue,
    find_by_key,
    get_job,
    heartbeat,
)

API = settings.API_V1_STR
PW = "J0bS12!pass"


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
async def db():
    uri = settings.async_database_uri
    if not await _reachable(uri):
        pytest.skip("DB not reachable for S12 tests")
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
async def school(db):
    from app.core.security import get_password_hash

    suf = uuid.uuid4().hex[:8]
    sid = (
        await db.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Trial') RETURNING id"
            ),
            {"n": f"S12 {suf}", "s": f"s12-{suf}"},
        )
    ).scalar()
    role = (
        await db.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": str(sid)},
        )
    ).scalar()
    email = f"s12-{suf}@x.com"
    await db.execute(
        text(
            "INSERT INTO users (school_id, email, hashed_password, role_id)"
            " VALUES (:s, :e, :p, :r)"
        ),
        {"s": str(sid), "e": email, "p": get_password_hash(PW), "r": str(role)},
    )
    await db.commit()
    try:
        yield {"school": sid, "email": email}
    finally:
        for tbl in (
            "background_jobs",
            "messages_log",
            "students",
            "parents",
            "staff",
            "fee_receipts",
            "fee_payments",
            "fee_schedules",
            "audit_logs",
        ):
            await db.execute(text(f"DELETE FROM {tbl} WHERE school_id = :s"), {"s": str(sid)})
        await db.execute(
            text(
                "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
            ),
            {"s": str(sid)},
        )
        await db.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": str(sid)})
        await db.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": str(sid)})
        await db.execute(text("DELETE FROM schools WHERE id = :s"), {"s": str(sid)})
        await db.commit()


async def _login(ac, email):
    r = await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text[:200]
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_enqueue_guards(db, school):
    import pytest as pt

    sid = school["school"]
    good = {"a": 1}
    for bad_kind in ["", "Nope", "has space", "x" * 65, "UPPER"]:
        with pt.raises(ValueError, match="[Kk]ind"):
            await enqueue(db, school_id=sid, kind=bad_kind, payload=good, idempotency_key="k")
    for bad_n in [0, -1, 21, 99]:
        with pt.raises(ValueError, match="max_attempts"):
            await enqueue(
                db,
                school_id=sid,
                kind="csv_import",
                payload=good,
                idempotency_key="k",
                max_attempts=bad_n,
            )
    with pt.raises(ValueError, match="idempotency_key"):
        await enqueue(db, school_id=sid, kind="csv_import", payload=good, idempotency_key="")
    big = {"blob": "x" * (70 * 1024)}
    with pt.raises(ValueError, match="exceeds"):
        await enqueue(db, school_id=sid, kind="csv_import", payload=big, idempotency_key="big")
    # ...unless the kind explicitly raises the ceiling.
    jid, created = await enqueue(
        db,
        school_id=sid,
        kind="csv_import",
        payload=big,
        idempotency_key="big2",
        payload_max_bytes=2 * 1024 * 1024,
    )
    assert created and jid


async def test_heartbeat_renews_claim(db, school):

    from app.worker.worker import run_one

    sid = school["school"]
    jid, _ = await enqueue(
        db,
        school_id=sid,
        kind="csv_import",
        payload={"target": "students", "rows": [], "filename": "x.csv"},
        idempotency_key="hb1",
    )
    before = (
        await db.execute(
            text("SELECT locked_at FROM background_jobs WHERE id = :i"), {"i": str(jid)}
        )
    ).scalar()
    assert before is None
    await heartbeat(db, jid)
    after = (
        await db.execute(
            text("SELECT locked_at FROM background_jobs WHERE id = :i"), {"i": str(jid)}
        )
    ).scalar()
    assert after is not None
    # Terminal errors skip retries entirely.
    assert await run_one(db, "w") is True  # empty rows -> terminal
    row = await get_job(db, jid)
    assert row["status"] == "failed" and row["attempts"] == 1


async def test_fanout_crash_resume_sends_remainder(db, school, monkeypatch):
    from app.worker import jobs as jobs_mod
    from app.worker.worker import run_one

    sid = school["school"]
    log = (
        await db.execute(
            text(
                "INSERT INTO messages_log (school_id, channel, recipient_type,"
                " recipient_count, message_content, status)"
                " VALUES (:s, 'Email', 'Parents', 3, 'hi', 'Processing') RETURNING id"
            ),
            {"s": str(sid)},
        )
    ).scalar()
    await db.commit()
    sent = []
    monkeypatch.setattr(jobs_mod, "send_email", lambda to, subj, msg: sent.append(to) or True)
    # Simulate a crash after 1 of 3 sends: progress persisted, job requeued.
    jid, _ = await enqueue(
        db,
        school_id=sid,
        kind="broadcast_fanout",
        payload={
            "recipients": ["a@x.com", "b@x.com", "c@x.com"],
            "channel": "Email",
            "subject": "s",
            "message_content": "hi",
            "log_id": str(log),
            "sent_to": ["a@x.com"],
        },
        idempotency_key="resume1",
    )
    assert await run_one(db, "w") is True
    assert sent == ["b@x.com", "c@x.com"]  # a@x.com NOT re-sent
    row = await get_job(db, jid)
    assert row["status"] == "done" and row["result"]["sent"] == 3


async def test_fanout_recipient_cap_terminal(db, school):
    from app.worker.worker import run_one

    sid = school["school"]
    log = (
        await db.execute(
            text(
                "INSERT INTO messages_log (school_id, channel, recipient_type,"
                " recipient_count, message_content, status)"
                " VALUES (:s, 'Email', 'Parents', 1, 'hi', 'Processing') RETURNING id"
            ),
            {"s": str(sid)},
        )
    ).scalar()
    await db.commit()
    jid, _ = await enqueue(
        db,
        school_id=sid,
        kind="broadcast_fanout",
        payload={
            "recipients": [f"u{i}@x.com" for i in range(2001)],
            "channel": "Email",
            "subject": "s",
            "message_content": "hi",
            "log_id": str(log),
        },
        idempotency_key="cap1",
        payload_max_bytes=2 * 1024 * 1024,
    )
    assert await run_one(db, "w") is True
    row = await get_job(db, jid)
    assert row["status"] == "failed" and row["attempts"] == 1
    st = (
        await db.execute(text("SELECT status FROM messages_log WHERE id = :i"), {"i": str(log)})
    ).scalar()
    assert st == "Failed"


async def test_csv_async_end_to_end(db, school, ac):
    sid = school["school"]
    await db.execute(
        text(
            "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
            " VALUES (:s, 'S12', '2026-04-01', '2027-03-31', TRUE)"
        ),
        {"s": str(sid)},
    )
    await db.commit()
    h = await _login(ac, school["email"])
    csv = (
        "first_name,last_name,dob,parent_email\n"
        "Async,One,2015-01-01,ao1@example.com\n"
        "Async,Two,2015-02-02,ao2@example.com\n"
    )
    r = await ac.post(
        f"{API}/students/bulk-import?background=1",
        headers=h,
        files={"file": ("imp.csv", csv.encode(), "text/csv")},
    )
    assert r.status_code == 202, r.text
    jid = r.json()["data"]["job_id"]
    from app.worker.worker import run_one

    assert await run_one(db, "w") is True
    row = await get_job(db, jid)
    assert row["status"] == "done", row
    assert row["result"]["success_count"] == 2, row["result"]
    n = (
        await db.execute(
            text("SELECT count(*) FROM students WHERE school_id = :s"), {"s": str(sid)}
        )
    ).scalar()
    assert n == 2


async def test_csv_async_rejects_oversize(ac, school):
    h = await _login(ac, school["email"])
    rows = "\n".join(f"R{i},L,2015-01-01,r{i}@example.com" for i in range(2001))
    csv = "first_name,last_name,dob,parent_email\n" + rows + "\n"
    r = await ac.post(
        f"{API}/students/bulk-import?background=1",
        headers=h,
        files={"file": ("big.csv", csv.encode(), "text/csv")},
    )
    assert r.status_code == 400, r.text


async def test_csv_import_skips_done_rows(db, school):
    """A retry whose payload already lists row 0 must not duplicate it."""

    sid = school["school"]
    await db.execute(
        text(
            "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
            " VALUES (:s, 'S12B', '2026-04-01', '2027-03-31', TRUE)"
        ),
        {"s": str(sid)},
    )
    await db.commit()
    rows = [
        {
            "first_name": "Skip",
            "last_name": "Me",
            "dob": "2015-03-03",
            "parent_email": "sk1@example.com",
        },
        {
            "first_name": "Do",
            "last_name": "Me",
            "dob": "2015-04-04",
            "parent_email": "do1@example.com",
        },
    ]
    # First pass imports row 0 only (simulate crash before row 1).
    jid, _ = await enqueue(
        db,
        school_id=sid,
        kind="csv_import",
        payload={"target": "students", "rows": rows, "filename": "t.csv"},
        idempotency_key="skip1",
    )
    import pandas as pd

    from app.services.students import import_csv_rows

    ok, _ = await import_csv_rows(db, str(sid), pd.DataFrame([rows[0]]))
    assert ok == 1
    await db.commit()
    # Retry with row 0 marked done: only row 1 processes, no duplicates.
    await db.execute(
        text("UPDATE background_jobs SET payload = CAST(:p AS jsonb) WHERE id = :i"),
        {
            "p": '{"target": "students", "rows": %s, "filename": "t.csv", "done": [0],'
            ' "totals": {"success": 1, "errors": []}}' % __import__("json").dumps(rows),
            "i": str(jid),
        },
    )
    await db.commit()
    from app.worker.worker import run_one

    assert await run_one(db, "w") is True
    row = await get_job(db, jid)
    assert row["status"] == "done" and row["result"]["success_count"] == 2, row["result"]
    n = (
        await db.execute(
            text("SELECT count(*) FROM students WHERE school_id = :s AND first_name = 'Skip'"),
            {"s": str(sid)},
        )
    ).scalar()
    assert n == 1  # not duplicated


async def test_payslip_period_validation(ac, school):
    h = await _login(ac, school["email"])
    for bad in [
        ("Smarch", "2026"),
        ("January", "99"),
        ("13", "2026"),
        ("../x", "2026"),
        ('January", "2026', "2026"),
    ]:
        r = await ac.get(
            f"{API}/payroll/payslip/batch/download",
            headers=h,
            params={"month": bad[0], "year": bad[1]},
        )
        assert r.status_code == 400, (bad, r.status_code)


async def test_payslip_batch_async_queues(ac, school, db, monkeypatch):

    h = await _login(ac, school["email"])
    r = await ac.get(
        f"{API}/payroll/payslip/batch/download",
        headers=h,
        params={"month": "January", "year": "2026", "background": "1"},
    )
    assert r.status_code == 202, r.text
    jid = r.json()["data"]["job_id"]
    row = await get_job(db, jid)
    assert row["kind"] == "payslip_batch" and row["status"] == "queued"


async def test_tenant_export_async_inline_result(ac, school, db):
    from app.worker.worker import run_one

    h = await _login(ac, school["email"])
    r = await ac.get(f"{API}/schools/export?background=1", headers=h)
    assert r.status_code == 202, r.text
    jid = r.json()["data"]["job_id"]
    assert await run_one(db, "w") is True
    row = await get_job(db, jid)
    assert row["status"] == "done", row
    assert "counts" in row["result"] and "data" in row["result"]  # small: inline


async def test_job_artifact_gating(ac, school, db, monkeypatch):

    h = await _login(ac, school["email"])
    # A job with no artifact: 404. Use a done csv job... simpler: fabricate.
    jid, _ = await enqueue(
        db,
        school_id=school["school"],
        kind="tenant_export",
        payload={},
        idempotency_key="art1",
    )
    await db.execute(
        text(
            "UPDATE background_jobs SET status = 'done', result = CAST('{}' AS jsonb) WHERE id = :i"
        ),
        {"i": str(jid)},
    )
    await db.commit()
    assert (await ac.get(f"{API}/jobs/{jid}/artifact", headers=h)).status_code == 404
    # Pending job with a key: 409 until done.
    jid2, _ = await enqueue(
        db,
        school_id=school["school"],
        kind="tenant_export",
        payload={},
        idempotency_key="art2",
    )
    await db.execute(
        text(
            "UPDATE background_jobs SET status = 'queued', result = CAST(:r AS jsonb) WHERE id = :i"
        ),
        {"r": '{"storage_key": "doc_x.pdf"}', "i": str(jid2)},
    )
    await db.commit()
    assert (await ac.get(f"{API}/jobs/{jid2}/artifact", headers=h)).status_code == 409
    # Done + key: signed URL (real HMAC, no network).
    await db.execute(
        text("UPDATE background_jobs SET status = 'done' WHERE id = :i"), {"i": str(jid2)}
    )
    await db.commit()
    r = await ac.get(f"{API}/jobs/{jid2}/artifact", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["download_url"].startswith("https://")


async def test_broadcast_boundary_validation(ac, school):
    h = await _login(ac, school["email"])
    base = {"recipient_type": "Parents", "message_content": "hi"}
    r = await ac.post(f"{API}/communication/broadcast", headers=h, json={**base, "channel": "SMS"})
    assert r.status_code == 400, r.text
    r = await ac.post(
        f"{API}/communication/broadcast",
        headers=h,
        json={"recipient_type": "Class", "channel": "Email", "message_content": "hi"},
    )
    assert r.status_code == 400, r.text  # Class without target => no recipients


async def test_cli_purge_and_reconcile(db, school, monkeypatch):
    # NOTE: worker_main() uses asyncio.run, which cannot nest inside this
    # async test — drive the underlying coroutines (arg parsing is trivial).
    from sqlalchemy.ext.asyncio import create_async_engine as _create_engine

    import app.worker.worker as workermod

    monkeypatch.setattr(
        workermod, "create_worker_engine", lambda: _create_engine(settings.async_database_uri)
    )
    sid = school["school"]
    jid, _ = await enqueue(
        db,
        school_id=sid,
        kind="csv_import",
        payload={},
        idempotency_key="purge1",
    )
    await db.execute(
        text(
            "UPDATE background_jobs SET status = 'failed', updated_at = now() - interval '40 days' WHERE id = :i"
        ),
        {"i": str(jid)},
    )
    await db.commit()
    assert await workermod._purge_old_jobs(30) >= 1
    assert await get_job(db, jid) is None
    # Reconcile sweep enqueues per razorpay-enabled school (hourly idempotent).
    await db.execute(
        text("UPDATE schools SET razorpay_enabled = TRUE WHERE id = :s"), {"s": str(sid)}
    )
    await db.commit()
    from datetime import datetime, timezone

    assert await workermod._enqueue_reconcile_sweep() >= 1
    row = await find_by_key(
        db, sid, f"reconcile:{sid}:" + datetime.now(timezone.utc).strftime("%Y%m%d%H")
    )
    assert row is not None and row["kind"] == "reconcile_sweep"
    # Second tick dedupes (same hourly key).
    n_before = (
        await db.execute(
            text(
                "SELECT count(*) FROM background_jobs WHERE school_id = :s AND kind = 'reconcile_sweep'"
            ),
            {"s": str(sid)},
        )
    ).scalar()
    await workermod._enqueue_reconcile_sweep()
    n_after = (
        await db.execute(
            text(
                "SELECT count(*) FROM background_jobs WHERE school_id = :s AND kind = 'reconcile_sweep'"
            ),
            {"s": str(sid)},
        )
    ).scalar()
    assert n_before == n_after == 1
