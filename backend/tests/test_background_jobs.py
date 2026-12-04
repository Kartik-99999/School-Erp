"""Background jobs queue (G11): idempotent enqueue, atomic claims, bounded
retries, stale-claim recovery, tenant-scoped monitoring, and the broadcast
fan-out migrated end to end. Needs local Postgres (same settings as the rest
of the DB-backed suite); the RLS test additionally needs the educore_app
role (skipped otherwise, like test_rls_isolation).
"""

import uuid
from datetime import timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.main import app
from app.worker.queue import (
    claim,
    enqueue,
    fail,
    find_by_key,
    get_job,
    purge_old,
    set_tenant,
)
from app.worker.worker import main as worker_main
from app.worker.worker import run_loop, run_one

API = settings.API_V1_STR
PW = "J0bPass!23"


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
        pytest.skip("DB not reachable for background-jobs tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def app_client():
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=True
    ) as ac:
        yield ac
    # Drop pooled app connections: asyncpg connections are loop-bound, so a
    # pool carried into the next test's loop breaks (repo-wide convention).
    await app_engine.dispose()


@pytest_asyncio.fixture
async def school(db):
    """A school + School Admin login. Yields ids; cleans jobs/users/etc."""
    from app.core.security import get_password_hash

    suf = uuid.uuid4().hex[:8]
    school = (
        await db.execute(
            text(
                "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Trial') RETURNING id"
            ),
            {"n": f"Jobs {suf}", "s": f"jobs-{suf}"},
        )
    ).scalar()
    role = (
        await db.execute(
            text("INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"),
            {"s": str(school)},
        )
    ).scalar()
    email = f"jobs-{suf}@x.com"
    await db.execute(
        text(
            "INSERT INTO users (school_id, email, hashed_password, role_id)"
            " VALUES (:s, :e, :p, :r)"
        ),
        {"s": str(school), "e": email, "p": get_password_hash(PW), "r": str(role)},
    )
    await db.commit()
    yield {"school": school, "email": email}
    for tbl in ("background_jobs", "messages_log", "students", "parents", "audit_logs"):
        await db.execute(text(f"DELETE FROM {tbl} WHERE school_id = :s"), {"s": str(school)})
    await db.execute(
        text(
            "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
        ),
        {"s": str(school)},
    )
    await db.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": str(school)})
    await db.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": str(school)})
    await db.execute(text("DELETE FROM schools WHERE id = :s"), {"s": str(school)})
    await db.commit()


async def _login(app_client, email):
    r = await app_client.post(f"{API}/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text[:200]
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_enqueue_is_idempotent(db, school):
    sid = school["school"]
    j1, c1 = await enqueue(db, school_id=sid, kind="k", payload={"a": 1}, idempotency_key="dup")
    j2, c2 = await enqueue(db, school_id=sid, kind="k", payload={"a": 2}, idempotency_key="dup")
    assert (c1, c2) == (True, False)
    assert str(j1) == str(j2)
    assert (await get_job(db, j1))["payload"] == {"a": 1}  # first write wins
    n = (
        await db.execute(
            text("SELECT count(*) FROM background_jobs WHERE school_id = :s"), {"s": str(sid)}
        )
    ).scalar()
    assert n == 1


async def test_concurrent_claims_are_disjoint(db, school):
    import asyncio

    sid = school["school"]
    ours = set()
    for i in range(4):
        jid, _ = await enqueue(db, school_id=sid, kind="k", payload={}, idempotency_key=f"c{i}")
        ours.add(str(jid))

    # The queue is global by design (cross-tenant worker), so older foreign
    # jobs may be claimed before ours — workers claim until this test's jobs
    # are all taken, and the assertions below only cover test-owned rows.
    seen: set = set()

    async def one(w):
        eng = create_async_engine(settings.async_database_uri)
        S = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
        got = []
        async with S() as s:
            for _ in range(64):
                if ours.issubset(seen):
                    break
                job = await claim(s, w)
                if job:
                    got.append(str(job["id"]))
                    seen.add(str(job["id"]))
                else:
                    await asyncio.sleep(0.02)
        await eng.dispose()
        return got

    a, b = await asyncio.gather(one("w-a"), one("w-b"))
    assert ours.issubset(set(a) | set(b)), "test jobs were not all claimed"
    assert not (set(a) & set(b)), "same job claimed by two workers"
    assert len(a) == len(set(a)) and len(b) == len(set(b)), "worker claimed a job twice"


async def test_fail_retries_then_terminal(db, school):
    sid = school["school"]
    jid, _ = await enqueue(
        db, school_id=sid, kind="k", payload={}, idempotency_key="rt", max_attempts=2
    )
    job = await claim(db, "w")
    assert job["attempts"] == 1
    assert await fail(db, job, "boom") == "queued"
    row = await get_job(db, jid)
    assert row["status"] == "queued" and row["run_at"] > row["updated_at"] - timedelta(seconds=1)
    assert "boom" in (row["last_error"] or "")
    # Not yet due -> unclaimable; force due and exhaust.
    assert await claim(db, "w") is None
    await db.execute(
        text("UPDATE background_jobs SET run_at = now() - interval '1 minute' WHERE id = :i"),
        {"i": str(jid)},
    )
    await db.commit()
    job2 = await claim(db, "w")
    assert job2["attempts"] == 2
    assert await fail(db, job2, "boom2") == "failed"
    assert (await get_job(db, jid))["status"] == "failed"


async def test_stale_running_claim_is_reclaimed(db, school):
    sid = school["school"]
    jid, _ = await enqueue(db, school_id=sid, kind="k", payload={}, idempotency_key="stale")
    job = await claim(db, "dead-worker")
    assert await claim(db, "w2") is None  # fresh claim is exclusive
    await db.execute(
        text("UPDATE background_jobs SET locked_at = now() - interval '11 minutes' WHERE id = :i"),
        {"i": str(jid)},
    )
    await db.commit()
    job2 = await claim(db, "w2")
    assert str(job2["id"]) == str(job["id"]) and job2["attempts"] == 2
    assert job2["locked_by"] == "w2"


async def test_unknown_kind_fails_fast_without_retries(db, school):
    sid = school["school"]
    jid, _ = await enqueue(db, school_id=sid, kind="nope", payload={}, idempotency_key="unk")
    assert await run_one(db, "w") is True
    row = await get_job(db, jid)
    assert row["status"] == "failed" and "unknown job kind" in (row["last_error"] or "")


async def test_run_one_empty_queue(db):
    assert await run_one(db, "w") is False


async def test_handler_exception_retries_with_backoff(db, school):
    from app.worker.jobs import HANDLERS

    async def boom(db, job):
        raise RuntimeError("downstream on fire")

    HANDLERS["boom"] = boom
    try:
        sid = school["school"]
        jid, _ = await enqueue(
            db, school_id=sid, kind="boom", payload={}, idempotency_key="boom", max_attempts=3
        )
        assert await run_one(db, "w") is True
        row = await get_job(db, jid)
        assert row["status"] == "queued" and "RuntimeError" in (row["last_error"] or "")
    finally:
        del HANDLERS["boom"]


async def test_run_loop_stop_after_and_stop_event(db, school):
    import asyncio

    sid = school["school"]
    await enqueue(db, school_id=sid, kind="nope", payload={}, idempotency_key="loop1")
    n = await run_loop(asyncio.Event(), "w", poll_interval=0.01, stop_after=1)
    assert n == 1
    stop = asyncio.Event()
    stop.set()
    assert await run_loop(stop, "w", poll_interval=0.01) == 0


async def test_run_loop_survives_transient_error(monkeypatch):
    import asyncio

    import app.worker.worker as worker_mod

    calls = []
    stop = asyncio.Event()

    async def flaky(db, wid):
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("db blip")
        stop.set()
        return False

    monkeypatch.setattr(worker_mod, "run_one", flaky)
    assert await run_loop(stop, "w", poll_interval=0.01) == 0
    assert len(calls) == 2


async def test_main_once_processes_one_job(db, school):
    import anyio.to_thread

    sid = school["school"]
    await enqueue(db, school_id=sid, kind="nope", payload={}, idempotency_key="main1")
    # main() owns its loop via asyncio.run, so it runs in a worker thread.
    assert await anyio.to_thread.run_sync(worker_main, ["--once", "--poll", "0.01"]) == 0
    # Empty queue: --once exits instead of hanging.
    assert await anyio.to_thread.run_sync(worker_main, ["--once", "--poll", "0.01"]) == 0


async def test_purge_old_deletes_only_aged_terminal(db, school):
    sid = school["school"]
    old, _ = await enqueue(db, school_id=sid, kind="k", payload={}, idempotency_key="old")
    await db.execute(
        text(
            "UPDATE background_jobs SET status='done', updated_at = now() - interval '40 days' WHERE id = :i"
        ),
        {"i": str(old)},
    )
    await db.commit()
    await enqueue(db, school_id=sid, kind="k", payload={}, idempotency_key="new")
    assert await purge_old(db, older_than_days=30) == 1
    assert await get_job(db, old) is None


async def test_broadcast_whatsapp_branch(db, school, monkeypatch):
    """WhatsApp broadcasts gate on the school flag and resolve the log."""
    from app.worker import jobs as jobs_mod

    sid = school["school"]
    await db.execute(
        text("UPDATE schools SET whatsapp_enabled = TRUE WHERE id = :s"), {"s": str(sid)}
    )
    log = (
        await db.execute(
            text(
                "INSERT INTO messages_log (school_id, channel, recipient_type,"
                " recipient_count, message_content, status)"
                " VALUES (:s, 'WhatsApp', 'Parents', 1, 'hi', 'Processing') RETURNING id"
            ),
            {"s": str(sid)},
        )
    ).scalar()
    await db.commit()
    sent = []
    monkeypatch.setattr(
        jobs_mod, "send_whatsapp_if_enabled", lambda school, to, msg: sent.append(to) or True
    )
    await enqueue(
        db,
        school_id=sid,
        kind="broadcast_fanout",
        payload={
            "recipients": ["+911234567890"],
            "channel": "WhatsApp",
            "subject": "",
            "message_content": "hi",
            "log_id": str(log),
        },
        idempotency_key="wa1",
    )
    assert await run_one(db, "w") is True
    assert sent == ["+911234567890"]
    st = (
        await db.execute(text("SELECT status FROM messages_log WHERE id = :i"), {"i": str(log)})
    ).scalar()
    assert st == "Sent"


async def test_broadcast_unknown_channel_marks_failed(db, school):
    sid = school["school"]
    log = (
        await db.execute(
            text(
                "INSERT INTO messages_log (school_id, channel, recipient_type,"
                " recipient_count, message_content, status)"
                " VALUES (:s, 'SMS', 'Parents', 1, 'hi', 'Processing') RETURNING id"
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
            "recipients": ["x"],
            "channel": "SMS",
            "subject": "",
            "message_content": "hi",
            "log_id": str(log),
        },
        idempotency_key="sms1",
    )
    assert await run_one(db, "w") is True
    row = await get_job(db, jid)
    # S12: corrupt payloads fail the job terminally (no pointless retries)...
    assert row["status"] == "failed" and row["attempts"] == 1
    # ...while still resolving the log (never stuck at Processing).
    st = (
        await db.execute(text("SELECT status FROM messages_log WHERE id = :i"), {"i": str(log)})
    ).scalar()
    assert st == "Failed"


async def test_broadcast_end_to_end_via_worker(db, school, app_client, monkeypatch):
    """POST /communication/broadcast -> durable job -> worker sends -> log
    resolves to Sent; a double POST dedupes to one job."""
    from app.worker import jobs as jobs_mod

    sid = school["school"]
    h = await _login(app_client, school["email"])
    await db.execute(
        text(
            "INSERT INTO parents (school_id, father_name, primary_contact_email)"
            " VALUES (:s, 'Dad', :e)"
        ),
        {"s": str(sid), "e": f"par-{uuid.uuid4().hex[:8]}@x.com"},
    )
    await db.commit()

    body = {
        "recipient_type": "Parents",
        "channel": "Email",
        "subject": "Hello",
        "message_content": "test broadcast",
    }
    r1 = await app_client.post(f"{API}/communication/broadcast", headers=h, json=body)
    assert r1.status_code == 200, r1.text[:300]
    r2 = await app_client.post(f"{API}/communication/broadcast", headers=h, json=body)
    assert r2.status_code == 200
    n = (
        await db.execute(
            text("SELECT count(*) FROM background_jobs WHERE school_id = :s"), {"s": str(sid)}
        )
    ).scalar()
    assert n == 1  # double submit -> one job
    logs = (
        await db.execute(
            text("SELECT count(*) FROM messages_log WHERE school_id = :s"), {"s": str(sid)}
        )
    ).scalar()
    assert logs == 1  # ... and one log (pre-check dedupes the common case)

    sent = []
    monkeypatch.setattr(jobs_mod, "send_email", lambda to, subj, content: sent.append(to) or True)
    assert await run_one(db, "w") is True
    assert len(sent) == 1
    key = (
        await db.execute(
            text("SELECT idempotency_key FROM background_jobs WHERE school_id = :s"),
            {"s": str(sid)},
        )
    ).scalar()
    job = await find_by_key(db, sid, key)
    assert job["status"] == "done" and job["result"]["status"] == "Sent"
    st = (
        await db.execute(
            text("SELECT status FROM messages_log WHERE school_id = :s"), {"s": str(sid)}
        )
    ).scalar()
    assert st == "Sent"  # the old path left this stuck at Processing

    # Monitoring endpoints see the finished job (tenant-scoped).
    stats = await app_client.get(f"{API}/jobs/stats", headers=h)
    assert stats.status_code == 200 and stats.json()["data"]["done"] == 1
    lst = await app_client.get(f"{API}/jobs", headers=h)
    assert lst.status_code == 200 and len(lst.json()["data"]) == 1
    det = await app_client.get(f"{API}/jobs/{job['id']}", headers=h)
    assert det.status_code == 200 and det.json()["data"]["kind"] == "broadcast_fanout"


async def test_job_detail_cross_tenant_404(db, school, app_client):
    h = await _login(app_client, school["email"])
    other = uuid.uuid4()
    jid, _ = await enqueue(db, school_id=other, kind="k", payload={}, idempotency_key="x")
    try:
        r = await app_client.get(f"{API}/jobs/{jid}", headers=h)
        assert r.status_code == 404
    finally:
        await db.execute(text("DELETE FROM background_jobs WHERE id = :i"), {"i": str(jid)})
        await db.commit()


async def test_queue_scoping_under_app_role(school):
    """Under the NOBYPASSRLS app role: tenant context sees only that tenant's
    jobs; the worker's claim bypass sees across tenants."""
    app_role = settings.APP_DB_USER or "educore_app"
    app_pw = settings.APP_DB_PASSWORD or "educore_app"
    uri = (
        f"postgresql+asyncpg://{app_role}:{app_pw}@{settings.POSTGRES_SERVER}:"
        f"{settings.POSTGRES_PORT}/{settings.POSTGRES_DB}"
    )
    if not await _reachable(uri):
        pytest.skip(f"RLS role {app_role!r} not reachable — run enable_rls.py on a local DB")
    sid = school["school"]
    other = uuid.uuid4()
    # A foreign-tenant row, inserted as owner (the app role could never write it).
    owner = create_async_engine(settings.async_database_uri)
    OS = async_sessionmaker(bind=owner, class_=AsyncSession, expire_on_commit=False)
    async with OS() as s:
        await s.execute(
            text(
                "INSERT INTO background_jobs (school_id, kind, idempotency_key)"
                " VALUES (:o, 'k', 'rls2')"
            ),
            {"o": str(other)},
        )
        await s.commit()
    eng = create_async_engine(uri)
    S = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with S() as s:
            await set_tenant(s, sid)
            _, created = await enqueue(
                s, school_id=sid, kind="k", payload={}, idempotency_key="rls1"
            )
            assert created is True
            # Tenant-scoped read: only the own row is visible (the policy, not
            # just the filter — two rows exist).
            await set_tenant(s, sid)
            n = (await s.execute(text("SELECT count(*) FROM background_jobs"))).scalar()
            await s.commit()
            assert n == 1
            # Cross-tenant claim works via the claim's own bypass.
            got = await claim(s, "w-rls")
            assert got is not None
    finally:
        await eng.dispose()
        async with OS() as s:
            await s.execute(
                text("DELETE FROM background_jobs WHERE idempotency_key IN ('rls1', 'rls2')")
            )
            await s.commit()
        await owner.dispose()
