# Changelog

All notable changes to ERPCore are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
This is an internally-versioned product; dates use `YYYY-MM-DD`.

## [Unreleased]

### Added
- Student and staff **profile photo upload** (Cloudinary-backed) on their profile pages.
- Repository documentation: README, `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, this changelog.
- **Alembic versioned migrations** with an idempotent brownfield baseline
  (clean install + existing-database upgrade verified on disposable DBs);
  CI and deploy bring-up run `alembic upgrade head` (`docs/MIGRATIONS.md`).
- **Authorization matrix** for all six roles across 232 routes
  (`docs/AUTHORIZATION.md`); **disaster-recovery runbook** with a verified
  encrypted backup-restore drill (`docs/DISASTER_RECOVERY.md`).
- `/readyz` readiness probe (DB + RLS enforcement check) for deploy verification.
- Payment **reconciliation endpoint** (`POST /fees/payments/online/reconcile`)
  that settles missed webhooks and expires stale intents.
- Versioned PII encryption with key rotation (`reencrypt_pii.py`); short-lived
  signed download URLs for private Cloudinary documents; request-ID
  correlation across logs and audit trail (22 event types).
- Automated dependency scanning (pip-audit gating, npm audit advisory) and
  Dependabot; branch protection on `main` (green CI + 1 approval).
- **Background jobs queue** (Postgres-backed, zero new services) with a worker
  daemon (`python -m app.worker.worker`, also in `deploy/docker-compose.yml`),
  idempotent enqueue, bounded retries, and tenant-scoped `GET /jobs`
  monitoring; broadcast messaging migrated onto it.
- **Domain service modules** for all 8 backend areas (payments, admissions,
  students, exams, attendance, academic years, communications, payroll);
  endpoint files are thin HTTP layers with unchanged behavior.
- Extended perf probes (attendance, report PDF, CSV import, multi-tenant
  search with a live isolation assertion) and a batched monthly-register
  fetch; repeatable via `backend/perf_probe.py`.

### Changed
- Production deployment moved to **AWS EC2** (Docker Compose: Caddy · Next.js ·
  FastAPI · PostgreSQL · PgBouncer · Redis) with wildcard TLS and `*.erpcore.tech`
  DNS via Cloudflare.
- Runtimes aligned: **Python 3.12** and **Node 24** in local dev, CI, and Docker
  (locked dependencies); Next.js 14.1.3 → **14.2.35** (middleware auth CVEs
  patched); JWT library python-jose → **PyJWT**.
- JWTs now carry purpose/issuer/audience claims with live session validation
  (deactivation, role/school change, and password reset invalidate outstanding
  tokens); refresh rotation is atomic with reuse detection; central password
  policy; `REQUIRE_ADMIN_MFA` flag (default off pending enrollment UX).
- Money is exact end to end: integer paise / `Decimal` only, float input
  rejected; captured-only settlement (authorized payments can no longer settle).
- Deploy workflow re-targeted from Oracle to the actual AWS EC2 host, deploying
  the exact CI-verified commit SHA (dormant — no production access).

### Fixed
- Login behind the reverse proxy (secure session cookie + `X-Forwarded-Proto`
  trust), class creation 307-redirect downgrade, and Cloudinary upload configuration.
- Tenant isolation is now fail-closed: strict RLS via narrow `SECURITY DEFINER`
  pre-auth lookups, per-transaction tenant validation, no pooled-connection
  leakage, and a production startup gate that refuses RLS-bypassing credentials.
- Cross-tenant and object-level authorization gaps found in the 232-route audit
  (student lists, receipts, portals); students/parents can only reach their own
  records.
- Concurrent payment settlement race (advisory lock + unique receipt index);
  duplicate webhooks now settle exactly once.
- Broadcast `MessageLog` rows no longer stick at `Processing`: the worker
  resolves them to Sent / Partial / Failed; identical double-submits send
  once (content-hash idempotency).
- Mobile deep links (`erpcore{school}://…`) with push-tap navigation and
  typed navigation param lists; offline banner + connectivity handling.
- Landing hero degrades to a branded still when WebGL is unavailable or the
  context is lost; removed the unused `@react-three/drei` dependency tree.
- Silent plaintext PII fallback removed in production; malformed-password-hash
  crash on unknown-user login fixed.

## [2026-06-23] — Public landing & portal polish

### Added
- Animated marketing landing page (floating hero, spotlight modules, live-activity
  feed, integrations marquee, student-journey section).
- Student & parent portals: unified timeline feed, notifications, photo galleries,
  polls (vote + live results), report cards, syllabus progress, attendance,
  read-only profiles.
- Teacher self-service: homework assignment, own-leave application, publishable
  appointment slots.
- Academic-year switch (per-user active year) and authenticated change-password.

### Security
- Ownership-aware authorization on `GET /students/{id}`, teacher timetable, and
  student activities.
- Role gates added to staff/finance-only endpoints (`/fees/dues`,
  `/fees/receipts`, `/payroll/*`).
- Role × endpoint integration audit across all six roles.

## [2026-06-19] — Tenant isolation hardening

### Security
- **PostgreSQL Row-Level Security** enforced on all tenant-scoped tables via a
  fail-closed `tenant_isolation` policy (`enable_rls.py`), with a non-owner
  database role.
- JWT signing moved to **RS256** (asymmetric).
- DB hardening: indexes, uniqueness guards, audit log, password-reset tokens.

## [2026-06-17] — Initial platform

### Added
- Multi-tenant School ERP core: 30 API routers / 200+ routes, six roles.
- Modules: Students, Staff/HR, Admissions, Academics (timetable/syllabus/homework),
  Attendance, Exams & Results, Fees, Payroll, Hostel, Library, Transport,
  Communication (WhatsApp), Messaging, Notifications, Activities, Reports,
  Settings, Super-Admin platform, Audit Log, Two-Factor Auth.
- Integrations: Razorpay, Twilio, Cloudinary, WeasyPrint (PDF), pandas (CSV import).
- CI: backend suite against a real `postgres:15` service + frontend type-check.

[Unreleased]: https://github.com/Kartik-99999/School-Erp/compare/main...HEAD
