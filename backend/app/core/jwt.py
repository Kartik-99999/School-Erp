from datetime import datetime, timedelta
from typing import Any, Optional, Union

import jwt
from jwt import InvalidTokenError as JWTError

from app.core.config import settings

# Step-1 (password OK, 2FA pending) token lifetime. Short — it only bridges the gap
# until the client calls /auth/2fa/verify.
MFA_TOKEN_EXPIRE_MINUTES = 5

# Token purposes. Access and MFA tokens are different capabilities; the purpose
# claim is enforced on decode so one can never be replayed as the other.
# The MFA step itself is split: a challenge token unlocks /verify only, while
# a setup ticket (REQUIRE_ADMIN_MFA first enrollment) unlocks /setup+/enable
# only — otherwise a setup ticket could be replayed at /verify to mint full
# tokens without ever enrolling (S01 auth-F1).
PURPOSE_ACCESS = "access"
PURPOSE_MFA = "mfa"
PURPOSE_MFA_SETUP = "mfa_setup"


def _sign(claims: dict) -> str:
    """Sign claims with the configured key + algorithm (RS256 private key by default)."""
    return jwt.encode(claims, settings.jwt_private_key, algorithm=settings.JWT_ALGORITHM)


def decode_token(token: str, *, purpose: str = PURPOSE_ACCESS) -> dict:
    """Verify a JWT's signature + claims with the configured public key/algorithm.

    Enforces the expected ``purpose`` plus the configured issuer/audience, so a
    token minted for another purpose (or another deployment) is rejected even
    with a valid signature.

    Raises ``jwt.InvalidTokenError`` on any failure — bad signature, an expired
    token, a disallowed algorithm, or a purpose/issuer/audience mismatch.
    Because only ``settings.JWT_ALGORITHM`` is accepted, an HS256-signed token
    is rejected under RS256 (blocks the alg-confusion attack)."""
    payload = jwt.decode(
        token,
        settings.jwt_public_key,
        algorithms=[settings.JWT_ALGORITHM],
        issuer=settings.JWT_ISSUER,
        audience=settings.JWT_AUDIENCE,
    )
    if payload.get("purpose") != purpose:
        raise jwt.InvalidTokenError(f"wrong token purpose (expected {purpose!r})")
    return payload


def create_access_token(
    subject: Union[str, Any],
    role: str,
    school_id: str = None,
    expires_delta: timedelta = None,
    token_version: int = 0,
) -> str:
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return _sign(
        {
            "exp": expire,
            "iss": settings.JWT_ISSUER,
            "aud": settings.JWT_AUDIENCE,
            "sub": str(subject),
            "purpose": PURPOSE_ACCESS,
            "role": role,
            "school_id": str(school_id) if school_id else None,
            # Session generation: bumped on password change/reset (app code),
            # role/school change, and deactivation (DB trigger 0005, so even
            # direct operator changes kill outstanding tokens immediately).
            "tv": int(token_version),
        }
    )


def create_mfa_token(
    subject: Union[str, Any],
    school_id: Union[str, Any] = None,
    *,
    for_setup: bool = False,
    token_version: int,
    role: str,
) -> str:
    """Issue a short-lived token proving step-1 (password) succeeded but 2FA is still
    pending. Carries ``purpose='mfa'`` (or ``'mfa_setup'`` for first-enrollment
    tickets) so it can never be used as an access token — or replayed across
    the verify/setup steps — plus the step-1 school so step-2 can cross-check
    the account didn't move tenants.

    G01 lifecycle binding: the ticket also pins the step-1 session generation
    (``tv``) and role. Step-2 (/verify, /setup, /enable) re-reads both fresh
    and rejects on ANY drift — password reset/change, role/school change,
    deactivation, and MFA disable/re-enroll (all bump ``tv`` via app code or
    the 0005 trigger) kill in-flight tickets. Tickets minted before this
    binding carry no tv/role and fail closed (5-minute lifetime bounds the
    transition pain to one re-login)."""
    expire = datetime.utcnow() + timedelta(minutes=MFA_TOKEN_EXPIRE_MINUTES)
    return _sign(
        {
            "exp": expire,
            "iss": settings.JWT_ISSUER,
            "aud": settings.JWT_AUDIENCE,
            "sub": str(subject),
            "purpose": PURPOSE_MFA_SETUP if for_setup else PURPOSE_MFA,
            "school_id": str(school_id) if school_id else None,
            "tv": int(token_version),
            "role": str(role),
        }
    )


def verify_mfa_token_payload(token: str) -> Optional[dict]:
    """Return the full payload of a valid MFA *challenge* token, else ``None``
    (expired, tampered, wrong algorithm, access token, or setup ticket)."""
    try:
        return decode_token(token, purpose=PURPOSE_MFA)
    except JWTError:
        return None


def verify_mfa_setup_token_payload(token: str) -> Optional[dict]:
    """Return the full payload of a valid MFA *setup ticket*, else ``None``."""
    try:
        return decode_token(token, purpose=PURPOSE_MFA_SETUP)
    except JWTError:
        return None


def verify_mfa_token(token: str) -> Optional[str]:
    """Return the subject (user id) from a valid MFA token, else ``None``."""
    payload = verify_mfa_token_payload(token)
    return payload.get("sub") if payload else None
