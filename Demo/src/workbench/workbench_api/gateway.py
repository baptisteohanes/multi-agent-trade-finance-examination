"""The outer ASGI app: security headers on every response, the authenticated ``/api`` and ``/healthz``, and the static SPA.

* ``/api/**`` and ``/healthz`` go to the FastAPI app, behind the ``tfdemo_common`` auth middleware (default deny).
* Every other GET or HEAD is the built SPA (``/``, ``/assets/**``) or ``/config.json`` (public sign-in values: tenant, client ID, scope; no secret). Nothing under ``/api`` is ever served from
  disk, a path with ``..``, a backslash, an empty segment or a NUL byte is a 404, and a resolved path outside the build folder is a 404.
* Same-origin only: there is no CORS middleware and no ``Access-Control-*`` header. The CSP allows scripts and styles from this origin only (no inline code), images from this origin and
  ``blob:`` (page images fetched with the bearer token), and the Entra sign-in host for token and sign-in requests (interfaces section 5, row ``workbench``).
"""

from __future__ import annotations

import json
import mimetypes
from pathlib import Path
from typing import Any, Awaitable, Callable, MutableMapping

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGI = Callable[[Scope, Receive, Send], Awaitable[None]]

LOGIN_HOST = "https://login.microsoftonline.com"
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' blob: data:",
    "font-src 'self'",
    f"connect-src 'self' {LOGIN_HOST}",
    f"frame-src {LOGIN_HOST}",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])
SECURITY_HEADERS = {
    b"content-security-policy": CSP.encode(),
    b"x-content-type-options": b"nosniff",
    b"referrer-policy": b"no-referrer",
    b"x-frame-options": b"DENY",
    b"permissions-policy": b"camera=(), microphone=(), geolocation=(), payment=()",
    b"cross-origin-resource-policy": b"same-origin",
}
_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".html": "text/html; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
          ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2", ".map": "application/json", ".txt": "text/plain; charset=utf-8"}


class SecurityHeaders:
    """Adds the security headers to every response of the inner app, and ``Cache-Control: no-store`` where the inner app did not choose a policy."""

    def __init__(self, app: ASGI) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def wrapped(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in SECURITY_HEADERS]
                names = {k.lower() for k, _ in headers}
                headers.extend(SECURITY_HEADERS.items())
                if b"cache-control" not in names:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self._app(scope, receive, wrapped)


class StaticSpa:
    def __init__(self, root: Path, spa_config: dict[str, str]) -> None:
        self._root = root
        self._config = json.dumps(spa_config, separators=(",", ":")).encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        method, path = scope["method"], scope["path"]
        if method not in ("GET", "HEAD"):
            await self._send(send, 405, b'{"error":"METHOD_NOT_ALLOWED"}', "application/json", head=False, extra=[(b"allow", b"GET, HEAD")])
            return
        head = method == "HEAD"
        if path == "/config.json":
            await self._send(send, 200, self._config, "application/json", head=head)
            return
        found = self._resolve(path)
        if found is None:
            await self._send(send, 404, b'{"error":"NOT_FOUND"}', "application/json", head=head)
            return
        body = found.read_bytes()
        content_type = _TYPES.get(found.suffix.lower()) or mimetypes.guess_type(found.name)[0] or "application/octet-stream"
        immutable = found.relative_to(self._root.resolve()).parts[:1] == ("assets",)
        cache = b"public, max-age=31536000, immutable" if immutable else b"no-cache"
        await self._send(send, 200, body, content_type, head=head, extra=[(b"cache-control", cache)])

    def _resolve(self, path: str) -> Path | None:
        if "\x00" in path or "\\" in path or not path.startswith("/") or path.startswith("/api"):
            return None
        rel = "index.html" if path in ("/", "/index.html") else path[1:]
        segments = rel.split("/")
        if any(s in ("", ".", "..") for s in segments):
            return None
        try:
            root = self._root.resolve()
            candidate = (root / rel).resolve()
            candidate.relative_to(root)
        except (OSError, ValueError):
            return None
        return candidate if candidate.is_file() else None

    @staticmethod
    async def _send(send: Send, status: int, body: bytes, content_type: str, *, head: bool, extra: list[tuple[bytes, bytes]] | None = None) -> None:
        headers = [(b"content-type", content_type.encode()), (b"content-length", str(len(body)).encode()), *(extra or [])]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if head else body})


class Gateway:
    """Routes a request to the authenticated API or to the static files. ``/api/...`` and ``/healthz`` never reach the static handler, and nothing else reaches the API."""

    def __init__(self, api: ASGI, static: ASGI) -> None:
        self.api, self.static = api, static

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.api(scope, receive, send)
            return
        if scope["type"] != "http":
            return
        path = scope["path"]
        if path == "/healthz" or path.startswith("/api/"):
            await self.api(scope, receive, send)
        else:
            await self.static(scope, receive, send)
