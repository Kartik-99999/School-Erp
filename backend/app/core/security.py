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
    password unchanged; raises ValueError otherwise (callers map to 400).

    NIST SP 800-63B alignment: min length 8, max 128 (>= 64 required), NO
    composition rules (explicitly discouraged), no periodic rotation. The
    breached-password check lives in validate_password_acceptable (async).
    """
    lo, hi = settings.PASSWORD_MIN_LENGTH, settings.PASSWORD_MAX_LENGTH
    if not password or not (lo <= len(password) <= hi):
        raise ValueError(f"Password must be between {lo} and {hi} characters.")
    return password


# Offline denylist (G07): always enforced, no network. Worst-known secrets
# plus product-context terms an attacker tries first. Matched
# case-insensitively against the stripped candidate. This is the floor, not
# the ceiling — the k-anonymity screen below covers the long tail.
_DENYLIST = frozenset(
    {
        "password",
        "password1",
        "password123",
        "passw0rd",
        "123456",
        "12345678",
        "123456789",
        "1234567890",
        "qwerty",
        "qwerty123",
        "abc123",
        "letmein",
        "welcome",
        "welcome123",
        "admin",
        "admin123",
        "administrator",
        "root",
        "monkey",
        "dragon",
        "master",
        "football",
        "superman",
        "michael",
        "jesus",
        "princess",
        "shadow",
        "sunshine",
        "iloveyou",
        "trustno1",
        "changeme",
        "default",
        "test123",
        "test1234",
        "school",
        "school123",
        "teacher",
        "teacher123",
        "student",
        "student123",
        "parent123",
        "erpcore",
        "erpcore123",
        "india123",
        "bharat123",
        "password@123",
        "pass@123",
        "admin@123",
    }
)

# HaveIBeenPwned range-response cache: prefix -> (monotonic_ts, suffix set).
# Responses barely change, so a 24h in-process cache cuts lookups and keeps
# screening working through short API outages.
_hibp_cache: dict = {}
_HIBP_TTL_SECONDS = 24 * 3600
_HIBP_TIMEOUT_SECONDS = 3.0


async def _hibp_suffixes(prefix: str):
    """Suffix set for a 5-char SHA-1 prefix, or None on any failure."""
    import time

    import httpx

    now = time.monotonic()
    hit = _hibp_cache.get(prefix)
    if hit is not None and now - hit[0] < _HIBP_TTL_SECONDS:
        return hit[1]
    try:
        async with httpx.AsyncClient(timeout=_HIBP_TIMEOUT_SECONDS) as client:
            r = await client.get(f"https://api.pwnedpasswords.com/range/{prefix}")
            r.raise_for_status()
            suffixes = {ln.split(":", 1)[0].strip() for ln in r.text.splitlines() if ":" in ln}
    except Exception as e:  # noqa: BLE001 — outage degrades screening (see below)
        import logging

        logging.getLogger(__name__).warning("breach screening unavailable: %s", type(e).__name__)
        return None
    if len(_hibp_cache) > 10000:
        _hibp_cache.clear()
    _hibp_cache[prefix] = (now, suffixes)
    return suffixes


async def is_password_breached(password: str) -> bool:
    """True when ``password`` appears in known breach corpora (G07).

    Privacy: k-anonymity — only the first 5 hex chars of SHA-1(password)
    leave the host (an ~800-candidate bucket); the password and full hash
    never do. The local denylist runs first (offline-safe).
    Availability: an HIBP outage/timeout degrades to denylist-only (False
    here) rather than blocking signup — hashing + MFA + rate limits remain,
    and the outage is logged. Screening is defense-in-depth, not a gate
    that may brick enrollment.
    """
    import hashlib

    if not password:
        return False
    if password.strip().lower() in _DENYLIST:
        return True
    digest = hashlib.sha1(password.encode("utf-8")).hexdigest().upper()
    suffixes = await _hibp_suffixes(digest[:5])
    if suffixes is None:
        return False
    return digest[5:] in suffixes


async def validate_password_acceptable(password: str) -> str:
    """Full acceptance check (length policy + breach screening). Single
    choke point for every password-setting path. Raises ValueError."""
    validate_password_policy(password)
    if await is_password_breached(password):
        raise ValueError("This password has appeared in data breaches — choose a different one.")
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
