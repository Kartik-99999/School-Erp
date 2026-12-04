<div align="center">

# ERPCore — Multi-Tenant School ERP

**One deployment, many schools.** A production SaaS that runs an entire school's
operations — admissions to alumni — with each school isolated on its own
subdomain and its own data boundary.

[![CI](https://github.com/Kartik-99999/School-Erp/actions/workflows/ci.yml/badge.svg)](https://github.com/Kartik-99999/School-Erp/actions/workflows/ci.yml)
[![Status](https://img.shields.io/badge/status-live-brightgreen)](https://erpcore.tech)
[![Backend](https://img.shields.io/badge/backend-FastAPI-009688)](#tech-stack)
[![Frontend](https://img.shields.io/badge/frontend-Next.js%2014-000000)](#tech-stack)
[![License](https://img.shields.io/badge/license-Proprietary-red)](./LICENSE)

**Live:** [erpcore.tech](https://erpcore.tech) · **API:** [api.erpcore.tech](https://api.erpcore.tech/health)

</div>

> ⚠️ **Proprietary & confidential.** This repository is the source of a commercial
> product. It is not open source — see [`LICENSE`](./LICENSE). Do not copy,
> redistribute, or deploy without written permission.

---

## What it is

ERPCore is a **multi-tenant School ERP**. A single deployment serves many schools
("tenants"), each on its own subdomain (e.g. `springfield.erpcore.tech`). A
platform **Super-Admin / Core Team** onboards schools from the base domain; from
that point each school administers itself in complete isolation.

Tenant isolation is enforced at the database layer with **PostgreSQL Row-Level
Security** — every tenant-scoped table is fail-closed, so one school can never
read another's rows even if application code slips.

India-first today (₹, Razorpay, WhatsApp, CBSE grading, APAAR/Aadhaar/PEN) and
built to generalize.

## Feature modules

| Area | Modules |
|------|---------|
| **People** | Students · Staff / HR · Admissions · Parent & Student portals |
| **Academics** | Classes & Subjects · Timetable · Syllabus · Homework · Exams & Results · Attendance |
| **Operations** | Fees & Invoicing · Payroll · Hostel · Library · Transport · Leaves · Appointments |
| **Engagement** | Communication (WhatsApp) · Notifications · Messaging · Activities (Houses / Clubs / Sports) |
| **Platform** | Super-Admin console · Per-school Settings · Reports · Audit Log · Two-Factor Auth |

Six roles: **Super Admin · School Admin · Teacher · Student · Parent · Accountant.**

## Tech stack

| Layer | Technology |
|-------|-----------|
| **Backend** | FastAPI (async) · Python 3.12 · SQLAlchemy 2.0 + asyncpg · Pydantic v2 · PostgreSQL 15 (RLS) · JWT (PyJWT, RS256) + bcrypt · Alembic migrations · **232 routes across 30 routers** |
| **Frontend** | Next.js 14.2.35 (App Router) · React 18 · TypeScript · TailwindCSS · NextAuth v4 · axios · recharts · lucide-react · **116 pages** |
| **Integrations** | Razorpay (payments) · Twilio (WhatsApp) · Cloudinary (uploads) · WeasyPrint (PDF payslips/receipts) · pandas (CSV bulk import) |
| **Infra** | Docker Compose · Caddy (wildcard TLS) · PgBouncer · Redis · AWS EC2 · Cloudflare DNS |

## Architecture

```
                    ┌──────────────────────────────┐
   *.erpcore.tech ─▶│  Caddy  (wildcard TLS, proxy) │
                    └───────────────┬──────────────┘
                        ┌───────────┴───────────┐
                        ▼                       ▼
              ┌──────────────────┐    ┌────────────────────┐
              │  Next.js 14      │    │  FastAPI (async)   │
              │  (App Router)    │───▶│  gunicorn+uvicorn  │
              │  NextAuth (JWT)  │    │  JWT RS256 · RBAC  │
              └──────────────────┘    └─────────┬──────────┘
                                                 ▼
                                   ┌───────────────────────────┐
                                   │  PgBouncer ─▶ PostgreSQL   │
                                   │  Row-Level Security (RLS)  │
                                   │  one row-boundary / tenant │
                                   └───────────────────────────┘
                                                 ▲
                                            Redis (cache)
```

The active subdomain selects the tenant; the tenant id rides in the JWT and is
pushed into a Postgres session variable so RLS scopes every query automatically.

## Repository layout

```
backend/            FastAPI application
  app/
    api/v1/endpoints/   route handlers (30 routers)
    models/             SQLAlchemy ORM
    schemas/            Pydantic models (APIResponse[T] envelope)
    crud/               data-access layer
    core/ utils/        config, security, JWT, integrations
  alembic/              versioned migrations (baseline wraps the idempotent scripts)
  tests/                pytest suite (218 tests, DB-backed)
  create_*.py migrate_*.py enable_rls.py   idempotent DB scripts (run via Alembic)
frontend/           Next.js app (App Router route tree per role)
mobile/             Expo / React Native app
db/schema.sql       full database DDL (fresh install)
deploy/             Docker Compose stack + Caddyfile (production)
sample_data/        example CSVs for bulk import
docs/               AUTHORIZATION · MIGRATIONS · DISASTER_RECOVERY
.github/workflows/  CI (lint + scans + backend/frontend/mobile + Docker)
```

## Quick start (local)

**Prerequisites:** Python 3.12, Node 24, PostgreSQL 15 (same versions as CI
and Docker — see [`CONTRIBUTING.md`](./CONTRIBUTING.md)).

```bash
# 1. Database — schema, then versioned migrations (baseline is idempotent)
psql -U postgres -d school_erp -f db/schema.sql
cd backend
PYTHONPATH=. ./venv/bin/python -m alembic upgrade head   # tables + RLS policies

# 2. Backend (port 8000)
cd backend && PYTHONPATH=. ./venv/bin/python -m uvicorn app.main:app --port 8000

# 2b. Background worker (separate terminal; processes queued jobs)
cd backend && PYTHONPATH=. ./venv/bin/python -m app.worker.worker

# 3. Frontend (port 3001)
cd frontend && npm install && npm run dev
```

Copy `backend/.env.example` to `backend/.env` and fill in at least `SECRET_KEY`,
`POSTGRES_*`, `APP_DB_USER`/`APP_DB_PASSWORD`, and (for production)
`JWT_PRIVATE_KEY`/`JWT_PUBLIC_KEY` + `PII_ENCRYPTION_KEY`. Frontend config lives
in `frontend/.env.local` (`NEXTAUTH_SECRET`, `NEXT_PUBLIC_API_URL`). See
[`CONTRIBUTING.md`](./CONTRIBUTING.md) for the full variable list and
[`docs/MIGRATIONS.md`](./docs/MIGRATIONS.md) for migration workflows.

**Login routing:** the base domain (`localhost:3001`) → Core-Team / Super-Admin
login; a subdomain (`school.localhost:3001`) → that school's portal.

## Test & lint

```bash
# Backend (218 tests, DB-backed; skips cleanly without Postgres)
cd backend && PYTHONPATH=. ./venv/bin/python -m pytest
cd backend && ./venv/bin/ruff check alembic app tests *.py \
  && ./venv/bin/black --check alembic app tests *.py \
  && ./venv/bin/isort --check-only alembic app tests *.py

# Frontend
cd frontend && npm test && npx tsc --noEmit && npx next build
```

CI (`.github/workflows/ci.yml`) runs lint + dependency/security scans + the full
backend suite against a real `postgres:15` service (schema + `alembic upgrade
head` + RLS verification) + frontend tests/type-check/build + mobile checks +
Docker builds on every push. `main` is branch-protected: green CI + 1 approval,
no force-pushes. See [`TESTING.md`](./TESTING.md).

## Deployment

Production runs as a Docker Compose stack (Caddy · Next.js · FastAPI · PostgreSQL ·
PgBouncer · Redis) on AWS EC2, with wildcard TLS and `*.erpcore.tech` DNS via
Cloudflare. The stack definition lives in [`deploy/`](./deploy). Operational
runbook and secrets are kept **outside this repository**.

## Documentation

| Doc | Purpose |
|-----|---------|
| [`CONTRIBUTING.md`](./CONTRIBUTING.md) | Dev setup, env vars, branch & PR conventions |
| [`SECURITY.md`](./SECURITY.md) | Vulnerability reporting & the security model |
| [`TESTING.md`](./TESTING.md) | Backend/frontend test setup & conventions |
| [`CHANGELOG.md`](./CHANGELOG.md) | Notable changes by release |
| [`docs/AUTHORIZATION.md`](./docs/AUTHORIZATION.md) | Role × endpoint authorization matrix |
| [`docs/MIGRATIONS.md`](./docs/MIGRATIONS.md) | Alembic workflows (new/existing databases) |
| [`docs/DISASTER_RECOVERY.md`](./docs/DISASTER_RECOVERY.md) | Backup/restore runbook (drill-verified) |
| [`LICENSE`](./LICENSE) | Proprietary license terms |

---

<div align="center">
<sub>© 2026 ERPCore · Kartik Bhardwaj. All rights reserved.</sub>
</div>
