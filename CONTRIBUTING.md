# Contributing to ERPCore

> This is a **proprietary** repository (see [`LICENSE`](./LICENSE)). These
> guidelines are for authorized contributors with write access. External
> contributions are not accepted.

Thanks for working on ERPCore. This guide gets you from a clean checkout to a
merged change.

## 1. Prerequisites

- **Python 3.12** (same version in local dev, CI, and Docker — follow
  `backend/requirements*.txt` lockfiles; don't use syntax newer than 3.12)
- **Node 24** (same version in CI and Docker)
- **PostgreSQL 15** (production, CI service, and Docker agree on 15)

## 2. Local setup

### Backend

```bash
cd backend
python -m venv venv
./venv/bin/pip install -r requirements.txt -r requirements-dev.txt
```

Copy `backend/.env.example` to `backend/.env`:

| Variable | Purpose |
|----------|---------|
| `SECRET_KEY` | JWT / crypto secret (generate a random one) |
| `ENVIRONMENT` | `development` / `staging` / `production` (production enforces RLS + RS256 + encryption keys at startup) |
| `POSTGRES_*` | Database connection (defaults: `localhost` / `postgres` / `postgres` / `school_erp` / `5432`) |
| `APP_DB_USER` / `APP_DB_PASSWORD` | Non-owner role the app connects as so RLS is enforced (blank = owner, dev only) |
| `JWT_ALGORITHM` / `JWT_PRIVATE_KEY` / `JWT_PUBLIC_KEY` | RS256 JWT signing (generate via `python generate_jwt_keys.py --env`) |
| `JWT_ISSUER` / `JWT_AUDIENCE` | Expected issuer/audience, validated on every decode |
| `PII_ENCRYPTION_KEY` (+ `_PREVIOUS` during rotation) | Fernet key for Aadhaar/APAAR/PEN + integration secrets (required in production) |
| `REQUIRE_ADMIN_MFA` | Require confirmed TOTP for admin logins (default `false` until portals ship enrollment UX) |
| `BACKEND_CORS_ORIGINS` | Comma-separated allowed origins |
| `CLOUDINARY_*` | Document uploads (optional locally) |
| `TWILIO_*` | WhatsApp (optional locally) |
| `SMTP_*` | Email (blank host = log instead of send, dev mock) |

Razorpay is configured **per school** in the app (School Settings → Payment
Gateway), not via env — each school collects into its own account.

### Database

Apply the schema, then run the versioned migrations (the baseline revision is
idempotent, safe to re-run):

```bash
psql -U postgres -d school_erp -f db/schema.sql
cd backend
PYTHONPATH=. ./venv/bin/python -m alembic upgrade head   # tables + RLS policies
```

> Schema changes are **Alembic revisions** in `backend/alembic/versions/` —
> hand-written DDL against `db/schema.sql` conventions, idempotent where an
> existing database may already have the object. New tenant-scoped tables must
> also get an RLS policy in `enable_rls.py` (the baseline re-applies it). See
> [`docs/MIGRATIONS.md`](./docs/MIGRATIONS.md).

### Frontend

```bash
cd frontend
npm install
```

Create `frontend/.env.local`:

| Variable | Purpose |
|----------|---------|
| `NEXTAUTH_SECRET` | NextAuth session signing |
| `NEXT_PUBLIC_API_URL` | Backend base URL (e.g. `http://localhost:8000`) |
| `NEXT_PUBLIC_BASE_DOMAIN` | Root domain for subdomain routing (e.g. `localhost:3001`) |

### Run

```bash
# Backend — port 8000
cd backend && PYTHONPATH=. ./venv/bin/python -m uvicorn app.main:app --reload --port 8000

# Frontend — port 3001
cd frontend && npm run dev
```

The base domain routes to Super-Admin login; a `<school>.` subdomain routes to
that school's portal.

## 3. Before you push — quality gates

CI will reject anything that fails these, so run them locally first.

```bash
# Backend: format, lint, test (DB-backed tests skip cleanly without Postgres)
cd backend
./venv/bin/isort alembic app tests *.py
./venv/bin/black alembic app tests *.py
./venv/bin/ruff check alembic app tests *.py
PYTHONPATH=. ./venv/bin/python -m pytest

# Frontend: test + type-check + build (tsc BEFORE build: build rewrites .next/types)
cd frontend
npm test
npx tsc --noEmit
npx next build
```

## 4. Branches & pull requests

- Branch off `main`. Use a descriptive prefix:
  - `feat/<slug>` — new functionality
  - `fix/<slug>` — bug fix
  - `hardening/<slug>` — security / infra / reliability
  - `docs/<slug>` — documentation only
- Keep PRs focused — one concern per branch.
- Open PRs against `main`. CI (backend suite on a real Postgres + frontend
  type-check) must be green before merge.
- Never commit secrets. `.env`, keys, and the deployment runbook stay **out of
  git**. If you add a new secret, document the *variable name* here, not the value.

## 5. Commit messages

Follow [Conventional Commits](https://www.conventionalcommits.org/):

```
feat(students): add profile photo upload
fix(auth): trust X-Forwarded-Proto behind the proxy
docs: add SECURITY policy
```

Prefix with the touched module (`students`, `fees`, `auth`, `landing`, …) where
it helps.

## 6. Tenant-isolation rule of thumb

Any new tenant-scoped table **must** have a `school_id` column and an RLS policy
(add it to `enable_rls.py`). Never filter by tenant in application code alone —
RLS is the source of truth. When in doubt, verify a second tenant cannot read
the rows.
