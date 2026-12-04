# ERPCore Implementation Tracker

Autonomous production-engineering mission. Baseline commit: `fcae297`
(`fix: pre-landing review fixes`). Ratings: audited 7.5/10 → target 9.3+/10.

Status values: NOT STARTED / IN PROGRESS / IMPLEMENTED BUT NOT VERIFIED /
IMPLEMENTED AND VERIFIED / BLOCKED.

## Phase 0 baseline (verified 2026-12-04, macOS arm64)

| Check | Result |
|---|---|
| Backend install (Python 3.14, unpinned reqs) | PASS |
| Backend pytest (DB-less) | 143 pass, **1 FAIL** (`test_2fa_routes_registered`: `_IncludedRouter` has no `path` on FastAPI 0.165) |
| Backend RLS tests (local PG15 + `educore_app`) | 3 pass |
| Ruff | PASS |
| Black | **FAIL** — 5 files would reformat (fees, exams, attendance, transport, payroll endpoints) |
| isort | PASS |
| Frontend `tsc --noEmit` (Node 24) | PASS |
| Frontend vitest | 15 pass |
| Frontend `next build` (Node 24) | **FAIL** — SWC binary fails to load under Next 14.1.3 |
| Mobile `npm ci` + `tsc --noEmit` | PASS |
| DB init (`db/schema.sql` + 13 scripts + `enable_rls.py`) | PASS |
| Backend Docker build | **FAIL** — `python:3.9-slim-bullseye` apt repos 404 (Debian 11 EOL) |
| Frontend Docker build | **FAIL** — `COPY --from=builder /app/public` (no `public/` dir) |
| `npm audit` (frontend) | **21 vulns: 14 high, 3 critical** (next, next-auth, zod, postcss, …) |
| `pip-audit` (backend) | 3 vulns in `ecdsa` + `python-jose` (no fixed release listed) |
| Secret scan (keys, tokens, secret files) | PASS — clean |

## Goal status

| Goal | Phase | Status | Evidence |
|---|---|---|---|
| Phase 0 baseline | 0 | IMPLEMENTED AND VERIFIED | This file; commands in §Baseline |
| G01 deps | 1 | IMPLEMENTED AND VERIFIED | Next 14.1.3→14.2.35 (build fixed, middleware CVE patched); next-auth→4.24.15; zod removed (unused); `npm audit fix`: 21→6. python-jose→PyJWT: pip-audit clean, pytest 144/144. Mobile 30→9. Dependabot added. Remaining highs documented below. |
| G02 tenant isolation | 1 | IMPLEMENTED AND VERIFIED | Strict fail-closed RLS on all 77 school_id tables + schools/tokens/plans; 6 SECURITY DEFINER pre-auth lookups; pre-auth endpoints rewired (login/refresh/logout/forgot/reset/signup/enquiry/webhook/2FA); production startup gate + no owner fallback; audit append-only. pytest 150/150 (owner + app-role modes); 8 RLS isolation tests; prod boot verified. |
| G03 authorization audit | 1 | IMPLEMENTED AND VERIFIED | Audited all 232 routes. Fixed: student lists (self-only), staff directory (staff-gated + teacher trim of bank/PII), attendance views (staff-only), library/transport/hostel/activity lists (own-scope), notices/events audience enforcement, staff-visible audiences. Shared `resolve_own_student_ids` + `docs/AUTHORIZATION.md` matrix. 8 new authz tests; pytest 158/158 both modes. |
| G04 auth/session | 1 | IMPLEMENTED AND VERIFIED | JWT purpose+iss+aud enforcement; production RS256-only; live session validation (status/role/school/tv via lookup fn); tv bump + refresh revoke on password change/reset/2FA-disable; reuse detection w/ 30s race grace + family burn + audit; central 8–72 password policy ×4 paths; REQUIRE_ADMIN_MFA flag (off) + enrollment-via-MFA; dummy-hash timing guard; cookies verified secure. 10 new tests; pytest 168/168 both modes. NOTE G14: add migrate_token_version.py to CI DB setup. |
| G05 encryption | 1 | IMPLEMENTED AND VERIFIED | Versioned Fernet keys (`kid$token`, current+previous, documented rotation); production refuses to start/boot without key; legacy plaintext refused in prod; undecryptable ciphertext raises (never garbage); legacy bare tokens still read; `reencrypt_pii.py` dry-run/apply verified on disposable DB (plaintext+bare+v0→v1, rotation, undecryptable reporting, idempotency); secrets API verified write-only. 9 crypto tests; pytest 177/177. |
| G06 file storage | 1 | IMPLEMENTED AND VERIFIED | Two-tier storage: public logos vs private docs (student/staff/resource uploads → `type=private` + storage_key); short-lived signed download URLs minted after ownership checks (new download endpoints); central validation (size/ext/magic-bytes/safe names) on all 4 uploads; 20/60-min rate limits; asset destroy on delete; moderation hook. 11 new tests; pytest 187/187 both modes. NOTE G14: add migrate_storage_keys.py to CI. |
| G07 audit logging | 1 | IMPLEMENTED AND VERIFIED | Append-only enforced in G02 (revoked UPDATE/DELETE). Added X-Request-ID correlation (middleware + column + auto-stamp); expanded coverage 9→22 event types (password flows, student CRUD/promote/import, school/platform admin, settings/gateway/fee-options/logo, doc downloads); summaries verified secret-free. 2 trail tests; pytest 189/189 both modes. NOTE G14: add migrate_audit_request_id.py to CI. |
| G08 payments | 2 | IMPLEMENTED AND VERIFIED | Captured-only settlement (authorized rejected); float eliminated (int paise/Decimal, float input raises); durable payment_intents with FOR UPDATE settle serialization + state machine; partial unique receipt index + IntegrityError fallback; failed/refund webhooks (dues reversal, idempotent); reconcile endpoint; SDK calls off event loop (to_thread); online-payment audit. 7 new tests; pytest 196/196 both modes. NOTE G14: add migrate_payment_intents.py to CI. |
| G09 migrations | 3 | IMPLEMENTED AND VERIFIED | Alembic (async owner env, 84/84 metadata); baseline runs canonical bring-up + RLS idempotently; verified on disposable DB + re-run + convergence; CI + deploy bring-up use `alembic upgrade head`; docs/MIGRATIONS.md. **CI GREEN** (run 47212096496). |
| G10 maintainability | 3 | IN PROGRESS | First service module extracted: `app/services/payments.py` (settle pipeline, refund reversal, reconcile loop, school loader — 381 lines) out of `fees.py` (1344→1015 lines); endpoints unchanged and thin; mock seams updated to both namespaces. Suite 233/233. Second module: `app/services/students.py` (ownership guard, profile builder, bulk promote, CSV import — 228 lines) out of `students.py` (813→632); cross-module private import in activities.py fixed; 2 new service tests. Suite 235/235. Remaining: admissions/exams/attendance/etc. modules. |
| G11 background jobs | 3 | NOT STARTED | |
| G12 frontend quality | 4 | IN PROGRESS | Toast system: `<Toaster/>` mounted in root layout (was missing — existing toast calls were silent); all 61 `alert()` files migrated to `toast.success/error` with per-call tone review; label/input association started on StudentForm identity + class/section fields. tsc + 15 vitest + `next build` green; proven in real Chromium via the onboarding e2e. Plus: `useConfirm` hook + all 13 `confirm()` sites in 10 files migrated to the branded ConfirmDialog; e2e extended with a dialog-driven class delete (green in Chromium). Plus: branded error/global-error/not-found boundaries, loading skeletons for all 6 role segments, reduced-motion support (CSS guard + static formed hero frame, screenshot-verified) and off-screen hero pause (frameloop demand via IntersectionObserver). Remaining: Three.js asset tuning (optional). |
| G13 mobile readiness | 4 | IN PROGRESS | Dev isolation: `DEV_FAKE_ROLE`/`DEV_FORCE_2FA` hard-gated on `__DEV__` (cannot activate in release builds even if the env leaks); startup `validateLiveConfig()` with a fatal config screen for broken release bundles (localhost API, missing school, leaked dev flags). First automated mobile tests: vitest + 5 config/gating tests, wired into CI (`npm test`). Verified: token storage already SecureStore, refresh+signout interceptor sound, push registration permission-safe. Remaining: offline handling, deep-link wiring, build validation on device. |
| G14 CI | 5 | IMPLEMENTED AND VERIFIED | Python 3.9→3.12 (local+CI+Docker, locked deps); Node 24 everywhere; CI runs lint+pip-audit+full DB setup+RLS verify+pytest+coverage, frontend tsc+tests+build, mobile checks, Docker builds. **CI GREEN** (run 47210309852: 4/4 jobs, backend 196/196). Fixed a real settle race CI caught. |
| G15 testing | 5 | IMPLEMENTED AND VERIFIED | All 9 critical modules ≥85%: deps 95, auth 86, fees 87, twofa 85, jwt 97, crud_fees 94, preauth 90, rls_verify 97, razorpay 85 (greenlet-aware coverage). 22 new tests: password recovery, full fee lifecycle (catalog/concessions/offline/Decimal), webhook/initiate/reconcile negatives, settle/orphan intent paths, adhoc-dues direct, dep + RLS-verify unit tests. Suite 218/218. Plus Playwright e2e (`frontend/e2e/onboarding.spec.ts`): signup → subdomain login → year → class → section → student + toast, green in real Chromium against the local stack. |
| G16 review | 5 | IMPLEMENTED AND VERIFIED | Independent subagent review (8 files, +1266/-339) verified RLS/JWT/rotation/captured-only/idempotency claims and found 3 HIGH + 7 MED + 7 LOW. Batch 1 fixed+verified: H1 reconcile phantom receipts (per-intent savepoint, proven fails-without/passes-with), H2 missing refresh_tokens DDL (script + Alembic 0002, fresh-DB bring-up verified), H3 negative allocations (schema gt=0 + server-side), M1 school-code oracle (generic 401), M3 partial/refund.created handling, M4 peer-admin reset block (self allowed), M7 webhook rate limit, L2/L3/L6. Suite 223/223. Batch 2 fixed+verified: M2 payment.failed no longer poisons retries (audit-only, enshrined test rewritten), M5 ambiguous admission/employee login fails closed, M6 double-initiate replays in-flight order + remaining-due check at initiate, L5 billed-once partial unique index (Alembic 0003) + ON CONFLICT insert with concurrent-generate test, L7 verifier enforces exact policy sets, L1 receipt-number claim corrected. Suite 227/227. All 17 findings resolved. |
| G17 deploy | 6 | IMPLEMENTED AND VERIFIED | Production proven AWS EC2 ap-south-1 (DNS 65.2.210.123); deploy workflow re-targeted (exact-SHA, health checks, rollback docs, dormant); both Dockerfiles fixed and boot-verified locally + in CI; bring-up + env examples updated; **main branch protection enabled** (strict CI checks, 1 review, no force-push). PRs #4–#7 open (stacked). No prod changes made (no access; dormant by design). |
| G18 observability | 6 | IMPLEMENTED AND VERIFIED | /readyz readiness probe + docs/DISASTER_RECOVERY.md; encrypted backup-restore drill verified on disposable DB (85/85 tables+policies, 8/8 RLS tests). Metrics foundations: GET /metrics (per-route counts/status/p50/p95/max, named signals, DB pool stats), MetricsMiddleware with exact {param} collapsing, signals for login failures / refresh-reuse / reconcile outcomes. 4 tests; suite 231/231. |
| G19 performance | 6 | IN PROGRESS | Repeatable `backend/perf_probe.py` (seed 500 + login/search/dues medians + x20 burst). Measured: bcrypt blocked the event loop (x20 burst = 20x sequential, 4.9/s) → async wrappers via anyio.to_thread on all 11 request-path call sites → 23.0/s (4.7x). Login ~200ms (bcrypt-bound), search ~3ms, dues ~2ms, 0 errors. Remaining: attendance/report/CSV/multi-tenant workloads. |
| G20 privacy | 7 | IMPLEMENTED AND VERIFIED | Tenant export `GET /api/v1/schools/export` (admin-only, rate-limited, audited; explicit secret-excluding allowlists; encrypted PII ported decrypted) + `docs/PRIVACY.md` (data inventory, controls map, retention/closure/backup guidance, known gaps). No compliance claims. 2 tests; suite 233/233. |
| G21 completeness | 7 | IMPLEMENTED AND VERIFIED | Static triage (`docs/COMPLETENESS_TRIAGE.md`): all 164 web + 59 mobile API calls resolve to real routes; zero stubs/dead links. Fixed: notices feed (dead filter/social buttons removed, real categories, working attachment links), student dashboard (fictional GPA/attendance/deadlines/notices replaced with real data + links + empty states), homework submit (mock file URL → real validated upload, backend-tested), teacher classes page (blank `[].map` → real cards from new `GET /staff/me` + teacher timetable, browser-verified). Frontend tsc + 15 tests + production build green. Suite 237/237 (new staff/me test). |
| G22 docs | 7 | IMPLEMENTED AND VERIFIED | README/CONTRIBUTING updated to Python 3.12 + Node 24 + Alembic + full env table + current CI gates; CHANGELOG Unreleased covers G01–G09/G14/G15/G17/G18; SECURITY auth model + TESTING backend conventions corrected; both .env.examples verified current. |

## G01 residual advisories (documented justification, 2026-12-04)

All remaining high/critical findings require a breaking Next 16 / Expo
downgrade or live in dev-only tooling; none is exploitable in shipped code:

- Frontend `next` critical (Image Optimizer DoS via `remotePatterns`):
  NOT EXPLOITABLE — `next.config.js` sets no `images.remotePatterns`
  (default denies remote optimization). Fix requires Next 16 major, which
  breaks next-auth v4 + React 18; deferred with this justification.
- Frontend `postcss` high (via Next): same Next-16-only fix; CSS pipeline
  input is developer-controlled, not user input.
- Frontend `eslint-config-next`/`glob` highs: dev-only lint CLI, never
  shipped; fix requires Next 16.
- Mobile `expo`/`@expo/cli`/`zod` highs: dev-server CLI chain, not in the
  shipped app binary. (Audit's "downgrade to expo 52" fix is rejected —
  wrong direction; Expo 56 is current.)
- Mobile `image-size` high: metro bundler build-time dep, not shipped.

Backend `pip-audit`: clean. CI scan automation + backend version locking
deferred to G14 (Python runtime alignment).

## Agents & skills used

| Agent/skill | Task | Contribution |
|---|---|---|
| (inline, Muse Spark) | Phase 0 baseline | All baseline checks above |

## Baseline reproduction

```bash
cd backend
/opt/homebrew/bin/python3.14 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
PYTHONPATH=. .venv/bin/python -m pytest            # 143 pass, 1 fail
.venv/bin/ruff check app tests *.py                # pass
.venv/bin/black --check app tests *.py             # 5 files fail
.venv/bin/isort --check-only app tests *.py        # pass

cd ../frontend
npx tsc --noEmit                                   # pass
npm test                                           # 15 pass
npm run build                                      # FAIL (SWC load error)

cd ../mobile
npm ci && npx tsc --noEmit                         # pass

# DB bring-up (needs local Postgres 15):
psql -U postgres -c "CREATE DATABASE school_erp_baseline;"
psql -U postgres -d school_erp_baseline -f db/schema.sql
cd backend && for s in create_academics_tables ... enable_rls; do ...; done  # pass
```

## G13 mobile offline batch (9a92c6c, pushed)
- `mobile/src/lib/errors.ts`: centralized requestErrorMessage (FastAPI lowercase `detail`), verified by hexdump — display/tooling renders it capitalized, bytes are correct
- `mobile/src/lib/connectivity.tsx` + `OfflineBanner` + App wiring; `api/client.ts` annotates network failures
- `__tests__/errors.test.ts`: 5 tests; suite 9/9 green, `tsc --noEmit` clean
- Note: commit 8c24f05 carried only 1 file (bad pathspec aborted first `git add`); remainder in 9a92c6c
- CI status on 9a92c6c: pending (Actions backlog observed)

## G13-rest deep links (b4c53fa, pushed)
- `mobile/src/lib/deeplink.ts`: per-school scheme (`erpcore{safe}`, matches app.config.js), full linking config (44 routes), push-payload contract `{target: "notices/42"}`
- `mobile/src/lib/linking.ts`: typed nav ref + tap handler (drops taps when signed out/unready); real param-list types (Home/Notices/Profile/Root) instead of `any`
- `NoticeDetailScreen` accepts `noticeId` via list-fetch fallback; App wires `linking`+`ref`; tap TODO closed
- `__tests__/deeplink.test.ts`: 8 tests; suite 17/17 green, tsc clean; all config routes cross-checked present in navigator
- Backend has no push sender yet (tokens stored only) — payload contract documented for when one is built

## G12-rest Three.js tuning (05922df, pushed) — G12 COMPLETE
- `HeroFallback`: branded static still when WebGL unavailable OR context lost at runtime (probe + `webglcontextlost` listener). R3F `fallback` prop proven insufficient (renders undisplayed `<canvas>` children — caught by failing e2e first).
- `gl`: `antialias:false` (EffectComposer already renders 8x MSAA target — verified in dist source), `powerPreference: high-performance`; sprite textures disposed on unmount
- Removed unused `@react-three/drei` + its nested duplicate `three@0.170.0` (single 0.169.0 now; -439 lockfile lines)
- Gates: 17/17 frontend vitest, tsc clean, `next build` green, 3/3 landing Playwright incl. real `--disable-webgl` browser run
- CI green on all prior SHAs (197a7eb era, 4/4 success); CI on 05922df pending at push

## G10-continued admissions service (ca684b6, pushed)
- `backend/app/services/admissions.py` (new): public intake, enquiry CRUD, stage transitions, atomic enquiry-to-student conversion — logic moved verbatim
- `endpoints/admissions.py`: 208 -> ~110 lines, thin HTTP layer
- Gates: ruff/black/isort clean, 237/237 backend tests green (0 failures/errors, JUnit-verified)

## G10-continued exams service (92899b9, pushed)
- `backend/app/services/exams.py` (new): scales/types/exams/schedules CRUD, marks bulk + CSV import, results processing, report-card assembly + PDF template (moved with logic)
- `endpoints/exams.py`: 415 -> ~230 lines, thin HTTP layer (file.read/Response shaping kept)
- Gates: ruff/black/isort clean, 237/237 backend tests green (JUnit-verified)

## G10-continued attendance service (da58cd9, pushed)
- `backend/app/services/attendance.py` (new): student/staff bulk marking, absent WhatsApp alerts, leave auto-override, daily/threshold views, monthly register assembly + PDF template (moved with logic)
- `endpoints/attendance.py`: 415 -> ~150 lines, thin HTTP layer
- Gates: ruff/black/isort clean, 237/237 backend tests green (JUnit-verified)

## G10-continued academic-years service (pushed)
- `backend/app/services/academic_years.py` (new): year CRUD + per-user active-year get/set (tenant-checked)
- Gates: ruff/black/isort clean, 237/237 backend tests green (JUnit-verified)

## G10-continued payroll service (pushed)
- `backend/app/services/payroll.py` (new): salary structures, payslip + batch ZIP, shared `payslip_numbers` helper deduplicating single/batch math
- Gates: ruff/black/isort clean, 237/237 backend tests green (JUnit-verified)

## G10-continued communications service (pushed) — G10 COMPLETE (8/8)
- `backend/app/services/communications.py` (new): notices + fan-out, broadcast recipients/log/fanout, events, polls, galleries
- `endpoints/communication.py`: 569 -> ~220 lines
- Gates: ruff/black/isort clean, 237/237 backend tests green (JUnit-verified)

## G19-rest probes (8453b04, pushed) — G19 COMPLETE
- `perf_probe.py`: + attendance bulk x50, register PDF, CSV import x20, multi-tenant alternating search with live isolation assertion (0 cross-tenant rows)
- Batched register fetch (1 query vs N); `test_monthly_register_pdf` covers it
- Measured local (200+100 rows): login ~200ms, search/dues/att 3-6ms, register PDF ~1.9s (WeasyPrint render dominates), CSV x20 ~7.4s (bcrypt CPU, thread-offloaded) — both flagged as G11 backgrounding candidates
- Suite now 238/238 green

## G11 background queue (6316a33, pushed) — G11 COMPLETE
- Alembic 0004 `background_jobs` (idempotent DDL, verified up+down on disposable `drill_g11`, dropped after); strict `tenant_isolation` RLS auto-converged; local DB at head 0004
- `app/worker/queue.py`: idempotent enqueue (returns created flag), SKIP LOCKED claims, bounded retries (2^n backoff, cap 300s), stale-claim recovery (10 min), retention purge; all RLS scoping transaction-local (no pool leakage)
- `app/worker/worker.py`: daemon loop (never-dies on transient errors), per-job tenant scoping, unknown-kind fast-fail, SIGINT/SIGTERM graceful stop, `--once/--jobs/--poll` CLI
- Broadcast migrated from BackgroundTasks: content-hash idempotency (sequential pre-check + atomic race close with orphan-log cleanup), MessageLog resolves Sent/Partial/Failed
- `GET /jobs/stats`, `/jobs`, `/jobs/{id}` (admin, tenant-scoped, explicit cross-tenant 404)
- 16 tests, 99% worker coverage; suite 254/254 green; live-verified: real API broadcast -> queued=1 -> `worker --once` -> done=1/Sent -> data cleaned

## G11/G22 hardening (19d7cac, pushed)
- Worker engine PgBouncer-safe (statement cache off under txn pooling); `worker` service added to `deploy/docker-compose.yml` (validated via `docker compose config` in temp dir; missing deploy/.env is pre-existing)
- TESTING.md (254 tests, worker smoke), CHANGELOG (G10/G11/G19, deep links, hero fallback), 0004 docstring Redis wording corrected
- G13 audit: SecureStore tokens, school-locked sessions, refresh flow, push permissions, offline/deep links all present — only EAS device-build validation remains (not achievable here)
