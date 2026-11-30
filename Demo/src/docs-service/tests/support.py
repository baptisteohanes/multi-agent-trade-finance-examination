"""Test doubles for docs-service. Fakes live here only: no production code path contains one.

* ``SqliteDocs``: an in-memory SQLite database with the ``doc`` tables (plus the ext/p06 columns) so the repository's portable SQL runs for real.
* ``MemoryBlobs``: the ``BlobStore`` protocol in memory.
* ``FakeDI`` / ``FakeShields``: record their calls; the real clients are tested separately against a fake HTTP session and a real local socket for clamd.
"""

from __future__ import annotations

import re
import socket
import sqlite3
import struct
import threading
import uuid
import zlib
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from docs_service.blob import BlobNotFound

NOW = 1_800_000_000.0
TENANT = str(uuid.uuid4())
PLATFORM_CLIENT = str(uuid.uuid4())
PLATFORM_URI = "api://tf-platform-demo"
WORKBENCH_CLIENT = str(uuid.uuid4())
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

PDF = b"%PDF-1.7\n%synthetic test file\n1 0 obj<<>>endobj\n%%EOF\n"
EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


def make_pdf(pages: int = 2, width: int = 612, height: int = 792) -> bytes:
    """A small valid PDF (xref computed) that PDFium renders: page n carries a black rectangle 2 x 1 inch whose lower-left corner is 1 inch from the page's lower-left."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{' '.join(f'{3 + 2 * i} 0 R' for i in range(pages))}] /Count {pages} >>"]
    for i in range(pages):
        content = "0 0 0 rg 72 72 144 72 re f"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] /Contents {4 + 2 * i} 0 R /Resources << >> >>")
        objs.append(f"<< /Length {len(content)} >>\nstream\n{content}\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    start = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    return out + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()


def make_png(width: int = 200, height: int = 100) -> bytes:
    import io

    from PIL import Image

    image = Image.new("RGB", (width, height), (255, 255, 255))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def make_tiff(frames: int = 2, width: int = 120, height: int = 80) -> bytes:
    import io

    from PIL import Image

    images = [Image.new("RGB", (width, height), (255 - 40 * i, 255, 255)) for i in range(frames)]
    out = io.BytesIO()
    images[0].save(out, format="TIFF", save_all=True, append_images=images[1:])
    return out.getvalue()


def app_token(role: str = "Svc.Workbench") -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": PLATFORM_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "idtyp": "app", "azp": str(uuid.uuid4())}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def user_token(role: str = "Examiner", aud: str | None = None) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": aud or WORKBENCH_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "scp": "access_as_user", "preferred_username": "u@example.test"}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


DDL = """
CREATE TABLE document (document_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, sha256 TEXT NOT NULL, blob_container TEXT NOT NULL, blob_name TEXT NOT NULL,
  declared_type TEXT NOT NULL, language_hint TEXT, content_type TEXT NOT NULL, size_bytes INTEGER NOT NULL, page_count INTEGER,
  malware_status TEXT NOT NULL DEFAULT 'pending', prompt_shield_status TEXT NOT NULL DEFAULT 'pending', layout_status TEXT NOT NULL DEFAULT 'pending',
  intake_source TEXT NOT NULL DEFAULT 'upload', created_at TEXT, created_by_oid TEXT, scanned_at TEXT, malware_signature TEXT, shield_detail TEXT, layout_error TEXT, analysed_at TEXT,
  UNIQUE (presentation_ref, sha256));
CREATE TABLE layout_page (document_id TEXT NOT NULL, page_number INTEGER NOT NULL, width REAL, height REAL, unit TEXT, layout_json TEXT NOT NULL, source_sha256 TEXT NOT NULL,
  PRIMARY KEY (document_id, page_number));
CREATE TABLE field_catalogue (catalogue_version TEXT NOT NULL, field_id TEXT NOT NULL, document_type TEXT NOT NULL, label TEXT NOT NULL, data_type TEXT NOT NULL,
  required INTEGER NOT NULL DEFAULT 0, definition_json TEXT, PRIMARY KEY (catalogue_version, field_id, document_type));
CREATE TABLE extraction_result (extraction_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, step_id TEXT NOT NULL, agent_version TEXT NOT NULL, catalogue_version TEXT NOT NULL,
  run_id TEXT, schema_valid INTEGER NOT NULL, status TEXT NOT NULL, result_sha256 TEXT NOT NULL, submitted_at TEXT, UNIQUE (presentation_ref, step_id));
CREATE TABLE extracted_field (extracted_field_id TEXT PRIMARY KEY, extraction_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, document_id TEXT NOT NULL, field_id TEXT NOT NULL,
  page_number INTEGER, value_text TEXT, original_text TEXT, translation_text TEXT, bbox_json TEXT, confidence REAL, reason_codes TEXT, review_status TEXT NOT NULL DEFAULT 'pending',
  reviewed_by_oid TEXT, reviewed_at TEXT, present INTEGER NOT NULL DEFAULT 1, value_type TEXT, currency TEXT, unit TEXT, calendar TEXT, transliteration TEXT);
CREATE TABLE field_review (review_id TEXT PRIMARY KEY, extracted_field_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, reviewer_oid TEXT NOT NULL, reviewer_upn TEXT NOT NULL,
  action TEXT NOT NULL, previous_value_sha256 TEXT, new_value TEXT, note TEXT, reviewed_at TEXT);
CREATE TABLE extraction_document (extraction_id TEXT NOT NULL, document_id TEXT NOT NULL, document_type TEXT NOT NULL, detected_type TEXT NOT NULL, status TEXT NOT NULL,
  schema_valid INTEGER NOT NULL, payload_sha256 TEXT NOT NULL, field_count INTEGER NOT NULL, error_count INTEGER NOT NULL, errors_json TEXT, notes TEXT, saved_at TEXT,
  PRIMARY KEY (extraction_id, document_id));
CREATE TABLE v_case_state (presentation_ref TEXT PRIMARY KEY, state TEXT NOT NULL, fields_locked INTEGER NOT NULL DEFAULT 0);
"""


class _Conn:
    """Shares one SQLite connection between repository calls; ``close`` is a no-op because the repository opens one connection per call."""

    def __init__(self, raw: sqlite3.Connection) -> None:
        self._raw = raw

    def cursor(self) -> Any:
        return _Cursor(self._raw.cursor())

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        pass


class _Cursor:
    """Maps the ``doc.`` schema prefix away (SQLite has no schemas; ``wf.v_case_state`` is a plain table named ``v_case_state``) and exposes the cursor API the repository uses."""

    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._cur = cur

    def execute(self, sql: str, params: Any = ()) -> "_Cursor":
        self._cur.execute(sql.replace("doc.", "").replace("wf.v_case_state", "v_case_state"), tuple(params))
        return self

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> Any:
        return self._cur.fetchall()

    def close(self) -> None:
        self._cur.close()

    @property
    def description(self) -> Any:
        return self._cur.description

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


class SqliteDocs:
    def __init__(self) -> None:
        raw = sqlite3.connect(":memory:", check_same_thread=False)
        raw.executescript(DDL)
        self.raw = raw
        self._lock = threading.Lock()

    def connect(self) -> _Conn:
        return _Conn(self.raw)


class MemoryBlobs:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], bytes] = {}
        self.metadata: dict[tuple[str, str], dict[str, str]] = {}
        self.puts: list[tuple[str, str]] = []

    def put(self, container: str, name: str, data: bytes, *, content_type: str, metadata: dict[str, str] | None = None, overwrite: bool = False) -> None:
        if (container, name) in self.data and not overwrite:
            raise FileExistsError(name)
        self.data[(container, name)] = data
        self.metadata[(container, name)] = dict(metadata or {})
        self.puts.append((container, name))

    def get(self, container: str, name: str) -> bytes:
        try:
            return self.data[(container, name)]
        except KeyError:
            raise BlobNotFound(f"{container}/{name}") from None

    def exists(self, container: str, name: str) -> bool:
        return (container, name) in self.data

    def size(self, container: str, name: str) -> int:
        return len(self.get(container, name))

    def set_metadata(self, container: str, name: str, metadata: dict[str, str]) -> None:
        self.metadata[(container, name)] = dict(metadata)


def di_result(pages: int = 2, text: str = "INVOICE 123") -> dict[str, Any]:
    """A Document Intelligence ``analyzeResult`` in the service's real shape (v4.0: pages, words, lines, tables, selection marks)."""
    out_pages, offset = [], 0
    for n in range(1, pages + 1):
        content = f"{text} page {n}"
        words = []
        for w_index, w in enumerate(content.split()):
            words.append({"content": w, "polygon": [10, 10, 20, 10, 20, 20, 10, 20], "confidence": 0.99 - 0.01 * w_index, "span": {"offset": offset + content.index(w), "length": len(w)}})
        out_pages.append({
            "pageNumber": n, "angle": 0, "width": 8.5, "height": 11, "unit": "inch",
            "words": words, "selectionMarks": [{"state": "selected", "polygon": [1, 1, 2, 1, 2, 2, 1, 2], "confidence": 0.9}],
            "lines": [{"content": content, "polygon": [10, 10, 100, 10, 100, 30, 10, 30], "spans": [{"offset": offset, "length": len(content)}]}],
        })
        offset += len(content) + 1
    return {"apiVersion": "2024-11-30", "modelId": "prebuilt-layout", "content": "x", "pages": out_pages,
            "tables": [{"rowCount": 1, "columnCount": 1, "boundingRegions": [{"pageNumber": 1, "polygon": [0, 0, 5, 0, 5, 5, 0, 5]}],
                        "cells": [{"rowIndex": 0, "columnIndex": 0, "content": "cell", "boundingRegions": [{"pageNumber": 1, "polygon": [0, 0, 5, 0, 5, 5, 0, 5]}]}]}]}


class FakeDI:
    def __init__(self, result: dict[str, Any] | None = None, fail: Exception | None = None) -> None:
        self.calls: list[tuple[int, str]] = []
        self.result = result or di_result()
        self.fail = fail

    def analyse_layout(self, data: bytes, content_type: str) -> dict[str, Any]:
        self.calls.append((len(data), content_type))
        if self.fail:
            raise self.fail
        return self.result


class FakeShields:
    def __init__(self, status: str = "clean") -> None:
        self.texts: list[str] = []
        self.status = status

    def check_document_text(self, text: str) -> Any:
        from docs_service.shields import ShieldResult

        self.texts.append(text)
        return ShieldResult(self.status, "" if self.status == "clean" else "attack detected in document text")


_PDF_OBJECT = re.compile(rb"\d+\s+\d+\s+obj\b(.*?)endobj", re.DOTALL)
# ClamAV's find_length reads "/Length 68 " as the start of an indirect reference ("68 0 R"); a length is trusted only when the digits are
# followed directly by a delimiter such as ">>" or "/" (quirk 2 in the dataset README).
_PDF_LENGTH = re.compile(rb"/Length\s+(\d+)(?![\d\s])")


def _pdf_stream_contents(data: bytes) -> list[bytes]:
    """The contents of the stream objects of a PDF (uncompressed, or /FlateDecode), the way the ClamAV 1.5.x PDF parser hands them to the scanner.

    Two quirks of the real parser are modelled, because they made the first two INT-1 fixtures scan clean on the live sidecar:

    1. the stream starts after the FIRST ``stream`` substring of the object (``pdf_parseobj``), even one inside the dictionary such as
       ``/Subtype /application#2Foctet-stream``; the part of the dictionary after that word becomes a prefix of the extracted data;
    2. ``/Length`` is honoured only when its digits are followed directly by ``>>`` or ``/`` and it lies before that ``stream`` word; otherwise the raw
       size up to ``endstream`` is extracted, including the newline before ``endstream``.
    """
    out = []
    for obj in _PDF_OBJECT.finditer(data):
        body = obj.group(1)
        at = body.find(b"stream")
        if at < 0:
            continue
        dictionary, rest = body[:at], body[at + len(b"stream"):]
        for eol in (b"\r\n", b"\n", b"\r"):                         # one end-of-line after the keyword is skipped
            if rest.startswith(eol):
                rest = rest[len(eol):]
                break
        end = rest.find(b"endstream")
        raw = rest if end < 0 else rest[:end]
        declared = _PDF_LENGTH.search(dictionary)
        if declared and int(declared.group(1)) <= len(raw):
            content = raw[: int(declared.group(1))]
        else:
            content = raw
        if b"/FlateDecode" in dictionary:
            try:
                content = zlib.decompress(content.rstrip(b"\r\n"))
            except zlib.error:
                continue
        out.append(content)
    return out


def is_eicar_to_clamav(data: bytes) -> bool:
    """The real ClamAV rule for the EICAR test string: it is detected when it is the WHOLE file (trailing whitespace allowed) or a file CONTAINED in a
    container (here: a stream of a PDF, which ClamAV's PDF parser extracts and scans on its own). It is NOT detected after an arbitrary prefix such as
    ``%PDF-1.4\\n`` + EICAR (Cisco-Talos/clamav issues 1277 and 1354)."""
    if data.rstrip() == EICAR:
        return True
    return data.startswith(b"%PDF-") and any(content == EICAR for content in _pdf_stream_contents(data))   # an extracted file must be exactly EICAR


def _pdf_with_embedded_object(object5: bytes) -> bytes:
    objs = [b"<< /Type /Catalog /Pages 2 0 R /Names << /EmbeddedFiles << /Names [(eicar.com) 4 0 R] >> >> >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << >> >>", b"<< /Type /Filespec /F (eicar.com) /EF << /F 5 0 R >> >>", object5]
    out = b"%PDF-1.7\n"
    for n, body in enumerate(objs, 1):
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    return out + b"trailer\n<< /Size 6 /Root 1 0 R >>\n%%EOF\n"


def eicar_in_pdf() -> bytes:
    """The INT-1 shape: a structured PDF carrying EICAR as an uncompressed embedded file stream that real ClamAV 1.5.x extracts as exactly 68 bytes
    (no ``stream`` word in the dictionary, ``/Length 68`` directly followed by ``>>``). What the dataset generator seeds."""
    return _pdf_with_embedded_object(b"<< /Type /EmbeddedFile /Params << /Size 68 >> /Length 68>>\nstream\n" + EICAR + b"\nendstream")


def eicar_in_pdf_missed_by_clamav() -> bytes:
    """The INT-1 shape of the failed live rerun (the 732-byte generator file also carried an xref): real ClamAV 1.5.5 scanned it clean (``stream`` inside
    ``/Subtype /application#2Foctet-stream``, and ``/Length 68 /Params`` read as an indirect reference)."""
    return _pdf_with_embedded_object(b"<< /Type /EmbeddedFile /Subtype /application#2Foctet-stream /Length 68 /Params << /Size 68 >> >>\nstream\n" + EICAR + b"\nendstream")


class FakeClam:
    """Detects the EICAR test string the way clamd does (see ``is_eicar_to_clamav``). ``unavailable`` simulates a daemon that cannot be reached."""

    def __init__(self, unavailable: bool = False) -> None:
        self.scans: list[int] = []
        self.unavailable = unavailable

    def scan(self, data: bytes) -> Any:
        from docs_service.clamav import ScanResult, ScanUnavailable

        if self.unavailable:
            raise ScanUnavailable("down")
        self.scans.append(len(data))
        return ScanResult("infected", "Eicar-Test-Signature") if is_eicar_to_clamav(data) else ScanResult("clean")

    def info(self) -> Any:
        from docs_service.clamav import EngineInfo

        return EngineInfo("ClamAV 1.4.2/27500/Fri Nov 14 08:21:03 2026", "Fri Nov 14 08:21:03 2026")


class FakeClamdServer:
    """A real TCP server that speaks the clamd INSTREAM / VERSION protocol, to test ``ClamdClient`` on a real socket."""

    def __init__(self, reply: bytes = b"stream: OK\0") -> None:
        self.reply = reply
        self.received = b""
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        conn, _ = self.sock.accept()
        with conn:
            buf = b""
            while True:
                part = conn.recv(65536)
                if not part:
                    break
                buf += part
                if buf.startswith(b"zVERSION\0"):
                    conn.sendall(b"ClamAV 1.4.2/27500/Fri Nov 14 08:21:03 2026\0")
                    break
                if buf.startswith(b"zINSTREAM\0") and buf.endswith(struct.pack("!I", 0)):
                    self.received = buf
                    conn.sendall(self.reply)
                    break
        self.sock.close()
