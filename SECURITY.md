# Security Policy

ERPCore stores student and staff **personally identifiable information (PII)** —
including minors' data — and processes school fee payments. We take security
seriously and appreciate responsible disclosure.

## Reporting a vulnerability

**Do not open a public GitHub issue for security problems.**

Email **security@erpcore.tech** (or hello@erpcore.tech) with:

- a description of the issue and its impact,
- steps to reproduce (proof-of-concept if possible),
- affected URL / endpoint / component,
- your name for acknowledgement (optional).

We aim to acknowledge reports within **72 hours** and to provide a remediation
timeline after triage. Please give us a reasonable window to fix an issue before
any public disclosure. We will credit reporters who wish to be named once a fix
ships.

### Please do not

- Access, modify, or exfiltrate data that is not yours (use only test tenants /
  accounts you own).
- Run automated scanners against production that degrade service for real schools.
- Perform denial-of-service, spam, or social-engineering attacks.

Testing that stays within your own tenant and does not harm others' data or
availability is welcome.

## Security model (overview)

- **Tenant isolation** — every tenant-scoped table is protected by PostgreSQL
  **Row-Level Security** with a strict fail-closed `tenant_isolation` policy
  (no context = no rows). The tenant id is set per transaction from the
  verified JWT; pre-authentication paths (login/signup/reset) resolve identity
  through narrow `SECURITY DEFINER` lookup functions. The app runs as a
  dedicated non-owner role, and production refuses to start unless RLS is
  provably enforced — queries cannot cross the boundary even if application
  code is wrong.
- **Authentication** — JWT (RS256, asymmetric) issued on login, with
  purpose/issuer/audience claims and live session validation (deactivation,
  role/school change, password reset invalidate outstanding tokens); atomic
  refresh-token rotation with reuse detection and a 30-day family cap;
  passwords hashed with **Argon2id** (RFC 9106; legacy bcrypt verifies during
  transparent upgrade). **Two-factor authentication** (TOTP + single-use
  recovery codes, replay-guarded) is **required for admin roles in
  production** (`REQUIRE_ADMIN_MFA=true`); first logins enroll via a
  single-purpose setup ticket, never via a token exchange.
- **Authorization** — role-based access control across six roles (Super Admin,
  School Admin, Teacher, Student, Parent, Accountant), enforced per endpoint;
  the browser additionally binds each session to its tenant subdomain.
- **Transport & browser** — HTTPS everywhere; wildcard TLS terminated at
  Caddy; strict security headers (CSP, framing DENY, nosniff, referrer,
  permissions-policy, production HSTS).
- **Secrets & crypto** — never committed (gitleaks scans full history).
  Production secrets live outside the repository; PII/bank/TOTP secrets are
  Fernet-encrypted at rest under versioned keys with rotation; webhook
  secrets are write-only.
- **Payments** — exact integer-paise/Decimal math only (no floats);
  idempotent settlement (webhook retries settle exactly once), row-locked
  refunds, captured-only booking with currency checks.
- **Background jobs** — at-least-once Postgres queue with idempotent effects
  (no exactly-once claims); tenant-scoped monitoring.
- **Audit & backup** — sensitive actions are recorded in an append-only,
  HMAC-chained audit log; encrypted backups are restore-drilled
  (`docs/DISASTER_RECOVERY.md`).

## Operational limitations (known, accepted)

- CSP `script-src` is nonce-enforced per request (middleware-minted UUID,
  forwarded via `x-nonce`); `style-src` keeps `'unsafe-inline'` (React
  `style={{}}` attributes require it). All pages render dynamically —
  static prerendering cannot carry per-request nonces (`M2-F5-G1`,
  closes `M2-S18-C1`).
- Mobile releases are validated by prebuild + audit + unit gates; native
  compilation (Xcode/Android SDK) and the Hermes upgrade (needs Expo SDK 57)
  are deferred pipeline/upgrade work, not done in this repo.
- One approved dependency exception: dev-only `zod` via `@expo/cli`
  (no untrusted input, expires 2027-06-04) — see
  `scripts/audit-exceptions.json`, enforced by the CI audit gate.
- No automated per-record retention purge yet; retention is an operator
  procedure (`docs/PRIVACY.md` §3). No per-tenant backup excision.

## Incident response (operator summary)

1. Contain: rotate `SECRET_KEY`/JWT/PII keys, force global session
   invalidation (`token_version` bump), revoke the affected credentials.
2. Preserve: `audit_logs` is append-only — export the window before any
   cleanup; snapshot the database.
3. Recover: re-deploy from the last known-good SHA (rollback procedure in
   `docs/RELEASE_CHECKLIST.md`), verify `/readyz`, re-run the restore drill.
4. Report: notify affected schools per contract, then follow the disclosure
   process above. Full privacy/breach notes live in `docs/PRIVACY.md`.

## Supported versions

Only the currently deployed production release (`main`) receives security fixes.

## Scope

In scope: the ERPCore application (frontend, backend API, deployment
configuration in this repository).

Out of scope: third-party services we integrate with (Razorpay, Twilio,
Cloudinary, Cloudflare, AWS) — report those to the respective vendor.
