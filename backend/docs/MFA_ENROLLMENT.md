# Privileged MFA enrollment & transition (S07)

## Policy

`require_admin_mfa` (effective value of `REQUIRE_ADMIN_MFA`) decides whether
School Admin and Super Admin accounts must confirm TOTP:

- Unset (recommended): **required in production** (`ENVIRONMENT=production`),
  optional elsewhere.
- `REQUIRE_ADMIN_MFA=true`: required everywhere (CI, staging drills).
- `REQUIRE_ADMIN_MFA=false`: disabled everywhere. Do not ship this in
  production without a compensating control and an expiry date.

Check the effective value: the setting is read live at every login; no
restart dance beyond the normal deploy.

## First login for an unenrolled admin (production)

1. Admin signs in with email + password as usual.
2. Instead of tokens, login returns HTTP 200
   `{requires_2fa_setup: true, mfa_token, token_type: "mfa"}`. The
   `mfa_token` is a 5-minute, single-purpose **setup ticket**
   (`purpose=mfa_setup`): it works at `/auth/2fa/setup` + `/enable` only
   and can never be exchanged for tokens at `/auth/2fa/verify`.
3. The portal shows the enrollment screen (QR code from `/setup`, confirm
   a TOTP code at `/enable`). Both portals ship this UX (web:
   `TwoFactorSettings` + login challenge; mobile: `AuthContext` challenge).
4. `/enable` returns 10 single-use recovery codes — shown **once**.
   Only sha256 hashes are stored. The admin must save them somewhere safe.
5. The admin signs in again and completes the normal TOTP challenge.

No bulk password reset is needed: enrollment is per-account, on next login.

## Everyday authentication

- Password login returns `{requires_2fa: true, mfa_token}` (5-minute
  challenge, `purpose=mfa`). The client exchanges it plus a TOTP code
  (or one recovery code) at `/auth/2fa/verify`.
- TOTP codes are single-use per 30s step (replay-tracked server-side):
  an intercepted code cannot be reused, even inside its window.
- Recovery codes are single-use and case/format-insensitive. `/status`
  reports how many remain; re-enrolling issues a fresh set.

## Lockout runbook (lost authenticator AND recovery codes)

Do NOT disable `REQUIRE_ADMIN_MFA` globally to recover one account.

1. A School Admin (for staff/student/parent accounts in their school) or a
   Super Admin (for anyone, including peer admins) calls
   `POST /auth/2fa/admin-reset` with the locked `user_id` plus their OWN
   password (step-up re-auth). The target's secret, codes, and sessions
   are destroyed; the reset is audit-logged with both identities.
2. The locked user signs in password-only and re-enrolls from scratch.
3. If the ONLY Super Admin is locked out, recovery requires database
   access: delete that user's rows in `two_factor_secrets` and
   `two_factor_recovery_codes` (operator runbook, second pair of eyes),
   then re-enroll immediately. Prevent this by keeping two enrolled
   Super Admins and sealed recovery-code copies.

## Break-glass rules

- `POST /auth/2fa/admin-reset` never accepts a peer-admin target from a
  School Admin (403); only Super Admins reset administrators.
- Every reset burns the target's sessions (token-version bump + refresh
  revocation), so a stolen session cannot survive the recovery.
- Audit action `auth.2fa_admin_reset` (actor + target + IP) is the review
  trail; alert on it outside business hours.

## Transition checklist (existing deployments)

1. Announce the date; confirm both portals render enrollment + challenge.
2. Ensure at least two Super Admins are enrolled with sealed recovery codes.
3. Deploy with `REQUIRE_ADMIN_MFA` unset (production default: required).
4. Watch `auth.2fa_enabled` / `auth.2fa_admin_reset` audit volume for a week.
5. Any admin who cannot enroll on day one uses the lockout runbook above —
   never a global flag flip.
