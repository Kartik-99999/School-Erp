import secrets
import string

from passlib.context import CryptContext

from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def validate_password_policy(password) -> str:
    """Enforce the central password policy everywhere a password is set
    (signup, self-service change, admin reset, reset-confirm). Returns the
    password unchanged; raises ValueError otherwise (callers map to 400)."""
    lo, hi = settings.PASSWORD_MIN_LENGTH, settings.PASSWORD_MAX_LENGTH
    if not password or not (lo <= len(password) <= hi):
        raise ValueError(f"Password must be between {lo} and {hi} characters.")
    if len(password.encode("utf-8")) > 72:  # bcrypt hard limit (bytes, not chars)
        raise ValueError("Password is too long (72-byte bcrypt limit).")
    return password


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


# Async wrappers: bcrypt costs ~200ms of pure CPU, which blocks the event loop
# and serializes concurrent logins (measured: a 20-login burst took the same
# wall time as 20 sequential logins). Request paths MUST use these; the sync
# versions remain for scripts, seeds, and tests.
async def averify_password(plain_password: str, hashed_password: str) -> bool:
    import anyio.to_thread

    return await anyio.to_thread.run_sync(verify_password, plain_password, hashed_password)


async def aget_password_hash(password: str) -> str:
    import anyio.to_thread

    return await anyio.to_thread.run_sync(get_password_hash, password)


def generate_random_password(length: int = 8) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for i in range(length))
