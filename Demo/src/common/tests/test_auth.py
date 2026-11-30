"""Auth middleware core (interfaces section 4)."""

from __future__ import annotations

import uuid

import pytest
from conftest import NOW, ISSUER, OTHER_TENANT_ID, PERSONA_ROLES, PLATFORM_CLIENT_ID, PLATFORM_URI, TENANT_ID, WORKBENCH_CLIENT_ID, bearer

from tfdemo_common.auth import AuthConfig, AuthError, Authenticator, StaticSigningKeyProvider
from tfdemo_common.routes import APP, USER, RouteConfigError, RouteRegistry


def denied(authenticator, method, path, headers, status, code):
    with pytest.raises(AuthError) as info:
        authenticator.authenticate(method, path, headers)
    assert (info.value.status, info.value.code) == (status, code)


# ------------------------------------------------------------------ valid requests
def test_valid_user_token(authenticator, entra):
    token = entra.make(roles=("Auditor.ReadOnly",))
    ctx = authenticator.authenticate("GET", "/api/replay/TF-1", bearer(token))
    assert ctx.token_type == USER and "Auditor.ReadOnly" in ctx.roles
    assert ctx.route.path == "/api/replay/{ref}"
    assert not hasattr(ctx, "token") and token not in repr(ctx)


def test_valid_app_token(authenticator, entra):
    ctx = authenticator.authenticate("POST", "/mcp-tf-extraction/get_layout_result", bearer(entra.make(kind="app", roles=("Svc.Apim",))))
    assert ctx.token_type == APP and ctx.app_id


def test_audience_accepts_client_id_and_app_id_uri(authenticator, entra):
    for aud in (WORKBENCH_CLIENT_ID, "api://tf-workbench-demo", [WORKBENCH_CLIENT_ID, "other"]):
        assert authenticator.authenticate("GET", "/api/me", bearer(entra.make(roles=("Examiner",), aud=aud)))


def test_health_is_the_only_public_route(authenticator):
    ctx = authenticator.authenticate("GET", "/healthz", {})
    assert ctx.anonymous
    denied(authenticator, "POST", "/healthz", {}, 401, "MISSING_TOKEN")      # not registered for POST: needs a token first
    assert authenticator.authenticate("GET", "/healthz", {"Authorization": "Bearer not-a-token"}).anonymous


# ------------------------------------------------------------------ 401: token cannot be trusted
def test_missing_or_malformed_authorization(authenticator):
    for headers in ({}, {"Authorization": ""}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}, {"authorization": "Bearer   "}):
        denied(authenticator, "GET", "/api/me", headers, 401, "MISSING_TOKEN")


def test_garbage_token(authenticator):
    denied(authenticator, "GET", "/api/me", bearer("not.a.jwt"), 401, "INVALID_TOKEN")


def test_expired_token(authenticator, entra):
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), exp_in=-3600)), 401, "TOKEN_EXPIRED")


def test_expiry_within_skew_is_accepted_and_beyond_is_not(authenticator, entra):
    assert authenticator.authenticate("GET", "/api/me", bearer(entra.make(roles=("Examiner",), exp_in=-30)))
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), exp_in=-61)), 401, "TOKEN_EXPIRED")


def test_not_yet_valid(authenticator, entra):
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), nbf_in=3600)), 401, "TOKEN_NOT_YET_VALID")


def test_wrong_issuer(authenticator, entra):
    v1_issuer = f"https://sts.windows.net/{TENANT_ID}/"
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), iss=v1_issuer)), 401, "INVALID_ISSUER")
    other = f"https://login.microsoftonline.com/{OTHER_TENANT_ID}/v2.0"
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), iss=other)), 401, "INVALID_ISSUER")


def test_wrong_tenant_claim(authenticator, entra):
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), tid=OTHER_TENANT_ID)), 401, "INVALID_TENANT")


def test_wrong_audience(authenticator, entra):
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), aud=str(uuid.uuid4()))), 401, "INVALID_AUDIENCE")
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), aud=[])), 401, "INVALID_AUDIENCE")


def test_bad_signature_and_algorithms(authenticator, entra):
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), signer=entra.other_key)), 401, "INVALID_TOKEN")
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), kid="unknown-kid")), 401, "INVALID_TOKEN")
    # algorithm confusion: an HS256 token must be refused outright, and so must "none"
    import jwt as pyjwt

    claims = {"iss": ISSUER, "tid": TENANT_ID, "aud": WORKBENCH_CLIENT_ID, "exp": int(NOW + 600), "roles": ["Examiner"], "scp": "x"}
    hs = pyjwt.encode(claims, "a-shared-secret-of-sufficient-length-0123456789", algorithm="HS256", headers={"kid": "test-kid"})
    denied(authenticator, "GET", "/api/me", bearer(hs), 401, "INVALID_TOKEN")
    none_token = pyjwt.encode({"iss": ISSUER}, None, algorithm="none", headers={"kid": "test-kid"})
    denied(authenticator, "GET", "/api/me", bearer(none_token), 401, "INVALID_TOKEN")


def test_required_claims(authenticator, entra):
    for claim in ("exp", "aud", "iss"):
        denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), drop=(claim,))), 401, "INVALID_TOKEN")


# ------------------------------------------------------------------ 403: token trusted, request not allowed
def test_app_only_token_on_a_human_route(authenticator, entra):
    token = entra.make(kind="app", roles=("Svc.Workbench",), aud=WORKBENCH_CLIENT_ID)
    denied(authenticator, "GET", "/api/me", bearer(token), 403, "WRONG_TOKEN_TYPE")
    # even if a persona role value sits in an app token's roles, the type decides first
    denied(authenticator, "GET", "/api/me", bearer(entra.make(kind="app", roles=("Examiner",), aud=WORKBENCH_CLIENT_ID)), 403, "WRONG_TOKEN_TYPE")


def test_user_token_on_a_service_route(authenticator, entra):
    token = entra.make(kind="user", roles=("Svc.Apim",), aud=PLATFORM_CLIENT_ID)
    denied(authenticator, "POST", "/mcp-tf-extraction/get_layout_result", bearer(token), 403, "WRONG_TOKEN_TYPE")
    denied(authenticator, "GET", "/approvals/presentations/TF-1/status", bearer(entra.make(kind="user", roles=("Examiner",), aud=PLATFORM_URI)), 403, "WRONG_TOKEN_TYPE")


def test_conflicting_or_empty_token_type_claims(authenticator, entra):
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=("Examiner",), extra={"idtyp": "app"})), 403, "WRONG_TOKEN_TYPE")
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=(), drop=("scp",), kind="user")), 403, "WRONG_TOKEN_TYPE")


def test_unlisted_route_and_method_are_denied(authenticator, entra):
    token = entra.make(roles=("Examiner",))
    denied(authenticator, "GET", "/api/not-registered", bearer(token), 403, "ROUTE_NOT_REGISTERED")
    denied(authenticator, "DELETE", "/api/me", bearer(token), 403, "ROUTE_NOT_REGISTERED")
    denied(authenticator, "OPTIONS", "/api/me", bearer(token), 403, "ROUTE_NOT_REGISTERED")
    denied(authenticator, "GET", "/api/not-registered", {}, 401, "MISSING_TOKEN")            # no token: 401 first


def test_wrong_role(authenticator, entra):
    denied(authenticator, "GET", "/api/replay/TF-1", bearer(entra.make(roles=("RelationshipManager",))), 403, "ROLE_NOT_ALLOWED")
    denied(authenticator, "GET", "/api/console/scr/x", bearer(entra.make(roles=("TradeOps.Officer",))), 403, "ROLE_NOT_ALLOWED")
    denied(authenticator, "POST", "/mcp-tf-extraction/op", bearer(entra.make(kind="app", roles=("Svc.Workflow",))), 403, "ROLE_NOT_ALLOWED")
    denied(authenticator, "GET", "/api/me", bearer(entra.make(roles=())), 403, "ROLE_NOT_ALLOWED")


@pytest.mark.parametrize("path", ["/api/console/tf/../scr/x", "/api/console/tf//x", "/api/console/tf/./x", "api/me", "/api/me\x00", "/api\\me"])
def test_path_tricks_never_borrow_another_route(authenticator, entra, path):
    token = entra.make(roles=("TradeOps.Officer",))
    denied(authenticator, "GET", path, bearer(token), 403, "ROUTE_NOT_REGISTERED")


def test_trailing_slash_and_wildcard_depth(authenticator, entra):
    token = entra.make(roles=("TradeOps.Officer",))
    assert authenticator.authenticate("GET", "/api/console/tf/lc/123/", bearer(token))
    denied(authenticator, "GET", "/api/console/tf", bearer(token), 403, "ROUTE_NOT_REGISTERED")   # '**' needs at least one segment


# ------------------------------------------------------------------ step-up
def test_step_up_on_a_user_route(authenticator, entra):
    path = "/api/presentations/TF-1/gates/G1/sign"
    assert authenticator.authenticate("POST", path, bearer(entra.make(roles=("Examiner",), auth_time_ago=299)))
    assert authenticator.authenticate("POST", path, bearer(entra.make(roles=("Examiner",), auth_time_ago=359)))   # 300 s + 60 s skew
    denied(authenticator, "POST", path, bearer(entra.make(roles=("Examiner",), auth_time_ago=361)), 403, "STALE_AUTH")
    denied(authenticator, "POST", path, bearer(entra.make(roles=("Examiner",), auth_time_ago=None)), 403, "STALE_AUTH")
    denied(authenticator, "POST", path, bearer(entra.make(roles=("Examiner",), auth_time_ago=-3600)), 403, "STALE_AUTH")   # auth_time in the future


# ------------------------------------------------------------------ forwarded user token (interfaces section 4.2)
def forwarded_headers(entra, *, app_roles=("Svc.Workbench",), user_roles=("Compliance.Officer",), **user_kwargs):
    app = entra.make(kind="app", roles=app_roles)
    user = entra.make(roles=user_roles, **user_kwargs)
    return {"Authorization": f"Bearer {app}", "X-TF-User-Assertion": user}, user


def test_forwarded_user_identity_comes_only_from_the_assertion(authenticator, entra):
    user_oid = str(uuid.uuid4())
    headers, _ = forwarded_headers(entra, oid=user_oid, upn="signer@example.test")
    ctx = authenticator.authenticate("POST", "/approvals/sign", headers)
    assert ctx.token_type == APP and ctx.forwarded_user.oid == user_oid
    assert ctx.approver.oid == user_oid and ctx.approver.upn == "signer@example.test"
    assert ctx.approver.oid != ctx.oid                          # the calling app's own oid is never the approver
    assert "Compliance.Officer" in ctx.approver.roles and "Svc.Workbench" in ctx.roles


def test_missing_assertion_is_unauthenticated(authenticator, entra):
    headers, _ = forwarded_headers(entra)
    del headers["X-TF-User-Assertion"]
    denied(authenticator, "POST", "/approvals/sign", headers, 401, "MISSING_USER_ASSERTION")


def test_app_only_assertion_is_refused(authenticator, entra):
    app = entra.make(kind="app", roles=("Svc.Workbench",))
    forged = entra.make(kind="app", roles=("Compliance.Officer",), aud=WORKBENCH_CLIENT_ID)
    denied(authenticator, "POST", "/approvals/sign", {"Authorization": f"Bearer {app}", "X-TF-User-Assertion": forged}, 403, "WRONG_TOKEN_TYPE")


def test_assertion_role_not_allowed_for_the_route(authenticator, entra):
    headers, _ = forwarded_headers(entra, user_roles=("TradeOps.Officer",))
    denied(authenticator, "POST", "/approvals/sign", headers, 403, "ROLE_NOT_ALLOWED")


def test_assertion_must_be_valid_and_for_the_workbench_audience(authenticator, entra):
    headers, _ = forwarded_headers(entra, exp_in=-3600)
    denied(authenticator, "POST", "/approvals/sign", headers, 401, "TOKEN_EXPIRED")
    headers, _ = forwarded_headers(entra, aud=PLATFORM_CLIENT_ID)           # platform audience is not the workbench audience
    denied(authenticator, "POST", "/approvals/sign", headers, 401, "INVALID_AUDIENCE")
    headers, _ = forwarded_headers(entra, signer=entra.other_key)
    denied(authenticator, "POST", "/approvals/sign", headers, 401, "INVALID_TOKEN")


def test_step_up_is_measured_on_the_forwarded_token(authenticator, entra):
    headers, _ = forwarded_headers(entra, auth_time_ago=1000)
    denied(authenticator, "POST", "/approvals/sign", headers, 403, "STALE_AUTH")
    headers, _ = forwarded_headers(entra, auth_time_ago=None)
    denied(authenticator, "POST", "/approvals/sign", headers, 403, "STALE_AUTH")
    # a fresh app token cannot stand in for the human's recent sign-in
    app = entra.make(kind="app", roles=("Svc.Workbench",), extra={"auth_time": int(NOW)})
    user = entra.make(roles=("Compliance.Officer",), auth_time_ago=1000)
    denied(authenticator, "POST", "/approvals/sign", {"Authorization": f"Bearer {app}", "X-TF-User-Assertion": user}, 403, "STALE_AUTH")


def test_forwarded_route_fails_closed_without_configured_audiences(registry, rsa_key, entra):
    cfg = AuthConfig(tenant_id=TENANT_ID, audiences=frozenset({PLATFORM_CLIENT_ID}))
    auth = Authenticator(cfg, registry, StaticSigningKeyProvider({"test-kid": rsa_key.public_key()}), clock=lambda: NOW)
    headers, _ = forwarded_headers(entra)
    denied(auth, "POST", "/approvals/sign", headers, 401, "INVALID_AUDIENCE")


def test_stop_route_roles(authenticator, entra):
    ok, _ = forwarded_headers(entra, user_roles=("ModelOwner",))
    assert authenticator.authenticate("POST", "/api/agents/extraction/stop", ok)
    bad, _ = forwarded_headers(entra, user_roles=("Examiner",))
    denied(authenticator, "POST", "/api/agents/extraction/stop", bad, 403, "ROLE_NOT_ALLOWED")


# ------------------------------------------------------------------ x-tf-agent trust
def test_agent_headers_only_from_apim(authenticator, entra):
    apim = {**bearer(entra.make(kind="app", roles=("Svc.Apim",))), "x-tf-agent": "extraction", "x-tf-agent-oid": "oid-1"}
    ctx = authenticator.authenticate("POST", "/mcp-tf-extraction/op", apim)
    assert (ctx.agent, ctx.agent_oid) == ("extraction", "oid-1")
    other = {**bearer(entra.make(kind="app", roles=("Svc.Workflow", "Svc.Workbench"))), "x-tf-agent": "extraction"}
    ctx = authenticator.authenticate("GET", "/approvals/presentations/TF-1/x", other)
    assert ctx.agent is None and ctx.agent_oid is None


# ------------------------------------------------------------------ registry
def test_registry_is_exportable_and_default_deny(registry):
    exported = registry.export()
    assert {"app", "method", "path", "token_type", "allowed_roles", "forwarded_user_roles", "step_up_seconds"} <= set(exported[0])
    health = [r for r in exported if r["token_type"] == "public"]
    assert [r["path"] for r in health] == ["/healthz"] and health[0]["method"] == "GET"
    assert all(r["allowed_roles"] for r in exported if r["token_type"] != "public")
    assert registry.match("GET", "/nothing") is None and registry.match("PATCH", "/api/me") is None


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(method="GET", path="/x", token_type=USER, roles=[]),                                  # empty allow-list
        dict(method="GET", path="/x", token_type="public"),                                         # public only for /healthz
        dict(method="GET", path="/x", token_type=USER, roles=["Svc.Apim"]),                         # service role on a human route
        dict(method="GET", path="/x", token_type=APP, roles=["Examiner"]),                          # persona role on a service route
        dict(method="GET", path="/x", token_type=USER, roles=["Examiner"], forwarded_user_roles=["Examiner"]),
        dict(method="GET", path="/x/**/y", token_type=USER, roles=["Examiner"]),
        dict(method="GET", path="/x", token_type=USER, roles=["Examiner"], step_up_seconds=900),
        dict(method="TRACE", path="/x", token_type=USER, roles=["Examiner"]),
        dict(method="GET", path="/a/../b", token_type=USER, roles=["Examiner"]),
    ],
)
def test_registry_refuses_weak_declarations(kwargs):
    with pytest.raises(RouteConfigError):
        RouteRegistry("t").add(**kwargs)


def test_duplicate_route_and_most_specific_wins():
    r = RouteRegistry("t")
    r.add("GET", "/api/presentations/{ref}", token_type=USER, roles=["Examiner"])
    r.add("GET", "/api/presentations/queue", token_type=USER, roles=["HeadTradeOps"])
    r.add("GET", "/api/**", token_type=USER, roles=["Auditor.ReadOnly"])
    with pytest.raises(RouteConfigError):
        r.add("GET", "/api/presentations/{ref}", token_type=USER, roles=["Examiner"])
    assert r.match("GET", "/api/presentations/queue").allowed_roles == {"HeadTradeOps"}
    assert r.match("GET", "/api/presentations/TF-9").allowed_roles == {"Examiner"}
    assert r.match("GET", "/api/other/thing").allowed_roles == {"Auditor.ReadOnly"}


def test_auth_config_rules():
    with pytest.raises(ValueError):
        AuthConfig(tenant_id=TENANT_ID, audiences=frozenset())
    with pytest.raises(ValueError):
        AuthConfig(tenant_id=TENANT_ID, audiences=frozenset({"a"}), clock_skew_seconds=301)
    assert AuthConfig(tenant_id=TENANT_ID, audiences=frozenset({"a"})).issuer == ISSUER


def test_every_persona_role_reaches_its_route(authenticator, entra):
    for role in PERSONA_ROLES:
        assert authenticator.authenticate("GET", "/api/me", bearer(entra.make(roles=(role,))))
