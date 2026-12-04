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
| Password hashes | `users.hashed_password` | Argon2id (RFC 9106); legacy bcrypt verifies during transparent upgrade; never returned by any API |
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

## 5. Technical mapping to India's DPDP Act, 2023 (informational only)

Authoritative source: the Digital Personal Data Protection Act, 2023
(Act No. 22 of 2023) as published on India Code / MeitY, plus the draft
DPDP Rules, 2025 (consultation draft — not final). The table below maps
Act concepts to the technical controls in THIS system. It is an
engineering aid, **not legal advice and not a compliance claim**: whether
the school (the Data Fiduciary deciding purposes) or ERPCore (processing
on the school's behalf) satisfies any section is a legal determination
for professional review.

| Act concept | What the system provides technically | What it does NOT provide |
|-------------|--------------------------------------|--------------------------|
| §8(4) reasonable security safeguards | Fail-closed RLS per tenant; Fernet at-rest encryption for PII/secrets with rotation; Argon2id passwords; RS256 JWTs with purpose binding + rotation; TOTP for admins; audit trail; encrypted restore-drilled backups | A legal finding of "reasonable" — that depends on deployment + process too |
| §8(6) breach intimation (Board + affected principals) | Append-only audit log to scope impact; `token_version` global session kill; key-rotation procedure (§3); incident steps in `SECURITY.md` | The notification itself — the fiduciary must file it; no automated Board/principal notice exists |
| §9 children's data (verifiable parental consent; no tracking, behavioral monitoring, or targeted ads) | Student/parent records are tenant-isolated with object-level scoping; no ad SDKs, no cross-tenant analytics, no behavioral tracking in the product; parent-linked records support guardian-mediated flows | Consent capture/verification workflows — the school must obtain and record parental consent outside the system (see §4 gaps) |
| Data-principal rights (access, correction, erasure, grievance) | Tenant export endpoint (portability); tenant-scoped correction via normal APIs; operator deletion procedure (§3); per-request audit correlation | Self-service rights workflows; automated erasure incl. backups (retention-window bound, §3) |
| Purpose limitation / retention (§8(7)–(8)) | Records are collected per school workflows; no secondary-use processing exists in the codebase | Automated purpose/retention enforcement — retention windows are operator policy (§3) |
