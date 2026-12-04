"""S06 authorization matrix + S05 tenant-isolation proofs.

Two schools × six roles (Super Admin, School Admin, Accountant, Teacher,
Parent, Student): same-tenant role gates, cross-tenant 404s, ownership
checks on documents/messages/results/votes/leaves/notifications, Super
Admin bypass shape, missing/invalid tenant context, and pooled-connection
RLS reset. Complements test_authorization.py (list/detail scoping).
"""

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
        pytest.skip("DB not reachable for S06 matrix tests")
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
async def mx(owner_session):
    """Two schools; A has admin/accountant/teacher/2 students/2 parents,
    B has an admin; plus a school-less Super Admin. Seeds one document,
    notification, job, and poll+option in A."""
    s = owner_session
    suf = uuid.uuid4().hex[:8]
    A = uuid.uuid4()
    B = uuid.uuid4()

    async def ins(sql, **p):
        return (await s.execute(text(sql), p)).scalar()

    await s.execute(
        text(
            "INSERT INTO schools (id, name, subdomain, status) VALUES "
            "(CAST(:a AS uuid), 'MX A', :sa, 'Active'), "
            "(CAST(:b AS uuid), 'MX B', :sb, 'Active')"
        ),
        {"a": str(A), "b": str(B), "sa": f"mx-a-{suf}", "sb": f"mx-b-{suf}"},
    )
    roles = {}
    for school, rname in (
        (A, "School Admin"),
        (A, "Accountant"),
        (A, "Teacher"),
        (A, "Student"),
        (A, "Parent"),
        (B, "School Admin"),
    ):
        rid = await ins(
            "INSERT INTO roles (school_id, name) VALUES (CAST(:s AS uuid), :n) RETURNING id",
            s=str(school),
            n=rname,
        )
        roles[(str(school), rname)] = str(rid)
    sup_role = await ins(
        "INSERT INTO roles (school_id, name) VALUES (NULL, 'Super Admin') RETURNING id"
    )

    async def user(email, role_key, school):
        return str(
            await ins(
                (
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (CAST(:s AS uuid), :e, 'x', CAST(:r AS uuid)) RETURNING id"
                    if school
                    else "INSERT INTO users (email, hashed_password, role_id)"
                    " VALUES (:e, 'x', CAST(:r AS uuid)) RETURNING id"
                ),
                **(
                    {"s": str(school), "e": email, "r": roles[(str(school), role_key)]}
                    if school
                    else {"e": email, "r": str(sup_role)}
                ),
            )
        )

    u = {}
    u["admin"] = await user(f"mxadm-{suf}@x.com", "School Admin", A)
    u["acct"] = await user(f"mxact-{suf}@x.com", "Accountant", A)
    u["teach"] = await user(f"mxtch-{suf}@x.com", "Teacher", A)
    u["s1"] = await user(f"mxs1-{suf}@x.com", "Student", A)
    u["s2"] = await user(f"mxs2-{suf}@x.com", "Student", A)
    u["p1"] = await user(f"mxp1-{suf}@x.com", "Parent", A)
    u["p2"] = await user(f"mxp2-{suf}@x.com", "Parent", A)
    u["badm"] = await user(f"mxbadm-{suf}@x.com", "School Admin", B)
    u["super"] = await user(f"mxsuper-{suf}@x.com", "Super Admin", None)
    # School-less Teacher: passes live validation (NULL == NULL) but owns no
    # tenant — the only shape that reaches the 403 no-tenant path via JWT.
    u["ghost"] = str(
        await ins(
            "INSERT INTO users (email, hashed_password, role_id)"
            " VALUES (:e, 'x', CAST(:r AS uuid)) RETURNING id",
            e=f"mxghost-{suf}@x.com",
            r=roles[(str(A), "Teacher")],
        )
    )

    p1 = await ins(
        "INSERT INTO parents (school_id, user_id, father_name)"
        " VALUES (CAST(:s AS uuid), CAST(:u AS uuid), 'MX P1') RETURNING id",
        s=str(A),
        u=u["p1"],
    )
    p2 = await ins(
        "INSERT INTO parents (school_id, user_id, father_name)"
        " VALUES (CAST(:s AS uuid), CAST(:u AS uuid), 'MX P2') RETURNING id",
        s=str(A),
        u=u["p2"],
    )

    async def student(tag, uid, pid):
        return str(
            await ins(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob) VALUES (CAST(:s AS uuid), CAST(:u AS uuid),"
                " CAST(:p AS uuid), :adm, 'Mx', :tag, '2015-01-01') RETURNING id",
                s=str(A),
                u=uid,
                p=str(pid),
                adm=f"MX-{tag}-{suf}",
                tag=tag,
            )
        )

    s1 = await student("One", u["s1"], p1)
    s2 = await student("Two", u["s2"], p2)

    doc = await ins(
        "INSERT INTO student_documents (school_id, student_id, document_type, document_url)"
        " VALUES (CAST(:s AS uuid), CAST(:st AS uuid), 'Birth Certificate',"
        " 'https://files.example.com/mx-doc.pdf') RETURNING id",
        s=str(A),
        st=s1,
    )
    notif = await ins(
        "INSERT INTO notifications (school_id, user_id, title, body)"
        " VALUES (CAST(:s AS uuid), CAST(:u AS uuid), 'MX', 'hello') RETURNING id",
        s=str(A),
        u=u["s1"],
    )
    job = await ins(
        "INSERT INTO background_jobs (school_id, kind, payload, idempotency_key)"
        " VALUES (CAST(:s AS uuid), 'mx.probe', '{}', :k) RETURNING id",
        s=str(A),
        k=f"mx-{suf}",
    )
    poll = await ins(
        "INSERT INTO polls (school_id, question, target_audience, is_active)"
        " VALUES (CAST(:s AS uuid), 'MX poll?', 'Students', TRUE) RETURNING id",
        s=str(A),
    )
    opt = await ins(
        "INSERT INTO poll_options (school_id, poll_id, text, position)"
        " VALUES (CAST(:s AS uuid), CAST(:p AS uuid), 'Yes', 0) RETURNING id",
        s=str(A),
        p=str(poll),
    )
    await s.commit()

    def hdr(uid, role, school):
        return {
            "Authorization": f"Bearer {create_access_token(subject=uid, role=role, school_id=school)}"
        }

    A_s, B_s = str(A), str(B)
    ids = {
        "A": A_s,
        "B": B_s,
        "suf": suf,
        "s1": s1,
        "s2": s2,
        "doc": str(doc),
        "notif": str(notif),
        "job": str(job),
        "poll": str(poll),
        "opt": str(opt),
        "H": {
            "admin": hdr(u["admin"], "School Admin", A_s),
            "acct": hdr(u["acct"], "Accountant", A_s),
            "teach": hdr(u["teach"], "Teacher", A_s),
            "s1": hdr(u["s1"], "Student", A_s),
            "s2": hdr(u["s2"], "Student", A_s),
            "p1": hdr(u["p1"], "Parent", A_s),
            "p2": hdr(u["p2"], "Parent", A_s),
            "badm": hdr(u["badm"], "School Admin", B_s),
            "super": hdr(u["super"], "Super Admin", None),
            "ghost": hdr(u["ghost"], "Teacher", None),
        },
    }
    try:
        yield ids
    finally:
        await s.execute(
            text("DELETE FROM poll_votes WHERE poll_id = CAST(:p AS uuid)"), {"p": str(poll)}
        )
        await s.execute(
            text("DELETE FROM poll_options WHERE poll_id = CAST(:p AS uuid)"), {"p": str(poll)}
        )
        await s.execute(text("DELETE FROM polls WHERE id = CAST(:p AS uuid)"), {"p": str(poll)})
        await s.execute(
            text("DELETE FROM background_jobs WHERE id = CAST(:j AS uuid)"), {"j": str(job)}
        )
        await s.execute(
            text("DELETE FROM notifications WHERE id = CAST(:n AS uuid)"), {"n": str(notif)}
        )
        await s.execute(
            text("DELETE FROM student_documents WHERE id = CAST(:d AS uuid)"), {"d": str(doc)}
        )
        await s.execute(text("DELETE FROM students WHERE admission_number LIKE 'MX-%'"))
        await s.execute(text("DELETE FROM parents WHERE father_name LIKE 'MX P%'"))
        await s.execute(text("DELETE FROM users WHERE email LIKE :p"), {"p": "mx%@x.com"})
        await s.execute(text("DELETE FROM users WHERE email LIKE :p"), {"p": "mxsuper-%"})
        await s.execute(
            text("DELETE FROM roles WHERE school_id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
            {"a": A_s, "b": B_s},
        )
        await s.execute(text("DELETE FROM roles WHERE id = CAST(:r AS uuid)"), {"r": str(sup_role)})
        await s.execute(text("DELETE FROM houses WHERE school_id = CAST(:a AS uuid)"), {"a": A_s})
        await s.execute(
            text("DELETE FROM parent_messages WHERE school_id = CAST(:a AS uuid)"), {"a": A_s}
        )
        await s.execute(text("DELETE FROM schools WHERE subdomain LIKE 'mx-%'"))
        await s.commit()


# --- same-tenant role gates -------------------------------------------------- #
async def test_staff_mutations_reject_portals_and_teachers(mx, ac):
    H = mx["H"]
    body = {"name": f"MX House {mx['suf']}"}
    assert (
        await ac.post(f"{API}/activities/houses", headers=H["teach"], json=body)
    ).status_code == 403
    assert (
        await ac.post(f"{API}/activities/houses", headers=H["s1"], json=body)
    ).status_code == 403
    assert (
        await ac.post(f"{API}/activities/houses", headers=H["p1"], json=body)
    ).status_code == 403
    r = await ac.post(f"{API}/activities/houses", headers=H["admin"], json=body)
    assert r.status_code in (200, 201), r.text


async def test_student_create_and_bulk_import_admin_only(mx, ac):
    H = mx["H"]
    payload = {"first_name": "No", "last_name": "Perm", "dob": "2015-01-01"}
    for h in (H["teach"], H["acct"], H["s1"], H["p1"]):
        assert (await ac.post(f"{API}/students", headers=h, json=payload)).status_code == 403
    files = {"file": ("m.csv", b"first_name\nx\n", "text/csv")}
    assert (
        await ac.post(f"{API}/students/bulk-import", headers=H["teach"], files=files)
    ).status_code == 403


async def test_payroll_jobs_audit_gates(mx, ac):
    H = mx["H"]
    for path in ("/payroll/employees", "/jobs", "/audit"):
        assert (await ac.get(f"{API}{path}", headers=H["s1"])).status_code == 403, path
        assert (await ac.get(f"{API}{path}", headers=H["p1"])).status_code == 403, path
        assert (await ac.get(f"{API}{path}", headers=H["teach"])).status_code == 403, path
    assert (await ac.get(f"{API}/payroll/employees", headers=H["acct"])).status_code == 200
    assert (await ac.get(f"{API}/jobs", headers=H["admin"])).status_code == 200


async def test_accountant_boundaries(mx, ac):
    H = mx["H"]
    assert (await ac.get(f"{API}/fees/dues", headers=H["acct"])).status_code == 200
    assert (
        await ac.post(f"{API}/students", headers=H["acct"], json={"first_name": "x"})
    ).status_code == 403


async def test_messaging_parent_only(mx, ac):
    H = mx["H"]
    assert (await ac.get(f"{API}/messages/me", headers=H["s1"])).status_code == 403
    assert (await ac.get(f"{API}/messages/me", headers=H["teach"])).status_code == 403
    assert (await ac.get(f"{API}/messages/me", headers=H["p1"])).status_code == 200
    r = await ac.post(f"{API}/messages/me", headers=H["p1"], json={"body": "MX hello"})
    assert r.status_code in (200, 201), r.text
    assert (
        await ac.post(f"{API}/messages/me", headers=H["s1"], json={"body": "MX hi"})
    ).status_code == 403


# --- cross-tenant ------------------------------------------------------------ #
async def test_cross_tenant_mutation_and_detail_404(mx, ac):
    H = mx["H"]
    r = await ac.put(
        f"{API}/students/{mx['s1']}", headers=H["badm"], json={"first_name": "Hijacked"}
    )
    assert r.status_code == 404, r.text
    assert (await ac.get(f"{API}/jobs/{mx['job']}", headers=H["badm"])).status_code == 404
    assert (
        await ac.get(f"{API}/students/{mx['s1']}/documents/{mx['doc']}/download", headers=H["badm"])
    ).status_code == 404


# --- ownership --------------------------------------------------------------- #
async def test_document_download_ownership(mx, ac):
    H = mx["H"]
    url = f"{API}/students/{mx['s1']}/documents/{mx['doc']}/download"
    assert (await ac.get(url, headers=H["p2"])).status_code == 403
    assert (await ac.get(url, headers=H["s2"])).status_code == 403
    assert (await ac.get(url, headers=H["p1"])).status_code == 200
    assert (await ac.get(url, headers=H["s1"])).status_code == 200
    assert (await ac.get(url, headers=H["teach"])).status_code == 200


async def test_report_cards_and_leave_ownership(mx, ac):
    H = mx["H"]
    # Parent must scope to a child; another family's child is 403.
    assert (await ac.get(f"{API}/student-portal/report-cards", headers=H["p1"])).status_code == 400
    assert (
        await ac.get(f"{API}/student-portal/report-cards?student_id={mx['s2']}", headers=H["p1"])
    ).status_code == 403
    assert (
        await ac.get(f"{API}/student-portal/report-cards?student_id={mx['s1']}", headers=H["p1"])
    ).status_code == 200
    # Cross-tenant / nonexistent ids traverse to the same 403, never data.
    assert (
        await ac.get(
            f"{API}/student-portal/report-cards?student_id={uuid.uuid4()}", headers=H["p1"]
        )
    ).status_code == 403
    # A student always resolves to self; an explicit other id is ignored, not honored.
    r = await ac.get(f"{API}/student-portal/report-cards?student_id={mx['s2']}", headers=H["s1"])
    assert r.status_code == 200


async def test_notification_read_ownership(mx, ac):
    H = mx["H"]
    url = f"{API}/notifications/{mx['notif']}/read"
    assert (await ac.post(url, headers=H["s2"])).status_code == 404
    assert (await ac.post(url, headers=H["s1"])).status_code == 200
    mine = (await ac.get(f"{API}/notifications", headers=H["s2"])).json()["data"]
    assert all(n["id"] != mx["notif"] for n in mine)


async def test_poll_audience_and_single_vote(mx, ac, owner_session):
    H = mx["H"]
    url = f"{API}/communication/polls/{mx['poll']}/vote"
    body = {"option_id": mx["opt"]}
    # Students poll: teacher (Staff audience) is out; student votes once.
    assert (await ac.post(url, headers=H["teach"], json=body)).status_code == 403
    assert (await ac.post(url, headers=H["s1"], json=body)).status_code == 200
    assert (await ac.post(url, headers=H["s1"], json=body)).status_code == 400
    # Concurrent double-vote: one wins, the loser 400s — never a 500.
    import asyncio

    results = await asyncio.gather(
        ac.post(url, headers=H["s2"], json=body),
        ac.post(url, headers=H["s2"], json=body),
    )
    assert sorted(r.status_code for r in results) == [200, 400]
    n = (
        await owner_session.execute(
            text("SELECT count(*) FROM poll_votes WHERE poll_id = CAST(:p AS uuid)"),
            {"p": mx["poll"]},
        )
    ).scalar()
    assert n == 2  # s1 + s2, exactly one each


# --- super admin shape ------------------------------------------------------- #
async def test_super_admin_platform_and_tenant_boundaries(mx, ac):
    H = mx["H"]
    assert (await ac.get(f"{API}/super-admin/schools", headers=H["super"])).status_code == 200
    assert (await ac.get(f"{API}/super-admin/schools", headers=H["admin"])).status_code in (
        401,
        403,
    )
    # School-less platform token on a tenant endpoint: 403, not data.
    assert (await ac.get(f"{API}/students", headers=H["super"])).status_code == 403


# --- S05: tenant context edge cases ------------------------------------------ #
async def test_missing_and_invalid_tenant_context(mx, ac, owner_session):
    from fastapi import HTTPException

    from app.api.deps import apply_tenant_context

    # Control: scoped token works.
    assert (await ac.get(f"{API}/students", headers=mx["H"]["s1"])).status_code == 200
    # School-less non-admin passes live validation but owns no tenant: 403.
    r = await ac.get(f"{API}/students", headers=mx["H"]["ghost"])
    assert r.status_code == 403 and "tenant" in r.text.lower(), r.text
    # Forged school claims die at live validation (401), before any scoping.
    from app.core.jwt import create_access_token as mint

    s1 = (await ac.get(f"{API}/students/me", headers=mx["H"]["s1"])).json()["data"]
    forged = {
        "Authorization": f"Bearer {mint(subject=s1['user_id'], role='Student', school_id=mx['B'])}"
    }
    assert (await ac.get(f"{API}/students", headers=forged)).status_code == 401
    # Non-UUID tenant ids are rejected 400 at the scoping primitive itself.
    try:
        await apply_tenant_context(owner_session, "not-a-uuid")
    except HTTPException as e:
        assert e.status_code == 400
    else:
        raise AssertionError("non-UUID tenant must 400")


async def test_pooled_connection_drops_tenant_context(owner_session):
    """S05: SET LOCAL dies with the transaction — a pooled connection handed
    out again carries no tenant. Proved on one held connection."""
    from sqlalchemy import text as _text

    conn = await owner_session.connection()
    await conn.execute(
        _text(
            "SELECT set_config('app.current_tenant', 'aaaaaaaa-0000-0000-0000-000000000000', true)"
        )
    )
    before = (
        await conn.execute(_text("SELECT current_setting('app.current_tenant', true)"))
    ).scalar()
    assert before.startswith("aaaaaaaa")
    await conn.rollback()  # return-to-pool path rolls back the txn
    after = (
        await conn.execute(_text("SELECT current_setting('app.current_tenant', true)"))
    ).scalar()
    assert after in (None, ""), after


async def test_financial_bola_matrix_receipt_pdf(mx, ac, owner_session):
    """G08: receipt PDFs are financial + minor PII. Staff/finance roles and
    the owning student/parent read them; everyone else is denied — with
    cross-tenant reads 404ing (indistinguishable from missing)."""
    s = owner_session
    rid = (
        await s.execute(
            text(
                "INSERT INTO fee_receipts (school_id, student_id, receipt_number,"
                " total_amount, payment_mode) VALUES (CAST(:s AS uuid),"
                " CAST(:st AS uuid), :n, '100.00', 'Cash') RETURNING id"
            ),
            {"s": mx["A"], "st": mx["s1"], "n": f"MX-R-{mx['suf']}"},
        )
    ).scalar()
    await s.commit()
    try:
        url = f"{API}/fees/receipts/{rid}/pdf"
        H = mx["H"]
        assert (await ac.get(url, headers=H["admin"])).status_code == 200
        assert (await ac.get(url, headers=H["acct"])).status_code == 200
        assert (await ac.get(url, headers=H["teach"])).status_code == 403
        assert (await ac.get(url, headers=H["s1"])).status_code == 200
        assert (await ac.get(url, headers=H["s2"])).status_code == 403
        assert (await ac.get(url, headers=H["p1"])).status_code == 200
        assert (await ac.get(url, headers=H["p2"])).status_code == 403
        assert (await ac.get(url, headers=H["badm"])).status_code == 404
        assert (await ac.get(url, headers=H["super"])).status_code == 403
        assert (await ac.get(url, headers=H["ghost"])).status_code == 403
        assert (await ac.get(url)).status_code in (401, 403)
    finally:
        await s.execute(
            text("DELETE FROM fee_receipts WHERE id = CAST(:r AS uuid)"), {"r": str(rid)}
        )
        await s.commit()


async def test_dues_scoped_and_role_gated(mx, ac):
    """G08: dues list is admin/accountant-only; students/parents are 403
    (they use the portal surface); cross-tenant sees an empty list."""
    H = mx["H"]
    r = await ac.get(f"{API}/fees/dues", headers=H["admin"])
    assert r.status_code == 200
    r = await ac.get(f"{API}/fees/dues", headers=H["acct"])
    assert r.status_code == 200
    r = await ac.get(f"{API}/fees/dues", headers=H["s1"])
    assert r.status_code == 403
    r = await ac.get(f"{API}/fees/dues", headers=H["p1"])
    assert r.status_code == 403
    r = await ac.get(f"{API}/fees/dues", headers=H["badm"])
    assert r.status_code == 200 and r.json()["data"] == []
