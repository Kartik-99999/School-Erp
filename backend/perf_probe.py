"""Repeatable API performance probe (G19).

Measures representative workloads against a local backend through the ASGI
transport (in-process — no network): sequential login, paginated student
search, dues listing, attendance bulk-marking, monthly register PDF,
student CSV import, multi-tenant alternating search (with an isolation
assertion), plus a concurrent-login burst. Seeds its own schools, reports
median/p95 latency + throughput + errors, then cleans up. Requires local
Postgres (same settings as the pytest suite).

Usage:  PYTHONPATH=. ./venv/bin/python perf_probe.py [--students 500] [--rounds 100]
"""

import argparse
import asyncio
import statistics
import sys
import time
import uuid

sys.path.insert(0, ".")

from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import settings  # noqa: E402
from app.core.security import get_password_hash  # noqa: E402

if settings.JWT_ALGORITHM == "RS256" and not settings.JWT_PRIVATE_KEY:
    from generate_jwt_keys import generate_pem  # noqa: E402

    settings.JWT_PRIVATE_KEY, settings.JWT_PUBLIC_KEY = generate_pem()

from app.core.limiter import limiter  # noqa: E402

limiter.enabled = False  # measure the app, not the rate limiter

from app.main import app  # noqa: E402

API = settings.API_V1_STR
PW = "Perf!Probe1"


async def seed_school(s, n_students: int, tag: str, first: str):
    """Seed one school: roles, admin, active year, class+section, N students
    assigned to that class/section. Returns the id bundle."""
    suf = uuid.uuid4().hex[:8]
    school = (
        await s.execute(
            text("INSERT INTO schools (name, subdomain) VALUES (:n, :s) RETURNING id"),
            {"n": f"PERF {suf}", "s": f"perf-{suf}"},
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
    admin = (
        await s.execute(
            text(
                "INSERT INTO users (school_id, email, hashed_password, role_id)"
                " VALUES (:s, :e, :p, :r) RETURNING id"
            ),
            {"s": school, "e": f"perf-{suf}@x.com", "p": get_password_hash(PW), "r": r_admin},
        )
    ).scalar()
    ay = (
        await s.execute(
            text(
                "INSERT INTO academic_years (school_id, name, start_date, end_date, is_active)"
                " VALUES (:s, 'PF', '2026-04-01', '2027-03-31', TRUE) RETURNING id"
            ),
            {"s": school},
        )
    ).scalar()
    cls = (
        await s.execute(
            text("INSERT INTO classes (school_id, name) VALUES (:s, 'P1') RETURNING id"),
            {"s": school},
        )
    ).scalar()
    sec = (
        await s.execute(
            text(
                "INSERT INTO sections (school_id, class_id, name)"
                " VALUES (:s, :c, 'A') RETURNING id"
            ),
            {"s": school, "c": cls},
        )
    ).scalar()
    hpw = get_password_hash(PW)
    for i in range(n_students):
        par = (
            await s.execute(
                text("INSERT INTO parents (school_id) VALUES (:s) RETURNING id"), {"s": school}
            )
        ).scalar()
        u = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id)"
                    " VALUES (:s, :e, :p, :r) RETURNING id"
                ),
                {"s": school, "e": f"pf{i}-{suf}@x.com", "p": hpw, "r": r_stu},
            )
        ).scalar()
        await s.execute(
            text(
                "INSERT INTO students (school_id, user_id, parent_id, admission_number,"
                " first_name, last_name, dob, current_class_id, current_section_id)"
                " VALUES (:s, :u, :p, :a, :f, 'Probe', '2015-01-01', :c, :e)"
            ),
            {
                "s": school,
                "u": u,
                "p": par,
                "a": f"{tag}-{i}-{suf}",
                "f": f"{first}{i:04d}",
                "c": cls,
                "e": sec,
            },
        )
    await s.commit()
    return {
        "school": school,
        "admin": admin,
        "ay": ay,
        "sub": f"perf-{suf}",
        "cls": cls,
        "sec": sec,
    }


async def seed(n_students: int):
    eng = create_async_engine(settings.async_database_uri)
    Session = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    s = Session()
    ids = await seed_school(s, n_students, "PF", "Perf")
    # Second tenant for the multi-tenant probe (distinct name prefix).
    ids2 = await seed_school(s, 100, "QB", "Qrobe")
    return eng, s, ids, ids2


async def cleanup_school(s, ids):
    school, ay = ids["school"], ids["ay"]
    await s.execute(text("DELETE FROM attendance_students WHERE school_id = :s"), {"s": school})
    await s.execute(text("DELETE FROM students WHERE school_id = :s"), {"s": school})
    await s.execute(text("DELETE FROM parents WHERE school_id = :s"), {"s": school})
    await s.execute(text("DELETE FROM audit_logs WHERE school_id = :s"), {"s": school})
    await s.execute(
        text(
            "DELETE FROM refresh_tokens WHERE user_id IN (SELECT id FROM users WHERE school_id = :s)"
        ),
        {"s": school},
    )
    await s.execute(text("DELETE FROM users WHERE school_id = :s"), {"s": school})
    await s.execute(text("DELETE FROM roles WHERE school_id = :s"), {"s": school})
    await s.execute(text("DELETE FROM sections WHERE school_id = :s"), {"s": school})
    await s.execute(text("DELETE FROM classes WHERE school_id = :s"), {"s": school})
    await s.execute(text("DELETE FROM academic_years WHERE id = :a"), {"a": ay})
    await s.execute(text("DELETE FROM schools WHERE id = :s"), {"s": school})
    await s.commit()


async def cleanup(s, ids, ids2):
    await cleanup_school(s, ids)
    await cleanup_school(s, ids2)


async def time_calls(calls):
    """Run awaitable factories sequentially; return (latencies_ms, errors)."""
    lat, err = [], 0
    for fn in calls:
        t0 = time.perf_counter()
        try:
            r = await fn()
            if r.status_code >= 500:
                err += 1
        except Exception:
            err += 1
        lat.append((time.perf_counter() - t0) * 1000)
    return lat, err


def summary(name, lat, err, extra=""):
    lat = sorted(lat)
    p50 = statistics.median(lat)
    p95 = lat[min(len(lat) - 1, int(len(lat) * 0.95))]
    print(
        f"{name:28s} n={len(lat):4d} median={p50:8.1f}ms p95={p95:8.1f}ms "
        f"errors={err} {extra}".rstrip()
    )


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--students", type=int, default=500)
    ap.add_argument("--rounds", type=int, default=100)
    args = ap.parse_args()

    t0 = time.perf_counter()
    eng, s, ids, ids2 = await seed(args.students)
    print(f"seeded {args.students}+100 students in {time.perf_counter() - t0:.1f}s")
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(
            transport=transport, base_url="http://test", follow_redirects=True
        ) as ac:
            email = f"perf-{ids['sub'].split('-', 1)[1]}@x.com"

            async def do_login():
                return await ac.post(f"{API}/auth/login", data={"username": email, "password": PW})

            r = await do_login()
            assert r.status_code == 200, r.text[:200]
            token = r.json()["access_token"]
            h = {"Authorization": f"Bearer {token}"}

            lat, err = await time_calls([do_login for _ in range(args.rounds)])
            summary("login (sequential)", lat, err)

            async def do_search(i=[0]):
                i[0] += 1
                return await ac.get(
                    f"{API}/students/paged",
                    headers=h,
                    params={"search": f"perf{i[0] % 100:02d}", "page_size": 20},
                )

            lat, err = await time_calls([do_search for _ in range(args.rounds)])
            summary(f"student search ({args.students} rows)", lat, err)

            async def do_dues():
                return await ac.get(f"{API}/fees/dues", headers=h)

            lat, err = await time_calls([do_dues for _ in range(args.rounds)])
            summary("dues list", lat, err)

            # Attendance bulk-mark: 50 records, re-marking the same day updates.
            import datetime as _dt

            stu_ids = (
                (
                    await s.execute(
                        text("SELECT id FROM students WHERE school_id = :s LIMIT 50"),
                        {"s": ids["school"]},
                    )
                )
                .scalars()
                .all()
            )
            today = _dt.date.today().isoformat()
            att_body = {
                "date": today,
                "class_id": str(ids["cls"]),
                "section_id": str(ids["sec"]),
                "attendance_records": [
                    {"student_id": str(sid), "date": today, "status": "Present"} for sid in stu_ids
                ],
            }

            async def do_att():
                return await ac.post(f"{API}/attendance/students/bulk", headers=h, json=att_body)

            r = await do_att()
            assert r.status_code == 200, r.text[:200]
            lat, err = await time_calls([do_att for _ in range(max(5, args.rounds // 4))])
            summary("attendance bulk x50", lat, err)

            # Monthly register PDF for the marked class.
            now = _dt.date.today()

            async def do_reg():
                return await ac.get(
                    f"{API}/attendance/students/register/pdf",
                    headers=h,
                    params={
                        "class_id": str(ids["cls"]),
                        "section_id": str(ids["sec"]),
                        "month": now.month,
                        "year": now.year,
                    },
                )

            r = await do_reg()
            assert r.status_code == 200, r.text[:200]
            lat, err = await time_calls([do_reg for _ in range(max(5, args.rounds // 4))])
            summary("register PDF", lat, err)

            # Student CSV import: 20 fresh rows per round (unique names/emails).
            def csv_round(k):
                lines = [
                    "first_name,last_name,dob,father_name,parent_email,class_name,section_name"
                ]
                for i in range(20):
                    lines.append(
                        f"CsvR{k}F{i},Last{i},2015-02-0{(i % 9) + 1},"
                        f"Dad{k}{i},csv{k}-{i}-{ids['sub']}@x.com,PC,A"
                    )
                return "\n".join(lines)

            async def do_csv(i=[0]):
                i[0] += 1
                return await ac.post(
                    f"{API}/students/bulk-import",
                    headers=h,
                    files={"file": ("probe.csv", csv_round(i[0]).encode(), "text/csv")},
                )

            r = await do_csv()
            assert r.status_code == 200, r.text[:300]
            assert r.json()["data"]["success_count"] == 20, r.text[:300]
            lat, err = await time_calls([do_csv for _ in range(max(3, args.rounds // 10))])
            summary("CSV import x20 rows", lat, err)

            # Multi-tenant: alternate searches across two schools with their own
            # tokens, and assert tenant isolation holds under the load.
            email2 = f"perf-{ids2['sub'].split('-', 1)[1]}@x.com"
            r = await ac.post(f"{API}/auth/login", data={"username": email2, "password": PW})
            assert r.status_code == 200, r.text[:200]
            h2 = {"Authorization": f"Bearer {r.json()['access_token']}"}

            async def do_mt(i=[0]):
                i[0] += 1
                if i[0] % 2:
                    return await ac.get(
                        f"{API}/students/paged",
                        headers=h,
                        params={"search": "perf00", "page_size": 20},
                    )
                return await ac.get(
                    f"{API}/students/paged",
                    headers=h2,
                    params={"search": "qrobe00", "page_size": 20},
                )

            lat, err = await time_calls([do_mt for _ in range(args.rounds)])
            summary("multi-tenant search", lat, err)
            r = await ac.get(
                f"{API}/students/paged",
                headers=h2,
                params={"search": "perf00", "page_size": 20},
            )
            assert r.status_code == 200 and r.json()["data"]["total"] == 0, r.text[:200]
            print("multi-tenant isolation under load: OK (0 cross-tenant rows)")

            # Concurrent burst: 20 simultaneous logins.
            t0 = time.perf_counter()
            res = await asyncio.gather(*[do_login() for _ in range(20)])
            wall = (time.perf_counter() - t0) * 1000
            ok = sum(1 for r in res if r.status_code == 200)
            print(
                f"{'login burst x20':28s} wall={wall:8.1f}ms "
                f"throughput={20 / (wall / 1000):6.1f}/s ok={ok}/20"
            )
    finally:
        await cleanup(s, ids, ids2)
        await s.close()
        await eng.dispose()
        from app.db.session import engine as app_engine

        await app_engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
