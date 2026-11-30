"""ASGI adapter for :class:`tfdemo_common.auth.Authenticator` (FastAPI and Starlette apps).

    app.add_middleware(AuthMiddleware, authenticator=authenticator)

The validated context is stored in ``scope["tf_auth"]`` (read it with :func:`get_auth`). Errors are answered with a generic JSON body
``{"error": "<CODE>"}`` and never echo token content; the SPA reacts to ``STALE_AUTH`` by prompting for a fresh sign-in. The decision is
logged without the bearer value (route template, status, caller id).

The Function app (not ASGI) calls ``authenticator.authenticate(method, path, headers)`` directly and maps ``AuthError`` to a response.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Awaitable, Callable, MutableMapping

from .auth import AuthContext, AuthError, Authenticator
from .redact import log_auth_decision

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

_LOG = logging.getLogger("tfdemo.auth")


class AuthMiddleware:
    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]], authenticator: Authenticator, logger: logging.Logger | None = None) -> None:
        self._app = app
        self._auth = authenticator
        self._log = logger or _LOG

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "lifespan":
            await self._app(scope, receive, send)
            return
        if kind != "http":
            # websocket and anything else: no route allows it, so deny (fail closed)
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        method, path = scope["method"], scope["path"]
        loop = asyncio.get_running_loop()
        try:
            ctx: AuthContext = await loop.run_in_executor(None, self._auth.authenticate, method, path, headers)
        except AuthError as exc:
            route = self._auth.registry.match(method, path)
            log_auth_decision(self._log, route=route.path if route else "(unregistered)", status=exc.status, caller=None, reason=exc.code)
            await _respond(send, exc.status, exc.code)
            return
        except Exception:  # never let a validator bug turn into an allow
            self._log.exception("auth_internal_error")
            await _respond(send, 401, "INVALID_TOKEN")
            return

        log_auth_decision(self._log, route=ctx.route.path if ctx.route else "(public)", status=200, caller=ctx.caller_id)
        scope["tf_auth"] = ctx
        await self._app(scope, receive, send)


def get_auth(scope: Scope) -> AuthContext:
    """The context set by the middleware; a handler reached without it is a wiring bug, so this raises."""
    try:
        return scope["tf_auth"]
    except KeyError:
        raise RuntimeError("AuthMiddleware is not installed in front of this handler") from None


async def _respond(send: Send, status: int, code: str) -> None:
    body = json.dumps({"error": code}).encode("utf-8")
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"cache-control", b"no-store")]
    if status == 401:
        headers.append((b"www-authenticate", b'Bearer error="invalid_token"'))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
