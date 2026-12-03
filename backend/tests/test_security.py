from app.core.security import generate_random_password, get_password_hash, verify_password


def test_password_hash_roundtrip():
    h = get_password_hash("s3cret!")
    assert h != "s3cret!"  # never stored in plaintext
    assert verify_password("s3cret!", h)
    assert not verify_password("wrong", h)


def test_password_hash_is_salted():
    # bcrypt salts, so two hashes of the same password differ.
    assert get_password_hash("same") != get_password_hash("same")


def test_generate_random_password_length_and_charset():
    pw = generate_random_password(16)
    assert len(pw) == 16
    assert pw.isalnum()


def test_generate_random_password_is_random():
    assert generate_random_password() != generate_random_password()


def test_production_refuses_owner_db_fallback(monkeypatch):
    """In production there is no silent fallback to the RLS-bypassing owner
    connection: missing APP_DB_* credentials fail fast instead of running
    unisolated. (Non-production keeps the owner fallback for dev/CI.)"""
    import pytest

    from app.core.config import settings

    monkeypatch.setattr(settings, "APP_DB_USER", None)
    monkeypatch.setattr(settings, "APP_DB_PASSWORD", None)
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    with pytest.raises(RuntimeError, match="APP_DB_USER"):
        settings.app_database_uri
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    assert settings.app_database_uri == settings.async_database_uri  # owner fallback off-prod
