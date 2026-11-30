"""Agent stop and re-arm (the workflow is the single writer), the role-scoped read-only bank-systems console (WF-8), payments operations and screening-list administration."""

from __future__ import annotations

import support
from workbench_api import roles as R
from workbench_api.backends import UpstreamError


def auth(env, *roles, **kw):
    return support.bearer(env.tokens.user(*roles, **kw))


# ---------------------------------------------------------------------- stop and re-arm
def test_stop_is_for_model_owner_and_head_and_forwards_the_users_token(env):
    for role in (R.MODEL_OWNER, R.HEAD):
        env.backends.calls.clear()
        token = env.tokens.user(role)
        response = env.client.post("/api/agents/release/stop", headers=support.bearer(token), json={"reason": "model drift suspected"})
        assert response.status_code == 200 and response.json() == {"agent": "release", "state": "stopped", "confirmed": True}
        (args, kwargs), = env.backends.named("workflow_control")
        assert args == ("release", "stop", {"reason": "model drift suspected"}) and kwargs == {"user_token": token}
    for role in (R.EXAMINER, R.TEAM_LEAD, R.COMPLIANCE, R.AUDITOR, R.RM, R.SHARIA):
        assert env.client.post("/api/agents/release/stop", headers=auth(env, role), json={}).status_code == 403


def test_rearm_is_for_the_head_only(env):
    assert env.client.post("/api/agents/release/rearm", headers=auth(env, R.MODEL_OWNER), json={}).status_code == 403
    token = env.tokens.user(R.HEAD)
    ok = env.client.post("/api/agents/release/rearm", headers=support.bearer(token), json={})
    assert ok.status_code == 200 and env.backends.named("workflow_control")[0][0][:2] == ("release", "rearm") and env.backends.named("workflow_control")[0][1]["user_token"] == token


def test_stop_and_rearm_need_a_fresh_sign_in_and_never_reach_the_workflow_without_it(env):
    for path in ("/api/agents/release/stop", "/api/agents/release/rearm"):
        for ago in (400, None):
            response = env.client.post(path, headers=auth(env, R.HEAD, auth_time_ago=ago), json={})
            assert response.status_code == 403 and response.json() == {"error": "STALE_AUTH"}
    assert env.backends.calls == []


def test_unknown_agents_are_refused_before_any_call(env):
    for agent in ("nope", "EXTRACTION", "extraction;x", "../x"):
        assert env.client.post(f"/api/agents/{agent}/stop", headers=auth(env, R.HEAD), json={}).status_code in (403, 404)
    assert env.backends.calls == []


def test_unconfirmed_gateway_write_is_reported_as_504(env):
    env.backends.fail["workflow_control"] = UpstreamError(504, "KS_UNCONFIRMED", "layer 1 is stopped; the gateway value was not confirmed")
    response = env.client.post("/api/agents/sharia/stop", headers=auth(env, R.HEAD), json={})
    assert response.status_code == 504 and response.json()["error"] == "KS_UNCONFIRMED"


def test_a_failed_gateway_write_keeps_its_ks_code_and_status_through_the_workbench(env):
    """APIM upgrade outage: the workflow's 502 KS_WRITE_FAILED reaches the operator as such, not as UPSTREAM_ERROR."""
    env.backends.fail["workflow_control"] = UpstreamError(502, "KS_WRITE_FAILED", "layer 1 (workflow) is stopped but the gateway value was not written")
    response = env.client.post("/api/agents/examination/stop", headers=auth(env, R.MODEL_OWNER), json={})
    assert response.status_code == 502 and response.json()["error"] == "KS_WRITE_FAILED" and "layer 1" in response.json()["detail"]
    env.backends.fail["workflow_control"] = UpstreamError(502, "KS_WRITE_FAILED", "the agent stays stopped")
    assert env.client.post("/api/agents/examination/rearm", headers=auth(env, R.HEAD), json={}).json()["error"] == "KS_WRITE_FAILED"


def test_the_split_flag_of_the_agent_list_is_relayed(env):
    env.backends.responses["workflow_agents"] = {"agents": [{"agent": "examination", "state": "stopped", "split": True}]}
    assert env.client.get("/api/agents", headers=auth(env, R.MODEL_OWNER)).json()["agents"][0]["split"] is True


def test_workflow_refusal_of_the_forwarded_user_is_relayed(env):
    env.backends.fail["workflow_control"] = UpstreamError(403, "ROLE_NOT_ALLOWED")
    assert env.client.post("/api/agents/sharia/stop", headers=auth(env, R.MODEL_OWNER), json={}).json() == {"error": "ROLE_NOT_ALLOWED"}


def test_the_workbench_holds_no_kill_switch_writer(env):
    """The workbench never writes an APIM named value or tf.agent_switch itself: the only call is the workflow's stop or re-arm."""
    import workbench_api, pathlib
    source = "\n".join(p.read_text(encoding="utf-8") for p in pathlib.Path(workbench_api.__file__).parent.glob("*.py"))
    assert "namedValues" not in source and "tf.agent_switch" not in source and "management.azure.com" not in source


def test_agent_list_is_the_workflows_answer(env):
    env.backends.responses["workflow_agents"] = {"agents": [{"agent": "extraction", "state": "stopped"}]}
    assert env.client.get("/api/agents", headers=auth(env, R.MODEL_OWNER)).json() == {"agents": [{"agent": "extraction", "state": "stopped"}]}
    assert env.client.get("/api/agents", headers=auth(env, R.EXAMINER)).status_code == 403


# ---------------------------------------------------------------------- bank-systems console (WF-8)
VISIBLE = {
    "tf": {R.TRADEOPS, R.EXAMINER, R.TEAM_LEAD, R.AUDITOR},
    "cbs": {R.COMPLIANCE, R.AUDITOR},
    "aml": {R.COMPLIANCE, R.AUDITOR},
    "pay": {R.PAYMENTS, R.AUDITOR},
    "scr": {R.AUDITOR},
}
PATHS = {"tf": "credits", "cbs": "holds", "aml": "cases", "pay": "instructions", "scr": "lists"}


def test_console_visibility_is_exactly_the_decided_matrix(env):
    """Compliance: holds and AML; PaymentsOps: payment hub; TradeOps and Examiner: trade finance; Auditor: all, read only; RM: none."""
    for service, visible in VISIBLE.items():
        for role in R.ALL_PERSONAS:
            response = env.client.get(f"/api/console/{service}/{PATHS[service]}", headers=auth(env, role))
            assert response.status_code == (200 if role in visible else 403), (service, role, response.status_code)
    assert not any(R.RM in v for v in VISIBLE.values())
    assert VISIBLE["tf"] | VISIBLE["cbs"] | VISIBLE["pay"] | VISIBLE["scr"] >= {R.AUDITOR}
    assert all(R.AUDITOR in v for v in VISIBLE.values())


def test_console_is_read_only_for_everybody(env):
    for service in VISIBLE:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            for role in (R.AUDITOR, R.COMPLIANCE, R.PAYMENTS, R.TRADEOPS):
                assert env.client.request(method, f"/api/console/{service}/{PATHS[service]}", headers=auth(env, role), json={}).status_code == 403


def test_console_passes_the_path_and_two_filters_only(env):
    env.client.get("/api/console/scr/lists/SYN-LIST/v1/entries?presentation_ref=PRS-1&status=open&evil=1&token=abc", headers=auth(env, R.AUDITOR))
    (args, _), = env.backends.named("sim_console")
    assert args == ("scr", "lists/SYN-LIST/v1/entries", {"presentation_ref": "PRS-1", "status": "open"})


def test_console_refuses_odd_paths_and_filters(env):
    for rest in ("credits/%2e%2e/settings", "credits/a b", "credits/a%00", "a/b/c/d/e/f/g", "credits/;x", "credits/%5c"):
        assert env.client.get(f"/api/console/tf/{rest}", headers=auth(env, R.AUDITOR)).status_code in (403, 404), rest
    assert env.client.get("/api/console/tf/credits?presentation_ref=bad ref!", headers=auth(env, R.AUDITOR)).status_code == 422
    assert env.client.get("/api/console/tf/credits?status=a;b", headers=auth(env, R.AUDITOR)).status_code == 422
    assert env.backends.named("sim_console") == []


def test_upstream_console_failure_is_a_bad_gateway_not_a_leak(env):
    env.backends.fail["sim_console"] = UpstreamError(502, "UPSTREAM_ERROR")
    response = env.client.get("/api/console/cbs/holds", headers=auth(env, R.COMPLIANCE))
    assert response.status_code == 502 and response.json() == {"error": "UPSTREAM_ERROR"}


# ---------------------------------------------------------------------- payments operations
def test_payments_routes(env):
    assert env.client.get("/api/payments/exceptions?status=open", headers=auth(env, R.PAYMENTS)).status_code == 200
    assert env.backends.named("sim_get")[0][0] == ("pay", "/pay/exceptions", {"status": "open"})
    assert env.client.get("/api/payments/exceptions?status=weird", headers=auth(env, R.PAYMENTS)).status_code == 422
    assert env.client.get("/api/payments/approved-cases", headers=auth(env, R.PAYMENTS)).status_code == 200
    assert env.backends.named("sim_console")[0][0] == ("tf", "approved-cases", {})
    token = env.tokens.user(R.PAYMENTS)
    release = env.client.post("/api/payments/PAY-1/manual-release", headers=support.bearer(token))
    assert release.status_code == 200 and env.backends.named("pay_manual_release")[0] == (("PAY-1",), {"user_token": token})
    for role in (R.EXAMINER, R.COMPLIANCE, R.AUDITOR, R.RM, R.HEAD):
        assert env.client.post("/api/payments/PAY-1/manual-release", headers=auth(env, role)).status_code == 403


def test_manual_release_refusal_of_the_hub_is_relayed(env):
    env.backends.fail["pay_manual_release"] = UpstreamError(409, "OPEN_HOLD")
    response = env.client.post("/api/payments/PAY-1/manual-release", headers=auth(env, R.PAYMENTS))
    assert response.status_code == 409 and response.json() == {"error": "OPEN_HOLD"}


# ---------------------------------------------------------------------- screening list administration (SC-8)
ENTRY = {"entry": {"entry_type": "entity", "name": "Synthetic Trading FZE", "aliases": ["STF"], "script": "latin", "country": "AE", "identifiers": ["SYN-1"]}}


def test_list_administration_is_compliance_with_step_up_and_forwards_the_users_token(env):
    token = env.tokens.user(R.COMPLIANCE)
    response = env.client.post("/api/admin/screening-lists/SYN-LIST/entries", headers=support.bearer(token), json=ENTRY)
    assert response.status_code == 201
    (args, kwargs), = env.backends.named("screening_add_entry")
    assert args[0] == {"publisher": "SYN-LIST", "entry": {**ENTRY["entry"]}} and kwargs == {"user_token": token}
    stale = env.client.post("/api/admin/screening-lists/SYN-LIST/entries", headers=auth(env, R.COMPLIANCE, auth_time_ago=900), json=ENTRY)
    assert stale.status_code == 403 and stale.json() == {"error": "STALE_AUTH"}
    for role in (R.AUDITOR, R.EXAMINER, R.RM):
        assert env.client.post("/api/admin/screening-lists/SYN-LIST/entries", headers=auth(env, role), json=ENTRY).status_code == 403
    for bad in ({}, {"entry": {"entry_type": "planet", "name": "x"}}, {"entry": {**ENTRY["entry"], "entry_ref": "X"}}, {**ENTRY, "publisher": "OTHER"}):
        assert env.client.post("/api/admin/screening-lists/SYN-LIST/entries", headers=auth(env, R.COMPLIANCE), json=bad).status_code == 422
    assert len(env.backends.named("screening_add_entry")) == 1
