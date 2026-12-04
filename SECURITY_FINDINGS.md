# SECURITY_FINDINGS.md — Mission 2 sanitized findings ledger

One row per confirmed finding. Severities: Critical / High / Medium / Low.
No live-exploitable detail, credentials, or real data ever appear here.

| ID | Component | Severity | Confidence | Status | Notes |
|----|-----------|----------|------------|--------|-------|
| M2-S01-RLS-F1 | worker DB role | High | High | FIXED | Worker used owner URI (RLS bypassed); now `app_database_uri` + `create_worker_engine`; tests in `test_mission2_s01.py` |
| M2-S01-RLS-F6a | enable_rls.py | Low | High | FIXED | Password printed to stdout; now masked via `_next_steps_message` + test |
| M2-S01-AUTH-F1 | MFA setup/verify | High | High | FIXED | Setup ticket replayable at /verify; split `mfa`/`mfa_setup` purposes; unit + endpoint tests, negative-controlled |
| M2-S01-AUTH-F2 | Session invalidation | High | High | FIXED | Role change absorbed by refresh; deactivation resurrectable. DB trigger 0005 (tv bump + refresh revoke on is_active/role_id/school_id change); 2 endpoint tests, negative-controlled |
| M2-SCAN-01 | push.py urlopen | — | High | FALSE POSITIVE | Bandit B310 on fixed https Expo constant; suppression corrected to `# nosec` |
| M2-SCAN-02 | PROJECT_STATE.md | — | High | FALSE POSITIVE | Gitleaks `generic-api-key` on prose "HS256-forged" in old commit; allowlist at S14 |

Status values: OPEN / FIXED (with regression test) / BLOCKED (with reason) /
FALSE POSITIVE (with evidence) / ACCEPTED RISK (owner approval required).
