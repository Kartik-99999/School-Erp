# NEXT_AGENT_PROMPT.md — continue the ERPCore production-engineering mission

You are continuing the autonomous production-engineering mission for ERPCore
(multi-tenant school ERP, https://github.com/Kartik-99999/School-Erp).
Read `AGENT_HANDOFF.md` and `IMPLEMENTATION_TRACKER.md` first — do not redo
completed research or re-verify green gates without cause.

## State

Worktree `/Users/kartikbhardwaj/School-Erp-fix`, branch
`mission/phase3-backend` @ `8a9b23d`, all pushed, CI green (runs 47233273325
+ 47233263615), suite 236/236 + frontend tsc/tests/build green, PRs #4–#8
open awaiting OWNER review (you
cannot self-approve; never force-push). Goals done: Phase 0, G01–G09,
G14–G22 except G11/G12/G13 (G10 partial with 2 modules, G19 core).

## Your task

Pick the next goal in this order and execute it fully (inspect → implement →
test → verify → commit → push → update tracker):

1. **G12 frontend quality** (recommended): replace `alert()` feedback
   (~30 sites, see `docs/COMPLETENESS_TRIAGE.md`) with toasts/inline states,
   then add error boundaries + loading/empty states per route. Verify in a
   real browser (headless) against the local stack; keep `tsc`, `npm test`,
   and `next build` green. One concern per commit.
2. **G10-continued** (alternative): extract the next service module
   (admissions or exams) following the proven pattern in
   `app/services/payments.py` + `app/services/students.py`; keep all 236
   tests green with zero behavior change.
3. Do NOT start G11/G13 in this session unless explicitly instructed —
   each needs a fresh session with device/infra verification.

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
