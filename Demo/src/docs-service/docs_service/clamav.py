"""ClamAV client: the clamd ``INSTREAM`` protocol over TCP to the sidecar (real malware scan).

The sidecar image has its signatures baked in at build time (imported into ACR by the postprovision hook; no ``freshclam`` at start), so the
signature date ``VERSION`` reports equals the image build date: that is exposed on ``GET /docs/scan/status`` for the README freshness label.
A scan that cannot be completed is ``error`` (fail closed: the document is never parsed or sent to an agent).
"""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass
from typing import Callable

CHUNK = 64 * 1024
CLEAN, INFECTED, ERROR = "clean", "infected", "error"


class ScanUnavailable(RuntimeError):
    """The daemon could not be reached or answered something unusable."""


@dataclass(frozen=True)
class ScanResult:
    status: str                  # clean | infected | error
    signature: str | None = None  # name of the signature that matched (infected only), for the examiner queue


@dataclass(frozen=True)
class EngineInfo:
    version: str                 # as printed by clamd, e.g. ``ClamAV 1.4.2/27500/Fri Nov 14 08:21:03 2026``
    signature_date: str | None   # the last field of VERSION when present


def parse_reply(reply: str) -> ScanResult:
    """``stream: OK`` -> clean; ``stream: <sig> FOUND`` -> infected; anything else (``ERROR``, size limit exceeded, garbage) -> error."""
    text = reply.rstrip("\x00\n ").strip()
    if text.endswith(" OK"):
        return ScanResult(CLEAN)
    if text.endswith(" FOUND"):
        name = text[: -len(" FOUND")]
        name = name.split(":", 1)[1].strip() if ":" in name else name.strip()
        return ScanResult(INFECTED, name[:128] or "unknown")
    return ScanResult(ERROR)


class ClamdClient:
    def __init__(self, host: str, port: int, *, timeout_seconds: float = 120.0, connect: Callable[[tuple[str, int], float], socket.socket] | None = None) -> None:
        self._addr = (host, port)
        self._timeout = timeout_seconds
        self._connect = connect or (lambda addr, timeout: socket.create_connection(addr, timeout=timeout))

    def _open(self) -> socket.socket:
        try:
            return self._connect(self._addr, self._timeout)
        except OSError as exc:
            raise ScanUnavailable(f"clamd not reachable: {type(exc).__name__}") from exc

    def scan(self, data: bytes) -> ScanResult:
        """Stream the bytes to clamd. Never raises for a scan outcome; raises :class:`ScanUnavailable` when the daemon cannot be used."""
        sock = self._open()
        try:
            sock.sendall(b"zINSTREAM\0")
            for offset in range(0, len(data), CHUNK):
                chunk = data[offset: offset + CHUNK]
                sock.sendall(struct.pack("!I", len(chunk)) + chunk)
            sock.sendall(struct.pack("!I", 0))
            return parse_reply(self._read_reply(sock))
        except OSError as exc:
            raise ScanUnavailable(f"clamd connection failed: {type(exc).__name__}") from exc
        finally:
            sock.close()

    def info(self) -> EngineInfo:
        sock = self._open()
        try:
            sock.sendall(b"zVERSION\0")
            text = self._read_reply(sock).rstrip("\x00\n ")
        except OSError as exc:
            raise ScanUnavailable(f"clamd connection failed: {type(exc).__name__}") from exc
        finally:
            sock.close()
        parts = text.split("/", 2)
        return EngineInfo(version=text[:200], signature_date=parts[2].strip()[:64] if len(parts) == 3 else None)

    @staticmethod
    def _read_reply(sock: socket.socket) -> str:
        buf = b""
        while len(buf) < 4096:
            part = sock.recv(1024)
            if not part:
                break
            buf += part
            if b"\0" in part or b"\n" in part:
                break
        if not buf:
            raise ScanUnavailable("clamd closed the connection without a reply")
        return buf.decode("utf-8", errors="replace")
