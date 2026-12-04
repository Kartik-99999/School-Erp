"""Password hashing (S04): Argon2id for new passwords, transparent upgrade.

Scheme policy (2026-12):
- NEW passwords: Argon2id (argon2-cffi, maintained) with RFC 9106
  parameters (t=3, m=64 MiB, p=4). PHC string, ~110 chars.
- LEGACY ``$2a$/$2b$`` bcrypt hashes: still verify, with the EXACT
  historical semantics — the old stack (passlib 1.9.6 + bcrypt 3.2.2)
  silently truncated candidates to 72 bytes (proven empirically), so
  legacy verification truncates to 72 bytes before ``bcrypt.checkpw``.
  Any deviation would lock out users whose passwords exceed 72 bytes.
- Transparent upgrade: :func:`needs_update` flags every bcrypt hash (and
  any argon2 hash whose parameters drift from policy); the login endpoint
  re-hashes with the FULL password on successful authentication. No mass
  password reset, ever.
- Length policy: 8–128 chars at creation (``validate_password_policy``);
  the old 72-byte creation cap is gone with bcrypt-as-default. Rejection,
  never silent truncation.
- CPU/memory bounding: hashing runs off the event loop behind a dedicated
  8-slot limiter — worst case 8 × 64 MiB, never thread-pool exhaustion
  (anyio's default pool is 40 slots shared with all blocking I/O).
"""

import secrets
import string

import anyio.to_thread
import bcrypt
from anyio import CapacityLimiter
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerifyMismatchError
from argon2.low_level import Type

from app.core.config import settings

_ph = PasswordHasher(
    time_cost=3,
    memory_cost=65536,  # 64 MiB (RFC 9106 first recommendation)
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

# Dedicated password-hashing limiter: 8 concurrent Argon2id ops max.
_hash_limiter = CapacityLimiter(8)

_BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2x$", "$2y$")
_ARGON2_PREFIX = "$argon2id$"
_LEGACY_BCRYPT_BYTES = 72


def validate_password_policy(password) -> str:
    """Enforce the central password policy everywhere a password is set
    (signup, self-service change, admin reset, reset-confirm). Returns the
    password unchanged; raises ValueError otherwise (callers map to 400)."""
    lo, hi = settings.PASSWORD_MIN_LENGTH, settings.PASSWORD_MAX_LENGTH
    if not password or not (lo <= len(password) <= hi):
        raise ValueError(f"Password must be between {lo} and {hi} characters.")
    return password


def get_password_hash(password: str) -> str:
    """Hash a NEW password with Argon2id (creation, change, reset)."""
    return _ph.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify against Argon2id (new) or bcrypt (legacy) hashes.

    Fail-closed: unknown formats, malformed hashes, and unexpected errors
    all return False — never raise to the caller.
    """
    if not plain_password or not hashed_password:
        return False
    try:
        if hashed_password.startswith(_ARGON2_PREFIX):
            return _ph.verify(hashed_password, plain_password)
        if hashed_password.startswith(_BCRYPT_PREFIXES):
            # Legacy semantics: the old stack truncated to 72 bytes
            # (bcrypt 3.x behavior); replicate exactly so every existing
            # user keeps authenticating. bcrypt 5 raises past 72 bytes,
            # hence the explicit pre-truncation.
            candidate = plain_password.encode("utf-8")[:_LEGACY_BCRYPT_BYTES]
            return bcrypt.checkpw(candidate, hashed_password.encode("utf-8"))
    except (VerifyMismatchError, InvalidHash, ValueError):
        return False
    except Exception:  # noqa: BLE001 — auth verification must fail closed
        return False
    return False


def needs_update(hashed_password: str) -> bool:
    """True when a verified hash should be re-hashed under current policy:
    every legacy bcrypt hash, or an argon2 hash with drifted parameters."""
    if not hashed_password:
        return False
    if hashed_password.startswith(_BCRYPT_PREFIXES):
        # Well-formed bcrypt crypt strings are exactly 60 chars; anything
        # else is garbage with a borrowed prefix (never upgradeable, and it
        # could never have verified — verify stays the gate regardless).
        return len(hashed_password) == 60
    if hashed_password.startswith(_ARGON2_PREFIX):
        try:
            return _ph.check_needs_rehash(hashed_password)
        except InvalidHash:
            return False
    return False


# Async wrappers: Argon2id costs ~50-150ms CPU + 64 MiB, which must never run
# on the event loop. Request paths MUST use these; the sync versions remain
# for scripts, seeds, and tests.
async def averify_password(plain_password: str, hashed_password: str) -> bool:
    return await anyio.to_thread.run_sync(
        verify_password, plain_password, hashed_password, limiter=_hash_limiter
    )


async def aget_password_hash(password: str) -> str:
    return await anyio.to_thread.run_sync(get_password_hash, password, limiter=_hash_limiter)


def generate_random_password(length: int = 8) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for i in range(length))
