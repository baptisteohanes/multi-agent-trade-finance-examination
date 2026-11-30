"""AML case management: write-only alerts, unique per presentation, run and type, supported by the data of the run; one case per presentation; Compliance/Auditor console."""

from __future__ import annotations

import json

import pytest

import support
from conftest import Env

ALERT = {"presentation_ref": "PRS-1", "run_id": "SR-1", "alert_type": "SANCTIONS", "rule_ids": [], "summary": "Notify party resembles list entry SYN-E1."}
FLAGS = [{"rule_id": "TBML-PRICE", "title": "price", "result": "flag", "facts": "x"}, {"rule_id": "TBML-VESSEL", "title": "vessel", "result": "alert_recommended", "facts": "y"}]


def test_a_sanctions_alert_is_written_and_the_answer_is_write_only(env, client, adapters):
    env.db.add_run()
    r = client.post("/aml/alerts", json=ALERT, headers=adapters)
    assert r.status_code == 200 and set(r.json()) == {"alert_ref", "raised_at"} and "Notify" not in r.text and "case" not in r.text
    row = env.db.execute("SELECT alert_type, severity, raised_by_agent, status, summary, case_id FROM aml.aml_alert")[0]
    assert row[:5] == ("SANCTIONS", "high", "screening", "open", ALERT["summary"]) and row[5]
    assert env.db.execute("SELECT presentation_ref, status, highest_severity FROM aml.aml_case") == [("PRS-1", "open", "high")]


def test_an_alert_is_unique_per_presentation_run_and_type_and_the_repeat_returns_the_same_reference(env, client, adapters):
    env.db.add_run(flags=FLAGS)
    first = client.post("/aml/alerts", json=ALERT, headers=adapters).json()
    assert client.post("/aml/alerts", json=ALERT, headers=adapters).json() == first
    other_type = client.post("/aml/alerts", json=dict(ALERT, alert_type="TBML", rule_ids=["TBML-PRICE"]), headers=adapters).json()
    assert other_type["alert_ref"] != first["alert_ref"]
    assert env.db.execute("SELECT COUNT(*) FROM aml.aml_alert") == [(2,)] and env.db.execute("SELECT COUNT(*) FROM aml.aml_case") == [(1,)]      # one case per presentation


def test_the_case_keeps_the_highest_severity_of_its_alerts(env, client, adapters):
    env.db.add_run(flags=FLAGS)
    client.post("/aml/alerts", json=dict(ALERT, alert_type="TBML", rule_ids=["TBML-PRICE"]), headers=adapters)
    assert env.db.execute("SELECT highest_severity FROM aml.aml_case") == [("medium",)]            # only a plain flag was referenced
    client.post("/aml/alerts", json=dict(ALERT, alert_type="SANCTIONS"), headers=adapters)
    assert env.db.execute("SELECT highest_severity FROM aml.aml_case") == [("high",)]
    client.post("/aml/alerts", json=dict(ALERT, alert_type="OTHER"), headers=adapters)
    assert env.db.execute("SELECT highest_severity FROM aml.aml_case") == [("high",)]              # never lowered
    assert env.db.execute("SELECT severity FROM aml.aml_alert WHERE alert_type = 'OTHER'") == [("low",)]


def test_a_tbml_alert_needs_flags_and_known_rule_ids_and_takes_its_severity_from_them(env, client, adapters):
    env.db.add_run("SR-1", flags=None)
    assert client.post("/aml/alerts", json=dict(ALERT, alert_type="TBML", rule_ids=["TBML-PRICE"]), headers=adapters).json() == {"error": "ALERT_NOT_SUPPORTED_BY_RUN"}
    env.db.add_run("SR-2", flags=FLAGS)
    unknown = client.post("/aml/alerts", json=dict(ALERT, run_id="SR-2", alert_type="TBML", rule_ids=["TBML-NOPE"]), headers=adapters)
    assert unknown.status_code == 422 and unknown.json() == {"error": "UNKNOWN_RULE_ID"}
    assert client.post("/aml/alerts", json=dict(ALERT, run_id="SR-2", alert_type="TBML", rule_ids=["TBML-VESSEL"]), headers=adapters).status_code == 200
    assert env.db.execute("SELECT severity FROM aml.aml_alert WHERE screening_run_id = 'SR-2'") == [("high",)]


def test_a_sanctions_alert_needs_a_matched_entity_and_a_dual_use_alert_needs_a_classification(env, client, adapters):
    env.db.add_run("SR-1", outcome="clear", entities=(("P1", "clear"),))
    assert client.post("/aml/alerts", json=ALERT, headers=adapters).json() == {"error": "ALERT_NOT_SUPPORTED_BY_RUN"}
    assert client.post("/aml/alerts", json=dict(ALERT, alert_type="DUAL_USE"), headers=adapters).json() == {"error": "ALERT_NOT_SUPPORTED_BY_RUN"}
    env.db.insert("scr.goods_classification_result", result_id="g1", presentation_ref="PRS-1", goods_sha256="s", classes_json=json.dumps(["dual_use"]))
    assert client.post("/aml/alerts", json=dict(ALERT, alert_type="DUAL_USE"), headers=adapters).status_code == 200
    assert env.db.execute("SELECT severity FROM aml.aml_alert WHERE alert_type = 'DUAL_USE'") == [("medium",)]


@pytest.mark.parametrize("setup, change, code", [
    ({}, {"run_id": "SR-404"}, "RUN_NOT_FOUND"),
    ({}, {"presentation_ref": "PRS-2"}, "RUN_PRESENTATION_MISMATCH"),
    ({"status": "running", "outcome": None}, {}, "RUN_NOT_COMPLETE"),
])
def test_an_alert_for_a_missing_foreign_or_unfinished_run_is_refused(env, client, adapters, setup, change, code):
    env.db.add_run(**setup)
    r = client.post("/aml/alerts", json=dict(ALERT, **change), headers=adapters)
    assert r.status_code == 422 and r.json() == {"error": code} and env.db.execute("SELECT COUNT(*) FROM aml.aml_alert") == [(0,)]


def test_the_summary_is_bounded_and_unknown_fields_are_refused(client, adapters):
    assert client.post("/aml/alerts", json=dict(ALERT, summary="x" * 1001), headers=adapters).status_code == 422
    assert client.post("/aml/alerts", json=dict(ALERT, severity="low"), headers=adapters).status_code == 422          # the agent cannot choose the severity


def test_only_the_adapters_may_raise_an_alert(env, client, workflow):
    env.db.add_run()
    for headers in (workflow, support.bearer(support.app_token("Svc.Workbench")), support.bearer(support.app_token("Svc.Apim"))):
        assert client.post("/aml/alerts", json=ALERT, headers=headers).status_code == 403


# ---------------------------------------------------------------- console
def test_the_console_serves_holds_cases_and_alerts_read_only(env, client, adapters):
    env.db.add_run(flags=FLAGS)
    client.post("/cbs/holds", json={"presentation_ref": "PRS-1", "run_id": "SR-1", "entity_refs": ["P1"], "reason_code": "SANCTIONS_POTENTIAL_MATCH"}, headers=adapters)
    client.post("/aml/alerts", json=ALERT, headers=adapters)
    client.post("/aml/alerts", json=dict(ALERT, alert_type="TBML", rule_ids=["TBML-PRICE"]), headers=adapters)
    wb = support.bearer(support.app_token("Svc.Workbench"))
    holds = client.get("/cbs/console/holds", headers=wb).json()["holds"]
    assert holds[0]["clocks"][0]["seconds_remaining"] is not None and client.get(f"/cbs/console/holds/{holds[0]['hold_id']}", headers=wb).status_code == 200
    alerts = client.get("/aml/console/alerts", params={"presentation_ref": "PRS-1"}, headers=wb).json()["alerts"]
    assert {a["alert_type"] for a in alerts} == {"SANCTIONS", "TBML"} and alerts[0]["summary"]
    cases = client.get("/aml/console/cases", headers=wb).json()["cases"]
    assert cases[0]["alerts"] == 2 and cases[0]["highest_severity"] == "high"
    detail = client.get(f"/aml/console/cases/{cases[0]['case_id']}", headers=wb).json()
    assert len(detail["alert_list"]) == 2
    assert client.get("/aml/console/cases/none", headers=wb).status_code == 404 and client.get("/cbs/console/holds/none", headers=wb).status_code == 404
    for path in ("/cbs/console/holds", "/aml/console/cases"):
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)(path, headers=wb).status_code == 403


def test_the_console_is_closed_to_the_adapters_and_the_workflow(env, client, adapters, workflow):
    for headers in (adapters, workflow, support.bearer(support.app_token("Svc.BankSystems"))):
        for path in ("/cbs/console/holds", "/aml/console/alerts", "/aml/console/cases"):
            assert client.get(path, headers=headers).status_code == 403


def test_console_scope_mode_admits_only_compliance_and_the_auditor():
    env = Env(console_user_scope=True)
    client, wb = env.client(), support.app_token("Svc.Workbench")
    paths = ("/cbs/console/holds", "/aml/console/alerts", "/aml/console/cases")
    for path in paths:
        assert client.get(path, headers=support.bearer(wb)).json() == {"error": "MISSING_USER_ASSERTION"}
        for ok in ("Compliance.Officer", "Auditor.ReadOnly"):
            assert client.get(path, headers=support.with_user(wb, support.user_token(ok))).status_code == 200
        for no in ("RelationshipManager", "PaymentsOps", "TradeOps.Officer", "Examiner", "SecondApprover", "HeadTradeOps"):
            assert client.get(path, headers=support.with_user(wb, support.user_token(no))).status_code == 403
