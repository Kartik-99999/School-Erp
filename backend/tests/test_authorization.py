"""Authorization regression tests for list/detail scoping (G03).

Seeds two tenants and mints one JWT per role directly (no login round-trips),
then proves over HTTP: Students see only themselves, Parents only their
children, staff-only views reject portals, audiences are role-derived, and
cross-tenant detail reads 404. Auto-skips without Postgres.
"""

import uuid
from datetime import date

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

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
async def scope():
    """Two schools; school A has admin/teacher/2 students/2 parents + per-feature
    rows. Yields ids + minted Authorization headers per role."""
    uri = settings.async_database_uri
    if not await _reachable(uri):
        pytest.skip("DB not reachable for authorization tests")
    owner = create_async_engine(uri)
    suf = uuid.uuid4().hex[:8]
    A, B = uuid.uuid4(), uuid.uuid4()
    ids = {"A": str(A), "B": str(B), "suf": suf}

    async def ins(sql, **p):
        return (await c.execute(text(sql), p)).scalar()

    async with owner.begin() as c:
        await c.execute(
            text(
                "INSERT INTO schools (id, name, subdomain, status) VALUES "
                "(CAST(:a AS uuid), 'AuthZ A', :sa, 'Active'), "
                "(CAST(:b AS uuid), 'AuthZ B', :sb, 'Active')"
            ),
            {"a": str(A), "b": str(B), "sa": f"authz-a-{suf}", "sb": f"authz-b-{suf}"},
        )
        roles = {}
        for school, rname in (
            (A, "School Admin"),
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

        async def user(email, role_key, school):
            uid = await ins(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (CAST(:s AS uuid), :e, 'x', CAST(:r AS uuid)) RETURNING id",
                s=str(school),
                e=email,
                r=roles[(str(school), role_key)],
            )
            return str(uid)

        u_admin = await user(f"adm-{suf}@x.com", "School Admin", A)
        u_teach = await user(f"tch-{suf}@x.com", "Teacher", A)
        u_s1 = await user(f"s1-{suf}@x.com", "Student", A)
        u_s2 = await user(f"s2-{suf}@x.com", "Student", A)
        u_p1 = await user(f"p1-{suf}@x.com", "Parent", A)
        u_p2 = await user(f"p2-{suf}@x.com", "Parent", A)
        u_badm = await user(f"badm-{suf}@x.com", "School Admin", B)

        p1 = await ins(
            "INSERT INTO parents (school_id, user_id, father_name)"
            " VALUES (CAST(:s AS uuid), CAST(:u AS uuid), 'P One') RETURNING id",
            s=str(A),
            u=u_p1,
        )
        p2 = await ins(
            "INSERT INTO parents (school_id, user_id, father_name)"
            " VALUES (CAST(:s AS uuid), CAST(:u AS uuid), 'P Two') RETURNING id",
            s=str(A),
            u=u_p2,
        )

        async def student(tag, user_id, parent_id):
            return await ins(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob) VALUES (CAST(:s AS uuid), CAST(:u AS uuid),"
                " CAST(:p AS uuid), :adm, 'Stu', :tag, '2015-01-01') RETURNING id",
                s=str(A),
                u=user_id,
                p=str(parent_id),
                adm=f"AUTHZ-{tag}-{suf}",
                tag=tag,
            )

        s1 = str(await student("One", u_s1, p1))
        s2 = str(await student("Two", u_s2, p2))
        ids.update(s1=s1, s2=s2)

        # Staff row for the teacher (bank fields set, to prove trimming).
        await c.execute(
            text(
                "INSERT INTO staff (school_id, user_id, first_name, last_name, employee_id,"
                " phone, address, bank_account_no, bank_ifsc, bank_name)"
                " VALUES (CAST(:s AS uuid), CAST(:u AS uuid), 'Tea', 'Cher', :e,"
                " '99999', 'Somewhere', 'ACC123', 'IFSC1', 'Bank')"
            ),
            {"s": str(A), "u": u_teach, "e": f"EMP-{suf}"},
        )
        # Academic year (transport/hostel FK).
        ay = await ins(
            "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
            " VALUES (CAST(:s AS uuid), 'AUTHZ', '2026-04-01', '2027-03-31', TRUE) RETURNING id",
            s=str(A),
        )
        # Library: one loan per student.
        book = await ins(
            "INSERT INTO library_books (school_id, title) VALUES (CAST(:s AS uuid), 'AuthZ') RETURNING id",
            s=str(A),
        )
        for sid in (s1, s2):
            await c.execute(
                text(
                    "INSERT INTO library_issues (school_id, book_id, student_id, status,"
                    " due_date, fine_amount, fine_paid) VALUES (CAST(:s AS uuid),"
                    " CAST(:b AS uuid), CAST(:st AS uuid), 'Issued', '2027-01-01', 0, FALSE)"
                ),
                {"s": str(A), "b": str(book), "st": sid},
            )
        # Transport: route + stop + both students aboard.
        route = await ins(
            "INSERT INTO transport_routes (school_id, name) VALUES (CAST(:s AS uuid), 'R1') RETURNING id",
            s=str(A),
        )
        stop = await ins(
            "INSERT INTO transport_stops (school_id, route_id, stop_name)"
            " VALUES (CAST(:s AS uuid), CAST(:r AS uuid), 'S1') RETURNING id",
            s=str(A),
            r=str(route),
        )
        for sid in (s1, s2):
            await c.execute(
                text(
                    "INSERT INTO student_transport (school_id, student_id, route_id, stop_id,"
                    " academic_year_id) VALUES (CAST(:s AS uuid), CAST(:st AS uuid),"
                    " CAST(:r AS uuid), CAST(:sp AS uuid), CAST(:ay AS uuid))"
                ),
                {"s": str(A), "st": sid, "r": str(route), "sp": str(stop), "ay": str(ay)},
            )
        ids["route"] = str(route)
        # Hostel: one room, both students allocated.
        bld = await ins(
            "INSERT INTO hostel_buildings (school_id, name) VALUES (CAST(:s AS uuid), 'H1') RETURNING id",
            s=str(A),
        )
        room = await ins(
            "INSERT INTO hostel_rooms (school_id, building_id, room_number)"
            " VALUES (CAST(:s AS uuid), CAST(:b AS uuid), '101') RETURNING id",
            s=str(A),
            b=str(bld),
        )
        for sid in (s1, s2):
            await c.execute(
                text(
                    "INSERT INTO hostel_allocations (school_id, student_id, room_id,"
                    " academic_year_id, status) VALUES (CAST(:s AS uuid), CAST(:st AS uuid),"
                    " CAST(:r AS uuid), CAST(:ay AS uuid), 'Active')"
                ),
                {"s": str(A), "st": sid, "r": str(room), "ay": str(ay)},
            )
        # Activities: house + club + sport, both students enrolled.
        house = await ins(
            "INSERT INTO houses (school_id, name) VALUES (CAST(:s AS uuid), 'H') RETURNING id",
            s=str(A),
        )
        club = await ins(
            "INSERT INTO clubs (school_id, name) VALUES (CAST(:s AS uuid), 'C') RETURNING id",
            s=str(A),
        )
        sport = await ins(
            "INSERT INTO sports (school_id, name) VALUES (CAST(:s AS uuid), 'S') RETURNING id",
            s=str(A),
        )
        ids.update(house=str(house), club=str(club), sport=str(sport))
        for sid in (s1, s2):
            await c.execute(
                text(
                    "INSERT INTO house_memberships (school_id, house_id, student_id)"
                    " VALUES (CAST(:s AS uuid), CAST(:h AS uuid), CAST(:st AS uuid))"
                ),
                {"s": str(A), "h": str(house), "st": sid},
            )
            await c.execute(
                text(
                    "INSERT INTO club_memberships (school_id, club_id, student_id)"
                    " VALUES (CAST(:s AS uuid), CAST(:h AS uuid), CAST(:st AS uuid))"
                ),
                {"s": str(A), "h": str(club), "st": sid},
            )
            await c.execute(
                text(
                    "INSERT INTO sport_memberships (school_id, sport_id, student_id)"
                    " VALUES (CAST(:s AS uuid), CAST(:h AS uuid), CAST(:st AS uuid))"
                ),
                {"s": str(A), "h": str(sport), "st": sid},
            )
        # Staff-audience notice + event (must stay hidden from portals).
        await c.execute(
            text(
                "INSERT INTO notices (school_id, title, body, target_audience)"
                f" VALUES (CAST(:s AS uuid), 'AUTHZ-STAFF-{suf}', 'x', 'Staff')"
            ),
            {"s": str(A)},
        )
        await c.execute(
            text(
                "INSERT INTO events (school_id, title, start_date, end_date, event_type,"
                f" target_audience) VALUES (CAST(:s AS uuid), 'AUTHZ-STAFF-{suf}',"
                " '2026-05-01', '2026-05-01', 'Activity', 'Staff')"
            ),
            {"s": str(A)},
        )

    def hdr(uid, role, school):
        return {
            "Authorization": f"Bearer {create_access_token(subject=uid, role=role, school_id=school)}"
        }

    ids["H"] = {
        "admin": hdr(u_admin, "School Admin", A),
        "teacher": hdr(u_teach, "Teacher", A),
        "s1": hdr(u_s1, "Student", A),
        "s2": hdr(u_s2, "Student", A),
        "p1": hdr(u_p1, "Parent", A),
        "badm": hdr(u_badm, "School Admin", B),
    }
    try:
        yield ids
    finally:
        async with owner.begin() as c:
            for t, col, like in (
                ("house_memberships", "student_id", None),
                ("club_memberships", "student_id", None),
                ("sport_memberships", "student_id", None),
                ("library_issues", "student_id", None),
                ("student_transport", "student_id", None),
                ("hostel_allocations", "student_id", None),
            ):
                await c.execute(
                    text(f"DELETE FROM {t} WHERE {col} IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                    {"a": ids["s1"], "b": ids["s2"]},
                )
            await c.execute(text("DELETE FROM students WHERE admission_number LIKE 'AUTHZ-%'"))
            await c.execute(text("DELETE FROM staff WHERE employee_id LIKE 'EMP-%'"))
            await c.execute(text("DELETE FROM users WHERE email LIKE :p"), {"p": f"%-{suf}@x.com"})
            await c.execute(text("DELETE FROM parents WHERE father_name IN ('P One','P Two')"))
            await c.execute(
                text("DELETE FROM roles WHERE school_id IN (CAST(:a AS uuid), CAST(:b AS uuid))"),
                {"a": ids["A"], "b": ids["B"]},
            )
            await c.execute(text("DELETE FROM academic_years WHERE name = 'AUTHZ'"))
            await c.execute(text("DELETE FROM library_books WHERE title = 'AuthZ'"))
            await c.execute(
                text("DELETE FROM transport_routes WHERE school_id = CAST(:a AS uuid)"),
                {"a": ids["A"]},
            )
            await c.execute(
                text("DELETE FROM hostel_buildings WHERE school_id = CAST(:a AS uuid)"),
                {"a": ids["A"]},
            )
            await c.execute(
                text("DELETE FROM houses WHERE name = 'H' AND school_id = CAST(:a AS uuid)"),
                {"a": ids["A"]},
            )
            await c.execute(
                text("DELETE FROM clubs WHERE name = 'C' AND school_id = CAST(:a AS uuid)"),
                {"a": ids["A"]},
            )
            await c.execute(
                text("DELETE FROM sports WHERE name = 'S' AND school_id = CAST(:a AS uuid)"),
                {"a": ids["A"]},
            )
            await c.execute(text("DELETE FROM notices WHERE title LIKE 'AUTHZ-STAFF-%'"))
            await c.execute(text("DELETE FROM events WHERE title LIKE 'AUTHZ-STAFF-%'"))
            await c.execute(text("DELETE FROM schools WHERE subdomain LIKE 'authz-%'"))
        await owner.dispose()


@pytest_asyncio.fixture
async def ac():
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=True
    ) as client:
        yield client
    # Drop pooled connections: each test runs on a fresh event loop and the
    # process-global engine pool would otherwise hand out stale-loop handles.
    await app_engine.dispose()


def _ids(resp, key="id"):
    return {r[key] for r in resp.json()["data"]}


async def test_student_lists_scoped_to_self_and_children(scope, ac):
    H = scope["H"]
    # Admin sees both; teacher sees both (staff roster need, tenant-bounded).
    assert _ids(await ac.get(f"{API}/students", headers=H["admin"])) >= {scope["s1"], scope["s2"]}
    # Student sees ONLY themselves (list + paged + total).
    r = await ac.get(f"{API}/students", headers=H["s1"])
    assert r.status_code == 200 and _ids(r) == {scope["s1"]}
    rp = await ac.get(f"{API}/students/paged", headers=H["s1"])
    assert rp.json()["data"]["total"] == 1
    assert {i["id"] for i in rp.json()["data"]["items"]} == {scope["s1"]}
    # Parent sees ONLY their child.
    assert _ids(await ac.get(f"{API}/students", headers=H["p1"])) == {scope["s1"]}


async def test_peer_profile_forbidden(scope, ac):
    H = scope["H"]
    assert (await ac.get(f"{API}/students/{scope['s2']}", headers=H["s1"])).status_code == 403
    assert (await ac.get(f"{API}/students/{scope['s2']}", headers=H["p1"])).status_code == 403
    assert (await ac.get(f"{API}/students/{scope['s2']}", headers=H["teacher"])).status_code == 200


async def test_staff_directory_gated_and_trimmed(scope, ac):
    H = scope["H"]
    assert (await ac.get(f"{API}/staff", headers=H["s1"])).status_code == 403
    assert (await ac.get(f"{API}/staff", headers=H["p1"])).status_code == 403
    mine = [
        s
        for s in (await ac.get(f"{API}/staff", headers=H["teacher"])).json()["data"]
        if s["employee_id"].startswith("EMP-")
    ]
    assert len(mine) == 1
    for f in ("bank_account_no", "bank_ifsc", "bank_name", "phone", "address", "dob"):
        assert mine[0][f] is None, f
    full = [
        s
        for s in (await ac.get(f"{API}/staff", headers=H["admin"])).json()["data"]
        if s["employee_id"].startswith("EMP-")
    ]
    assert full[0]["bank_account_no"] == "ACC123"
    assert (
        await ac.get(f"{API}/staff/attendance/daily?date={date.today()}", headers=H["s1"])
    ).status_code == 403


async def test_staff_me_returns_own_record(scope, ac):
    H = scope["H"]
    me = (await ac.get(f"{API}/staff/me", headers=H["teacher"])).json()["data"]
    assert me["employee_id"].startswith("EMP-") and me["first_name"] == "Tea"
    # Own record is untrimmed (unlike the directory view of others).
    assert me["bank_account_no"] == "ACC123"
    # No staff row -> 404, never another tenant's row.
    assert (await ac.get(f"{API}/staff/me", headers=H["s1"])).status_code == 404
    assert (await ac.get(f"{API}/staff/me", headers=H["badm"])).status_code == 404


async def test_attendance_views_staff_only(scope, ac):
    H = scope["H"]
    today = date.today().isoformat()
    # Need a class+section for the daily view — use nonexistent ids: staff get 200
    # (empty), students get 403 regardless.
    bogus = uuid.uuid4()
    r = await ac.get(
        f"{API}/attendance/students/daily?class_id={bogus}&section_id={bogus}&target_date={today}",
        headers=H["s1"],
    )
    assert r.status_code == 403
    r = await ac.get(
        f"{API}/attendance/students/daily?class_id={bogus}&section_id={bogus}&target_date={today}",
        headers=H["teacher"],
    )
    assert r.status_code == 200
    assert (
        await ac.get(f"{API}/attendance/students/threshold", headers=H["s1"])
    ).status_code == 403
    assert (
        await ac.get(f"{API}/attendance/students/threshold", headers=H["teacher"])
    ).status_code == 200


async def test_library_transport_hostel_scoped(scope, ac):
    H = scope["H"]
    issues = (await ac.get(f"{API}/library/issues", headers=H["s1"])).json()["data"]
    assert issues and all(i["student_id"] == scope["s1"] for i in issues)
    assert len((await ac.get(f"{API}/library/issues", headers=H["admin"])).json()["data"]) >= 2
    riders = (
        await ac.get(f"{API}/transport/routes/{scope['route']}/students", headers=H["s1"])
    ).json()["data"]
    assert {r["student_id"] for r in riders} == {scope["s1"]}
    allocs = (await ac.get(f"{API}/hostel/allocations", headers=H["p1"])).json()["data"]
    assert allocs and all(a["student_id"] == scope["s1"] for a in allocs)


async def test_activity_rosters_scoped(scope, ac):
    H = scope["H"]
    for kind in ("houses", "clubs", "sports"):
        key = kind[:-1]
        mine = (
            await ac.get(f"{API}/activities/{kind}/{scope[key]}/members", headers=H["s1"])
        ).json()["data"]
        assert {m["student_id"] for m in mine} == {scope["s1"]}, kind
        full = (
            await ac.get(f"{API}/activities/{kind}/{scope[key]}/members", headers=H["admin"])
        ).json()["data"]
        assert len(full) == 2, kind


async def test_notices_events_audience_enforced(scope, ac):
    H = scope["H"]
    suf = scope["suf"]
    # A student passing target=Staff must NOT see staff-only rows.
    ns = (await ac.get(f"{API}/communication/notices?target=Staff", headers=H["s1"])).json()["data"]
    assert all("AUTHZ-STAFF" not in n["title"] for n in ns)
    na = (await ac.get(f"{API}/communication/notices", headers=H["admin"])).json()["data"]
    assert any(n["title"] == f"AUTHZ-STAFF-{suf}" for n in na)
    es = (await ac.get(f"{API}/communication/events", headers=H["s1"])).json()["data"]
    assert all("AUTHZ-STAFF" not in e["title"] for e in es)
    ea = (await ac.get(f"{API}/communication/events", headers=H["admin"])).json()["data"]
    assert any(e["title"] == f"AUTHZ-STAFF-{suf}" for e in ea)


async def test_cross_tenant_detail_404(scope, ac):
    H = scope["H"]
    # School-B admin asks for school-A rows by id: 404, never data.
    assert (await ac.get(f"{API}/students/{scope['s1']}", headers=H["badm"])).status_code == 404
    assert (await ac.get(f"{API}/communication/notices", headers=H["badm"])).status_code == 200
    assert (await ac.get(f"{API}/communication/notices", headers=H["badm"])).json()["data"] == []
