"""HTTP: one small transport interface (real: ``urllib``; tests: fakes), and the client that adds the runner's limits.

The client caps concurrent requests, retries 429 and 5xx with exponential backoff and jitter (honouring ``Retry-After``), never retries a
non-idempotent request after the server may have processed it, never relaxes TLS and never logs a body.
"""

from __future__ import annotations

import json
import random
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from .util import Clock, backoff_delays


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    elapsed_ms: int = 0
    error: str | None = None                    # transport-level failure (no HTTP answer): status is then 0

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        if not self.body:
            return None
        try:
            return json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def header(self, name: str) -> str | None:
        low = name.lower()
        for k, v in self.headers.items():
            if k.lower() == low:
                return v
        return None

    @property
    def code(self) -> str | None:
        """The stable machine code of an error answer (``{"error": "CODE"}`` or ``{"code": ...}``), else ``None``."""
        data = self.json()
        if isinstance(data, dict):
            for key in ("error", "code", "reason"):
                v = data.get(key)
                if isinstance(v, str):
                    return v
                if isinstance(v, dict) and isinstance(v.get("code"), str):
                    return v["code"]
        return None


class Transport(Protocol):
    def request(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float) -> Response: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any, **k: Any) -> None:            # an API call never follows a redirect (a redirect would carry the bearer token elsewhere)
        return None


class UrllibTransport:
    """Real transport. TLS verification stays on (default context); no redirects; the body is returned as bytes and never logged."""

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))

    def request(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float) -> Response:
        req = urllib.request.Request(url, data=body, method=method.upper(), headers=dict(headers))
        t0 = time.monotonic()
        try:
            with self._opener.open(req, timeout=timeout) as r:
                data = r.read()
                return Response(r.status, {k: v for k, v in r.headers.items()}, data, int((time.monotonic() - t0) * 1000))
        except urllib.error.HTTPError as e:
            try:
                data = e.read()
            except Exception:  # noqa: BLE001
                data = b""
            return Response(e.code, {k: v for k, v in e.headers.items()}, data, int((time.monotonic() - t0) * 1000))
        except (urllib.error.URLError, socket.timeout, TimeoutError, ssl.SSLError, ConnectionError, OSError) as e:
            return Response(0, {}, b"", int((time.monotonic() - t0) * 1000), error=type(getattr(e, "reason", e)).__name__)


@dataclass
class RetryPolicy:
    max_attempts: int = 6
    base_seconds: float = 1.0
    cap_seconds: float = 30.0
    retry_statuses: tuple[int, ...] = (429, 500, 502, 503, 504)


@dataclass
class Stats:
    requests: int = 0
    retries: int = 0
    throttled_429: int = 0
    transport_errors: int = 0
    max_in_flight: int = 0


class ApiClient:
    """``request(...)`` returns a :class:`Response` (never raises on an HTTP error status). Bearer tokens are added here and nowhere else."""

    def __init__(self, transport: Transport, *, max_concurrency: int = 4, retry: RetryPolicy | None = None, clock: Clock | None = None,
                 rng: random.Random | None = None, timeout: float = 120.0) -> None:
        self._t = transport
        self._sem = threading.BoundedSemaphore(max(1, max_concurrency))
        self._retry = retry or RetryPolicy()
        self._clock = clock or Clock()
        self._rng = rng or random.Random()
        self._timeout = timeout
        self._lock = threading.Lock()
        self._in_flight = 0
        self.stats = Stats()

    def request(self, method: str, url: str, *, token: str | None = None, json_body: Any = None, raw: bytes | None = None, content_type: str | None = None,
                headers: Mapping[str, str] | None = None, retry_5xx: bool | None = None, timeout: float | None = None) -> Response:
        method = method.upper()
        h: dict[str, str] = {"Accept": "application/json", "User-Agent": "cs22-demo-e2e"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        body: bytes | None = None
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            h["Content-Type"] = "application/json"
        elif raw is not None:
            body = raw
            if content_type:
                h["Content-Type"] = content_type
        if headers:
            h.update(headers)
        idempotent = method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS")
        allow_5xx = idempotent if retry_5xx is None else retry_5xx
        delays = backoff_delays(self._retry.max_attempts, base=self._retry.base_seconds, cap=self._retry.cap_seconds, rng=self._rng)
        last: Response | None = None
        for attempt in range(self._retry.max_attempts):
            with self._sem:
                with self._lock:
                    self._in_flight += 1
                    self.stats.requests += 1
                    self.stats.max_in_flight = max(self.stats.max_in_flight, self._in_flight)
                try:
                    last = self._t.request(method, url, h, body, timeout or self._timeout)
                finally:
                    with self._lock:
                        self._in_flight -= 1
            if last.status == 0:                                          # no answer: nothing was processed (connect/TLS failure) or unknown (timeout)
                with self._lock:
                    self.stats.transport_errors += 1
                if not (idempotent or last.error in ("gaierror", "ConnectionRefusedError", "SSLError")):
                    break
            elif last.status == 429:
                with self._lock:
                    self.stats.throttled_429 += 1
            elif last.status in self._retry.retry_statuses:
                if last.status != 429 and not allow_5xx:
                    break
            else:
                break
            if attempt == self._retry.max_attempts - 1:
                break
            wait = delays[attempt]
            ra = last.header("Retry-After")
            if ra and ra.strip().isdigit():
                wait = max(wait, min(float(ra), self._retry.cap_seconds * 2))
            with self._lock:
                self.stats.retries += 1
            self._clock.sleep(wait)
        assert last is not None
        return last
