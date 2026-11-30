from __future__ import annotations

import json
import re

import pytest

import support
from conftest import World
from support import app_token, headers, user_token
from tf_workflow.api.routes import build_registry
from tfdemo_common.journal import JournalWriter

PRS = "/api/presentations"


def call(world: World, method: str, path: str, hdrs=None, body=None):
    raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    return world.api.handle(method, path, hdrs or {}, raw)


def stop_headers(role="ModelOwner", **kw):
    return headers("Svc.Workbench", assertion=user_token(role, **kw))


def journal_ok(world, ref):
    with world.db.tx() as cur:
        return JournalWriter().verify(cur, ref).ok


# ---------------------------------------------------------------------------------------------- T1: auth matrix for every route (fail closed)
def test_auth_matrix_unauthenticated_401_wrong_role_or_token_type_403(world):
    routes = [r for r in build_registry().export()]
    assert len(routes) == 9
    for r in routes:
        path = r["path"].replace("{ref}", "PRS-1").replace("{agent}", "extraction").replace("{event}", "g1_decision").replace("{findingId}", "F-01")
        assert call(world, r["method"], path).status == 401, r
        assert call(world, r["method"], path, headers("Svc.Docs")).status == 403, r                  # an app role this route does not allow
        assert call(world, r["method"], path, {"Authorization": f"Bearer {user_token('ModelOwner')}"}).status in (401, 403), r      # a user token on an app route
        wrong_aud = {"Authorization": f"Bearer {app_token('Svc.Workbench', aud='someone-else')}"}
        assert call(world, r["method"], path, wrong_aud).status == 401, r


def test_unregistered_routes_and_methods_are_denied_after_authentication(world):
    h = headers("Svc.Workbench")
    for method, path in (("GET", "/api/presentations"), ("GET", "/api/presentations/PRS-1/events/g1_decision"), ("DELETE", "/api/agents/extraction/stop"), ("POST", "/runtime/webhooks/durabletask/x"),
                         ("GET", "/api/presentations/PRS-1/status/extra"), ("GET", "/api/screening/list-changed"), ("POST", "/api/presentations/PRS-1/findings/F-1")):
        assert call(world, method, path, h).status == 403, (method, path)
    assert call(world, "POST", PRS).status == 401


def test_every_registered_route_has_a_dispatcher(world):
    """The registry and the dispatcher agree: a registered route never answers ROUTE_NOT_REGISTERED."""
    src = re.findall(r'\(method, template\) == \("(\w+)", "([^"]+)"\)', open(__import__("tf_workflow.api.service", fromlist=["x"]).__file__, encoding="utf-8").read())
    assert {(r["method"], r["path"]) for r in build_registry().export()} == set(src)


def test_healthz_is_anonymous_and_touches_no_sql(world):
    world.db = None
    world.repo._db = None
    world.ks._db = None
    r = call(world, "GET", "/api/healthz")
    assert r.status == 200 and r.body == {"status": "ok"}


# ---------------------------------------------------------------------------------------------- start and status over the API
def test_start_over_http_requires_the_workbench_app_role_and_validates_the_body(world):
    h = headers("Svc.Workbench")
    ok = call(world, "POST", PRS, h, world.start_body())
    assert ok.status == 201 and ok.body == {"presentation_ref": "PRS-1", "created": True, "state": "RECEIVED"} and ok.start_input["presentation_ref"] == "PRS-1"
    assert call(world, "POST", PRS, h, world.start_body()).status == 200
    bad = call(world, "POST", PRS, h, world.start_body("PRS-2", presentation_date=None))
    assert bad.status == 422 and bad.body["error"] == "VALIDATION"
    assert call(world, "POST", PRS, h, b"{not json").status == 422
    assert call(world, "POST", PRS, h, b"[1]").status == 422
    assert call(world, "POST", PRS, h, b"").status == 422


def test_status_and_agent_list(world):
    h = headers("Svc.Workbench")
    call(world, "POST", PRS, h, world.start_body())
    st = call(world, "GET", f"{PRS}/PRS-1/status", h)
    assert st.status == 200 and st.body["state"] == "RECEIVED" and st.body["overlays"]["manual_queue"] is False
    assert call(world, "GET", f"{PRS}/PRS-NOPE/status", h).status == 404
    agents = call(world, "GET", "/api/agents", h).body["agents"]
    assert [a["agent"] for a in agents] == ["extraction", "examination", "sharia", "screening", "release", "supervisor"] and {a["state"] for a in agents} == {"running"}


# ---------------------------------------------------------------------------------------------- stop control: single writer (WF-2, WF-2b, T5)
def test_stop_writes_layer1_then_the_named_value_then_polls_then_journals(world):
    oid = "0a0a0a0a-0000-4000-8000-000000000001"
    r = call(world, "POST", "/api/agents/extraction/stop", stop_headers(oid=oid), {"reason": "model drift"})
    assert r.status == 200 and r.body == {"agent": "extraction", "state": "stopped", "confirmed": True}
    assert world.apim.layer1_at_put == {"stopped": 0}                                        # layer 1 was already stopped when the PUT happened
    assert [c[0] for c in world.apim.calls] == ["PUT", "GET"] and world.apim.calls[0] == ("PUT", "extraction", "stopped")
    assert world.sql.q("SELECT enabled, changed_by, reason FROM agent_switch WHERE agent_name = 'extraction'") == [(0, oid, "model drift")]
    ev = world.sql.q("SELECT event_type, actor, detail_json FROM workflow_event WHERE presentation_ref = 'SYS-KILLSWITCH'")
    assert ev[0][0] == "agent_stopped" and ev[0][1] == oid and json.loads(ev[0][2]) == {"agent": "extraction", "confirmed": True, "layer1": "tf.agent_switch", "layer2": "tf-ks-extraction"}
    assert journal_ok(world, "SYS-KILLSWITCH")
    assert world.store.agent_enabled("tf-extraction") is False                               # effective from the next step


def test_the_named_value_write_is_asynchronous_so_the_writer_polls_until_the_read_back_matches():
    world = World(lag=3)
    r = call(world, "POST", "/api/agents/extraction/stop", stop_headers())
    assert r.status == 200 and [c[0] for c in world.apim.calls].count("GET") == 4 and world.sleeps == [5, 5, 5]


def test_a_stop_that_is_not_confirmed_in_90_seconds_is_a_504_but_layer1_stays_stopped():
    world = World(never_confirm=True)
    r = call(world, "POST", "/api/agents/extraction/stop", stop_headers())
    assert r.status == 504 and r.body["error"] == "KS_UNCONFIRMED"
    assert world.sql.q("SELECT enabled FROM agent_switch WHERE agent_name = 'extraction'") == [(0,)]
    assert json.loads(world.sql.q("SELECT detail_json FROM workflow_event WHERE event_type = 'agent_stopped'")[0][0])["confirmed"] is False
    assert sum(world.sleeps) <= 90 and sum(world.sleeps) >= 85


def test_rearm_is_head_of_trade_ops_only_and_orders_named_value_poll_then_layer1():
    world = World()
    call(world, "POST", "/api/agents/extraction/stop", stop_headers("ModelOwner"))
    denied = call(world, "POST", "/api/agents/extraction/rearm", stop_headers("ModelOwner"))
    assert denied.status == 403 and denied.body["error"] == "ROLE_NOT_ALLOWED"
    assert world.sql.q("SELECT enabled FROM agent_switch WHERE agent_name = 'extraction'") == [(0,)]            # still stopped
    ok = call(world, "POST", "/api/agents/extraction/rearm", stop_headers("HeadTradeOps"))
    assert ok.status == 200 and ok.body["state"] == "running"
    assert world.apim.layer1_at_put["running"] == 0                                         # the PUT happened while layer 1 was still stopped
    assert world.sql.q("SELECT enabled FROM agent_switch WHERE agent_name = 'extraction'") == [(1,)]
    kinds = [r[0] for r in world.sql.q("SELECT event_type FROM workflow_event WHERE presentation_ref = 'SYS-KILLSWITCH' ORDER BY event_id")]
    assert kinds == ["agent_stopped", "agent_rearmed"] and journal_ok(world, "SYS-KILLSWITCH")


def test_a_rearm_that_cannot_be_confirmed_leaves_the_agent_stopped():
    world = World()
    call(world, "POST", "/api/agents/extraction/stop", stop_headers("HeadTradeOps"))
    world.apim.never = True
    r = call(world, "POST", "/api/agents/extraction/rearm", stop_headers("HeadTradeOps"))
    assert r.status == 504 and world.sql.q("SELECT enabled FROM agent_switch WHERE agent_name = 'extraction'") == [(0,)]


def test_head_of_trade_ops_may_stop_and_an_unknown_agent_is_a_404(world):
    assert call(world, "POST", "/api/agents/release/stop", stop_headers("HeadTradeOps")).status == 200
    assert call(world, "POST", "/api/agents/nobody/stop", stop_headers()).status == 404 and world.apim.calls[-1][1] == "release"


def test_manual_resume_route_takes_the_head_or_team_lead_with_step_up_from_the_forwarded_user_token(world):
    path = "/api/presentations/PRS-1/manual-resume"
    assert call(world, "POST", path, stop_headers("HeadTradeOps", auth_age=3600)).body == {"error": "STALE_AUTH"}
    assert call(world, "POST", path, stop_headers("HeadTradeOps", auth_age=None)).status == 403
    assert call(world, "POST", path, headers("Svc.Workbench")).status == 401                           # no forwarded user token
    for role in ("Examiner", "ModelOwner", "SecondApprover", "Auditor.ReadOnly"):
        assert call(world, "POST", path, stop_headers(role)).status == 403, role
    for role in ("HeadTradeOps", "ExamTeamLead"):                                                      # authenticated; this world has no event service, so the handler answers 503
        assert call(world, "POST", path, stop_headers(role)).body == {"error": "NOT_CONFIGURED"}, role
    assert call(world, "POST", path, headers("Svc.Workflow", assertion=user_token("HeadTradeOps"))).status == 403
    assert world.sql.q("SELECT count(*) FROM workflow_event WHERE event_type = 'manual_queue_entered'") == [(0,)]


def test_step_up_identity_and_assertion_rules_are_enforced_in_code(world):
    path = "/api/agents/extraction/stop"
    assert call(world, "POST", path, stop_headers(auth_age=3600)).body == {"error": "STALE_AUTH"}
    assert call(world, "POST", path, stop_headers(auth_age=None)).status == 403
    assert call(world, "POST", path, headers("Svc.Workbench")).status == 401                           # no forwarded user token: the workbench's own token is not a human
    mi_assertion = headers("Svc.Workbench", assertion=user_token("ModelOwner", app_only=True))
    assert call(world, "POST", path, mi_assertion).status == 403                                       # an app-only token in the assertion header is refused
    wrong_role = stop_headers("Examiner")
    assert call(world, "POST", path, wrong_role).status == 403
    wrong_aud = headers("Svc.Workbench", assertion=user_token("ModelOwner", aud="not-the-workbench"))
    assert call(world, "POST", path, wrong_aud).status == 401
    assert call(world, "POST", path, headers("Svc.Workflow", assertion=user_token("ModelOwner"))).status == 403          # wrong caller app role
    assert world.apim.calls == [] and world.sql.q("SELECT enabled FROM agent_switch WHERE agent_name = 'extraction'") == [(1,)]


def test_the_workbench_cannot_write_a_forged_identity_through_the_body(world):
    victim = "0a0a0a0a-0000-4000-8000-0000000000ff"
    oid = "0a0a0a0a-0000-4000-8000-000000000002"
    r = call(world, "POST", "/api/agents/extraction/stop", stop_headers(oid=oid), {"reason": "x", "oid": victim, "actor_oid": victim, "approver_oid": victim})
    assert r.status == 200
    assert world.sql.q("SELECT changed_by FROM agent_switch WHERE agent_name = 'extraction'") == [(oid,)]


def test_the_arm_client_calls_only_the_named_value_resource_with_the_pinned_api_version():
    from tf_workflow.config import WorkflowConfig
    from tf_workflow.services.killswitch import ApimNamedValues, ControlRefused
    from tfdemo_common.config import Settings

    class Resp:
        def __init__(self, status, body=None): self.status_code, self._b = status, body
        def json(self): return self._b

    class Session:
        def __init__(self): self.calls = []
        def put(self, url, **kw): self.calls.append(("PUT", url, kw)); return Resp(202)
        def get(self, url, **kw): self.calls.append(("GET", url, kw)); return Resp(200, {"properties": {"value": "stopped"}})

    cfg = WorkflowConfig(Settings(tenant_id=support.TENANT), subscription_id="sub1", apim_name="apim-x", apim_rg="rg-x")
    s = Session()
    apim = ApimNamedValues(cfg, lambda: "arm-token", session=s)
    apim.put("extraction", "stopped")
    assert apim.get("extraction") == "stopped"
    method, url, kw = s.calls[0]
    assert url == "https://management.azure.com/subscriptions/sub1/resourceGroups/rg-x/providers/Microsoft.ApiManagement/service/apim-x/namedValues/tf-ks-extraction?api-version=2024-05-01"
    assert kw["json"] == {"properties": {"displayName": "tf-ks-extraction", "value": "stopped", "secret": False}} and kw["headers"] == {"Authorization": "Bearer arm-token"}
    with pytest.raises(ControlRefused):
        apim.put("../../policies", "x")                                                     # only the six switches can be addressed
    with pytest.raises(ControlRefused) as e:
        ApimNamedValues(WorkflowConfig(Settings(tenant_id=support.TENANT)), lambda: "t")
    assert e.value.status == 503
