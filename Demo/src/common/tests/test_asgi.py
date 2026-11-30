"""ASGI adapter: the middleware answers before any handler runs and never leaks token content."""

from __future__ import annotations

import asyncio
import json
import logging

from conftest import bearer

from tfdemo_common.asgi import AuthMiddleware, get_auth


def run(middleware, method, path, headers=None, scope_type="http"):
    sent, calls = [], []

    async def app(scope, receive, send):
        calls.append(scope)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    scope = {"type": scope_type, "method": method, "path": path, "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]}
    asyncio.run(AuthMiddleware(app, middleware)(scope, receive, send))
    start = next((m for m in sent if m["type"] in ("http.response.start", "websocket.close")), None)
    body = next((m for m in sent if m["type"] == "http.response.body"), {"body": b""})["body"]
    return start, body, calls


def test_allowed_request_reaches_the_handler_with_the_context(authenticator, entra):
    start, _, calls = run(authenticator, "GET", "/api/replay/TF-1", bearer(entra.make(roles=("Auditor.ReadOnly",))))
    assert start["status"] == 200 and len(calls) == 1
    ctx = get_auth(calls[0])
    assert "Auditor.ReadOnly" in ctx.roles and ctx.route.path == "/api/replay/{ref}"


def test_missing_token_is_401_with_a_challenge_and_no_handler_call(authenticator):
    start, body, calls = run(authenticator, "GET", "/api/me")
    assert start["status"] == 401 and calls == []
    assert (b"www-authenticate", b'Bearer error="invalid_token"') in start["headers"]
    assert json.loads(body) == {"error": "MISSING_TOKEN"}


def test_wrong_role_is_403_and_unlisted_route_is_403(authenticator, entra):
    token = entra.make(roles=("RelationshipManager",))
    start, body, calls = run(authenticator, "GET", "/api/replay/TF-1", bearer(token))
    assert (start["status"], json.loads(body)) == (403, {"error": "ROLE_NOT_ALLOWED"}) and calls == []
    start, body, _ = run(authenticator, "GET", "/api/unlisted", bearer(token))
    assert (start["status"], json.loads(body)) == (403, {"error": "ROUTE_NOT_REGISTERED"})
    assert token.encode() not in body


def test_stale_auth_code_reaches_the_client_so_the_spa_can_reprompt(authenticator, entra):
    token = entra.make(roles=("Examiner",), auth_time_ago=3000)
    start, body, _ = run(authenticator, "POST", "/api/presentations/TF-1/gates/G1/sign", bearer(token))
    assert (start["status"], json.loads(body)) == (403, {"error": "STALE_AUTH"})


def test_health_is_anonymous(authenticator):
    start, _, calls = run(authenticator, "GET", "/healthz")
    assert start["status"] == 200 and get_auth(calls[0]).anonymous


def test_websocket_is_denied(authenticator):
    start, _, calls = run(authenticator, "GET", "/api/me", scope_type="websocket")
    assert start["type"] == "websocket.close" and calls == []


def test_decisions_are_logged_without_the_bearer_value(authenticator, entra, caplog):
    token = entra.make(roles=("Auditor.ReadOnly",))
    with caplog.at_level(logging.INFO, logger="tfdemo.auth"):
        run(authenticator, "GET", "/api/replay/TF-1", bearer(token))
        run(authenticator, "GET", "/api/replay/TF-1", bearer(entra.make(roles=("RelationshipManager",))))
    text = caplog.text
    assert "auth_decision" in text and token not in text
    statuses = [r.__dict__["fields"]["status"] for r in caplog.records if r.getMessage() == "auth_decision"]
    assert statuses == [200, 403]


def test_a_validator_bug_never_becomes_an_allow(registry, entra):
    class Broken:
        registry = None

        def authenticate(self, *args):
            raise RuntimeError("boom")

    broken = Broken()
    broken.registry = registry
    start, body, calls = run(broken, "GET", "/api/me", bearer(entra.make(roles=("Examiner",))))
    assert start["status"] == 401 and calls == []
