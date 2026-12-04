# Testing

Every change to behaviour should ship with a test that would fail if that behaviour broke.

## Backend (FastAPI)

- Framework: pytest (386 tests, 0 skipped; see `backend/tests/`). Most tests
  are DB-backed integration tests and skip cleanly when Postgres is
  unreachable; CI always runs them against a real `postgres:15` service.
- Environment: Python 3.12 (`backend/.venv312`; locked `requirements.txt`).
  Run: `cd backend && PYTHONPATH=. .venv312/bin/python -m pytest tests -q`.
  Authoritative counts come from `--junitxml` output, not the dotted line.
- Gates (must pass before every push): `ruff check`, `black --check`,
  `isort --check-only` on `alembic app tests *.py`.
- Coverage (greenlet-aware config in `pyproject.toml`, required because the
  async engine hops greenlets): append `--cov=app --cov-report=term-missing`.
  All 9 critical auth/payment modules hold ≥85%, as does the worker queue
  (`app/worker`, 99% — see `tests/test_background_jobs.py`).
- Background worker: run `cd backend && PYTHONPATH=. .venv312/bin/python
  -m app.worker.worker --once` to smoke-test job processing against the
  local DB (exits after one job, or immediately when idle).
- Conventions: one fixture per file builds its own school + users and deletes
  them in teardown; Razorpay is fully mocked (no production payments possible);
  never print secrets or real PII in tests. DB property checks use
  seeded-random sweeps — hypothesis `@given` cannot drive async examples.

## Frontend (Next.js 15)

- Framework: Vitest 4 + Testing Library (React), jsdom environment (31 tests).
  Needs Node 22.22.2+ on 22.x, or 24.15+.
- Run: `cd frontend && npm test` (one run) or `npx vitest` (watch mode).
  Type gate: `npx tsc --noEmit`; prod gate: `npm run build`.
- Tests live in `__tests__/` folders next to the code they cover, named `*.test.ts` / `*.test.tsx`.
  Folders starting with `_` are private in the Next.js app router, so they never become routes.
- Config: `frontend/vitest.config.mts` (the `@/` path alias, JSX compiled for tests) and
  `frontend/vitest.setup.ts` (jest-dom matchers, cleanup after each test).

### Layers

- **Unit**: pure functions such as `getTenantSubdomain` in `src/lib/config.ts`.
- **Component**: render a component with Testing Library and assert on what a user sees
  (roles, labels, text). Mock the network boundary (`next-auth/react`, `fetch`), not the component.
- **End-to-end**: Playwright (`frontend/e2e/`, config in
  `frontend/playwright.config.ts`) — 7 specs: landing (3), onboarding (1),
  security (3). Needs the backend running locally
  (`cd backend && PYTHONPATH=. .venv312/bin/python -m uvicorn app.main:app --port 8000`
  with a local `backend/.env`); the Next dev server starts automatically
  (port 3001; set `NEXTAUTH_SECRET` when reusing a hand-started server or
  the middleware bounces logins with `?error=Configuration`).
  Run: `cd frontend && npx playwright test`. Specs use unique `e2e-*`
  subdomains so runs never collide; delete those tenants after debugging
  runs. Note: signup is rate-limited (5/hour/IP), so repeated full runs
  need a backend restart. The suite also runs in CI (`e2e` job).

### Conventions

- Start each test file with a one-line value note: what it protects and which breakage makes it fail.
- Query by role, label or visible text; avoid test ids and CSS selectors.
- Use `vi.stubGlobal("fetch", ...)` for network calls and undo it in `afterEach` with `vi.unstubAllGlobals()`.

## Mobile (Expo)

- Framework: Vitest (19 tests). Run: `cd mobile && npm test`.
  Type gate: `npx tsc --noEmit`. Release gate: `validateConfig` refuses
  non-`https://` API URLs in release builds (see `src/config.ts`).

## Before pushing

```bash
cd backend && PYTHONPATH=. .venv312/bin/python -m pytest tests -q
cd backend && PYTHONPATH=. .venv312/bin/python -m ruff check alembic app tests *.py
cd frontend && npm test && npx tsc --noEmit && npx next build
cd mobile && npm test && npx tsc --noEmit
```

Run the frontend type check and build one after the other: `next build` rewrites `.next/types`,
which `tsc` also reads. For browser-touching changes, also run
`cd frontend && npx playwright test` with the API up (see E2E above).
