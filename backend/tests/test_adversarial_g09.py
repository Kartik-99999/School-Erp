"""Adversarial input handling (G09): pagination caps, upstream hardening,
mass-assignment boundaries, and LIKE-wildcard non-escalation.

Covered elsewhere and NOT duplicated here: SQLi (bound params everywhere —
no f-string SQL outside validated literals), BOLA/IDOR matrices (S06),
webhook HMAC + idempotency, payment signature/ownership, queue claim
atomicity, upload bounds/EXIF/SVG (S09), CSRF (Bearer-only API: no ambient
credentials; next-auth manages its own csrfToken). Verified by inspection
this round; this file pins the newly fixed behaviors.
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
        pytest.skip("DB not reachable for G09 tests")
    engine = create_async_engine(uri)
    Session = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest_asyncio.fixture
async def ac():
    from app.db.session import engine as app_engine

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await app_engine.dispose()


@pytest_asyncio.fixture
async def two_schools(owner_session):
    s = owner_session
    suf = uuid.uuid4().hex[:8]
    ids = {}
    for tag in ("ga", "gb"):
        sch = (
            await s.execute(
                text(
                    "INSERT INTO schools (name, subdomain, status) VALUES (:n, :s, 'Active') RETURNING id"
                ),
                {"n": f"G9 {tag} {suf}", "s": f"g9-{tag}-{suf}"},
            )
        ).scalar()
        rid = (
            await s.execute(
                text(
                    "INSERT INTO roles (school_id, name) VALUES (:s, 'School Admin') RETURNING id"
                ),
                {"s": sch},
            )
        ).scalar()
        uid = (
            await s.execute(
                text(
                    "INSERT INTO users (school_id, email, hashed_password, role_id) VALUES (:s, :e, 'x', :r) RETURNING id"
                ),
                {"s": sch, "e": f"g9-{tag}-{suf}@x.com", "r": rid},
            )
        ).scalar()
        ids[tag] = {"school": str(sch), "uid": str(uid)}
    await s.commit()

    def hdr(tag):
        return {
            "Authorization": f"Bearer {create_access_token(subject=ids[tag]['uid'], role='School Admin', school_id=ids[tag]['school'])}"
        }

    try:
        yield {"ids": ids, "H": {"a": hdr("ga"), "b": hdr("gb")}}
    finally:
        for tag in ("ga", "gb"):
            sch = ids[tag]["school"]
            await s.execute(
                text("DELETE FROM houses WHERE school_id = CAST(:s AS uuid)"), {"s": sch}
            )
            await s.execute(
                text("DELETE FROM users WHERE school_id = CAST(:s AS uuid)"), {"s": sch}
            )
            await s.execute(
                text("DELETE FROM roles WHERE school_id = CAST(:s AS uuid)"), {"s": sch}
            )
            await s.execute(
                text("DELETE FROM audit_logs WHERE school_id = CAST(:s AS uuid)"), {"s": sch}
            )
            await s.execute(text("DELETE FROM schools WHERE id = CAST(:s AS uuid)"), {"s": sch})
        await s.commit()


async def test_pagination_bounds_reject_absurd_values(ac, two_schools):
    h = two_schools["H"]["a"]
    for qs in ("limit=1000000000", "limit=0", "limit=-5", "skip=-1"):
        r = await ac.get(f"{API}/students/?{qs}", headers=h)
        assert r.status_code == 422, (qs, r.text[:200])
    r = await ac.get(f"{API}/students/?limit=5&skip=0", headers=h)
    assert r.status_code == 200


async def test_like_wildcard_does_not_escalate(ac, two_schools):
    """LIKE metacharacters in search broaden within the tenant only — the
    unfiltered list (same caller) is a superset, so no new rows leak."""
    h = two_schools["H"]["a"]
    wild = await ac.get(f"{API}/students/", headers=h, params={"search": "%"})
    plain = await ac.get(f"{API}/students/", headers=h)
    assert wild.status_code == plain.status_code == 200
    assert len(wild.json()["data"]) <= len(plain.json()["data"])


async def test_house_create_ignores_foreign_school_id(ac, two_schools):
    """Mass assignment: a school_id smuggled in the body must not plant the
    row in another tenant (pydantic drops it; server scopes explicitly)."""
    other = two_schools["ids"]["gb"]["school"]
    r = await ac.post(
        f"{API}/activities/houses",
        headers=two_schools["H"]["a"],
        json={"name": "Gryff", "school_id": other},
    )
    assert r.status_code in (200, 201), r.text
    mine = await ac.get(f"{API}/activities/houses", headers=two_schools["H"]["a"])
    theirs = await ac.get(f"{API}/activities/houses", headers=two_schools["H"]["b"])
    assert any(h["name"] == "Gryff" for h in mine.json()["data"])
    assert not any(h["name"] == "Gryff" for h in theirs.json()["data"])


async def test_isbn_malformed_upstream_is_502_not_500(ac, two_schools, monkeypatch):
    import httpx as _httpx

    class Resp:
        def json(self):
            raise ValueError("not json")

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            assert url.startswith("https://openlibrary.org/")
            return Resp()

    monkeypatch.setattr(_httpx, "AsyncClient", Client)
    r = await ac.get(f"{API}/library/lookup/isbn/9780140328721", headers=two_schools["H"]["a"])
    assert r.status_code == 502, r.text


async def test_isbn_ragged_authors_tolerated(ac, two_schools, monkeypatch):
    import httpx as _httpx

    class Resp:
        def json(self):
            return {"ISBN:9780140328721": {"title": "T", "authors": [{"n": "x"}, "junk", {}]}}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            return Resp()

    monkeypatch.setattr(_httpx, "AsyncClient", Client)
    r = await ac.get(f"{API}/library/lookup/isbn/9780140328721", headers=two_schools["H"]["a"])
    assert r.status_code == 200, r.text
    assert r.json()["data"]["title"] == "T"


async def test_oversize_body_rejected_before_parsing(ac, two_schools):
    """Bodies declaring >20MB die with 413 in middleware (S01-H3 still
    holding) instead of exhausting parse time/memory."""
    big = "x" * (21 * 1024 * 1024)
    r = await ac.post(f"{API}/activities/houses", headers=two_schools["H"]["a"], content=big)
    assert r.status_code == 413, r.status_code
    assert "too large" in r.json()["detail"]


async def test_isbn_rejects_injection_into_url(ac, two_schools, monkeypatch):
    """Digits-only interpolation: no SSRF/parameter smuggling via the path."""
    import httpx as _httpx

    seen = []

    class Resp:
        def json(self):
            return {}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            seen.append(url)
            return Resp()

    monkeypatch.setattr(_httpx, "AsyncClient", Client)
    r = await ac.get(
        f"{API}/library/lookup/isbn/9780%26jscmd%3Ddelete%23", headers=two_schools["H"]["a"]
    )
    assert r.status_code == 404  # key missing -> not found, never fetched evil URL
    assert seen and seen[0].startswith("https://openlibrary.org/api/books?bibkeys=ISBN:9780&")
