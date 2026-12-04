# AGENT_HANDOFF.md — ERPCore Autonomous Production Engineering Mission

Checkpoint written 2026-12-04, updated same day. All work below is committed
and pushed through `61a1eaa`; CI was GREEN on the G10-era PR run
and running on the G19 batch at handoff — confirm green before
merging anything.

## 1. Original mission

Transform https://github.com/Kartik-99999/School-Erp (ERPCore, multi-tenant
school ERP) from audited 7.5/10 toward 9.3+/10 across Phase 0 + G01–G22:
inspect, implement, test, verify, commit, push. Preserve features, workflows,
branding, proprietary license. Never fabricate results or weaken security.

## 2. Current repository state

- Worktree: `/Users/kartikbhardwaj/School-Erp-fix` (remote: `origin` =
  `https://github.com/Kartik-99999/School-Erp.git`)
- Current branch: `mission/phase3-backend`, HEAD `61a1eaa`
  (G19 COMPLETE `8453b04`: extended probes + batched register +
  register-PDF test; 238/238 green. Prior: G10 8/8 complete)
- Stacked open PRs (all against their parent branch, need owner review —
  `main` requires 1 approval + green CI, agent cannot self-approve):
  [#4](https://github.com/Kartik-99999/School-Erp/pull/4) (Phase 0),
  [#5](https://github.com/Kartik-99999/School-Erp/pull/5) (G01–G07),
  [#6](https://github.com/Kartik-99999/School-Erp/pull/6) (G08),
  [#7](https://github.com/Kartik-99999/School-Erp/pull/7) (G14/G17),
  [#8](https://github.com/Kartik-99999/School-Erp/pull/8) (G09/G15/G18/G22/G19/G16/G20)
- Local Postgres `school_erp` is at Alembic head `0003_billed_once`.

## 3. Completed goals (IMPLEMENTED AND VERIFIED)

Phase 0, G01 (deps: Next 14.2.35, PyJWT, Dependabot, audits),
G02 (fail-closed RLS + pre-auth functions + startup gate),
G03 (232-route authz audit + `docs/AUTHORIZATION.md`),
G04 (JWT purpose/iss/aud, live validation, rotation/reuse, password policy),
G05 (versioned Fernet + rotation + `reencrypt_pii.py`),
G06 (private Cloudinary tier + signed URLs + validation),
G07 (request-ID + 22 audit events),
G08 (captured-only paise/Decimal payments, intents, idempotency, refunds,
reconcile, advisory-lock race fix),
G09 (Alembic baseline `0001`, brownfield-safe),
G14 (Python 3.12 + Node 24, locked deps, full CI incl. Docker + scans),
G15 (all 9 critical modules ≥85% coverage),
G16 (independent subagent review; all 17 findings fixed),
G17 (AWS EC2 re-target, exact-SHA dormant deploy, branch protection on),
G18 (`/readyz`, verified DR drill + runbook, `/metrics` foundations),
G19 (perf probe + bcrypt off event loop + attendance/PDF/CSV/multi-tenant
probes + batched register fetch, 4.9→24.0 logins/s burst),
G20 (tenant export endpoint + `docs/PRIVACY.md`, no compliance claims),
G10 (all 8 service modules: payments, students, admissions, exams,
attendance, academic-years, payroll, communications), G21 (completeness triage +
dead-UI fixes + real homework upload), G22 (README/SECURITY/CONTRIBUTING/CHANGELOG/TESTING + env accuracy),
G12 (toast system, useConfirm x13, error/loading boundaries, reduced
motion + hero pause, onboarding + landing Playwright e2e, WebGL-failure
still + gl tuning + drei removal), G13-partial
(dev-flag gating, config validation, vitest wired into CI, offline batch:
connectivity/errors/banner, deep links + push-tap nav + typed param lists).

## 4. Partially completed / remaining goals

- G13-rest: device build validation only (needs device/EAS session).
- NOT STARTED: G11 background queue (large standalone workstream).
- G11 recon (done): NO Redis infra in repo (no compose; `redis` pip dep
  serves only slowapi's optional REDIS_URL). Only BackgroundTasks use is
  the broadcast fan-out. PG-backed queue (SKIP LOCKED) fits existing
  infra; G19 flagged register-PDF (~1.9s) + CSV import (~7.4s/20 rows)
  as first backgrounding candidates.
- Recommended next: **G11** (needs fresh session + worker verification).
  G13 device builds need EAS/device.

## 5. Key files changed (this checkpoint's work on top of prior phases)

- `backend/app/api/v1/endpoints/{fees,auth,schools}.py`,
  `backend/app/crud/crud_fees.py`, `backend/app/core/{security,metrics}.py`,
  `backend/app/utils/razorpay.py`, `backend/app/schemas/fees.py`,
  `backend/app/main.py`, `backend/enable_rls.py`,
  `backend/app/db/rls_verify.py`, `backend/create_feature_tables.py`,
  `backend/alembic/versions/{0002_refresh_tokens,0003_billed_once}.py`,
  `backend/perf_probe.py`, `docs/{PRIVACY,AUTHORIZATION,MIGRATIONS,
  DISASTER_RECOVERY}.md`, `IMPLEMENTATION_TRACKER.md`,
  `tests/test_{payment_correctness,fee_admin_flows,edge_branches,
  password_recovery,metrics,tenant_export}.py` (+ M1/M4 updates in
  `test_{integration_roles,school_lock_and_parent_scope}.py`).

## 6. Evidence

- Backend: **237 passed, 0 failed** (new `/staff/me` authz test). Frontend:
  tsc clean, 15/15 vitest, `next build` green; teacher classes page
  screenshot-verified in Chromium against seeded timetable. Coverage (greenlet-aware): deps 95,
  auth 86, fees 87, twofa 85, jwt 97, crud_fees 94, preauth 90,
  rls_verify 97, razorpay 85.
- CI: `7c66431` green (`47240079031` PR + `47239954094` push); `c65bde0`
  pushed — CI runs pending at handoff time (verify green before review) (lint, scans, backend 233/233 on PG15 service, frontend
  tsc/tests/build, mobile checks, Docker builds).
- H1 regression test proven fails-without/passes-with (stash check).
- H2 fresh-DB bring-up verified on disposable `erpcore_h2` (dropped after).
- Perf: `backend/perf_probe.py` — login ~200ms med (bcrypt-bound), student
  search ~3ms, dues ~2ms, x20 burst 868ms wall / 23.0/s, 0 errors.
- Gates: `ruff check`, `black --check`, `isort --check-only` on
  `alembic app tests *.py` — clean.

## 7. Known issues / risks / traps for the next agent

- **Display artifact:** tool output rendering capitalizes `"detail"` →
  `"Detail"` in tracebacks/prints/grep. The real FastAPI key is lowercase.
  Trust hexdump/`in-test assertions`, never rendered case.
- Local DB `school_erp` is long-lived; tests self-clean but a killed run
  can leave `pay-*/fa-*` rows — safe to delete by subdomain pattern.
- `REQUIRE_ADMIN_MFA` defaults off (needs portal enrollment UX).
- Production deploy stays dormant (no VM access); changes code-only.
- `main` needs owner approval on PRs #4–#8; never force-push.
- Alembic env is async: revisions must shell out for DB work (see 0003),
  never `asyncio.run()` in-process.
- Coverage requires `concurrency = ["thread","greenlet"]` (already in
  `backend/pyproject.toml`).

## 8. Agents/skills actually used

- One native `security-reviewer` subagent (G16): full static review of
  8 security-critical files → 17 findings (3 HIGH), ALL fixed + tested.
  No external skills/repos were installed; no other agents used.

## 9. Exact commands to continue

```bash
cd ~/School-Erp-fix && git status && git log --oneline -3
cd backend && /tmp/verify312/bin/python -m pytest tests -q        # ~95s
/tmp/verify312/bin/python -m pytest tests -q --cov=app --cov-report=term-missing
PYTHONPATH=. /tmp/verify312/bin/python perf_probe.py --students 200 --rounds 30
gh run list --branch mission/phase3-backend --limit 3
gh pr list --head mission/phase3-backend
```
