# School ERP (Erpcore)

## Testing

- Backend: `cd backend && PYTHONPATH=. ./venv/bin/python -m pytest` (tests in `backend/tests/`)
- Frontend: `cd frontend && npm test` (Vitest + Testing Library; tests in `__tests__/` folders next to the code)
- Frontend type check and build: `cd frontend && npx tsc --noEmit && npx next build` (run them one after the other)
- Details and conventions: `TESTING.md`

Expectations:
- New functions and changed behaviour get a test that would fail if the behaviour broke.
- A bug fix comes with a regression test that fails before the fix.
- New error handling gets a test that triggers the error; new branches get a test for each path.
- Never commit code that makes existing tests fail.
