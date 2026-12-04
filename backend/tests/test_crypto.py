"""Unit tests for versioned PII encryption (no DB): key parsing, rotation
fallback, legacy formats, and fail-closed production behavior."""

import pytest
from cryptography.fernet import Fernet

from app.core.config import settings
from app.core.crypto import EncryptedString, parse_key_setting, validate_encryption_config

K1 = Fernet.generate_key().decode()
K2 = Fernet.generate_key().decode()
CODEC = EncryptedString()


def _set(monkeypatch, key, prev=None, env="development"):
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", prev)
    monkeypatch.setattr(settings, "ENVIRONMENT", env)


def test_versioned_roundtrip_and_format(monkeypatch):
    _set(monkeypatch, f"v7:{K1}")
    stored = CODEC.process_bind_param("123456789012", None)
    assert stored.startswith("v7$gAAAAA")
    assert CODEC.process_result_value(stored, None) == "123456789012"


def test_bare_key_means_v0(monkeypatch):
    _set(monkeypatch, K1)
    assert CODEC.process_bind_param("x", None).startswith("v0$")


def test_rotation_previous_key_reads_old_values(monkeypatch):
    _set(monkeypatch, f"v1:{K1}")
    old = CODEC.process_bind_param("secret", None)
    assert old.startswith("v1$")
    # Rotate: v2 current, v1 previous. Old rows still read; new rows use v2.
    _set(monkeypatch, f"v2:{K2}", prev=f"v1:{K1}")
    assert CODEC.process_result_value(old, None) == "secret"
    assert CODEC.process_bind_param("new", None).startswith("v2$")
    # Dropping the previous key too early breaks old rows loudly (never garbage).
    _set(monkeypatch, f"v2:{K2}")
    with pytest.raises(ValueError, match="no configured key"):
        CODEC.process_result_value(old, None)


def test_legacy_bare_fernet_token_reads(monkeypatch):
    _set(monkeypatch, f"v3:{K1}")
    legacy = Fernet(K1.encode()).encrypt(b"plain-id").decode()
    assert legacy.startswith("gAAAAA") and "$" not in legacy
    assert CODEC.process_result_value(legacy, None) == "plain-id"


def test_legacy_plaintext_dev_ok_prod_refused(monkeypatch):
    _set(monkeypatch, f"v1:{K1}", env="development")
    assert CODEC.process_result_value("plaintext-id", None) == "plaintext-id"
    _set(monkeypatch, f"v1:{K1}", env="production")
    with pytest.raises(ValueError, match="Legacy plaintext"):
        CODEC.process_result_value("plaintext-id", None)


def test_undecryptable_ciphertext_raises(monkeypatch):
    _set(monkeypatch, f"v1:{K1}")
    other = Fernet(K2.encode()).encrypt(b"x").decode()
    with pytest.raises(ValueError, match="no configured key"):
        CODEC.process_result_value(f"v9${other}", None)  # unknown kid
    with pytest.raises(ValueError, match="no configured key"):
        CODEC.process_result_value(other, None)  # wrong key, bare token


def test_no_key_dev_plaintext_prod_raises(monkeypatch):
    _set(monkeypatch, None, env="development")
    assert CODEC.process_bind_param("x", None) == "x"
    assert CODEC.process_result_value("x", None) == "x"
    _set(monkeypatch, None, env="production")
    with pytest.raises(RuntimeError, match="PII_ENCRYPTION_KEY is required"):
        CODEC.process_bind_param("x", None)
    with pytest.raises(RuntimeError, match="PII_ENCRYPTION_KEY is required"):
        validate_encryption_config()


def test_malformed_key_settings_rejected():
    with pytest.raises(RuntimeError, match="PII_ENCRYPTION_KEY"):
        parse_key_setting("not-a-key", "PII_ENCRYPTION_KEY")
    with pytest.raises(RuntimeError, match="key id"):
        parse_key_setting("bad kid!:AAAA", "PII_ENCRYPTION_KEY")


def test_none_passthrough(monkeypatch):
    _set(monkeypatch, f"v1:{K1}")
    assert CODEC.process_bind_param(None, None) is None
    assert CODEC.process_result_value(None, None) is None
