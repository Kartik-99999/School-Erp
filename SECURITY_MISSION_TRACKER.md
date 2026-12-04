# SECURITY_MISSION_TRACKER.md — Mission 2: Security Assurance & Production Readiness

Master spec: `ERPCore_SECURITY_MISSION_2.md` (repo root). Branch:
`mission/security-assurance-v2` (from `main @ 0ca4663`). One consolidated PR
to `main` at the end — no stacked PRs.

## S00 baseline (2026-12-04, main @ 0ca4663)

- Backend: **254/254** green (JUnit-verified, local PG at Alembic head 0004).
- Frontend: **17/17 vitest**, `tsc` clean.
- Mobile: **17/17 vitest**, `tsc` clean.
- Backend deps: `pip-audit` clean. Frontend: **1 critical / 4 high /
  1 moderate** (eslint→glob→minimatch chain, next→postcss GHSA-r28c —
  all in dev/build toolchain; reachability TBD in S02). Mobile: **4 high /
  5 moderate** (IDs TBD in S02).
- Main CI green (push `47279441931` success); Deploy workflow skipped (no
  prod access — expected).
- Open PRs: Dependabot #12–#24 (13 PRs, see S03 section when started).
- Local security tools installed: NONE yet (gitleaks/trivy/semgrep/bandit/
  osv-scanner all absent — acquisition required per spec §6).

## Findings ledger

Kept in `SECURITY_FINDINGS.md` (sanitized: no live-exploitable detail).

## Goal status

- S00 baseline: DONE (this entry).
- S01 differential audit: DONE (batches 1–10; 299/299 green).
- S02 dependency advisories: DONE (backend clean; FE 6→0; mobile 9→3+exception; CI gate live).
- S03 Dependabot: DONE (10 applied+verified, 3 rejected with ignores, 0 open).
- S04 password hashing: DONE (Argon2id + transparent upgrade; 310/310 green).
- S05+S06 isolation+authz: DONE (registry gate + 6-role matrix; 328/328 green).
- S07 privileged MFA: DONE (replay guard + admin recovery + prod gate; 336/336 green).
- S08+S09 crypto+docs: DONE (L1/M9 closed; 352/352 green).
- S10 financial invariants: DONE (Money type + hypothesis + sweeps; 363/363 green).
- S11+S13 clients: DONE (headers+binding+SDK align; FE 30/30, mobile 19/19).
- S12 background jobs: DONE (hardened queue + 4 handlers; 376/376 green).
- S14+S15+S16 workflows+containers+backup: DONE (gates green, drill green).
- S17 verification: DONE (386/386 + FE 31/31 + mobile 19/19 + e2e 7/7 +
  prod build/smoke; hero reconciler fix; CSP dev-only eval).
- S18 adversarial review: DONE (e2e CI gate added, 2 mutations killed,
  scanners/exceptions re-verified; Ledger M2-S18-*).
- S19 release readiness: DONE (13/13 evidenced, RELEASE_CHECKLIST.md,
  PR #25 open; MFA template default fixed M2-S19-E1).
- S20 docs/governance: DONE (this file; SECURITY/CHANGELOG/TESTING/PRIVACY;
  handoff + next-prompt rewritten; DPDP technical mapping).

## S01 differential audit — batch 1 (IN PROGRESS)

- 4 specialist review agents executed (auth/RLS/payments/crypto, read-only);
  reports independently triaged — agent claims verified against code, not trusted.
- Scans: bandit 9 low + 0 high (1 medium was FP, suppression fixed);
  semgrep p/python + p/typescript (backend/frontend/mobile): 0 findings;
  gitleaks: 1 FP (prose in old commit, allowlist deferred to S14).
- FIXED M2-S01-RLS-F1 (worker owner-DB-connection -> app-role engine +
  `create_worker_engine` + fail-fast tests).
- FIXED M2-S01-RLS-F6a (enable_rls password print masked + test).
- FIXED M2-S01-AUTH-F1 (MFA setup/challenge purpose split + unit/endpoint
  tests, negative-controlled; 1 existing test updated — it encoded the hole).
- Suite: 259/259 green.
- Queued for verification: auth F2-F13, payments F1-F10, crypto H1-H3/M1-M11,
  RLS F2-F5.

## S01 batch 2
- FIXED M2-S01-AUTH-F2 (role change absorbed by refresh; deactivation
  resurrectable) via Alembic 0005 trigger (tv bump + refresh revoke);
  verified up/down on disposable DB + behavior test; local DB at head 0005.
- Suite: 261/261 green.

## S01 batch 3
- FIXED M2-S01-H1 (homework key loss) via migration 0006 + submit fix +
  signed download endpoint with student-ownership checks; existing
  homework test updated to the new contract.
- FIXED M2-S01-H2 (silent audit loss): error log + `audit_write_failed`
  metric; stays non-breaking by design (documented trade-off).
- FIXED M2-S01-H3 (unbounded uploads): 20MB middleware 413 + bounded
  reads at all 12 sites incl. previously uncapped CSV imports.
- Suite: 265/265 green.

## S01 batch 4
- FIXED M2-S01-PAY-F1 (missing receipt backstop) + M2-S01-PAY-F9
  (ad-hoc double-bill race) via migration 0007 (2 partial unique
  indexes, brownfield guards, verified up/down on disposable DB) +
  savepoint-scoped reselect; DB + concurrency tests, negative-controlled.

## S01 batch 5
- FIXED M2-S01-PAY-F6 (verify ownership) + M2-S01-PAY-F7 (order binding,
  mocks updated); FIXED M2-S01-AUTH-F3 (sibling reset burn).
- FIXED M2-S01-RLS-F2: startup verifier rewritten to check predicate
  semantics, special-table policy sets, audit ACL, exact function specs;
  9 committed drift regression tests + 8 disposable-DB scenarios, all fail
  loudly on induced drift and pass clean.
- Suite: 279/279 green.

## S01 batch 6
- FIXED M2-S01-PAY-F4 (concurrent refund double-reversal) via receipt row
  lock; race test drives record_refund directly (same-process HTTP pairs
  empirically serialize — documented in test), negative-controlled.
- FIXED M2-S01-M8 (request-ID spoofing): charset sanitization + tests.
- FIXED M2-S01-M7 (SVG logos): raster-only; downgraded to Low after
  verifying passive <img>/Image rendering on both clients.
- Suite: 282/282 green.

## S01 batch 7
- FIXED M2-S01-M1 (dup kid fail-fast), M2-S01-L2 (dev $ passthrough),
  M2-S01-M11 (audit summary sanitization), M2-S01-L4 (magic checks).
- FALSE POSITIVES with evidence: recovery rate limit (limiter exists),
  MFA TTL (already 5 min), preauth search_path (pinned 6/6 + verified).
- Suite: 286/286 green.

## S01 batch 8
- FIXED M2-S01-M5 (external URL validation on 3 link fields), M2-S01-M2
  (all-or-nothing reencrypt), M2-S01-L3 (verified-current classification).
- Suite: 291/291 green.

## S01 batch 9
- FIXED M2-S01-M6 (keyed audit HMAC `h1$<kid>$` over all content columns +
  verify API; 0008 widens content_hash to varchar(128); legacy unit tests
  migrated to the new signature, properties preserved + extended).
- FIXED M2-S01-M10 (school bank fields now EncryptedString; 0009 widens to
  text; reencrypt TARGETS extended; at-rest ciphertext + round-trip test).
- FIXED M2-S01-AUTH-F6 (refresh family cap: 0010 adds NOT NULL
  family_expires_at, backfilled, inherited across rotations, 401 past cap).
- Migrations verified on disposable DB (up to head, down to 0007, legacy
  data preserved) and applied locally (43/43 refresh rows backfilled).
- Suite: 295/295 green.

## S01 batch 10 (S01 COMPLETE)
- FIXED M2-S01-PAY-F10 (currency-blind settle: non-INR 400, missing 502;
  all payment mocks gained currency fidelity), M2-S01-PAY-F3 (surplus
  audit flag), M2-S01-PAY-F5 (reconcile multiple-captured audit flag).
- FIXED M2-S01-PAY-H1t (vacuous phantom test: mock lacked order_id so it
  passed via the F7 binding 400; fixed to full fidelity + mechanism lock).
- Triage close-out: every S01 spec bullet validated (RLS fail-closed on
  all tables, preauth pinned, JWT purpose/iss/aud, tv + rotation + reuse
  + family cap, versioned encryption, private delivery, append-only audit,
  intent state machine + locks, migrations, workers, exports).
- Mapped OPEN: M2-S01-M9 malware scanning -> S09, M2-S01-L1 ciphertext
  transplant -> S08.
- Ledger total: 29 FIXED (+1 test-only) + 5 FALSE POSITIVES + 2 OPEN.
- Suite: 299/299 green. Goal status: S01 DONE.

## S02 dependency advisories (DONE)
- Backend: pip-audit clean (no findings); CI already gates strictly.
- Frontend: refreshed to 26 advisories on next@14.2.35 (3 critical RCEs;
  no 14.x backport exists). Upgraded to next@15.5.29 (minimal major clearing
  all ranges; React 18 + next-auth v4 kept) + postcss ^8.5.34 override.
  Audit 6→0. Compat: awaited async headers() in / and /login, middleware
  import off next/dist internal; verified via production build, vitest
  17/17, and runtime smoke (/, /login, /terms 200; /admin, /teacher 307
  to signin through withAuth).
- Mobile: overrides clear 6/9 (image-size→2.3.0 with metro-interop proof,
  glob→14.0.6, minimatch→11.0.10, uuid→11.x); verified via vitest 17/17,
  ngrok load, expo export. zod GHSA-mrhx (dev-only via @expo/cli, no
  in-SDK fix) → explicit expiring exception (2027-06-04).
- Replaced `npm audit --audit-level=high || true` with
  scripts/audit-gate.py in CI (fails on unapproved high/critical, expired
  or out-of-scope exceptions; all three modes negative-tested).

## S03 Dependabot remediation (DONE)
- Applied + verified on the mission branch: #12 ssh-action 1.2.5, #14
  buildx v4, #22 bcrypt 5.1.0 (newer than the PR; legacy-hash compat
  proven), FE #17/#20/#23 + #15 vitest 5.1.2 (with required @types/node
  ^24), mobile #16/#18 + #19 react-dom 19.3.1 with paired react 19.3.1
  (the solo PR fails Mobile CI on ERESOLVE).
- Rejected with documented rationale + dependabot.yml semver-major
  ignores: #13/#21 solo Expo SDK 56→58 jumps (matrix rule), #24
  postprocessing 3.x (needs React 19 + fiber 9).
- All 13 PRs commented and closed; open-PR count is 0.

## S04 password hashing (DONE)
- passlib (unmaintained) removed; new passwords use Argon2id
  (argon2-cffi 25.1.0, RFC 9106 t=3/m=64MiB/p=4) with an 8-slot hashing
  limiter (512MB worst case) + thread offload; bcrypt stays for legacy
  verify only. Locks updated surgically (.in + both frozen files);
  pip-audit clean.
- Legacy semantics preserved bit-for-bit: old stack truncated to 72
  bytes (proven empirically against bcrypt 3.2.2 + passlib), so legacy
  verify pre-truncates; creation cap lifted 72 to 128 chars (rejection,
  never truncation; clients set no maxLength).
- Login transparently upgrades verified bcrypt hashes to Argon2id ahead
  of the MFA gates (TOTP/setup-ticket accounts migrate too); races are
  last-write-wins over valid hashes.
- Tests: 11 new (format/params, legacy verify + truncation compat,
  fail-closed unknowns, policy bounds, login upgrade, no-upgrade on
  failure, 100-byte migration incl. post-upgrade tail sensitivity,
  5-way concurrent logins, change writes argon2, MFA-gated upgrade) +
  reset-confirm argon2 assertion; suite 310/310.

## S05+S06 tenant isolation + authorization (DONE)
- Enumerated all 241 API operations at runtime: 229 carry JWT deps,
  12 reviewed no-JWT (7 public-by-design, logout token-credential,
  webhook HMAC, 3 MFA-token) — each manually verified in code.
- Registry gate (tests/test_route_registry.py): fails on any operation
  without auth/tenant deps outside the reviewed PUBLIC/NO_TENANT_SCOPE
  sets; stale-entry + walker-sanity guards included.
- Matrix (tests/test_s06_matrix.py, 2 schools × 6 roles + ghost):
  role gates (houses/students-create/bulk/payroll/jobs/audit/fees/
  messaging), cross-tenant 404s (mutation/detail/download), ownership
  (documents/report-cards/leaves-shape/notifications/votes), Super Admin
  bypass shape, missing/invalid tenant (403 ghost, 401 forged, 400
  primitive), pooled-connection GUC reset.
- FIXED M2-S06-V1 (vote race 500 → 400 + rollback).
- Overbroad-response review: Aadhaar masked last-4 for all roles;
  medical fully visible to intra-tenant staff (accepted school-safety
  practice, not trimmed); staff bank/PII trimming already enforced.
- Suite: 328/328 green.

## S07 privileged MFA (DONE)
- FIXED M2-S07-T1 (TOTP replay): 0011 adds last_used_step; verify
  enforces strictly-increasing counters under a row lock (seeded at
  enable); replay gets the generic invalid-code 400.
- FIXED M2-S07-R1 (recovery race): locked selects serialize burns.
- FIXED M2-S07-A1 (no recovery path): new admin-reset endpoint with
  admin-hierarchy rules, requester re-auth, session kill, audit.
- FIXED M2-S07-E1 (unenforced in prod): tri-state flag, production
  default required; docs/MFA_ENROLLMENT.md transition + lockout runbook.
- FIXED M2-S07-P1 (reset w/o re-auth): requester password now required;
  both FE reset modals updated (tsc + 17/17 green).
- Evaluated and deferred with rationale: MFA-challenge single-use (each
  exchange now needs a fresh single-use code, so challenge replay gains
  nothing; server-side jti tracking deferred as disproportionate).
- Tests: 7 new S07 + prod-gate matrix; existing enable→verify sequences
  moved to step-explicit codes. Suite: 336/336 green.

## S08+S09 crypto + documents (DONE)
- FIXED M2-S01-L1 (transplant): BoundEncryptedString on all 11 columns;
  reencrypt upgrades bindings, never auto-rebounds (transplant => failed).
- Rotation drill: committed v1->v2 test + real-CLI disposable-DB drill
  (dry-run/apply/read-after-drop all green, recorded above).
- S08 reviews (clean, evidence in run log): lifespan fail-fast wired,
  no secrets in logs/errors (debug off), secret generation via
  secrets/pyotp/RSA-2048. Export aligned (parent Aadhaar in, M2-S08-E1).
  Backup encryption handed to S16 (backup drill owns it).
- FIXED M2-S01-M9 (feasible edition): Pillow parse gate, SVG entity
  rejection, EXIF strip at validate, quarantine gate on 3 private
  downloads (inert without the add-on; engine needs the subscription).
- FIXED M2-S09-D1 (staff doc delete), M2-S09-X1 (EXIF), M2-S09-S1 (SVG),
  M2-S09-L1 (logo orphans).
- Tests: 5 S08 + 11 S09 new; L4 + cloudinary suites updated to the new
  contracts. Suite: 352/352 green.

## S10 financial invariants (DONE)
- FIXED M2-S10-M1 (silent sub-paise rounding + NaN 500): shared Money
  schema type (finite, <=2dp, float-dust tolerant within 1e-9 so the
  clients' JSON-number sums keep working) on all 11 client-supplied
  money fields; caught by the new hostile-amount sweep, proven fixed.
- FIXED M2-S10-M2 (float payroll): salary schemas to Money/MoneyFloat,
  payslip_numbers to exact Decimal math; 0.1-style exactness tests.
- Property tests (hypothesis 6.170.28, pinned + audited): paise/Decimal
  round-trips (100 examples each, stats-verified), float/sub-paise
  rejection. DB invariants as seeded-random sweeps — hypothesis @given
  cannot drive async examples (nested-loop failure, proven empirically):
  allocation conservation (25 trials), refund conservation (15),
  hostile-amount zero-movement (17 exhaustive), cross-student rejection.
- All 9 spec invariants evidenced (exactness, no-negatives, no-dupes,
  captured-only, refund bounds, no cross-student/tenant, reconcile
  consistency, concurrency). Partial refunds: durable manual-review
  handling confirmed tested; no workflow requires auto-partial.
- Suite: 363/363 green (11 new S10).

## S11+S13 frontend + mobile (DONE)
- FIXED M2-S11-T1 (cross-subdomain serving): host↔token binding.
- FIXED M2-S11-H1 (headers): full baseline + live curl proof + tests.
  FE 30/30 green. Cookie review: httpOnly/lax/secure/__Secure all
  correct; single shared session + per-request binding is the documented
  boundary (backend RLS final). CSRF N/A (Bearer API, no server actions;
  next-auth built-in only). Links: rel attrs + server URL validation;
  notices attachments[] is dead (backend sends none) — left, harmless.
- FIXED M2-S13-W1 (sessionStorage), M2-S13-N1 (release https),
  M2-S13-D1 (expo-font peer). Doctor 19/22 -> 21/22; audit still 3
  (zod exception holds); mobile 19/19, tsc clean, export green.
- SDK alignment: reverted react 19.3.1 -> 19.2.3 (PR #19 corrected:
  off-matrix); screens/notifications aligned within SDK 56.
- Prebuild validated both platforms (scheme/bundle consistent,
  permissions appropriate); native compilation BLOCKED (no Xcode.app /
  Android SDK on this machine — documented, incl. release-manifest
  permission-strip check for the pipeline); Hermes V1 fix needs SDK 57
  (standalone migration project, deferred with rationale).
- Push content reviewed (notice title+snippet only, no secrets).

## S12 background jobs (DONE)
- FIXED M2-S12-F1 (fanout double-send): progress tracking + validation.
- FIXED M2-S12-Q1 (queue bounds), M2-S12-R1 (retention CLI), M2-S12-P1
  (payslip period validation). TerminalJobError skips pointless retries.
- New handlers: csv_import (crash-safe progress, shared sync/async row
  fns), payslip_batch (artifact + orphan cleanup), tenant_export (inline
  or artifact), reconcile_sweep (hourly cron). ?background=1 on both CSV
  endpoints, export, payslip batch (sync defaults unchanged); artifact
  download endpoint (tenant-checked, moderation-gated).
- Ops: `worker --reconcile` (hourly) + `worker --purge 30` (daily) cron
  lines for the deploy runbook (S15/S20); CLI smoke-tested.
- No exactly-once claims: at-least-once + idempotent effects everywhere.
- Suite: 376/376 green (13 new S12).

## S14+S15+S16 workflows + containers + backup (DONE)
- S14: 13 actions SHA-pinned; default-deny permissions; persist-creds
  off; security job (gitleaks+bandit+semgrep+zizmor); trivy gates +
  SBOM; deploy input validation + env-passing; zizmor 25 -> 0
  unreviewed (3 residuals documented in-file). Bandit 0 med+ (2 nosec
  fixed/justified), semgrep 0, gitleaks 0 (1 FP allowlisted).
- S15: image CVEs fixed (backend 7, frontend 26 -> 0 fixable, gates
  green on real local builds); SHA image tags; resource limits; redis
  auth; Caddy/pgbouncer reviewed solid.
- S16: full backup drill green (counts/alembic/app-gate match);
  decrypt-validate step added to pg_backup.sh.

## S17 verification (DONE)
- Backend 386/386 (junit, 0 skipped): +5 payment-correctness (incl.
  settled-intent idempotency), +3 payroll, +1 logout; offline
  duplicate-reference race returns the winner (200) instead of 400.
- Queue test hardened for the global queue (per-test assertions, no
  global-drain assumption); ruff/black/isort clean.
- FE 31/31 vitest, tsc clean, `next build` clean; mobile 19/19.
- E2E 7/7 on Next 15.5.29 (landing 3, onboarding 1, security 3).
- Landing blank page root-caused: Next 15's browser layer aliases
  `react` to its vendored React 19 (SECRET_INTERNALS stripped),
  crashing fiber v8's reconciler at module eval (proven via bundle
  forensics + bisection). Fixed with a vanilla-three hero rewrite
  (same scene math + bloom); @react-three/fiber + postprocessing
  uninstalled; prod bundle verified reconciler-free + browser-smoked.
- CSP: `unsafe-eval` dev-only (Next dev sourcemaps), prod asserts
  forbid it + require HSTS; securityHeaders tests tsc-clean.
- Onboarding `?error=Configuration` was a harness artifact (hand-run
  dev server without NEXTAUTH_SECRET, reused by Playwright); real
  e2e path green. Documented in TESTING.md.

## S18 adversarial review (DONE)
- Method: fresh-evidence pass over the final tree (this session has no
  subagent runtime, so independence is by re-verification discipline
  per spec §4-Agent-L's proviso — every claim below was re-proven,
  none trusted from prior prose).
- M2-S18-E1 FIXED: e2e ran locally only — new CI `e2e` job (PG +
  migrated API + chromium + traces), YAML validated, SHAs pinned.
- M2-S18-FP1: trivy backend/.env key is untracked dev material (no
  committed PEM blocks; scanners consistent within scope).
- M2-S18-R1 ACCEPTED (holds): zod exception re-verified (exact pins,
  zero app imports, dev-only input, 2027-06-04 expiry).
- M2-S18-C1: CSP nonce follow-up moved from code comment to governed
  tracking (SECURITY.md limitations + S20).
- Confirmations (re-proven): S04 verify-gates-upgrade + dummy hash +
  async-only; mfa/mfa_setup split wired end to end; 2 fresh mutations
  killed (TOTP replay, CSP prod); refunds row-locked + idempotent, no
  float remnants; single alembic head 0011; RLS green; deploy
  dormant-by-default; audit-gate/gitleaks/FE/pip clean.
- No unresolved critical/high. Refund/offline-retry variants searched;
  fail-visible in all paths.

## S19 release readiness (DONE)
- 13/13 items evidenced (clean venv install, fresh-chain migration on a
  disposable DB, key fail-fast, /health + /readyz live, worker --once
  exit 0 with a real sweep processed, MFA runbook, e2e onboarding,
  FE prod build, mobile release gate, rollback doc; live Razorpay
  test-mode + DNS/TLS + DEPLOY_ENABLED explicitly OWNER items).
- M2-S19-E1 FIXED: prod `.env` template shipped
  `REQUIRE_ADMIN_MFA=false` — now explicit `true` + comment +
  `test_deploy_template.py` pins the invariant.
- `docs/RELEASE_CHECKLIST.md`: pre-merge, bring-up, rollback, post-deploy.
- Consolidated PR #25 open (mission branch → main), single PR per spec.

## Mission 3 G01–G10 final hardening (DONE, on PR #25 — no new branch)

Independent audit (85/100) listed 10 goals; all resolved on
`mission/security-assurance-v2` (suites 487 + 35 + 19 + 8 = 549):

- G01: MFA tickets pin step-1 tv + role; step-2 rejects any drift
  (reset/change/role/tenant/deactivation/MFA all bump tv); pre-binding
  tickets fail closed. 11 lifecycle tests incl. deterministic concurrency.
- G02: mid-flow MFA disable/admin-reset now 401s instead of minting
  tokens with no code check. Mint audit: login/refresh/verify only,
  refresh uses live tv, reset mints nothing, no alternate paths.
- G03: exceptions need explicit non-weasel approval + exact package +
  lockfile version + valid expiry + strict schema; trivy sidecar +
  trivy-gate.py with identical governance + CI step. Gates now honestly
  FAIL on the 4 pending entries (owner-blocked, recorded, not bypassed).
- G04: dummy verify short-circuit removed; Argon2id policy-matched dummy
  (measured 26.3 vs 26.4ms, ratio 0.997); 7 tests incl. stash-control
  negative proof + enumeration uniformity review.
- G05: 13/13 columns verified bound-to-self + TARGETS pinned; prod
  rejects unbound ciphertext; --unbind rollback mode; disposable-DB
  migration e2e; AEAD/key-separation evaluated as justified residuals.
- G06: proxy-trust via gunicorn.conf.py (expose-only topology pinned);
  REDIS_URL required in prod; 9 misconfiguration-rejection tests; TLS/
  cookies/roles re-verified; gunicorn --check-config green.
- G07: NIST 800-63B screening (offline denylist + HIBP k-anonymity, 5-char
  prefix only, cached, outage-degrading); single choke point, all 4
  set-paths; 9 tests; lifetimes reviewed sound.
- G08: 251 routes inventoried; 6 DEFINER fns least-privilege; bypass
  boundaries verified; no role-reassignment endpoint; financial BOLA
  matrix (receipts/dues × 6 roles × 2 schools) added.
- G09: pagination/skip caps, ISBN 502 hardening, body-cap pin, mass
  assignment/SQLi/XSS/uploads/CSRF verified clean; 7 adversarial tests.
- G10: 10/10 actions SHA-pinned, 5 engines pinned, both images 0
  HIGH/CRITICAL, deploy = exact-SHA on-host + CI SBOM. Unfixed, reported
  separately: zod HIGH + phantom MED/LOW trio (all governed-pending).
- Pre-existing s12 async suite flake observed twice (order-dependent,
  unrelated paths, green on rerun) — noted, not masked, left for owner.

## Final corrections F1–F10 (DONE, on PR #25 — no new branch per instructions)

Independent audit confirmed 443 tests and substantial improvements, then
listed 10 assurance defects. All resolved on `mission/security-assurance-v2`:

- F1: GHSA-9p44 (trivy-action script injection, our v0.33.1 in range) →
  upgraded to verified v0.36.0 (tag peeled, post-incident commit, inputs
  re-checked). GHSA-69fq: NO exposure (pin equals restored legit tag;
  engine outside compromised set). CI docker green on v0.36.0 (all six
  jobs × push+PR).
- F2: audit-gate failed open on empty output/errors/unknown shapes/
  unattributable advisories — rewrote fail-closed + 20 regression tests.
- F3: rls_verify trusted substrings (smuggled tautologies pass) — now
  exact canonical PG15 predicates + PG-major guard + live behavioral
  probe; 11 disposable-DB negative tests with old-check controls.
- F4: binding boundary pinned — column-level only (all 13 columns);
  row/tenant non-binding assessed NOT required (arbitrary-write attacker
  strictly dominates); rationale in crypto.py + test.
- F5: CSP nonces shipped — per-request UUID via middleware x-nonce
  (byte-equal in header and scripts, verified), script-src drops
  unsafe-inline, root layout force-dynamic; 8 unit + 2 e2e tests; prod
  bundle browser-validated (4 pages, 0 violations, signup+hero live).
- F6: exception approval claims corrected to PENDING owner sign-off
  (zod + trivy trio + F4 residual); evidence re-verified; review dates set.
- F7: all six CI jobs proven to enforce (observed failures + exit codes);
  required-set expansion requested (owner setting, PR comment).
- F8: ToB skills (149d7b2) applied — differential review, insecure-defaults
  sweep (9 public routes legit), variant hunts (clean), zizmor engine
  pinned v1.33.1 (was floating).
- F9: suites 418 + 35 + 19 + 8 = 480 green; scans clean; prod build +
  browser smoke green; everything pushed to PR #25.
- F10: this entry + ledger F1–F8 rows + handoff/next-prompt updates.

## S20 docs + governance (DONE)
- SECURITY.md: Argon2id, required admin MFA, headers, payments, queue,
  backup; new Operational limitations + Incident response sections.
- TESTING.md: true counts (386/31/19/7), .venv312 paths, gates, e2e notes.
- CHANGELOG.md: Mission 2 entry under [Unreleased] (PR #25).
- docs/PRIVACY.md: Argon2id row + §5 DPDP Act 2023 technical mapping
  (informational only, no compliance claims).
- dependabot.yml: retired the moot postprocessing major-ignore (S17).
- Ledger path drift fixed (backend/docs/MFA_ENROLLMENT.md).
- AGENT_HANDOFF.md + NEXT_AGENT_PROMPT.md rewritten for mission completion.
