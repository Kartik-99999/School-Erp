import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.core.config import settings
from app.core.limiter import limiter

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


from app.api.v1.api import api_router

app.include_router(api_router, prefix=settings.API_V1_STR)
