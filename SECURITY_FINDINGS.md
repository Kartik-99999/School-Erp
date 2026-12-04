# SECURITY_FINDINGS.md — Mission 2 sanitized findings ledger

One row per confirmed finding. Severities: Critical / High / Medium / Low.
No live-exploitable detail, credentials, or real data ever appear here.

| ID | Component | Severity | Confidence | Status | Notes |
|----|-----------|----------|------------|--------|-------|
| M2-S01-RLS-F1 | worker DB role | High | High | FIXED | Worker used owner URI (RLS bypassed); now `app_database_uri` + `create_worker_engine`; tests in `test_mission2_s01.py` |
| M2-S01-RLS-F6a | enable_rls.py | Low | High | FIXED | Password printed to stdout; now masked via `_next_steps_message` + test |
| M2-S01-AUTH-F1 | MFA setup/verify | High | High | FIXED | Setup ticket replayable at /verify; split `mfa`/`mfa_setup` purposes; unit + endpoint tests, negative-controlled |
| M2-S01-AUTH-F2 | Session invalidation | High | High | FIXED | Role change absorbed by refresh; deactivation resurrectable. DB trigger 0005 (tv bump + refresh revoke on is_active/role_id/school_id change); 2 endpoint tests, negative-controlled |
| M2-S01-H1 | Homework storage key | High | High | FIXED | Key discarded, hint persisted. Migration 0006 adds `storage_key`; submit persists key (hint dropped); new signed download endpoint with ownership checks + tests |
| M2-S01-H2 | Silent audit loss | High | High | FIXED | `record_audit` swallowed all errors via print. Now error-logged + `audit_write_failed` metric (fail-visible; business op still never breaks) + test |
| M2-S01-H3 | Unbounded uploads | High | High | FIXED | 20MB Content-Length middleware (413) + `read_bounded_upload` at all 12 read sites (5 doc/image + 7 CSV, new 5MB CSV cap); unit + middleware + endpoint tests |
| M2-S01-PAY-F1 | Receipt backstop | Medium | High | FIXED | Claimed unique receipt index didn't exist. Migration 0007 adds it (partial, NULL-safe) with brownfield guards; dead except-branch is now live; DB rejection test |
| M2-S01-PAY-F9 | Ad-hoc double-bill | Medium | High | FIXED | Check-then-insert raced. Partial unique index (0007) + savepoint-scoped reselect in `create_adhoc_due`; concurrent test, negative-controlled |
| M2-S01-PAY-F6 | Verify ownership | Medium | High | FIXED | Any student/parent could verify anyone's order. Verify now checks order-notes student against payable set (403); own/other tests |
| M2-S01-PAY-F7 | Webhook order binding | Medium | High | FIXED | Crossed order/payment pairs settled silently. `get_captured_paise` requires `payment.order_id == order_id` (400); mocks updated for API fidelity; mismatch test |
| M2-S01-AUTH-F3 | Sibling reset links | Medium | High | FIXED | Older outstanding reset links survived a completed reset. Confirm now burns all sibling links; episode test |
| M2-S01-RLS-F2 | Verifier semantics | Medium | High | FIXED | Startup gate checked names only. Now verifies predicate contents, special-table sets, audit ACL, exact function specs; 9 committed drift tests + 8 disposable-DB scenarios |
| M2-S01-PAY-F4 | Refund double-reversal | Medium | High | FIXED | Concurrent refunds raced on unlocked receipt row. Row lock added; direct-call race test (HTTP pairs observed to serialize) fails pre-fix, passes post-fix |
| M2-S01-M8 | Request-ID spoofing | Medium | High | FIXED | Client X-Request-ID honored verbatim into audit rows. Sanitized to safe charset (mint on empty); middleware test |
| M2-S01-M7 | SVG logo XSS | Low | Medium | FIXED (hardening) | SVG excluded from logo formats. Direct-open execution only — web/mobile render in passive image elements (verified), so downgraded from Medium |
| M2-S01-M1 | Duplicate kid | Medium | High | FIXED | Reused kid across current/previous silently dropped a generation. `_keyring` now raises; test |
| M2-S01-L2 | $-plaintext misclassify | Low | High | FIXED | Dev no-key reads of `$` values raised; now pass through in dev plaintext mode (prod unchanged — keys always required); test |
| M2-S01-M11 | Audit summary injection | Low | High | FIXED | Control chars stripped + 2k cap centrally in `record_audit`; test |
| M2-S01-L4 | Weak magic checks | Low | High | FIXED | Full RIFF/WEBP header, ftyp-at-any-size, HTML-opener rejection for txt/csv; tests |
| M2-S01-FP3 | Recovery rate limit | — | High | FALSE POSITIVE | Agent claimed none; `/verify` carries 10/min limiter (two_factor.py:261), recovery flows through it |
| M2-S01-FP4 | MFA token TTL | — | High | FALSE POSITIVE | Agent claimed 10 min; `MFA_TOKEN_EXPIRE_MINUTES = 5` (jwt.py:11) |
| M2-S01-FP5 | preauth search_path | — | High | FALSE POSITIVE | All 6 functions pin `SET search_path = public, pg_temp`; now continuously enforced by the hardened verifier |
| M2-S01-M5 | External URL phishing | Medium | High | FIXED | `clean_external_url` generalized + enforced on students/resources/homework link fields; unit + endpoint tests |
| M2-S01-M2 | Partial reencrypt | Medium | High | FIXED | `--apply` committed per-table before failing. Now classify-all-then-apply (all-or-nothing) + abort-with-zero-writes; unit + integration tests |
| M2-S01-L3 | Unverified current kid | Low | High | FIXED | Current-kid rows trusted by prefix. Trial-decrypt in `classify_value`; corrupt rows reported, never counted current; tests |
| M2-SCAN-01 | push.py urlopen | — | High | FALSE POSITIVE | Bandit B310 on fixed https Expo constant; suppression corrected to `# nosec` |
| M2-SCAN-02 | PROJECT_STATE.md | — | High | FALSE POSITIVE | Gitleaks `generic-api-key` on prose "HS256-forged" in old commit; allowlist at S14 |
| M2-S01-M6 | Audit hash forgeable | Medium | High | FIXED | Plain sha256 anyone could recompute. Now `h1$<kid>$` HMAC-SHA256 over all 10 content columns keyed by PII keyring + `verify_content_hash` (True/False/None-legacy); 0008 widens column to varchar(128); legacy rows preserved; old-signature unit tests migrated; verifier tests |
| M2-S01-M10 | Bank details plaintext | Medium | High | FIXED | School bank account/IFSC/holder/UPI stored plaintext. Now `EncryptedString` (0009 widens to text) + reencrypt TARGETS extended; at-rest ciphertext test + API round-trip |
| M2-S01-AUTH-F6 | Endless refresh slide | Medium | High | FIXED | Every rotation minted a fresh 8-day token with no lineage. New `family_expires_at` (0010, backfilled created_at+30d, NOT NULL): set at login, inherited across rotations, refresh 401s past cap; set/inherit/expiry tests; raw RLS-test INSERT updated |
| M2-S01-PAY-F10 | Currency-blind settle | Medium | High | FIXED | `get_captured_paise` never checked currency — a non-INR capture would book as INR paise. Explicit non-INR → 400 (permanent), missing → 502; all payment mocks gained currency fidelity; unit matrix + webhook tests |
| M2-S01-PAY-F3 | Silent surplus | Low | High | FIXED | Captured > allocated vanished from the books. Receipt audit summary now carries a SURPLUS flag with both paise figures; webhook test |
| M2-S01-PAY-F5 | Silent double-charge | Medium | High | FIXED | Reconcile settled the first of N captured payments and ignored the rest (money collected, unbooked). Now audit-flags `fee.reconcile.multiple_captured` with payment ids; reconcile test |
| M2-S01-PAY-H1t | Vacuous phantom test | — | High | FIXED (test) | `test_reconcile_failure_leaves_no_phantom_receipt` mock lacked order_id, so it failed at the F7 binding check and never exercised the dues-changed savepoint path. Mock fixed to full fidelity + error-detail assertion locks the mechanism |
| M2-S01-M9 | Upload malware scanning | Medium | High | FIXED (S09) | Feasible-controls edition: Pillow full-parse gate (truncation/polyglot rejection), SVG entity-bomb rejection, pre-storage EXIF strip, plus a quarantine workflow (`moderation_verdict` + `require_moderation_clear` on all 3 private downloads) that activates with the CLOUDINARY_MODERATION add-on. Engine verdicts still need the subscription |
| M2-S01-L1 | Ciphertext transplant | Low | High | FIXED (S08) | `BoundEncryptedString(table.column)` authenticates the column inside the Fernet payload; cross-column reads raise context-mismatch. Pre-binding rows read during transition; reencrypt upgrades them and never auto-rebounds transplants (failed → human review). Rotation drill green |
| M2-S06-V1 | Concurrent double-vote 500 | Low | High | FIXED | `vote_poll` check-then-insert raced: the loser hit the unique backstop as an unhandled IntegrityError (500). Now rolls back and returns the same 400 already-voted; sequential + concurrent tests |
| M2-S07-T1 | TOTP replay in window | Medium | High | FIXED | A code verified repeatedly inside the ±30s window. New `last_used_step` (0011) enforces strictly-increasing counters (seeded at enable, locked row); replay returns the generic invalid-code 400; unit + endpoint tests |
| M2-S07-R1 | Recovery-code race | Medium | High | FIXED | Concurrent /verify with one recovery code both passed the unused check. Row locks serialize consumption (secret + code rows); concurrent test pins [200, 400] + single burn |
| M2-S07-A1 | No controlled recovery | High | High | FIXED | Lost authenticator + codes meant permanent lockout (or silent global flag flip). New Super/Admin-hierarchy `POST /auth/2fa/admin-reset` with requester re-auth, session kill, and dual-identity audit; hierarchy + flow tests |
| M2-S07-E1 | Admin MFA unenforced | High | High | FIXED | `REQUIRE_ADMIN_MFA` defaulted False everywhere. Now tri-state: explicit override wins, else required in production; transition + lockout runbook in docs/MFA_ENROLLMENT.md; default-matrix tests |
| M2-S07-P1 | Reset without re-auth | Medium | High | FIXED | Admin password reset (account-takeover primitive) needed only a session. Now requires the requester's own password; both FE reset modals updated with confirm field; wrong-password test |
| M2-S08-E1 | Export omitted parent IDs | Low | High | FIXED | Tenant export docstring promised decrypted PII but dropped parent Aadhaar fields (students included). Aligned code to contract; export test extended |
| M2-S09-D1 | Staff docs unremovable | Medium | High | FIXED | No DELETE for staff documents (retention/deletion-request gap). New admin-only endpoint mirrors student-doc delete (asset destroy + row delete); 403/404/200 tests |
| M2-S09-X1 | EXIF in stored images | Medium | High | FIXED | Originals served byte-identical, leaking EXIF GPS/XMP to link holders. `validate_upload` now re-encodes raster images EXIF-free (GIF excepted: no EXIF, frames preserved); logo upload test proves stripped bytes reach storage |
| M2-S09-S1 | SVG entity attacks | Low | High | FIXED | SVG was extension-only (entity-expansion bombs, XXE-shaped exfil). Now requires well-formed `<svg>` root with no `<!ENTITY`; tests |
| M2-S09-L1 | Replaced logos orphaned | Low | High | FIXED | Logo replace left the old public asset live forever. `destroy_public_asset` parses the public id from the delivery URL and removes it best-effort; covered in the logo test |
| M2-S10-M1 | Silent sub-paise rounding | High | High | FIXED | Allocation "10.001" was accepted and stored as 10.00 (Postgres NUMERIC rounding); NaN would 500. New `Money` schema type on every client-supplied amount (allocations, initiate, dues, concessions, structures, plans, salaries): finite, ≤2dp, float-dust tolerant; exhaustive hostile-amount sweep pins 400/422 + zero movement |
| M2-S10-M2 | Float payroll math | Medium | High | FIXED | `payslip_numbers` summed floats (0.1+0.2 dust on payslips); salary schemas took raw floats. Schemas now `Money`/`MoneyFloat` (JSON-safe validated); math is exact Decimal via str(); exactness unit tests |
| M2-S11-T1 | Cross-subdomain serving | Medium | High | FIXED | Shared session cookie + role-only middleware: a school-A session rendered school-B's pages (backend RLS still scoped data). Middleware now binds token subdomain to request host (`tenantMismatch` redirect); 10-case unit matrix |
| M2-S11-H1 | No security headers | Medium | High | FIXED | Zero hardening headers. Now: CSP (Razorpay/Cloudinary allowlists, no eval/wildcards), DENY framing, nosniff, referrer, permissions-policy, prod HSTS, no X-Powered-By. Config regression tests + live production-build curl proof |
| M2-S13-W1 | Web token persistence | Low | High | FIXED | Session tokens persisted in localStorage on web (XSS-readable forever). Now sessionStorage (tab lifetime); round-trip test pins never-localStorage |
| M2-S13-N1 | Release allowed http API | Medium | High | FIXED | Release config check blocked only localhost; any http:// LAN URL passed (token interception). Now requires https:// in release; tests |
| M2-S13-D1 | Missing expo-font peer | Medium | High | FIXED | expo-doctor: missing peer crashes production builds outside Expo Go. Installed SDK-pinned expo-font; doctor 19/22 → 21/22 |
| M2-S12-F1 | Fanout double-send on retry | High | High | FIXED | Crash mid-broadcast re-sent to everyone (no progress tracking). Progress persisted every 25 sends + skip-on-retry; payload validated (channel allowlist, 2k cap, in-tenant log) with log-resolving terminal failures; crash-resume test |
| M2-S12-Q1 | Unbounded queue inputs | Medium | High | FIXED | enqueue accepted any kind/attempts/payload size (queue-as-filestore, retry storms). Now: kind allowlist-shape, 1..20 attempts, 64KB payload cap (2MB for csv_import), 1..128 idempotency keys; guard tests |
| M2-S12-R1 | Retention never ran | Low | High | FIXED | purge_old existed but was never invoked (terminal jobs accumulate forever). Worker `--purge N` CLI for cron + test |
| M2-S12-P1 | Payslip period injection | Low | High | FIXED | month/year prompt strings flowed unvalidated into filenames + PDF text. Shared _clean_month_year (1-12/full names, 4-digit years) at endpoint + handler; tests |
| M2-S14-A1 | Unpinned actions (13) | High | High | FIXED | All third-party actions floated on tags. Pinned to SHAs with version comments; zizmor 25 → 0 unreviewed |
| M2-S14-A2 | Excessive workflow perms | Medium | High | FIXED | Default-permissive tokens on all jobs. Top-level deny + minimal per-job grants; Dependabot reachability analyzed (no prod secrets in CI) |
| M2-S14-A3 | Missing CI sec gates | Medium | High | FIXED | New security job (gitleaks + bandit + semgrep + zizmor gate), trivy image gates, SPDX SBOM artifact |
| M2-S14-A4 | Deploy template expansion | Low | High | FIXED | SHA/flag expanded inside the SSH script (charset-safe but scanner-flagged). Restructured to validated env-passing; closed-alphabet pre-check |
| M2-S15-C1 | Fixable image CVEs | High | High | FIXED | Backend 7 + frontend 26 fixable HIGH/CRITICAL in shipped images (apt/apk upgrades, setuptools, npm strip). Trivy --ignore-unfixed gate now green on real builds; .trivyignore documents the 1 scanner artifact |
| M2-S15-C2 | Mutable image tags | Medium | High | FIXED | `:latest` deploys. SHA-pinned image tags (DEPLOY_SHA with local fallback) |
| M2-S15-C3 | No container limits | Low | High | FIXED | No memory/CPU bounds anywhere. Per-service mem_limit/cpus; compose validated |
| M2-S15-C4 | Redis unauthenticated | Medium | High | FIXED | requirepass + URL-embedded auth + fail-fast .env template entry |
| M2-S16-B1 | Backups never verified | High | High | FIXED | Encrypted dumps existed but no restore was ever proven. Full drill on disposable DBs (dump→encrypt→validate→restore→counts+alembic+app-gate all match); decrypt-validate step added to pg_backup.sh |

Status values: OPEN / FIXED (with regression test) / BLOCKED (with reason) /
FALSE POSITIVE (with evidence) / ACCEPTED RISK (owner approval required).
