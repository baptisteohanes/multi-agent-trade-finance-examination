"""List administration (SC-8), re-screening, the console and the edge: roles, forwarded user, step-up, deny by default, RM sweep."""

from __future__ import annotations

import pytest

import support
from conftest import Env
from support import party, screening_body
from tfdemo_common.tipping_off import find_terms

WORKBENCH = support.app_token("Svc.Workbench")


def admin_headers(role: str = "Compliance.Officer", auth_time_ago: int | None = 10) -> dict[str, str]:
    return support.with_user(WORKBENCH, support.user_token(role, auth_time_ago=auth_time_ago))


NEW_ENTRY = {"publisher": "SYN-LIST", "entry": {"entry_ref": "SYN-NEW1", "entry_type": "entity", "name": "Baltic Marine Supplies", "aliases": ["BMS Shipping"], "script": "latin", "country": "ae",
                                                 "identifiers": []}}


def test_sc8_a_list_entry_creates_a_new_version_notifies_the_workflow_and_changes_the_next_screening(env):
    client, adapters = env.client(), support.bearer(support.app_token())
    first = client.post("/scr/runs", json=screening_body("PRS-1", parties=[party("P1", "Baltic Marine Supplies Ltd")]), headers=adapters).json()
    assert first["results"][0]["result"] == "no_match"

    added = client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=admin_headers())
    assert added.status_code == 201
    body = added.json()
    assert body["version_no"] == "v2" and body["previous_version_no"] == "v1" and body["entries_total"] == 5 and body["workflow_notified"] is True
    assert env.notifier.calls == [{"publisher": "SYN-LIST", "version_no": "v2", "entry_ref": "SYN-NEW1", "changed_at": body["retrieved_at"]}]
    assert env.db.execute("SELECT version_no, is_active FROM scr.list_version ORDER BY version_no") == [("v1", 0), ("v2", 1)]       # the old version stays readable, inactive
    assert env.db.execute("SELECT COUNT(*) FROM scr.sanctions_list_entry WHERE version_no = 'v2'") == [(5,)]

    again = client.post("/scr/rescreen", json={"presentation_ref": "PRS-1", "moment": "list_change", "run_id": "SR-LC-1"}, headers=support.bearer(support.app_token("Svc.Workflow")))
    assert again.status_code == 200
    out = again.json()
    assert out["run_id"] == "SR-LC-1" and out["moment"] == "list_change" and out["overall_outcome"] == "potential_match"
    assert out["results"][0]["result"] == "potential_match" and out["results"][0]["list_entry_ref"] == "SYN-NEW1"
    assert out["lists"][0]["version"] == "v2" and out["lists"][0]["sha256"] != first["lists"][0]["sha256"]
    assert env.db.execute("SELECT moment FROM scr.screening_run WHERE run_id = 'SR-LC-1'") == [("list_change",)]
    # the replay is idempotent on run_id and the first run still reports the version it used
    assert client.post("/scr/rescreen", json={"presentation_ref": "PRS-1", "moment": "list_change", "run_id": "SR-LC-1"}, headers=support.bearer(support.app_token("Svc.Workflow"))).json() == out
    assert client.post("/scr/runs", json=screening_body("PRS-1", run_id=first["run_id"]), headers=adapters).json()["lists"][0]["version"] == "v1"


def test_a_notice_that_cannot_be_delivered_does_not_undo_the_list_change():
    env = Env(notifier_ok=False)
    r = env.client().post("/scr/admin/list-entries", json=NEW_ENTRY, headers=admin_headers())
    assert r.status_code == 201 and r.json()["workflow_notified"] is False
    assert env.db.execute("SELECT version_no FROM scr.list_version WHERE is_active = 1") == [("v2",)]


def test_list_administration_refuses_duplicates_unknown_lists_and_bad_entries(env):
    client = env.client()
    assert client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=admin_headers()).status_code == 201
    dup = dict(NEW_ENTRY, entry=dict(NEW_ENTRY["entry"], entry_ref="SYN-E1"))
    assert client.post("/scr/admin/list-entries", json=dup, headers=admin_headers()).json() == {"error": "DUPLICATE_ENTRY"}
    assert client.post("/scr/admin/list-entries", json=dict(NEW_ENTRY, publisher="NOPE"), headers=admin_headers()).json() == {"error": "UNKNOWN_LIST"}
    assert client.post("/scr/admin/list-entries", json=dict(NEW_ENTRY, entry=dict(NEW_ENTRY["entry"], entry_type="alien")), headers=admin_headers()).status_code == 422
    assert client.post("/scr/admin/list-entries", json=dict(NEW_ENTRY, entry=dict(NEW_ENTRY["entry"], entry_ref="bad ref!")), headers=admin_headers()).json() == {"error": "INVALID_ENTRY_REF"}


@pytest.mark.parametrize("role", ["Examiner", "SecondApprover", "RelationshipManager", "Auditor.ReadOnly", "PaymentsOps"])
def test_only_compliance_may_administer_the_lists(client, role):
    r = client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=admin_headers(role))
    assert r.status_code == 403 and r.json() == {"error": "ROLE_NOT_ALLOWED"}


def test_list_administration_needs_a_fresh_sign_in_and_a_user_behind_the_call(client):
    assert client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=admin_headers(auth_time_ago=600)).json() == {"error": "STALE_AUTH"}
    assert client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=admin_headers(auth_time_ago=None)).json() == {"error": "STALE_AUTH"}
    assert client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=support.bearer(WORKBENCH)).json() == {"error": "MISSING_USER_ASSERTION"}
    forwarded_app_token = support.with_user(WORKBENCH, support.app_token("Svc.Workbench"))
    assert client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=forwarded_app_token).status_code in (401, 403)
    wrong_audience = support.with_user(WORKBENCH, support.user_token(aud="someone-else"))
    assert client.post("/scr/admin/list-entries", json=NEW_ENTRY, headers=wrong_audience).status_code == 401


def test_rescreen_without_subjects_needs_a_prior_run_and_final_moment_takes_explicit_subjects(env):
    client, workflow = env.client(), support.bearer(support.app_token("Svc.Workflow"))
    assert client.post("/scr/rescreen", json={"presentation_ref": "PRS-9", "moment": "list_change"}, headers=workflow).json() == {"error": "NO_PRIOR_RUN"}
    hub = support.bearer(support.app_token("Svc.BankSystems"))
    r = client.post("/scr/rescreen", json={"presentation_ref": "PRS-9", "moment": "final", "run_id": "FIN-1", "subjects": {"parties": [party("B1", "Qasr Al-Noor Trading", role="beneficiary")]}}, headers=hub)
    assert r.status_code == 200 and r.json()["overall_outcome"] == "potential_match" and r.json()["moment"] == "final"
    assert env.db.execute("SELECT moment, requested_by FROM scr.screening_run WHERE run_id = 'FIN-1'") == [("final", "payment-hub")]


def test_rescreen_while_the_engine_is_off_is_pending(env):
    env.db.execute("UPDATE scr.screening_config SET engine_available = 0")
    out = env.client().post("/scr/rescreen", json={"presentation_ref": "PRS-9", "moment": "final", "run_id": "FIN-1", "subjects": {"parties": [party("B1", "Anyone")]}},
                            headers=support.bearer(support.app_token("Svc.BankSystems"))).json()
    assert out["status"] == "pending" and out["overall_outcome"] is None


# ---------------------------------------------------------------- console
def test_console_is_read_only_and_serves_lists_versions_runs_reference_and_config(env):
    client, wb = env.client(), support.bearer(WORKBENCH)
    run = client.post("/scr/runs", json=screening_body(parties=[party("P1", "Qasr Al-Noor Trading FZE")]), headers=support.bearer(support.app_token())).json()
    lists = client.get("/scr/console/lists", headers=wb).json()["lists"]
    assert lists == [{"publisher": "SYN-LIST", "version_no": "v1", "retrieved_at": "2027-01-01T00:00:00Z", "sha256": "a" * 64, "is_active": True, "label": "synthetic list", "entries": 4}]
    assert len(client.get("/scr/console/lists/SYN-LIST/v1/entries", headers=wb).json()["entries"]) == 4
    assert client.get("/scr/console/runs", params={"presentation_ref": "PRS-1"}, headers=wb).json()["runs"][0]["moment"] == "presentation"
    detail = client.get(f"/scr/console/runs/{run['run_id']}", headers=wb).json()
    assert detail["input"]["parties"][0]["original_name"] == "Qasr Al-Noor Trading FZE"
    assert next(r for r in detail["results"] if r["entity_ref"] == "P1")["explain"]["components"]["exact"] == 1.0
    config = client.get("/scr/console/config", headers=wb).json()
    assert config["match_threshold"] == 0.9 and config["label"].startswith("simulator setting") and len(config["tbml_rules"]) == 7
    assert client.get("/scr/console/reference/country_risk", headers=wb).json()["records"][0]["record_id"] == "AE"
    assert client.get("/scr/console/reference/passwords", headers=wb).status_code == 404
    assert client.get("/scr/console/runs/SR-none", headers=wb).status_code == 404
    for method in ("post", "put", "delete", "patch"):
        assert getattr(client, method)("/scr/console/lists", headers=wb).status_code == 403          # no write method is registered for the console


def test_console_scope_mode_requires_the_forwarded_persona_as_well():
    env = Env(console_user_scope=True)
    client = env.client()
    assert client.get("/scr/console/lists", headers=support.bearer(WORKBENCH)).json() == {"error": "MISSING_USER_ASSERTION"}
    assert client.get("/scr/console/lists", headers=support.with_user(WORKBENCH, support.user_token("Auditor.ReadOnly"))).status_code == 200
    for role in ("RelationshipManager", "Compliance.Officer", "TradeOps.Officer", "PaymentsOps", "Examiner"):
        assert client.get("/scr/console/lists", headers=support.with_user(WORKBENCH, support.user_token(role))).status_code == 403


# ---------------------------------------------------------------- the edge
def concrete(path: str) -> str:
    return path.replace("**", "x").replace("{dataset}", "vessel_registry").replace("{publisher}", "SYN-LIST").replace("{version_no}", "v1").replace("{run_id}", "SR-x") \
               .replace("{ref}", "PRS-1")


def test_every_registered_route_is_deny_by_default(env):
    client = env.client()
    routes = [r for r in env.registry.export() if r["token_type"] != "public"]
    assert len(routes) == 7
    wrong_app_role = support.bearer(support.app_token("Svc.Apim"))
    user = support.bearer(support.user_token("Compliance.Officer", aud=support.PLATFORM_CLIENT))
    user_wrong_aud = support.bearer(support.user_token("Compliance.Officer"))
    for r in routes:
        path = concrete(r["path"])
        assert client.request(r["method"], path).status_code == 401, r                                   # no token
        assert client.request(r["method"], path, headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401, r
        assert client.request(r["method"], path, headers=wrong_app_role).status_code == 403, r           # an app token without the route's role
        assert client.request(r["method"], path, headers=user).status_code == 403, r                     # a user token on an app route
        assert client.request(r["method"], path, headers=user_wrong_aud).status_code == 401, r           # a token issued for the workbench is not a platform token


def test_health_is_the_only_anonymous_route_and_touches_no_sql(env):
    client = env.client()
    env.db.raw.close()                                          # any SQL access would now fail
    assert client.get("/healthz").json() == {"status": "ok"}
    assert [r["path"] for r in env.registry.export() if r["token_type"] == "public"] == ["/healthz"]


def env_registry_match(method: str, path: str):
    from sim_screening.routes import build_registry

    return build_registry().match(method, path)


def test_unregistered_routes_and_methods_are_403_even_with_a_valid_role(client, adapters):
    assert client.get("/scr/secret", headers=adapters).status_code == 403
    assert client.delete("/scr/runs", headers=adapters).status_code == 403
    assert client.get("/scr/runs", headers=adapters).status_code == 403
    assert env_registry_match("POST", "/scr/../scr/runs") is None                       # a path with dot segments never borrows another route's allow-list
    assert client.post("/docs/anything", headers=adapters).status_code == 403


def test_a_token_for_another_audience_or_tenant_or_expired_is_401(client):
    assert client.get("/scr/goods/PRS-1", headers=support.bearer(support.app_token("Svc.Adapters", aud="other"))).status_code == 401
    assert client.get("/scr/goods/PRS-1", headers=support.bearer(support.app_token("Svc.Adapters", tid=support.TENANT[::-1]))).status_code == 401
    assert client.get("/scr/goods/PRS-1", headers=support.bearer(support.app_token("Svc.Adapters", exp=int(support.NOW) - 3600))).status_code == 401


@pytest.mark.parametrize("persona", ["RelationshipManager"])
def test_rm_sweep_no_route_answers_the_relationship_manager_and_no_error_body_carries_a_restricted_term(env, persona):
    rm_user = support.bearer(support.user_token(persona))
    rm_behind_workbench = support.with_user(WORKBENCH, support.user_token(persona))
    # default mode: a user token never passes an app route; the workbench app token is the trusted caller, so the RM scope on the console is the workbench's job (interfaces 4.3)
    client = env.client()
    for r in env.registry.export():
        if r["token_type"] == "public":
            continue
        resp = client.request(r["method"], concrete(r["path"]), headers=rm_user)
        assert resp.status_code in (401, 403), (r, resp.status_code)
        assert not find_terms(resp.text, strict_gates=True), (r, resp.text)
        if r["forwarded_user_roles"]:
            resp = client.request(r["method"], concrete(r["path"]), headers=rm_behind_workbench)
            assert resp.status_code == 403 and not find_terms(resp.text, strict_gates=True), r
    # console-scope mode: the RM is refused on every route even behind the workbench app token
    scoped_env = Env(console_user_scope=True)
    scoped = scoped_env.client()
    for r in scoped_env.registry.export():
        if r["token_type"] == "public":
            continue
        resp = scoped.request(r["method"], concrete(r["path"]), headers=rm_behind_workbench)
        assert resp.status_code in (401, 403), (r, resp.status_code)
        assert not find_terms(resp.text, strict_gates=True), (r, resp.text)
