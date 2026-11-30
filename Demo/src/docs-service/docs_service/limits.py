"""Upload containment: type allow-list and size cap, applied BEFORE anything is stored or scanned.

The allow-list is PDF, PNG, JPEG and TIFF. The declared content type must be on the list AND the leading bytes must match the type
(a file that only claims to be a PDF is refused). Nothing here parses a file; it looks at the first bytes only.
"""

from __future__ import annotations

from dataclasses import dataclass

ALLOWED = {
    "application/pdf": (b"%PDF-",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/tiff": (b"II*\x00", b"MM\x00*"),
}
ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/x-tiff": "image/tiff", "application/x-pdf": "application/pdf"}


class IntakeRefused(Exception):
    """A file was refused before storage. ``status`` is the HTTP status, ``code`` a stable reason."""

    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(code if not detail else f"{code}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Checked:
    content_type: str
    size_bytes: int


def normalise_content_type(value: str | None) -> str:
    base = (value or "").split(";", 1)[0].strip().lower()
    return ALIASES.get(base, base)


def check_declared(content_type: str | None, content_length: int | None, max_bytes: int) -> str:
    """Early checks from headers only, before a single body byte is read."""
    ct = normalise_content_type(content_type)
    if ct not in ALLOWED:
        raise IntakeRefused(415, "UNSUPPORTED_TYPE", "allowed: PDF, PNG, JPEG, TIFF")
    if content_length is not None and content_length > max_bytes:
        raise IntakeRefused(413, "TOO_LARGE", f"limit {max_bytes} bytes")
    return ct


def check_content(data: bytes, content_type: str, max_bytes: int) -> Checked:
    """Checks on the bytes: size cap, non-empty, leading bytes agree with the declared type."""
    if content_type not in ALLOWED:
        raise IntakeRefused(415, "UNSUPPORTED_TYPE", "allowed: PDF, PNG, JPEG, TIFF")
    if len(data) == 0:
        raise IntakeRefused(400, "EMPTY_FILE")
    if len(data) > max_bytes:
        raise IntakeRefused(413, "TOO_LARGE", f"limit {max_bytes} bytes")
    if not any(data.startswith(sig) for sig in ALLOWED[content_type]):
        raise IntakeRefused(415, "TYPE_MISMATCH", "the file content does not match its declared type")
    return Checked(content_type, len(data))
