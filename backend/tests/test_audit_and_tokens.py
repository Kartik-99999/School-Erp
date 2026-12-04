import hashlib

from app.api.v1.endpoints.auth import _hash_token
from app.crud.crud_audit import _content_hash


def _h(
    school="s",
    user="u",
    email="e@x.com",
    role="Student",
    action="auth.login",
    etype="User",
    eid="e",
    summary="summary",
    ip="1.2.3.4",
    req="r",
):
    return _content_hash(school, user, email, role, action, etype, eid, summary, ip, req)


def test_content_hash_deterministic():
    a, b = _h(), _h()
    assert a == b
    assert len(a) == 64 or a.startswith("h1$")  # legacy hex, or keyed tag with a key set


def test_content_hash_detects_tampering():
    base = _h()
    assert base != _h(action="auth.logout")
    assert base != _h(summary="edited")
    assert base != _h(email="attacker@x.com")
    assert base != _h(role="Super Admin")
    assert base != _h(ip="9.9.9.9")


def test_content_hash_handles_none_fields():
    tag = _content_hash(None, None, None, None, "x", None, None, None, None, None)
    assert len(tag) == 64 or tag.startswith("h1$")


def test_hash_token_is_sha256():
    assert _hash_token("abc") == hashlib.sha256(b"abc").hexdigest()
    assert len(_hash_token("abc")) == 64


def test_hash_token_distinct_inputs_distinct_hashes():
    assert _hash_token("token-a") != _hash_token("token-b")
