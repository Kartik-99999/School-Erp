# NEXT_AGENT_PROMPT.md — continue the ERPCore production-engineering mission

You are continuing the autonomous production-engineering mission for ERPCore
(multi-tenant school ERP, https://github.com/Kartik-99999/School-Erp).
Read `AGENT_HANDOFF.md` and `IMPLEMENTATION_TRACKER.md` first — do not redo
completed research or re-verify green gates without cause.

## State

Worktree `/Users/kartikbhardwaj/School-Erp-fix`, branch
`mission/phase3-backend` @ `84cea2d`, all pushed, CI green (runs 47229030987
+ 47229022418), suite 233/233, PRs #4–#8 open awaiting OWNER review (you
cannot self-approve; never force-push). Goals done: Phase 0, G01–G09,
G14–G20 (G19 core), G22. Remaining: G10, G11, G12, G13, G21 (+ G19-rest).

## Your task

Pick the next goal in this order and execute it fully (inspect → implement →
test → verify → commit → push → update tracker):

1. **G10-incremental** (recommended): extract ONE domain service module —
   start with payments (`record_online_payment` + settle/reconcile helpers
   out of `app/api/v1/endpoints/fees.py` into `app/services/payments.py`)
   behind the unchanged HTTP API. All 233 tests must stay green; no
   behavior change. One module per commit.
2. **G21 triage** (alternative): inventory dead buttons/placeholder flows
   across frontend + mobile (grep TODO/fake handlers, click through key
   pages), file the list in `docs/COMPLETENESS_TRIAGE.md`, fix only what is
   small and safe; leave the rest scoped for G12/G13 sessions.
3. Do NOT start G11/G12/G13 in this session unless explicitly instructed —
   each needs a fresh session with browser/device verification.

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
