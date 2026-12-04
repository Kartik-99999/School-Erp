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
- S01–S20: NOT STARTED.
