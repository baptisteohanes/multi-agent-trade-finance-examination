"""Errors and request-containment helpers shared by the handlers."""

from __future__ import annotations

from typing import Any

from fastapi import Request

ALLOWED_UPLOAD = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/tiff": (b"II*\x00", b"MM\x00*"),
}
ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/x-tiff": "image/tiff", "application/x-pdf": "application/pdf"}


class ApiError(Exception):
    """An answer the handler decided on. ``code`` is a fixed machine-readable reason (the SPA maps it to a message); ``detail`` is a short inert text and never carries document text or a token."""

    def __init__(self, status: int, code: str, detail: str = "", **extra: Any) -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code, self.detail, self.extra = status, code, detail, extra


def normalise_content_type(value: str | None) -> str:
    base = (value or "").split(";", 1)[0].strip().lower()
    return ALIASES.get(base, base)


def check_declared(content_type: str | None, content_length: int | None, max_bytes: int) -> str:
    """Header-only checks before a body byte is read: PDF, PNG, JPEG or TIFF, and the size cap (the server of the document service enforces both again before the malware scan)."""
    ct = normalise_content_type(content_type)
    if ct not in ALLOWED_UPLOAD:
        raise ApiError(415, "UNSUPPORTED_TYPE", "allowed: PDF, PNG, JPEG, TIFF")
    if content_length is not None and content_length > max_bytes:
        raise ApiError(413, "TOO_LARGE", f"limit {max_bytes} bytes")
    return ct


def check_content(data: bytes, content_type: str) -> None:
    if not data:
        raise ApiError(400, "EMPTY_FILE")
    if not any(data.startswith(sig) for sig in ALLOWED_UPLOAD[content_type]):
        raise ApiError(415, "TYPE_MISMATCH", "the file content does not match its declared type")


async def read_capped(request: Request, cap: int) -> bytes:
    """The request body, cut off at ``cap`` bytes (413) so an oversized upload never sits in memory."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > cap:
            raise ApiError(413, "TOO_LARGE", f"limit {cap} bytes")
        chunks.append(chunk)
    return b"".join(chunks)
