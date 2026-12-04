# Staging/Production Release Checklist (S19)

One consolidated PR (`mission/security-assurance-v2` → `main`) carries the
whole mission. Do not cherry-pick: migrations, key formats, and the worker
queue assume the full set. Everything below was verified during S19 unless
marked OWNER (needs a human/credential the mission cannot mint).

## Pre-merge (CI must be green)

- [ ] CI `backend` job: ruff/black/isort + pip-audit + `alembic upgrade head`
      on empty DB + `rls_verify` + pytest 385/385 (incl. RLS + payments).
- [ ] CI `frontend` job: tsc + vitest 31/31 + production `next build` +
      audit gate (0 unapproved high/critical).
- [ ] CI `mobile` job: tsc + vitest 19/19 + audit gate (1 approved
      exception: dev-only zod GHSA-mrhx, expires 2027-06-04).
- [ ] CI `e2e` job: Playwright 7/7 (landing 3, onboarding 1, security 3).
- [ ] CI `security` job: gitleaks (full history) + bandit + semgrep + zizmor.
- [ ] CI `docker` job: both images build; trivy HIGH/CRITICAL (fixable) clean.

## Staging bring-up (first deploy)

- [ ] Copy `deploy/.env.example` → `.env` on the host (never commit it).
- [ ] Generate crypto material (commands are in the template header):
      `SECRET_KEY`, `JWT_PRIVATE_KEY`/`JWT_PUBLIC_KEY` (RS256),
      `PII_ENCRYPTION_KEY` (`<kid>:<fernet-b64>`), `NEXTAUTH_SECRET`,
      `REDIS_PASSWORD`, `POSTGRES_PASSWORD`, `APP_DB_PASSWORD`,
      `BACKUP_ENCRYPTION_PASSPHRASE`.
- [ ] Confirm `ENVIRONMENT=production` and `REQUIRE_ADMIN_MFA=true`
      (pinned by `backend/tests/test_deploy_template.py`).
- [ ] `docker compose build && docker compose up -d` (see `deploy/`).
- [ ] Migrations converge empty AND existing DBs: `alembic upgrade head`
      (single head `0011`; brownfield guards in 0007–0011).
- [ ] PII binding migration: `reencrypt_pii.py` dry-run, resolve any
      UNDECRYPTABLE rows, then `--apply` until every column reports current.
      REQUIRED — production now REJECTS unbound ciphertext (G05), so serving
      traffic before this step 500s on legacy rows. Rollback past this point
      needs `reencrypt_pii.py --unbind --apply` first (see module docstring).
- [ ] RLS bring-up: `enable_rls.py` creates the non-owner `educore_app`
      role; startup gate `python -m app.db.rls_verify` passes.
- [ ] Readiness: `GET /health` → `{"status":"ok"}` and `GET /readyz` →
      `{"ready":true, "schema":"0011_totp_replay_step"}`.
- [ ] Worker: container starts, claims nothing on an empty queue, `--once`
      exits 0 (verified live in S19).
- [ ] Admin MFA: first admin login returns `requires_2fa_setup` + setup
      ticket → enroll via QR → recovery codes shown once. Runbook:
      `backend/docs/MFA_ENROLLMENT.md`.
- [ ] Tenant onboarding: sign up a disposable school, sign in on its
      subdomain, register a student (mirrors the e2e onboarding spec).
- [ ] OWNER — Razorpay test-mode: connect a test key to the disposable
      school, run pay → webhook → refund → reconcile; dues must net to
      zero. (Mocked suites cover this in CI; live keys need the owner.)
- [ ] Backups: run `backup/pg_backup.sh`, then restore to a disposable DB
      per `docs/DISASTER_RECOVERY.md` (drill proven in S16 — re-prove on
      staging infra, not just locally).

## Rollback

- [ ] Every deploy log prints `PREV_SHA`. Roll back with:
      `git reset --hard <PREV_SHA> && cd deploy && docker compose build &&
      docker compose up -d` (full procedure in `.github/workflows/deploy.yml`
      header + `docs/DISASTER_RECOVERY.md`).
- [ ] Migrations are forward-only: rolling back code past 0011 requires the
      DR doc's downgrade notes, not just a re-deploy. Read them first.

## Post-deploy (within 24h)

- [ ] OWNER — set repo variable `DEPLOY_ENABLED=true` only after the first
      MANUAL `workflow_dispatch` deploy succeeds (auto-deploy stays dormant
      until then, by design).
- [ ] OWNER — DNS/TLS: Cloudflare token + ACME email serve the wildcard;
      HSTS (`max-age=63072000`) observed on production responses.
- [ ] OWNER — close or accept the residual risks in SECURITY_FINDINGS.md
      (`M2-S18-R1` zod exception; `M2-S18-C1` CSP nonce follow-up).

## Never

- Production deploy, live migration, or infra change without explicit owner
  authorization. No `latest` tags (SHA-pinned). No committed secrets
  (gitleaks scans full history). No `REQUIRE_ADMIN_MFA=false` in production
  without a compensating control and an expiry date.
