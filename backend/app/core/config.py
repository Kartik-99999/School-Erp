import secrets
from typing import List, Optional, Union

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    PROJECT_NAME: str = "School ERP SaaS API"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"

    # Deployment environment: development | staging | production. Production
    # refuses to start unless RLS is provably enforced (dedicated non-owner
    # APP_DB_* role + policies on every tenant table — see app.main lifespan).
    ENVIRONMENT: str = "development"

    # Generated per-process if not supplied via environment. Set SECRET_KEY in
    # the environment / .env to keep issued tokens valid across restarts.
    SECRET_KEY: str = secrets.token_urlsafe(48)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60  # short-lived; clients refresh via /auth/refresh
    REFRESH_TOKEN_EXPIRE_DAYS: int = 8
    REFRESH_FAMILY_EXPIRE_DAYS: int = 30

    # Comma-separated list of allowed browser origins for CORS.
    BACKEND_CORS_ORIGINS: Union[str, List[str]] = "http://localhost:3001,http://127.0.0.1:3001"

    # Platform base domain — tenants are subdomains (e.g. <school>.erpcore.tech). The frontend
    # uses NEXT_PUBLIC_BASE_DOMAIN; the backend uses this for the default per-school admin email.
    BASE_DOMAIN: str = "erpcore.tech"

    # Multi-tenant: tenants live on subdomains (e.g. dcmc.localhost:3001,
    # springfield.erpcore.tech). A plain origin list can't cover every subdomain,
    # so allow any subdomain of localhost / 127.0.0.1 / the platform domain.
    BACKEND_CORS_ORIGIN_REGEX: str = (
        r"^https?://([a-z0-9-]+\.)*(localhost|127\.0\.0\.1|erpcore\.tech)(:\d+)?$"
    )

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    @classmethod
    def _split_cors(cls, v):
        if isinstance(v, str):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    POSTGRES_SERVER: str = "localhost"
    POSTGRES_USER: str = "postgres"  # owner/superuser — used for migrations & DDL
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_DB: str = "school_erp"
    POSTGRES_PORT: str = "5432"

    # Optional non-owner role the running APP connects as so Postgres RLS
    # actually applies (superusers/owners bypass RLS). Leave unset to keep
    # connecting as POSTGRES_USER (RLS bypassed). Set both after running
    # `enable_rls.py`. See SECURITY.md (security model) and enable_rls.py.
    APP_DB_USER: Optional[str] = None
    APP_DB_PASSWORD: Optional[str] = None

    # --- Deployment / scale (production; all default to off/local-safe) ---
    # Shared rate-limit store so all replicas count against ONE counter (multi-replica
    # correctness). e.g. rediss://:<pwd>@<host>:6380/0. Unset -> slowapi uses in-memory
    # (single-process; fine for local/dev/CI). See app/core/limiter.py.
    REDIS_URL: Optional[str] = None

    # Set true when the app connects through PgBouncer in TRANSACTION pooling mode:
    # disables asyncpg's prepared-statement cache, which txn pooling can't support.
    # The per-transaction `SET LOCAL app.current_tenant` (RLS, see app/db/session.py)
    # stays correct under transaction pooling.
    DB_PGBOUNCER: bool = False

    # Require TLS to Postgres (most managed Postgres / PgBouncer front-ends enforce SSL).
    # Appends ssl=require to the asyncpg connection. Default off for local/CI.
    DB_SSL_REQUIRE: bool = False

    # SQLAlchemy connection pool, PER REPLICA/worker (size with PgBouncer in front).
    DB_POOL_SIZE: int = 20
    DB_MAX_OVERFLOW: int = 10

    # Third-party Integrations (Placeholders for local dev)
    CLOUDINARY_CLOUD_NAME: str = "demo"
    CLOUDINARY_API_KEY: str = "demo_key"
    CLOUDINARY_API_SECRET: str = "demo_secret"
    # Optional Cloudinary moderation add-on for uploads (e.g. a malware-scanning
    # add-on tag). Unset by default; see app/utils/cloudinary.py.
    CLOUDINARY_MODERATION: Optional[str] = None

    # Razorpay is configured PER-SCHOOL now (encrypted on the School row), not globally —
    # see app/models/school.py + app/utils/razorpay.get_client().

    TWILIO_ACCOUNT_SID: str = "AC_demo"
    TWILIO_AUTH_TOKEN: str = "demo_token"
    TWILIO_WHATSAPP_NUMBER: str = "whatsapp:+14155238886"

    # Email (SMTP). Leave SMTP_HOST blank to run in dev "mock" mode where emails are
    # logged instead of sent (so password reset / notices don't fail locally).
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USER: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM: Optional[str] = None
    SMTP_USE_TLS: bool = True

    # Fernet key for encrypting PII (Aadhaar/APAAR/PEN) at rest. Blank => store plaintext
    # (dev). Generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    # Format: "<kid>:<fernet-b64>" (e.g. "v1:...") or a bare key (kid "v0").
    # REQUIRED in production (startup fails without it). See app/core/crypto.py.
    PII_ENCRYPTION_KEY: Optional[str] = None
    # Previous key during rotation (same format): reads fall back to it while
    # stored values are re-encrypted. Remove after reencrypt_pii.py --apply.
    PII_ENCRYPTION_KEY_PREVIOUS: Optional[str] = None

    # Label shown in authenticator apps when enrolling 2FA (the otpauth:// issuer).
    TOTP_ISSUER: str = "Educore School ERP"

    # JWT signing. RS256 (asymmetric) by default: sign with the RSA private key, verify
    # with the public key. Generate a keypair via `python generate_jwt_keys.py` and set
    # JWT_PRIVATE_KEY / JWT_PUBLIC_KEY (PEM; env newlines may be \n-escaped). SECRET_KEY is
    # kept for non-JWT use and as the HS256 fallback when JWT_ALGORITHM=HS256.
    JWT_ALGORITHM: str = "RS256"
    JWT_PRIVATE_KEY: Optional[str] = None
    JWT_PUBLIC_KEY: Optional[str] = None
    # Expected token issuer/audience (validated on every decode; override per
    # deployment so tokens can't be replayed across environments).
    JWT_ISSUER: str = "erpcore-api"
    JWT_AUDIENCE: str = "erpcore"

    # Password policy (enforced identically on signup, self-service change,
    # admin reset, and reset-confirm). 72 = bcrypt's byte limit.
    PASSWORD_MIN_LENGTH: int = 8
    # 128 chars under Argon2id (S04): the old 72-byte cap was bcrypt's
    # truncation limit, not a policy choice. Clients enforce no password
    # maxLength, so this is wire-compatible.
    PASSWORD_MAX_LENGTH: int = 128

    # Require confirmed TOTP for School Admin / Super Admin logins. When no TOTP
    # is enrolled, login returns requires_2fa_setup + an MFA token the client
    # exchanges at /auth/2fa/setup (self-enrollment). Explicit override; when
    # unset, admins MUST enroll in production and MAY skip elsewhere (S07).
    # The enrollment UX exists on both portals and the transition + lockout
    # runbook is documented in docs/MFA_ENROLLMENT.md — see it before
    # disabling this in production.
    REQUIRE_ADMIN_MFA: bool | None = None

    @property
    def require_admin_mfa(self) -> bool:
        """Effective privileged-MFA requirement: explicit setting wins,
        otherwise production requires it (dev/test stay frictionless)."""
        if self.REQUIRE_ADMIN_MFA is not None:
            return self.REQUIRE_ADMIN_MFA
        return self.require_rls

    @property
    def jwt_private_key(self) -> str:
        """Key used to SIGN JWTs: the RSA private key PEM for RS256 (env newlines may be
        \\n-escaped), or the symmetric SECRET_KEY when JWT_ALGORITHM=HS256."""
        if self.JWT_ALGORITHM == "HS256":
            return self.SECRET_KEY
        if not self.JWT_PRIVATE_KEY:
            raise RuntimeError(
                "JWT_PRIVATE_KEY is required when JWT_ALGORITHM=RS256 — run "
                "`python generate_jwt_keys.py --env >> .env` and restart."
            )
        return self.JWT_PRIVATE_KEY.replace("\\n", "\n")

    @property
    def jwt_public_key(self) -> str:
        """Key used to VERIFY JWTs: the RSA public key PEM for RS256, or SECRET_KEY for HS256."""
        if self.JWT_ALGORITHM == "HS256":
            return self.SECRET_KEY
        if not self.JWT_PUBLIC_KEY:
            raise RuntimeError(
                "JWT_PUBLIC_KEY is required when JWT_ALGORITHM=RS256 — run "
                "`python generate_jwt_keys.py --env >> .env` and restart."
            )
        return self.JWT_PUBLIC_KEY.replace("\\n", "\n")

    def _with_ssl(self, uri: str) -> str:
        """Append ssl=require when DB_SSL_REQUIRE is set (asyncpg accepts the libpq
        sslmode strings). Central so every engine + bring-up script inherits it."""
        if self.DB_SSL_REQUIRE:
            return f"{uri}{'&' if '?' in uri else '?'}ssl=require"
        return uri

    @property
    def async_database_uri(self) -> str:
        """Owner connection (POSTGRES_USER) — used by migrations/DDL scripts."""
        return self._with_ssl(
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def require_rls(self) -> bool:
        return self.ENVIRONMENT.strip().lower() == "production"

    @model_validator(mode="after")
    def _production_guards(self):
        if self.require_rls and self.JWT_ALGORITHM != "RS256":
            raise ValueError(
                "JWT_ALGORITHM must be RS256 in production — the HS256 fallback "
                "(symmetric SECRET_KEY) is dev-only."
            )
        if self.require_rls and not (self.REDIS_URL or "").strip():
            raise ValueError(
                "REDIS_URL is required in production — without shared rate-limit "
                "storage, each gunicorn worker/container counts independently "
                "and per-IP limits silently multiply. Configure Redis."
            )
        return self

    @property
    def app_database_uri(self) -> str:
        """Connection the running app uses. Uses the dedicated non-owner role
        when APP_DB_USER/APP_DB_PASSWORD are set (then RLS is enforced).

        In production there is deliberately NO silent fallback to the owner
        connection (which bypasses RLS): misconfiguration fails fast instead
        of running unisolated."""
        if self.APP_DB_USER and self.APP_DB_PASSWORD:
            return self._with_ssl(
                f"postgresql+asyncpg://{self.APP_DB_USER}:{self.APP_DB_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        if self.require_rls:
            raise RuntimeError(
                "APP_DB_USER/APP_DB_PASSWORD are required in production — running as "
                "the database owner would bypass Row-Level Security. Run enable_rls.py "
                "and configure the dedicated app role."
            )
        return self.async_database_uri

    class Config:
        case_sensitive = True
        env_file = ".env"


settings = Settings()
