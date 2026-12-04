# NEXT_AGENT_PROMPT.md — Mission 2 is COMPLETE; shepherd the landing

Mission 2 (S00–S20, `ERPCore_SECURITY_MISSION_2.md`) is fully implemented on
`mission/security-assurance-v2` with consolidated PR
[#25](https://github.com/Kartik-99999/School-Erp/pull/25) → `main` open.
Read `AGENT_HANDOFF.md` + `SECURITY_MISSION_TRACKER.md` first — do not redo
completed work or re-verify green gates without cause.

## State

Worktree `/Users/kartikbhardwaj/School-Erp-fix`, all pushed. Final evidence:
backend 487/487 (junit), gates clean, FE 35/35 + build, mobile 19/19,
e2e 8/8, RLS green, head 0011, no unresolved critical/high except 4
owner-blocked exception attestations (`SECURITY_FINDINGS.md`). Mission 3
G01–G10 done on the same branch; owner-action comments posted on PR #25.

## Your task (in order)

1. Confirm CI state on PR #25 (`gh pr checks 25`): EXPECTED is mobile +
   security jobs red (pending owner attestations — honest G03 enforcement)
   with backend/frontend/e2e/docker green. Fix only genuine regressions
   attributable to this branch — never weaken a gate or a test to get
   green, and never attest exceptions yourself.
2. Nudge the OWNER for review + merge (you cannot self-approve; never
   force-push). After merge, verify `main` CI once.
3. Shepherd staging via `docs/RELEASE_CHECKLIST.md` up to — but never past —
   the OWNER items (live Razorpay test-mode, DNS/TLS, `DEPLOY_ENABLED`).
   No production deploys, migrations, or infra changes without explicit
   owner authorization.
4. Optional follow-ups (do NOT start unasked): CSP nonce upgrade (M2-S18-C1),
   native mobile builds + Hermes (needs SDKs), consent/retention automation
   (PRIVACY.md §4).

## Standing rules

- Implementation over discussion; evidence over assumptions; never fabricate
  results; never weaken security for green tests; never touch production.
- Synthetic data only; disposable DBs for drills; drop them after.
- Conventional commits; push regularly; keep the single-PR shape (no stacks).
- Gotchas: TESTING.md e2e env note; shared-DB sweep leftovers vs the queue
  test; standalone CWD quirk — all in AGENT_HANDOFF.md §5.
- If you run long, checkpoint: push everything, update `AGENT_HANDOFF.md`
  (new SHA, runs, counts) and this file, then report.
