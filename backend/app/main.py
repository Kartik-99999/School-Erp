import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import settings
from app.core.limiter import limiter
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


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Stamp every request with a correlation id (honor an incoming
    X-Request-ID, else mint one), expose it to audit writes via a contextvar,
    and echo it back on the response for log correlation."""

    async def dispatch(self, request: Request, call_next):
        rid = (request.headers.get("x-request-id") or "").strip()[:64] or uuid.uuid4().hex
        token = request_id_var.set(rid)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = rid
        return response


app.add_middleware(RequestIDMiddleware)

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
            version = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar()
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


from app.api.v1.api import api_router

app.include_router(api_router, prefix=settings.API_V1_STR)
