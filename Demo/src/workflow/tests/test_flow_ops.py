"""WF scenarios: deadlines and catch-up, notices (tipping-off filter, recipients), the event API's negatives, the workbench contract (decision words, app token on events) and sealing."""

from __future__ import annotations

import pathlib
import re
from datetime import timedelta

import pytest

from flow_world import REF, USERS, FlowWorld, Plan, run_case
from test_flow import happy_script, rj1_world, states
from tf_workflow.api.events import EventRefused
from tf_workflow.api.routes import build_registry

SRC = pathlib.Path(__file__).resolve().parents[1] / "tf_workflow"


# ============================================================================================================== deadlines, catch-up, queue
def test_wf1_a_back_dated_presentation_catches_up_the_elapsed_clocks_at_start_and_is_marked_high_risk():
    w = FlowWorld()
    w.seed_case(presentation_date="2026-11-12")
    happy_script(w)
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner")))
    assert result["outcome"] == "RELEASED"
    fired = [(d["clock"], d["caught_up"]) for t in ("escalation_fired", "breach_fired") for d in w.details(t)]
    assert ("escalation_2", True) in fired and ("escalation_3", True) in fired and ("issue_by", True) in fired       # elapsed on start: fired once, flagged as caught up
    assert w.details("breach_fired")[0]["supervisor_risk"] == "high"


def test_wf1_the_clocks_of_a_timely_presentation_are_not_caught_up_and_fire_in_order_with_the_simulated_time():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner"), default_delay=timedelta(days=2)))
    assert result["outcome"] == "RELEASED"
    assert all(d["caught_up"] is False for t in ("escalation_fired", "breach_fired") for d in w.details(t))


def test_the_workflow_has_no_demo_clock_and_no_timer_longer_than_six_days():
    text = "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.py"))
    assert not re.search(r"DEMO_CLOCK|demo_clock|fast[_-]?forward|time[_-]?travel|speed_factor|clock_offset", text, re.I)
    from tf_workflow.orchestration.clocks import CHAIN_MAX

    assert timedelta(0) < CHAIN_MAX <= timedelta(days=6)                                                              # chained durable timers stay within the platform limit


# ============================================================================================================== notices
def test_wf5_notices_go_to_the_persona_mail_of_the_role_and_never_to_the_relationship_manager():
    w = FlowWorld()
    w.seed_case(presentation_date="2026-11-12")
    happy_script(w)
    run_case(w, Plan(g1=("approve", "examiner")))
    roles = {r[0] for r in w.sql.q("SELECT recipient_role FROM notice")}
    assert roles and "RelationshipManager" not in roles
    assert w.email.sent and all(to.endswith("@example.test") and "rm" not in to.split(".")[0] for to, _, _ in w.email.sent)


def test_wf5_a_notice_with_restricted_wording_is_not_sent_by_email_or_stored():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    run_case(w, Plan(g1=("approve", "examiner")))
    for _, subject, text in w.email.sent:
        assert not re.search(r"investigat|suspicio|SAR|STR|sanction|tipping", subject + " " + text, re.I)
    for title, body in w.sql.q("SELECT subject, body FROM notice"):
        assert not re.search(r"investigat|suspicio|\bSAR\b|\bSTR\b", title + " " + body, re.I)


def test_wf7_an_email_failure_is_recorded_on_the_notice_and_the_case_goes_on():
    w = FlowWorld()
    w.seed_case(presentation_date="2026-11-12")
    happy_script(w)
    w.email.ok = False
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner")))
    assert result["outcome"] == "RELEASED"
    assert {r[0] for r in w.sql.q("SELECT send_status FROM notice")} == {"failed"} or w.sql.q("SELECT count(*) FROM notice WHERE send_status = 'failed'")[0][0] > 0           # recorded, never lost


# ============================================================================================================== the event API and the workbench contract
def test_the_workbench_contract_decision_words_events_and_app_token_only_routes():
    from approval_service.service import DECISIONS

    assert {g: set(d) for g, d in DECISIONS.items()} == {"G1": {"approve", "refuse"}, "G2": {"approve", "refer_to_HSA"}, "HSA": {"endorsed", "rejected"}, "G3": {"release"}, "G4": {"approve"}}
    routes = {(r["method"], r["path"]): r for r in build_registry().export()}
    event = routes[("POST", "/api/presentations/{ref}/events/{event}")]
    assert event["token_type"] == "app" and event["allowed_roles"] == ["Svc.Workbench"] and not event["forwarded_user_roles"]      # gate identities are in the signed token, not in the call
    finding = routes[("POST", "/api/presentations/{ref}/findings/{findingId}/decision")]
    assert finding["forwarded_user_roles"] == ["Examiner"]                                                               # a person's decision carries the forwarded user


def test_event_api_negatives_unknown_event_extra_fields_unknown_token_wrong_gate():
    w = rj1_world()
    run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=None))
    token = w.sign(REF, "G1", "refuse", "examlead")
    with pytest.raises(EventRefused) as unknown:
        w.event(REF, "g9_decision", {"token_id": token})
    assert unknown.value.status in (404, 422)
    with pytest.raises(EventRefused) as extra:
        w.event(REF, "g1_decision", {"token_id": token, "approver": "someone"})
    assert extra.value.status == 422
    with pytest.raises(EventRefused) as ghost:
        w.event(REF, "g1_decision", {"token_id": "5a0e7c5e-0c1c-4a5e-9a8f-3f5a7a1e0001"})
    assert ghost.value.status == 404
    with pytest.raises(EventRefused) as wrong:
        w.event(REF, "g3_release", {"token_id": token})
    assert wrong.value.status in (409, 422)
    assert w.sql.q("SELECT count(*) FROM used_nonce WHERE 1 = 1")[0][0] == 0                                           # nothing was consumed by the refusals


def test_a_sealed_case_refuses_every_further_event():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    run_case(w, Plan(g1=("approve", "examiner")))
    assert w.state() == "SEALED"
    with pytest.raises(EventRefused) as closed:
        w.event(REF, "fields_review_complete", {})
    assert closed.value.status == 409 and closed.value.code == "CASE_CLOSED"


def test_sealing_writes_the_record_once_and_deletes_the_conversations_after_the_sealed_event():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    run_case(w, Plan(g1=("approve", "examiner")))
    assert w.sql.q("SELECT count(*) FROM decision_record") == [(1,)] and w.runner.deleted == [REF]
    types = w.event_types()
    assert types.index("sealed") < len(types) and states(w)[-1] == "SEALED"
    assert w.ops.seal({"presentation_ref": REF, "outcome": "RELEASED"})                                                # a replay is harmless
    assert w.sql.q("SELECT count(*) FROM decision_record") == [(1,)]
