# NEXT_AGENT_PROMPT.md — continue the ERPCore production-engineering mission

You are continuing the autonomous production-engineering mission for ERPCore
(multi-tenant school ERP, https://github.com/Kartik-99999/School-Erp).
Read `AGENT_HANDOFF.md` and `IMPLEMENTATION_TRACKER.md` first — do not redo
completed research or re-verify green gates without cause.

## State

Worktree `/Users/kartikbhardwaj/School-Erp-fix`, branch
`mission/phase3-backend` @ `c9687b8`, all pushed (CI running on G11 at
handoff — confirm: `gh run list --branch mission/phase3-backend`), suite
254/254 + frontend 17/17 vitest + tsc + build + 3/3 landing e2e + mobile
17/17 vitest green, PRs #4–#8 open awaiting OWNER review (you cannot
self-approve; never force-push). Goals done: Phase 0, G01–G12, G14–G22
except G13-rest (G13 partial incl. offline batch + deep links; device
builds need EAS/device).

## Your task

Pick the next goal in this order and execute it fully (inspect → implement →
test → verify → commit → push → update tracker):

1. Confirm CI green on `c9687b8`, then write the final delivery
   report (mission §17): per-goal classifications, test counts (254
   backend + 17 frontend + 17 mobile + 3 landing e2e), CI results,
   commits/PRs, rating, blockers. Only G13 device builds (needs
   EAS/device) and owner PR reviews remain.
2. Optional follow-ups (do NOT start unasked): more queue consumers
   in `app/worker/jobs.py` (CSV import, register/report PDFs),
   G13 device validation with EAS access.
3. **G10-continued** (alternative): extract the next service module
   (admissions or exams) following the proven pattern in
   `app/services/payments.py` + `app/services/students.py`; keep all 237
   tests green with zero behavior change.
4. Do NOT start G11 in this session unless explicitly instructed —
   it needs a fresh session with infra verification.

## Standing rules

- Implementation over discussion; evidence over assumptions; never fabricate
  results; never weaken security for green tests; never touch production.
- Verify with `/tmp/verify312/bin/python -m pytest backend/tests` and
  `ruff/black/isort --check` on `alembic app tests *.py` before every push.
- Conventional commits on focused branches; push regularly; extend PR #8's
  branch or stack a new one — ask the owner before opening new PRs only if
  the stack gets confusing.
- Gotchas: tool output rendering mangles JSON key case (`detail` shows as
  `Detail`) — trust hexdump/in-test asserts. Alembic revisions must shell
  out for DB work (async env). Coverage needs the greenlet config already
  in `backend/pyproject.toml`.
- If you run long, checkpoint: push everything, update `AGENT_HANDOFF.md`
  (new SHA, runs, test counts) and this file, then report.
