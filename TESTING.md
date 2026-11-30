# Testing

Every change to behaviour should ship with a test that would fail if that behaviour broke.

## Backend (FastAPI)

- Framework: pytest
- Run: `cd backend && PYTHONPATH=. ./venv/bin/python -m pytest`
- Tests live in `backend/tests/` (`test_*.py`). They run without a database by default; CI runs the
  DB-backed ones (row-level security, payments) against a real Postgres.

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
- **End-to-end**: not set up yet. Full flows (tenant sign-in, 2FA, landing page rendering) would
  need Playwright against a running app.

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
