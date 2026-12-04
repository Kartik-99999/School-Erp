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
| M2-SCAN-01 | push.py urlopen | — | High | FALSE POSITIVE | Bandit B310 on fixed https Expo constant; suppression corrected to `# nosec` |
| M2-SCAN-02 | PROJECT_STATE.md | — | High | FALSE POSITIVE | Gitleaks `generic-api-key` on prose "HS256-forged" in old commit; allowlist at S14 |

Status values: OPEN / FIXED (with regression test) / BLOCKED (with reason) /
FALSE POSITIVE (with evidence) / ACCEPTED RISK (owner approval required).
