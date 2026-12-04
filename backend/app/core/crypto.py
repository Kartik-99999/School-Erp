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
"""

import re
from typing import Dict, Tuple

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from app.core.config import settings

_KID_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
_FERNET_MARKER = "gAAAAA"  # all current-version Fernet tokens start with this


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

    def process_bind_param(self, value, dialect):  # on write
        if value is None:
            return None
        if not settings.PII_ENCRYPTION_KEY:
            if settings.require_rls:
                raise RuntimeError("PII_ENCRYPTION_KEY is required in production.")
            return str(value)  # no key configured -> plaintext (dev only)
        kid, f = parse_key_setting(settings.PII_ENCRYPTION_KEY, "PII_ENCRYPTION_KEY")
        return f"{kid}${f.encrypt(str(value).encode()).decode()}"

    def process_result_value(self, value, dialect):  # on read
        if value is None:
            return None
        keys = _keyring()
        if not keys and not settings.require_rls:
            # Dev plaintext mode (no keys configured): nothing is decryptable
            # by definition, so even $-containing legacy values pass through
            # instead of raising (S01-L2). Production always has keys.
            return value
        # Versioned ciphertext: <kid>$<token> — prefer the tagged key.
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
        # Legacy bare Fernet token: try every key, then fail closed.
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
        # Legacy plaintext: tolerated in dev, refused in production.
        if settings.require_rls:
            raise ValueError(
                "Legacy plaintext in an encrypted column in production — run "
                "backend/reencrypt_pii.py --apply after setting PII_ENCRYPTION_KEY."
            )
        return value
