"""Kill switch under an APIM platform upgrade (run 20261128T014056Z: ARM 409 ManagementApiRequestFailed on the named-value PUT, 502 to the operator, layer 1 left stopped).

Retry on 409 and 5xx inside the 90 s budget, fail closed with the split state reported, and re-arm clearing it."""

from __future__ import annotations

import json

import pytest
import requests

import support
from conftest import World
from support import headers
from test_api import call, journal_ok, stop_headers
from tf_workflow.config import WorkflowConfig
from tf_workflow.services.killswitch import GATEWAY_UNCONFIRMED, ApimNamedValues, ControlRefused
from tfdemo_common.config import Settings

HEAD = "HeadTradeOps"


def refused(code="KS_WRITE_FAILED", status=502, detail="ARM answered 409 ManagementApiRequestFailed", retryable=True) -> ControlRefused:
    return ControlRefused(status, code, detail, retryable=retryable)


def layer1(world, agent="examination"):
    return world.sql.q("SELECT enabled, reason FROM agent_switch WHERE agent_name = ?", (agent,))[0]


def events(world):
    return [(r[0], json.loads(r[1])) for r in world.sql.q("SELECT event_type, detail_json FROM workflow_event WHERE presentation_ref = 'SYS-KILLSWITCH' ORDER BY event_id")]


# ---------------------------------------------------------------------------------------------- retry inside the budget
def test_a_409_during_the_upgrade_is_retried_with_a_bounded_exponential_back_off_until_the_write_succeeds():
    world = World()
    world.apim.put_errors = [refused(), refused(), refused()]                                 # three failed attempts, then the gateway is back
    r = call(world, "POST", "/api/agents/examination/stop", stop_headers())
    assert r.status == 200 and r.body == {"agent": "examination", "state": "stopped", "confirmed": True}
    assert [c[0] for c in world.apim.calls].count("PUT") == 4 and world.sleeps[:3] == [2.0, 4.0, 8.0]
    assert layer1(world)[0] == 0 and world.apim.values["examination"] == "stopped"
    assert events(world)[-1] == ("agent_stopped", {"agent": "examination", "confirmed": True, "layer1": "tf.agent_switch", "layer2": "tf-ks-examination"}) and journal_ok(world, "SYS-KILLSWITCH")


def test_the_back_off_is_capped_and_the_whole_operation_stays_inside_the_90_second_budget():
    world = World()
    world.apim.put_errors = [refused() for _ in range(50)]                                    # the gateway never comes back
    r = call(world, "POST", "/api/agents/examination/stop", stop_headers())
    assert r.status == 502 and r.body["error"] == "KS_WRITE_FAILED"
    delays = world.sleeps
    assert delays[:5] == [2.0, 4.0, 8.0, 16.0, 20.0] and max(delays) == 20.0 and sum(delays) <= 90
    assert sum(delays) > 60                                                                   # it really used the budget instead of giving up early


def test_a_5xx_and_a_429_are_retried_but_a_403_is_not():
    world = World()
    world.apim.put_errors = [refused(detail="ARM answered 503"), refused(detail="ARM answered 429")]
    assert call(world, "POST", "/api/agents/sharia/stop", stop_headers()).status == 200 and world.sleeps[:2] == [2.0, 4.0]
    forbidden = World()
    forbidden.apim.put_errors = [refused(detail="ARM answered 403 AuthorizationFailed", retryable=False)]
    r = call(forbidden, "POST", "/api/agents/sharia/stop", stop_headers())
    assert r.status == 502 and r.body["error"] == "KS_WRITE_FAILED" and [c[0] for c in forbidden.apim.calls] == ["PUT"] and forbidden.sleeps == []


def test_the_poll_tolerates_a_retryable_read_error_during_the_outage_but_not_a_fault():
    world = World()
    world.apim.get_errors = [refused("KS_READ_FAILED", detail="ARM answered 409"), refused("KS_READ_FAILED", detail="ARM answered 503")]
    assert call(world, "POST", "/api/agents/examination/stop", stop_headers()).status == 200 and world.sleeps == [5, 5]
    fault = World()
    fault.apim.get_errors = [refused("KS_READ_FAILED", detail="ARM answered 403", retryable=False)]
    r = call(fault, "POST", "/api/agents/examination/stop", stop_headers())
    assert r.status == 502 and r.body["error"] == "KS_READ_FAILED"
    assert layer1(fault)[0] == 0                                                              # a stop already written at layer 1 is never undone by a read fault


# ---------------------------------------------------------------------------------------------- fail closed: the split state is reported and recoverable
def test_a_gateway_write_that_finally_fails_leaves_layer1_stopped_and_says_so_explicitly():
    world = World()
    world.apim.put_errors = [refused() for _ in range(50)]
    r = call(world, "POST", "/api/agents/examination/stop", stop_headers(), {"reason": "model drift"})
    assert r.status == 502 and r.body["error"] == "KS_WRITE_FAILED"
    assert "layer 1 (workflow) is stopped" in r.body["detail"] and "tf-ks-examination was not written" in r.body["detail"] and "re-arm" in r.body["detail"]
    enabled, reason = layer1(world)
    assert enabled == 0 and reason.startswith(GATEWAY_UNCONFIRMED) and "model drift" in reason        # fail closed, never reverted
    assert world.store.agent_enabled("tf-examination") is False
    assert world.apim.values["examination"] == "running"                                      # the gateway never changed: the split state
    agents = {a["agent"]: a for a in call(world, "GET", "/api/agents", headers("Svc.Workbench")).body["agents"]}
    assert agents["examination"]["state"] == "stopped" and agents["examination"]["split"] is True
    assert all(a["split"] is False for n, a in agents.items() if n != "examination")
    kind, detail = events(world)[-1]
    assert kind == "agent_stopped" and detail["confirmed"] is False and detail["split"] is True and detail["error"] == "KS_WRITE_FAILED" and journal_ok(world, "SYS-KILLSWITCH")


def test_a_stop_repeated_after_the_gateway_is_back_clears_the_split_state():
    world = World()
    world.apim.put_errors = [refused() for _ in range(50)]
    call(world, "POST", "/api/agents/examination/stop", stop_headers())
    world.apim.put_errors = []
    assert call(world, "POST", "/api/agents/examination/stop", stop_headers()).status == 200
    agents = {a["agent"]: a for a in call(world, "GET", "/api/agents", headers("Svc.Workbench")).body["agents"]}
    assert agents["examination"]["state"] == "stopped" and agents["examination"]["split"] is False and world.apim.values["examination"] == "stopped"


def test_a_rearm_from_the_split_state_works_and_clears_it():
    world = World()
    world.apim.put_errors = [refused() for _ in range(50)]
    call(world, "POST", "/api/agents/examination/stop", stop_headers())
    world.apim.put_errors = []
    ok = call(world, "POST", "/api/agents/examination/rearm", stop_headers(HEAD))
    assert ok.status == 200 and ok.body["state"] == "running"
    enabled, reason = layer1(world)
    assert enabled == 1 and not reason.startswith(GATEWAY_UNCONFIRMED) and world.store.agent_enabled("tf-examination") is True
    assert next(a for a in call(world, "GET", "/api/agents", headers("Svc.Workbench")).body["agents"] if a["agent"] == "examination")["split"] is False


def test_a_stop_unconfirmed_after_the_write_is_marked_as_split_too():
    world = World(never_confirm=True)
    r = call(world, "POST", "/api/agents/examination/stop", stop_headers())
    assert r.status == 504 and r.body["error"] == "KS_UNCONFIRMED"
    assert layer1(world)[1].startswith(GATEWAY_UNCONFIRMED) and events(world)[-1][1]["split"] is True


def test_a_rearm_whose_gateway_write_fails_leaves_the_agent_stopped_and_reports_it():
    world = World()
    call(world, "POST", "/api/agents/examination/stop", stop_headers())
    world.apim.put_errors = [refused() for _ in range(50)]
    r = call(world, "POST", "/api/agents/examination/rearm", stop_headers(HEAD))
    assert r.status == 502 and r.body["error"] == "KS_WRITE_FAILED" and "stays stopped" in r.body["detail"]
    assert layer1(world)[0] == 0 and world.apim.values["examination"] == "stopped"            # both layers stopped: consistent
    kind, detail = events(world)[-1]
    assert kind == "agent_rearmed" and detail["confirmed"] is False and detail["error"] == "KS_WRITE_FAILED"


# ---------------------------------------------------------------------------------------------- the ARM client classifies what is worth another attempt
class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class Session:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def _next(self, method, url, kw):
        self.calls.append((method, url, kw))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def put(self, url, **kw): return self._next("PUT", url, kw)
    def get(self, url, **kw): return self._next("GET", url, kw)


def client(*results):
    cfg = WorkflowConfig(Settings(tenant_id=support.TENANT), subscription_id="sub1", apim_name="apim-x", apim_rg="rg-x")
    return ApimNamedValues(cfg, lambda: "arm-token", session=Session(*results))


@pytest.mark.parametrize("status, retryable", [(409, True), (408, True), (429, True), (500, True), (502, True), (503, True), (504, True), (400, False), (401, False), (403, False), (404, False)])
def test_arm_put_errors_are_classified_retryable_or_not(status, retryable):
    arm = {"error": {"code": "ManagementApiRequestFailed", "message": "Failed to connect to management endpoint ... Developer SKU"}}
    with pytest.raises(ControlRefused) as e:
        client(Resp(status, arm)).put("examination", "stopped")
    assert (e.value.status, e.value.code, e.value.retryable) == (502, "KS_WRITE_FAILED", retryable)
    assert e.value.detail == f"ARM answered {status} ManagementApiRequestFailed" and "Developer SKU" not in e.value.detail         # a short inert text, the ARM message is not forwarded


def test_a_non_json_arm_error_body_and_a_transport_failure_are_handled():
    with pytest.raises(ControlRefused) as e:
        client(Resp(409, None)).put("examination", "stopped")
    assert e.value.detail == "ARM answered 409" and e.value.retryable
    for exc in (requests.ConnectionError("reset"), requests.Timeout("slow")):
        with pytest.raises(ControlRefused) as t:
            client(exc).put("examination", "stopped")
        assert (t.value.code, t.value.retryable) == ("KS_WRITE_FAILED", True) and "reset" not in t.value.detail
        with pytest.raises(ControlRefused) as g:
            client(exc).get("examination")
        assert (g.value.code, g.value.retryable) == ("KS_READ_FAILED", True)
    with pytest.raises(ControlRefused) as read:
        client(Resp(409, {"error": {"code": "ManagementApiRequestFailed"}})).get("examination")
    assert read.value.code == "KS_READ_FAILED" and read.value.retryable
    assert client(Resp(404)).get("examination") is None and client(Resp(200, {"properties": {"value": "running"}})).get("examination") == "running"
