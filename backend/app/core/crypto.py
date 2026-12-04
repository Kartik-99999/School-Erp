"""Transparent column-level encryption for PII and integration secrets.

``EncryptedString`` encrypts on write and decrypts on read using Fernet
(AES-128-CBC + HMAC, i.e. authenticated). Covers Aadhaar/APAAR/PEN, parent
Aadhaar numbers, Razorpay key/webhook secrets, and TOTP secrets.

Key management:
  * ``PII_ENCRYPTION_KEY`` — the CURRENT key. Format ``<kid>:<fernet-b64>``
    (e.g. ``v1:<base64>``) or a bare Fernet key (implicit kid ``v0``).
    REQUIRED in production (startup fails without it); unset only in dev,
    where values are stored as plaintext for convenience.
  * ``PII_ENCRYPTION_KEY_PREVIOUS`` — optional previous key, same format.
    Writes always use the current key; reads try current, then previous.
    Rotation procedure: deploy new key as current with the old one as
    previous -> run ``backend/reencrypt_pii.py --apply`` -> remove previous.

Stored format is ``<kid>$<fernet-token>`` so reads select the right key.
Legacy values still decode: bare Fernet tokens (pre-versioning ciphertext)
are tried against current then previous; bare plaintext is accepted ONLY
outside production (production raises — run the re-encrypt migration).

Decryption failures fail closed: anything that looks like ciphertext but
decrypts with neither key raises instead of returning garbage, and legacy
plaintext in production raises instead of leaking silently.

Binding boundary (F4 — read precisely, the names matter):
  * COLUMN-bound: every BoundEncryptedString value authenticates its
    ``table.column``. Moving ciphertext to a different column (same table
    or another) is rejected on read. This is what "transplant resistance"
    means here, and it is test-pinned.
  * NOT row-bound: the same ciphertext moved to another ROW of the same
    column reads fine. TypeDecorator bind/result hooks see only the value,
    never the row identity, so row binding would need a service-layer
    restructure (and an AEAD with associated data — Fernet has none).
  * NOT tenant-bound as a crypto property: cross-tenant separation rests
    on fail-closed RLS + role separation, verified at startup.
Neither gap is required closed by the threat model: exploiting either needs
arbitrary database WRITE (bypassing RLS or as owner), and such an attacker
already has strictly more powerful direct paths (SELECT anything, disable
2FA flags, escalate roles, mint rows). Application-layer writes always
re-encrypt through this type, so no API can plant raw ciphertext; raw-SQL
writers can read directly and gain nothing from a swap. If the model ever
grows a writer-who-cannot-read, revisit row binding then.

G05 evaluations (accepted residuals, re-review on threat change):
  * Row/tenant-bound AEAD (AES-GCM with row-id AAD): rejected for now. It
    needs per-row context the ORM type cannot see (service-layer
    restructure) plus a format migration of all 13 columns, to stop an
    attacker class with no realistic member (see above). Revisit with the
    writer-who-cannot-read model.
  * Key separation (per-purpose keys for PII vs TOTP vs Razorpay vs bank):
    rejected for now. All keys would live in the same env/file; a key
    compromise is total compromise either way, while 4 keyrings quadruple
    rotation ceremony risk. The single versioned keyring + previous-key
    reads + reencrypt rotation drill is the proportionate control.
  * Rotation/rollback: rotate via PII_ENCRYPTION_KEY_PREVIOUS +
    reencrypt --apply (all-or-nothing, transplants abort with zero
    writes); roll the CODE back with reencrypt --unbind --apply first
    (strips markers, same keys/plaintext), else pre-S08 reads serve
    marker-prefixed garbage. Both directions are test-pinned.
"""

import re
from typing import Dict, Tuple

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.core.config import settings

_KID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
_FERNET_MARKER = "gAAAAA"  # all current-version Fernet tokens start with this
_CTX_MARKER = "CTX1:"  # context-bound payload prefix (S08-L1)


def parse_key_setting(value: str, name: str) -> Tuple[str, Fernet]:
    """Parse ``<kid>:<fernet-b64>`` (or a bare key, kid ``v0``). Raises
    RuntimeError naming the setting when malformed."""
    raw = (value or "").strip()
    if ":" in raw:
        kid, b64 = raw.split(":", 1)
        kid, b64 = kid.strip(), b64.strip()
    else:
        kid, b64 = "v0", raw
    if not kid or not _KID_RE.fullmatch(kid):
        raise RuntimeError(f"{name} has an invalid key id {kid!r} (want like 'v1').")
    try:
        return kid, Fernet(b64.encode())
    except Exception as e:  # noqa: BLE001 — re-raised with the setting name
        raise RuntimeError(f"{name} is not a valid Fernet key: {e}")


def _keyring() -> Dict[str, Fernet]:
    """Current (+ previous, if configured) decryption keys by kid."""
    keys: Dict[str, Fernet] = {}
    if settings.PII_ENCRYPTION_KEY:
        kid, f = parse_key_setting(settings.PII_ENCRYPTION_KEY, "PII_ENCRYPTION_KEY")
        keys[kid] = f
    if settings.PII_ENCRYPTION_KEY_PREVIOUS:
        kid, f = parse_key_setting(
            settings.PII_ENCRYPTION_KEY_PREVIOUS, "PII_ENCRYPTION_KEY_PREVIOUS"
        )
        if kid in keys:
            # A reused kid would silently drop one key generation and strand
            # every row encrypted under it — fail fast, everywhere (S01-M1).
            raise RuntimeError(
                "PII_ENCRYPTION_KEY and PII_ENCRYPTION_KEY_PREVIOUS share kid "
                f"{kid!r}: use a fresh kid for each rotation generation."
            )
        keys[kid] = f
    return keys


def validate_encryption_config() -> None:
    """Startup validation: production requires a parseable current key (fail
    fast instead of storing PII as plaintext); elsewhere warn-only. Called
    from the app lifespan and runnable standalone in deploy checks."""
    keys = _keyring()
    if settings.require_rls and not keys:
        raise RuntimeError(
            "PII_ENCRYPTION_KEY is required in production — refusing to store "
            "PII/secrets as plaintext. Generate one (see app/core/crypto.py) and set it."
        )


class EncryptedString(TypeDecorator):
    """String column encrypted at rest with versioned Fernet keys."""

    impl = Text
    cache_ok = True
    # Column context for transplant resistance (S08-L1). The base class binds
    # none (legacy behavior); BoundEncryptedString sets one per column.
    context: str = ""

    def process_bind_param(self, value, dialect):  # on write
        if value is None:
            return None
        if not settings.PII_ENCRYPTION_KEY:
            if settings.require_rls:
                raise RuntimeError("PII_ENCRYPTION_KEY is required in production.")
            return str(value)  # no key configured -> plaintext (dev only)
        kid, f = parse_key_setting(settings.PII_ENCRYPTION_KEY, "PII_ENCRYPTION_KEY")
        payload = str(value)
        if self.context:
            payload = f"{_CTX_MARKER}{self.context}\x00{payload}"
        return f"{kid}${f.encrypt(payload.encode()).decode()}"

    def _unwrap(self, plain: str) -> str:
        """Strip and verify the context binding (S08-L1, enforced G05).
        Payloads without a marker are pre-binding legacy rows: accepted in
        dev/test (reencrypt upgrades them), REJECTED in production — every
        prod row must be migrated (reencrypt_pii.py --apply) before this
        code serves it. A marker bound to a DIFFERENT column is a transplant
        — rejected, always."""
        if not plain.startswith(_CTX_MARKER):
            if self.context and settings.require_rls:
                raise ValueError(
                    "Unbound ciphertext in production: run "
                    "backend/reencrypt_pii.py --apply to migrate legacy rows."
                )
            return plain
        ctx, sep, val = plain[len(_CTX_MARKER) :].partition("\x00")
        if not sep or (self.context and ctx != self.context):
            raise ValueError(
                "Ciphertext context mismatch: value was encrypted for "
                f"{ctx or '?'} and cannot be read here."
            )
        return val

    def raw_plaintext(self, value: str) -> str:
        """Fernet layers only: decrypt ``<kid>$<token>`` or bare tokens with
        the keyring, with NO context unwrapping and NO legacy-plaintext
        tolerance. Raises ValueError on anything undecryptable. The
        re-encrypt tool uses this to inspect bindings before deciding."""
        keys = _keyring()
        if "$" in value:
            kid, _, token = value.partition("$")
            ordered = ([keys[kid]] if kid in keys else []) + [
                f for k, f in keys.items() if k != kid
            ]
            for f in ordered:
                try:
                    return f.decrypt(token.encode()).decode()
                except (InvalidToken, ValueError):
                    continue
            raise ValueError(
                "Cannot decrypt versioned ciphertext: no configured key matches. "
                "Wrong key, or rotation removed the previous key too early."
            )
        if value.startswith(_FERNET_MARKER):
            for f in keys.values():
                try:
                    return f.decrypt(value.encode()).decode()
                except (InvalidToken, ValueError):
                    continue
            raise ValueError(
                "Cannot decrypt ciphertext: no configured key matches. "
                "Set PII_ENCRYPTION_KEY[_PREVIOUS] correctly."
            )
        raise ValueError("Not ciphertext.")

    def process_result_value(self, value, dialect):  # on read
        if value is None:
            return None
        keys = _keyring()
        if not keys and not settings.require_rls:
            # Dev plaintext mode (no keys configured): nothing is decryptable
            # by definition, so even $-containing legacy values pass through
            # instead of raising (S01-L2). Production always has keys.
            return value
        if "$" in value or value.startswith(_FERNET_MARKER):
            # Decrypted — a context mismatch now propagates (transplant),
            # never retries as a key problem.
            return self._unwrap(self.raw_plaintext(value))
        # Legacy plaintext: tolerated in dev, refused in production.
        if settings.require_rls:
            raise ValueError(
                "Legacy plaintext in an encrypted column in production — run "
                "backend/reencrypt_pii.py --apply after setting PII_ENCRYPTION_KEY."
            )
        return value


class BoundEncryptedString(EncryptedString):
    """EncryptedString bound to one ``table.column`` (S08-L1).

    The column context is authenticated inside the Fernet payload, so a DB
    writer cannot transplant ciphertext from one column into another (e.g.
    a victim's Aadhaar into an attacker-readable field): reads verify the
    binding and reject mismatches. Pre-binding rows (no marker) keep
    reading during the transition; ``reencrypt_pii.py`` upgrades them.
    """

    def __init__(self, context: str = ""):
        super().__init__()
        self.context = context
