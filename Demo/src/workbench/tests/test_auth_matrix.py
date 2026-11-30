"""Auth matrix: every route of the registry, every persona, plus token-validation failures and the default-deny edge. 401 = no or invalid token; 403 = valid token, wrong role, wrong token
type or an unregistered route; step-up routes refuse an old ``auth_time`` with 403 ``STALE_AUTH``."""

from __future__ import annotations

import re
import uuid

import pytest

import support
from workbench_api import roles as R
from workbench_api.routes import ROUTES, build_registry

GUID = "11111111-1111-4111-8111-111111111111"
SAMPLE = {"ref": "PRS-1", "document_id": GUID, "page": "1", "field_id": GUID, "finding_id": "F1", "agent": "extraction", "instruction_id": "PAY-1", "list_name": "SYN-LIST"}


def concrete(path: str) -> str:
    path = path.replace("**", "credits")
    return re.sub(r"\{(\w+)\}", lambda m: SAMPLE[m.group(1)], path)


ROUTE_PARAMS = [pytest.param(r, id=f"{r.method} {r.path}") for r in ROUTES]


def call(env, spec, token=None, **kw):
    headers = support.bearer(token) if token else {}
    body = {"json": {}} if spec.method in ("POST", "PUT") else {}
    return env.client.request(spec.method, concrete(spec.path), headers=headers, **body, **kw)


def test_registry_and_handlers_agree(env):
    """The registry is the executable authority: every FastAPI route is registered, and every registered route is implemented."""
    api = env.client.app._app.api                                    # SecurityHeaders -> Gateway -> FastAPI
    implemented = {(m, r.path) for r in api.routes if hasattr(r, "methods") for m in r.methods if m not in ("HEAD", "OPTIONS")}
    implemented.discard(("GET", "/healthz"))
    def norm_registered(path: str) -> str:
        path = re.sub(r"/gates/(G1|G2|G3|G4|HSA)/sign$", "/gates/{gate}/sign", path)
        return re.sub(r"/console/(tf|cbs|aml|pay|scr)/\*\*$", "/console/{service}/{rest:path}", path)

    registered = {(s.method, norm_registered(s.path)) for s in ROUTES}
    assert implemented == registered, implemented ^ registered


def test_every_route_is_a_user_route_with_a_non_empty_allow_list():
    for route in build_registry():
        if route.path == "/healthz":
            assert route.token_type == "public"
            continue
        assert route.token_type == "user" and route.allowed_roles, route.path
        assert not route.forwarded_user_roles
    assert [r.path for r in build_registry() if r.token_type == "public"] == ["/healthz"]


@pytest.mark.parametrize("spec", ROUTE_PARAMS)
def test_no_token_is_401(env, spec):
    assert call(env, spec).status_code == 401


@pytest.mark.parametrize("spec", ROUTE_PARAMS)
def test_wrong_persona_is_403_and_allowed_persona_reaches_the_handler(env, spec):
    for role in R.ALL_PERSONAS:
        response = call(env, spec, env.tokens.user(role))
        if role in spec.roles:
            assert response.status_code not in (401,) and not (response.status_code == 403 and response.json().get("error") in ("ROLE_NOT_ALLOWED", "WRONG_TOKEN_TYPE", "ROUTE_NOT_REGISTERED")), (role, response.text)
        else:
            assert response.status_code == 403 and response.json() == {"error": "ROLE_NOT_ALLOWED"}, (role, response.status_code, response.text)


@pytest.mark.parametrize("spec", ROUTE_PARAMS)
def test_app_token_and_roleless_token_are_403(env, spec):
    assert call(env, spec, env.tokens.app("Svc.Workbench")).json() == {"error": "WRONG_TOKEN_TYPE"}
    assert call(env, spec, env.tokens.user()).status_code == 403                 # a user token without any app role


@pytest.mark.parametrize("spec", [p for p in ROUTE_PARAMS if p.values[0].step_up_seconds])
def test_step_up_routes_refuse_an_old_or_missing_auth_time(env, spec):
    role = spec.roles[0]
    fresh = call(env, spec, env.tokens.user(role, auth_time_ago=30))
    assert fresh.json().get("error") != "STALE_AUTH"
    for ago in (301 + 60 + 5, 3600):
        stale = call(env, spec, env.tokens.user(role, auth_time_ago=ago))
        assert stale.status_code == 403 and stale.json() == {"error": "STALE_AUTH"}
    missing = call(env, spec, env.tokens.user(role, auth_time_ago=None))
    assert missing.status_code == 403 and missing.json() == {"error": "STALE_AUTH"}


def test_step_up_covers_signing_stop_rearm_manual_resume_and_list_administration():
    stepped = {s.path for s in ROUTES if s.step_up_seconds == 300}
    assert stepped == {f"/api/presentations/{{ref}}/gates/{g}/sign" for g in ("G1", "G2", "G3", "G4", "HSA")} | {"/api/agents/{agent}/stop", "/api/agents/{agent}/rearm", "/api/admin/screening-lists/{list_name}/entries",
                                                                                                                 "/api/presentations/{ref}/manual-resume"}


# ---------------------------------------------------------------------- token validation (in code; this app has no Easy Auth)
def test_health_is_anonymous_and_touches_nothing(env):
    assert env.client.get("/healthz").json() == {"status": "ok"}
    assert env.backends.calls == []


@pytest.mark.parametrize("kw,status,code", [
    ({"exp_in": -400}, 401, "TOKEN_EXPIRED"),
    ({"aud": "99999999-0000-4000-8000-000000000000"}, 401, "INVALID_AUDIENCE"),
    ({"iss": "https://login.microsoftonline.com/other/v2.0"}, 401, "INVALID_ISSUER"),
    ({"tid": "99999999-0000-4000-8000-000000000000"}, 401, "INVALID_TENANT"),
    ({"key": support.OTHER_KEY}, 401, "INVALID_TOKEN"),
])
def test_token_validation_failures_are_401(env, kw, status, code):
    response = env.client.get("/api/me", headers=support.bearer(env.tokens.user(R.EXAMINER, **kw)))
    assert response.status_code == status and response.json() == {"error": code}


def test_both_audience_forms_are_accepted(env):
    for aud in (support.CLIENT_ID, support.APP_URI):
        assert env.client.get("/api/me", headers=support.bearer(env.tokens.user(R.EXAMINER, aud=aud))).status_code == 200


def test_bearer_scheme_and_garbage_tokens_are_401(env):
    assert env.client.get("/api/me", headers={"Authorization": "Basic abc"}).status_code == 401
    assert env.client.get("/api/me", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401
    assert env.client.get("/api/me", headers={"Authorization": "Bearer"}).status_code == 401


def test_unregistered_routes_and_methods_are_denied_by_default(env):
    token = support.bearer(env.tokens.user(R.HEAD, R.EXAMINER, R.AUDITOR, R.COMPLIANCE))
    for method, path in (("GET", "/api/unknown"), ("GET", "/api/admin"), ("DELETE", "/api/presentations/PRS-1"), ("PUT", "/api/me"), ("POST", "/api/presentations/PRS-1/gates/G9/sign"),
                         ("GET", "/api/console/xyz/anything"), ("GET", "/api/replay"), ("PATCH", "/api/queue")):
        response = env.client.request(method, path, headers=token)
        assert response.status_code == 403, (method, path, response.status_code)
        assert not any(h.lower().startswith("access-control-") for h in response.headers)


def test_there_is_no_cors_and_no_preflight_answer(env):
    response = env.client.options("/api/me", headers={**support.bearer(env.tokens.user(R.EXAMINER)), "Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert response.status_code == 403
    ok = env.client.get("/api/me", headers={**support.bearer(env.tokens.user(R.EXAMINER)), "Origin": "https://evil.example"})
    assert ok.status_code == 200 and not any(h.lower().startswith("access-control-") for h in ok.headers)
    assert env.client.options("/api/me").status_code == 401


def test_identity_is_never_read_from_headers_or_body(env):
    """A spoofed identity header or body field changes nothing: the caller is the token's oid."""
    token = env.tokens.user(R.EXAMINER, who="real-examiner")
    response = env.client.get("/api/me", headers={**support.bearer(token), "X-TF-User-Assertion": env.tokens.user(R.HEAD), "x-tf-agent": "release", "X-MS-CLIENT-PRINCIPAL-ID": str(uuid.uuid4())})
    assert response.json()["oid"] == support.oid_for("real-examiner") and response.json()["roles"] == [R.EXAMINER]


def test_dot_segments_and_empty_segments_never_borrow_another_routes_allow_list(env):
    """The HTTP client normalises such paths, so this drives the ASGI app with the raw path: the registry refuses them (403) instead of matching a looser route."""
    import asyncio

    async def request(path: str) -> int:
        sent: list[dict] = []
        headers = [(b"authorization", b"Bearer " + env.tokens.user(R.EXAMINER).encode())]
        scope = {"type": "http", "method": "GET", "path": path, "raw_path": path.encode(), "query_string": b"", "headers": headers, "http_version": "1.1", "scheme": "http", "server": ("t", 80), "client": ("c", 1)}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        await env.client.app(scope, receive, send)
        return next(m["status"] for m in sent if m["type"] == "http.response.start")

    for path in ("/api/presentations/../me", "/api/presentations//x", "/api/./me", "/api/presentations/PRS-1/../../queue", "/api/me/", "/api\\me"):
        assert asyncio.run(request(path)) in (403, 404, 307), path   # 307: a trailing slash is the same route (same allow-list), answered with a redirect, never data