# Testing

Every change to behaviour should ship with a test that would fail if that behaviour broke.

## Backend (FastAPI)

- Framework: pytest (254 tests; see `backend/tests/`). Most tests are DB-backed
  integration tests and skip cleanly when Postgres is unreachable; CI always
  runs them against a real `postgres:15` service.
- Run: `cd backend && PYTHONPATH=. ./venv/bin/python -m pytest`
- Coverage (greenlet-aware config in `pyproject.toml`, required because the
  async engine hops greenlets): append `--cov=app --cov-report=term-missing`.
  All 9 critical auth/payment modules hold ≥85%, as does the worker queue
  (`app/worker`, 99% — see `tests/test_background_jobs.py`).
- Background worker: run `cd backend && PYTHONPATH=. ./venv/bin/python
  -m app.worker.worker --once` to smoke-test job processing against the
  local DB (exits after one job, or immediately when idle).
- Conventions: one fixture per file builds its own school + users and deletes
  them in teardown; Razorpay is fully mocked (no production payments possible);
  never print secrets or real PII in tests.

## Frontend (Next.js)

- Framework: Vitest 4 + Testing Library (React), jsdom environment. Needs Node 22.22.2+ on 22.x, or 24.15+.
- Run: `cd frontend && npm test` (one run) or `npx vitest` (watch mode)
- Tests live in `__tests__/` folders next to the code they cover, named `*.test.ts` / `*.test.tsx`.
  Folders starting with `_` are private in the Next.js app router, so they never become routes.
- Config: `frontend/vitest.config.mts` (the `@/` path alias, JSX compiled for tests) and
  `frontend/vitest.setup.ts` (jest-dom matchers, cleanup after each test).

### Layers

- **Unit**: pure functions such as `getTenantSubdomain` in `src/lib/config.ts`.
- **Component**: render a component with Testing Library and assert on what a user sees
  (roles, labels, text). Mock the network boundary (`next-auth/react`, `fetch`), not the component.
- **End-to-end**: Playwright (`frontend/e2e/`, config in
  `frontend/playwright.config.ts`). Needs the backend running locally
  (`cd backend && PYTHONPATH=. ./venv/bin/python -m uvicorn app.main:app --port 8000`
  with a local `backend/.env`); the Next dev server starts automatically.
  Run: `cd frontend && npx playwright test`. Specs use unique `e2e-*`
  subdomains so runs never collide; delete those tenants after debugging
  runs. Note: signup is rate-limited (5/hour/IP), so repeated full runs
  need a backend restart.

### Conventions

- Start each test file with a one-line value note: what it protects and which breakage makes it fail.
- Query by role, label or visible text; avoid test ids and CSS selectors.
- Use `vi.stubGlobal("fetch", ...)` for network calls and undo it in `afterEach` with `vi.unstubAllGlobals()`.

## Before pushing

```bash
cd backend && PYTHONPATH=. ./venv/bin/python -m pytest
cd frontend && npm test && npx tsc --noEmit && npx next build
```

Run the frontend type check and build one after the other: `next build` rewrites `.next/types`,
which `tsc` also reads.
