import pytest
from fastapi import HTTPException

import app.utils.cloudinary as cu


def test_upload_file_uses_auto_resource_type(monkeypatch):
    """Regression: non-image docs (pdf/docx/xlsx/zip/txt) must not be forced through the
    image pipeline. upload_file must pass resource_type='auto' so Cloudinary stores them
    as 'raw' instead of rejecting them with 'Invalid image file'."""
    captured = {}

    def fake_upload(content, **kwargs):
        captured.update(kwargs)
        return {"secure_url": "https://res.cloudinary.com/x/raw/upload/v1/f/y.txt"}

    monkeypatch.setattr(cu.cloudinary.uploader, "upload", fake_upload)
    url = cu.upload_file(b"hello", folder="school_erp/test")
    assert url.endswith("y.txt")
    assert captured.get("resource_type") == "auto"
    assert captured.get("folder") == "school_erp/test"


def test_upload_private_uses_private_type_and_returns_key(monkeypatch):
    captured = {}

    def fake_upload(content, **kwargs):
        captured.update(kwargs)
        return {
            "public_id": "school_1/students/doc_abc",
            "format": "pdf",
            "secure_url": "https://res.cloudinary.com/x/private/upload/v1/doc",
        }

    monkeypatch.setattr(cu.cloudinary.uploader, "upload", fake_upload)
    key, url = cu.upload_private(b"%PDF-1.4", folder="school_1/students")
    assert captured.get("type") == "private"
    assert captured.get("resource_type") == "auto"
    assert key == "school_1/students/doc_abc.pdf"
    assert url.startswith("https://")


def test_signed_download_url_has_signature_and_expiry():
    # Pure offline HMAC with the configured (demo) secret — no network.
    url = cu.signed_download_url("school_1/students/doc_abc.pdf", expires_in=300)
    assert "doc_abc" in url  # public id (URL-encoded) is addressed
    assert "signature=" in url and "expires_at=" in url


def test_destroy_asset_best_effort(monkeypatch):
    assert cu.destroy_asset("") is False
    assert cu.destroy_asset(None) is False
    monkeypatch.setattr(cu.cloudinary.uploader, "destroy", lambda *a, **k: {"result": "ok"})
    assert cu.destroy_asset("folder/doc_abc.pdf") is True

    def boom(*a, **k):
        raise RuntimeError("network down")

    monkeypatch.setattr(cu.cloudinary.uploader, "destroy", boom)
    assert cu.destroy_asset("folder/doc_abc.pdf") is False  # never raises


def test_validate_upload_accepts_and_sanitizes():
    name, ext, _ = cu.validate_upload("../../etc/report.PDF", b"%PDF-1.4 body")
    assert ext == ".pdf"
    assert "/" not in name and ".." not in name
    name, ext, out = cu.validate_upload("notes.txt", b"plain text here")
    assert ext == ".txt"  # text formats: extension-only (no magic)
    assert out == b"plain text here"  # non-images pass through byte-identical


def test_validate_upload_rejects():
    with pytest.raises(HTTPException):
        cu.validate_upload("a.pdf", b"")
    with pytest.raises(HTTPException):
        cu.validate_upload("a.pdf", b"x" * (cu.MAX_DOC_BYTES + 1))
    with pytest.raises(HTTPException):
        cu.validate_upload("malware.exe", b"MZ")
    with pytest.raises(HTTPException):  # extension/content mismatch
        cu.validate_upload("fake.pdf", b"\x89PNG\r\n\x1a\n-not-a-pdf")
