import asyncio
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import settings
from app.core.limiter import limiter
from app.core.metrics import observe_request, route_key, snapshot
from app.crud.crud_audit import request_id_var

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup gate: in production, refuse to serve unless tenant isolation is
    provably enforced on the app's own DB connection (non-owner role, RLS +
    policies on every tenant table). Elsewhere, best-effort warn so drift is
    visible in dev/CI without breaking DB-less runs."""
    from app.core.crypto import validate_encryption_config
    from app.db.rls_verify import verify_app_connection

    try:
        validate_encryption_config()
    except Exception as e:  # noqa: BLE001 — startup gate: fail or warn by env
        if settings.require_rls:
            raise RuntimeError(f"Refusing to start: {e}")
        logger.warning("Encryption config check did not pass (non-production): %s", e)
    try:
        await asyncio.wait_for(verify_app_connection(), timeout=10)
        logger.info("RLS enforcement verified at startup.")
    except Exception as e:  # noqa: BLE001 — startup gate: fail or warn by env
        if settings.require_rls:
            raise RuntimeError(f"Refusing to start: tenant isolation NOT enforced ({e})")
        logger.warning("RLS startup check did not pass (non-production, continuing): %s", e)
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    lifespan=lifespan,
)

# Rate limiting (slowapi): per-endpoint @limiter.limit decorators + a 429 handler.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)


# Hard ceiling for any request body. Starlette buffers the full multipart body
# before endpoints run, so per-endpoint checks alone can't stop a multi-GB
# upload from exhausting disk/time — reject declared giants here (S01-H3).
# Must exceed the largest legitimate upload (15 MB docs + multipart overhead).
MAX_REQUEST_BYTES = 20 * 1024 * 1024


class RequestSizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject requests declaring a body over MAX_REQUEST_BYTES with 413
    before any parsing. Bodies without Content-Length (chunked) still hit
    the per-endpoint bounded reads."""

    async def dispatch(self, request: Request, call_next):
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > MAX_REQUEST_BYTES:
            return JSONResponse(status_code=413, content={"detail": "Request body too large."})
        return await call_next(request)


app.add_middleware(RequestSizeLimitMiddleware)


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Stamp every request with a correlation id (honor an incoming
    X-Request-ID, else mint one), expose it to audit writes via a contextvar,
    and echo it back on the response for log correlation."""

    async def dispatch(self, request: Request, call_next):
        # Sanitize client-supplied IDs: audit rows and logs join on this value,
        # so control characters/whitespace could forge or fracture incident
        # timelines (S01-M8). Anything outside the safe set collapses away;
        # an empty result mints a fresh id.
        raw = (request.headers.get("x-request-id") or "").strip()[:64]
        rid = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-") or uuid.uuid4().hex
        token = request_id_var.set(rid)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = rid
        return response


app.add_middleware(RequestIDMiddleware)


class MetricsMiddleware(BaseHTTPMiddleware):
    """Record per-route counts + latency for GET /metrics. Collapses routed
    params to {name} (exact, via scope path_params) and sanitizes the rest,
    so cardinality stays bounded."""

    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        try:
            response = await call_next(request)
            status = response.status_code
        except Exception:
            status = 500
            raise
        finally:
            seconds = time.perf_counter() - start
            observe_request(
                request.method,
                route_key(request.url.path, request.scope.get("path_params")),
                status,
                seconds,
            )
        return response


app.add_middleware(MetricsMiddleware)

# Set up CORS. Exact base origins plus a regex that also allows tenant
# subdomains (e.g. dcmc.localhost:3001) — without it, client-side calls from a
# school subdomain are blocked by the browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_origin_regex=settings.BACKEND_CORS_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check():
    return {"status": "ok", "version": settings.VERSION}


@app.get("/readyz")
async def readiness_check():
    """Readiness for orchestrators/load balancers: the app is ready only when
    the database answers AND the schema is at the expected Alembic head."""
    from sqlalchemy import text

    from app.db.session import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    except Exception as e:  # noqa: BLE001 — readiness reports, never raises internals
        return {"ready": False, "reason": f"database unreachable: {type(e).__name__}"}
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", os.path.join(os.path.dirname(__file__), "..", "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    if version not in heads:
        return {"ready": False, "reason": f"schema at {version}, head is {heads}"}
    return {"ready": True, "version": settings.VERSION, "schema": version}


@app.get("/metrics")
async def metrics_endpoint():
    """Scrape-friendly JSON metrics: per-route counts/status/latency, named
    security+payment signals, and DB pool stats. Counts only — no PII."""
    from app.db.session import engine

    pool = {}
    try:
        pool = {
            "size": engine.pool.size(),
            "checked_in": engine.pool.checkedin(),
            "checked_out": engine.pool.checkedout(),
            "overflow": engine.pool.overflow(),
        }
    except Exception:  # noqa: BLE001 — pool introspection is best-effort
        pass
    return snapshot(pool=pool)


from app.api.v1.api import api_router

app.include_router(api_router, prefix=settings.API_V1_STR)
