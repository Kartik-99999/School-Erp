# Changelog

All notable changes to ERPCore are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
This is an internally-versioned product; dates use `YYYY-MM-DD`.

## [Unreleased]

### Mission 2 — Security Assurance v2 (PR #25, `mission/security-assurance-v2`, unmerged)

126 files, +12140/−2450. Suites: backend 386/386, frontend 31/31, mobile
19/19, Playwright e2e 7/7. Ledger: `SECURITY_FINDINGS.md` (~50 rows, no
unresolved critical/high).

**Security**
- 299-item differential audit closed: MFA setup/verify purpose split, TOTP
  replay guard + single-use recovery races, role-change/deactivation session
  kill (DB trigger), receipt/ad-hoc unique backstops, order-verify ownership,
  webhook order binding, refund row lock, currency-aware settlement, keyed
  audit HMAC, bank at-rest encryption, 30-day refresh-family cap, URL
  validation, bounded uploads, EXIF strip, SVG hardening, quarantine workflow.
- Passwords: **Argon2id** (RFC 9106) + transparent bcrypt upgrade with exact
  legacy semantics; hashing off the event loop behind an 8-slot limiter.
- Admin MFA **required in production** (tri-state `REQUIRE_ADMIN_MFA`):
  first-login setup tickets, recovery codes, hierarchy-scoped admin reset
  with requester re-auth; prod `.env` template pins it (regression-tested).
- Context-bound PII encryption (cross-column transplant reads raise);
  all-or-nothing re-encryption; rotation drill green.
- Exact money: `Money` schema type on every client amount (float dust
  tolerated, sub-paise/NaN rejected); Decimal payroll math; hostile-amount
  sweeps prove zero movement on rejects.
- Browser: CSP (dev-only `unsafe-eval`, prod HSTS), framing DENY, nosniff,
  referrer + permissions policies; session bound to tenant subdomain;
  security-headers regression tests.
- Mobile: release builds refuse non-`https://` APIs; sessionStorage on web;
  SDK 56 alignment.
- Queue: idempotent enqueue, atomic `SKIP LOCKED` claims, stale recovery,
  CSV-import/payslip/export/reconcile handlers, 30-day retention CLI.
- CI: 6 jobs (backend, frontend, mobile, **e2e**, security scans, docker);
  SHA-pinned actions, deny-by-default permissions, gitleaks (full history),
  bandit, semgrep, zizmor, trivy image gates, SPDX SBOM.
- Containers: 0 fixable HIGH/CRITICAL in shipped images, SHA tags, resource
  limits, authenticated Redis, dormant-by-default auto-deploy (exact SHA).
- Encrypted backups with a proven restore drill; `docs/RELEASE_CHECKLIST.md`
  governs staging bring-up, rollback, and post-deploy.

**Changed**
- Next.js 14.2.35 → **15.5.29** (FE advisories 6→0); mobile advisories 9→3
  with one documented expiring exception (dev-only zod).
- Landing hero rewritten on vanilla three.js (Next 15's vendored React
  strips reconciler internals, which blanked the R3F page); two fewer deps.
- 10 Dependabot PRs applied, 3 rejected with rationale; 0 open.

### Final audit corrections F1–F10 (same PR)
- Trivy-action v0.33.1 → verified v0.36.0 (GHSA-9p44 script injection);
  GHSA-69fq supply-chain exposure ruled out with tag/pin evidence.
- Audit gate rewritten fail-closed (20 regression tests); RLS verifier
  moved to canonical predicates + behavioral probe (11 negative tests).
- Crypto binding boundary documented (column-level; row/tenant rationale).
- CSP nonces shipped; app renders dynamically; prod-validated in-browser.
- Exception approvals corrected to pending-owner; CI enforcement proven
  on all six jobs; zizmor engine pinned. Suites: 418 + 35 + 19 + 8.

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
