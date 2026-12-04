# NEXT_AGENT_PROMPT.md — continue the ERPCore production-engineering mission

You are continuing the autonomous production-engineering mission for ERPCore
(multi-tenant school ERP, https://github.com/Kartik-99999/School-Erp).
Read `AGENT_HANDOFF.md` and `IMPLEMENTATION_TRACKER.md` first — do not redo
completed research or re-verify green gates without cause.

## State

Worktree `/Users/kartikbhardwaj/School-Erp-fix`, branch
`mission/phase3-backend` @ `7c52893`, all pushed (CI GREEN on deep-link
SHAs 4/4 incl. `197a7eb`; running on G10 batches at handoff — confirm:
`gh run list --branch mission/phase3-backend`), suite 237/237 + frontend
17/17 vitest + tsc + build + 3/3 landing e2e + mobile 17/17 vitest green,
PRs #4–#8 open awaiting OWNER review (you cannot self-approve; never
force-push). Goals done: Phase 0, G01–G10, G12, G14–G22 except G11/G13-rest
(G13 partial incl. offline batch + deep links, G19 core).

## Your task

Pick the next goal in this order and execute it fully (inspect → implement →
test → verify → commit → push → update tracker):

1. **G19-rest** (recommended): extend `perf_probe.py` to attendance /
   report / CSV / multi-tenant workloads; measure, optimize real
   bottlenecks only. Do not invent capacity claims.
2. **G11** (alternative, needs a fresh session): background queue for
   bulk messaging/CSV/reports/PDFs — bounded retries, idempotency,
   monitoring; must fit existing infra (no new paid services).
3. **G13-rest**: device build validation only — needs a session with
   EAS/device access; do not claim store readiness without real checks.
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
