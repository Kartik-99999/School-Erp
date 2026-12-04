"""Production safeguard rejection tests (G06): insecure production
configuration must fail closed — at settings validation, at deploy wiring,
or at the respective gate. Never silently degrade."""

from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]


def test_prod_requires_redis_url(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("REDIS_URL", raising=False)
    with pytest.raises(ValueError, match="REDIS_URL is required"):
        Settings()
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    assert Settings().REDIS_URL == "redis://localhost:6379/0"


def test_dev_tolerates_missing_redis(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("REDIS_URL", raising=False)
    assert Settings().REDIS_URL in (None, "")


def test_prod_refuses_owner_db_role(monkeypatch):
    """Without APP_DB_USER/PASSWORD the app would run as the owner (RLS
    bypass) — production must fail fast instead of running unisolated."""
    from app.core.config import Settings

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.delenv("APP_DB_USER", raising=False)
    monkeypatch.delenv("APP_DB_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="APP_DB_USER.*required in production"):
        Settings().app_database_uri


def test_limiter_storage_follows_redis_url(monkeypatch):
    from app.core import limiter as lim
    from app.core.config import settings

    monkeypatch.setattr(settings, "REDIS_URL", "redis://x:6379/0")
    assert lim.storage_uri().startswith("redis://")
    monkeypatch.setattr(settings, "REDIS_URL", None)
    assert lim.storage_uri() == "memory://"


def test_gunicorn_trusts_proxy_headers():
    """Uvicorn must honor X-Forwarded-For or rate limiting + audit IPs see
    only Caddy's address (shared bucket self-DoS)."""
    conf = (REPO / "backend" / "gunicorn.conf.py").read_text()
    assert 'forwarded_allow_ips = "*"' in conf


def test_docker_cmd_loads_gunicorn_conf():
    cmd = (REPO / "backend" / "Dockerfile").read_text()
    assert "gunicorn.conf.py" in cmd, "gunicorn must load the proxy-trust config"


def test_backend_port_never_published():
    """The '*' proxy trust is safe ONLY because the backend port is
    expose-only (Caddy sole ingress). Publishing it would let internet
    clients spoof X-Forwarded-For past the trust."""
    compose = yaml.safe_load((REPO / "deploy" / "docker-compose.yml").read_text())
    backend = compose["services"]["backend"]
    assert "ports" not in backend, "backend must stay expose-only (Caddy sole ingress)"
    assert "8000" in str(backend.get("expose", []))


def test_nextauth_cookie_secure_in_production():
    """Tripwire on [...nextauth]/route.ts (text-level: importing next-auth
    in vitest is prohibitive): __Secure- prefix + secure flag must stay
    production-gated, httpOnly + lax always."""
    src = (REPO / "frontend/src/app/api/auth/[...nextauth]/route.ts").read_text()
    assert '"__Secure-next-auth.session-token"' in src
    assert 'secure: process.env.NODE_ENV === "production"' in src
    assert "httpOnly: true" in src
    assert 'sameSite: "lax"' in src


def test_prod_template_pins_security_defaults():
    """deploy/.env.example must ship secure production values (see M2-S19-E1:
    a template false once silently disabled admin MFA)."""
    text = (REPO / "deploy" / ".env.example").read_text()
    assert "\nREQUIRE_ADMIN_MFA=true" in text
    assert "\nENVIRONMENT=production" in text
    assert "JWT_ALGORITHM=RS256" in text
