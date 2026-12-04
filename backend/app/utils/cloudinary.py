"""File storage on Cloudinary: public assets + private documents.

Two tiers:
  * PUBLIC (school logos, gallery art): plain ``upload_file`` URLs. Anyone with
    the URL can fetch — used only for assets that are meant to be public
    (the login page shows the logo unauthenticated).
  * PRIVATE (student/staff documents, resource attachments): ``upload_private``
    stores with ``type='private'`` and returns a ``storage_key``
    (``<public_id>.<ext>``). Reads go through the download helpers, which mint
    short-lived HMAC-signed URLs (default 5 minutes) AFTER the endpoint has
    verified tenant + object ownership. Raw Cloudinary URLs are never
    returned for private assets, so a leaked link dies within minutes.

All uploads are validated centrally (``validate_upload``): non-empty, size
cap, extension allowlist, magic-byte content sniff, sanitized filename.
``destroy_asset`` removes replaced/deleted files best-effort (never raises).
"""

import os
import re
import time
import uuid

import cloudinary
import cloudinary.uploader
from cloudinary.utils import private_download_url
from fastapi import HTTPException, status

from app.core.config import settings

cloudinary.config(
    cloud_name=settings.CLOUDINARY_CLOUD_NAME,
    api_key=settings.CLOUDINARY_API_KEY,
    api_secret=settings.CLOUDINARY_API_SECRET,
)

MAX_DOC_BYTES = 15 * 1024 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_CSV_BYTES = 5 * 1024 * 1024
ALLOWED_DOC_EXTENSIONS = frozenset(
    {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".csv", ".zip"}
)
ALLOWED_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"})
ALLOWED_RESOURCE_EXTENSIONS = ALLOWED_DOC_EXTENSIONS | ALLOWED_IMAGE_EXTENSIONS | {".mp4"}

# Magic-byte prefixes per extension (content sniffing — extensions alone lie).
_MAGIC = {
    ".pdf": [b"%PDF"],
    ".png": [b"\x89PNG\r\n\x1a\n"],
    ".jpg": [b"\xff\xd8\xff"],
    ".jpeg": [b"\xff\xd8\xff"],
    ".gif": [b"GIF87a", b"GIF89a"],
    ".zip": [b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"],
}

# HTML/script openers rejected inside text-ish uploads (txt/csv have no magic
# of their own, so a trivial polyglot check beats nothing). Case-insensitive,
# leading whitespace/BOM tolerated.
_HTML_OPENER_RE = re.compile(
    rb"^\s*(?:\xef\xbb\xbf)?\s*<(?:!doctype\s+html|html|script|svg)\b", re.IGNORECASE
)


def _magic_ok(ext: str, content: bytes) -> bool:
    """True when content matches the extension's magic. WebP requires the full
    RIFF....WEBP header (RIFF alone also matches AVI/WAV); MP4 requires the
    ftyp box at offset 4 with ANY box size (fixed-size lists miss valid files
    and invite bypasses); txt/csv reject HTML openers (S01-L4)."""
    if ext == ".webp":
        return content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    if ext == ".mp4":
        return len(content) >= 8 and content[4:8] == b"ftyp"
    if ext in (".txt", ".csv"):
        return _HTML_OPENER_RE.match(content) is None
    prefixes = _MAGIC.get(ext)
    if prefixes is None:
        return True  # no rule (e.g. svg) — extension-only
    return any(content.startswith(p) for p in prefixes)


_MAGIC[".doc"] = _MAGIC[".xls"] = _MAGIC[".ppt"] = [b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"]
_MAGIC[".docx"] = _MAGIC[".xlsx"] = _MAGIC[".pptx"] = _MAGIC[".zip"]
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


async def read_bounded_upload(file, max_bytes: int) -> bytes:
    """Read an upload bounding memory to the cap: reads one byte past
    ``max_bytes`` and rejects with 400 instead of buffering gigabytes.
    Backstops the global Content-Length middleware for chunked bodies
    that declare no length (S01-H3)."""
    content = await file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=400, detail=f"File too large (max {max_bytes // (1024 * 1024)} MB)."
        )
    return content


def sanitize_filename(filename: str) -> str:
    """Strip directories and unsafe characters for download disposition."""
    base = os.path.basename(filename or "file")
    base = _SAFE_NAME_RE.sub("_", base).strip("._") or "file"
    return base[:120]


def validate_upload(
    filename: str,
    content: bytes,
    *,
    allowed_exts=ALLOWED_DOC_EXTENSIONS,
    max_bytes: int = MAX_DOC_BYTES,
) -> tuple:
    """Validate an upload; return (safe_filename, ext). Raises 400 otherwise."""
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=400, detail=f"File too large (max {max_bytes // (1024 * 1024)} MB)."
        )
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in allowed_exts:
        raise HTTPException(status_code=400, detail=f"Unsupported file type '{ext}'.")
    if not _magic_ok(ext, content):
        raise HTTPException(status_code=400, detail="File content does not match its extension.")
    return sanitize_filename(filename), ext


def _upload_options(**extra):
    opts = dict(extra)
    if settings.CLOUDINARY_MODERATION:
        # Cloudinary moderation add-on (e.g. VirusTotal/MetaDefender) when the
        # deployment configures one; see deploy docs.
        opts["moderation"] = settings.CLOUDINARY_MODERATION
    return opts


def upload_file(file_content: bytes, folder: str = "school_erp") -> str:
    """
    Upload a PUBLIC asset and return its secure URL. ``resource_type="auto"`` lets
    Cloudinary detect the type, so non-image documents are stored as ``raw``.
    Use only for intentionally-public assets (logos); documents go private.
    """
    try:
        response = cloudinary.uploader.upload(
            file_content, folder=folder, resource_type="auto", **_upload_options()
        )
        return response.get("secure_url")
    except Exception as e:
        # Fail loudly instead of persisting a fake URL that looks valid.
        print(f"Cloudinary upload failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="File upload failed. The file may be unsupported or corrupt, "
            "or the storage service is unavailable.",
        )


def upload_private(file_content: bytes, folder: str) -> tuple:
    """Upload a PRIVATE document (``type='private'`` — no unsigned delivery) and
    return ``(storage_key, delivery_hint_url)``. ``storage_key`` is
    ``<public_id>.<ext>``; persist it and serve downloads via
    ``private_download_url`` after ownership checks."""
    public_id = f"doc_{uuid.uuid4().hex}"
    try:
        response = cloudinary.uploader.upload(
            file_content,
            folder=folder,
            public_id=public_id,
            resource_type="auto",
            type="private",
            **_upload_options(),
        )
    except Exception as e:
        print(f"Cloudinary private upload failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="File upload failed. The file may be unsupported or corrupt, "
            "or the storage service is unavailable.",
        )
    ext = (response.get("format") or "").lower()
    storage_key = f"{response.get('public_id')}.{ext}" if ext else response.get("public_id")
    return storage_key, response.get("secure_url")


def signed_download_url(storage_key: str, expires_in: int = 300) -> str:
    """Mint a short-lived signed download URL for a private ``storage_key``.
    Pure local HMAC — no network. Call only after ownership checks."""
    if "." in storage_key:
        public_id, fmt = storage_key.rsplit(".", 1)
    else:
        public_id, fmt = storage_key, ""
    return private_download_url(
        public_id, fmt, attachment=True, expires_at=int(time.time()) + expires_in
    )


def destroy_asset(storage_key: str) -> bool:
    """Best-effort removal of a private asset (replaced/deleted files). Never
    raises — returns False when the backend call fails or no key is stored."""
    if not storage_key:
        return False
    public_id = storage_key.rsplit(".", 1)[0]
    try:
        res = cloudinary.uploader.destroy(public_id, invalidate=True, type="private")
        return (res or {}).get("result") == "ok"
    except Exception as e:  # noqa: BLE001 — best effort, logged
        print(f"Cloudinary destroy failed for {public_id}: {e}")
        return False
