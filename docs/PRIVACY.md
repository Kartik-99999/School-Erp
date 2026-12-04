# Sensitive-Data Handling (G20)

What personal data ERPCore stores, which technical controls protect it, and
how operators handle retention, export, and deletion. This is an engineering
reference, **not a legal compliance statement** — no claim of DPDP Act (or
any other) compliance is made here; get professional review before asserting
compliance to customers or regulators.

## 1. Data inventory (by sensitivity)

| Data | Where | Protection |
|------|-------|------------|
| Aadhaar / APAAR / PEN (students, parents) | `students.*`, `parents.*_aadhaar` (`EncryptedString`) | Fernet, versioned keys (`kid$token`), mandatory in production; plaintext refused at startup |
| Razorpay key/webhook secrets (per school) | `schools.*` (`EncryptedString`) | Same envelope; per-school values, never global |
| TOTP secrets + recovery codes | `two_factor_*` (encrypted) | Same envelope; recovery codes hashed |
| Password hashes | `users.hashed_password` | bcrypt; never returned by any API |
| Refresh / password-reset tokens | `*_tokens` tables | sha256 hashes only; single-use/expiring |
| Student PII (names, dob, contacts, medical) | `students`, `student_medical`, `parents` | RLS tenant isolation; object-level scoping (students/parents see only own) |
| Fee/financial records | `fee_*`, `payment_intents` | Same isolation; immutable receipt history |
| Documents (photos, certificates) | Cloudinary private tier | Signed short-lived URLs after ownership checks |
| Audit trail | `audit_logs` (append-only) | DB-revoked UPDATE/DELETE; no payload PII by convention |

## 2. Technical controls (implemented)

- **Tenant isolation:** fail-closed RLS on every tenant table; cross-tenant
  access tested (see `docs/AUTHORIZATION.md`).
- **Encryption:** `PII_ENCRYPTION_KEY` required in production; rotation via
  `PII_ENCRYPTION_KEY_PREVIOUS` + `reencrypt_pii.py --apply`.
- **Access logging:** 22 audit event types incl. auth, record changes,
  financial events, doc downloads, and `school.data_exported`; correlated
  by `X-Request-ID`. Audit writes must never include secret values.
- **Export (portability / closure):** `GET /api/v1/schools/export`
  (School Admin+, rate-limited, audited) returns the tenant's core records
  with secrets excluded by explicit per-model allowlists. Encrypted PII is
  included *decrypted* — it is the tenant's own data being ported.
- **Session hygiene:** password change/reset bumps `token_version` and
  revokes refresh tokens, killing outstanding sessions immediately.

## 3. Operator guidance

- **Retention:** no automated purge is implemented yet. Agree retention
  windows per record class with the school, then delete via tenant-scoped
  SQL in a transaction (RLS still applies to the operator role unless it
  is the owner — prefer explicit `school_id =` predicates and verify row
  counts before commit).
- **Account closure:** (1) run the tenant export and hand it to the school,
  (2) revoke sessions (deactivate users), (3) delete tenant rows top-down
  (children before parents; `ON DELETE CASCADE` covers most), (4) confirm
  Cloudinary assets destroyed, (5) note backup retention below.
- **Backups:** encrypted backups retain deleted data until the backup
  ages out — define the backup retention window and disclose it; there is
  no per-tenant backup excision (see `docs/DISASTER_RECOVERY.md`).
- **Breach response:** rotate `SECRET_KEY`/JWT keys/PII keys, force global
  session invalidation (`token_version` bump), preserve `audit_logs`
  (append-only), and follow the reporting duty in `SECURITY.md`.

## 4. Known gaps (not started)

Per-record retention automation, consent-tracking workflows, and
data-minimization review of optional profile fields.
