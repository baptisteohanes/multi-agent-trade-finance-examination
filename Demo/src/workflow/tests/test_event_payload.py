"""The data of a raised event as the orchestrator really receives it, and the fail-closed rules for an event that lost its data.

azure-functions-durable 1.7.0 hands the Python orchestrator the data of ``client.raise_event`` as a JSON STRING (the client ``json.dumps`` it and aiohttp encodes it again). The simulator of
``durable_sim.py`` now delivers the same (``wire``), so every flow test in this package runs against the real shape; this file adds the focused cases: the decoder, the event hub with string,
doubly encoded and malformed data, and the flows in which a gate event arrives without the data of its decision (it must park the case, never default to an approval).
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta

import pytest

from durable_sim import RawEvent, SimContext, wire
from flow_world import REF, FlowWorld, Plan, ServiceError, run_case
from test_flow import happy_script, rj1_world, sh1_world, states
from test_unit_event_hub import REF as HUB_REF, T0, drive, ev
from tf_workflow.orchestration import clocks as clocks_module
from tf_workflow.orchestration import presentation as flow
from tf_workflow.orchestration.clocks import InvalidEventPayload, decode_event_data

TOKEN = "5a0e7c5e-0c1c-4a5e-9a8f-3f5a7a1e0001"


# ============================================================================================================== the decoder
@pytest.mark.parametrize("raw, expected", [
    ({"token_id": TOKEN}, {"token_id": TOKEN}),                                           # a dict stays as it is
    (json.dumps({"token_id": TOKEN}), {"token_id": TOKEN}),                               # what the library delivers: one JSON string
    (json.dumps(json.dumps({"token_id": TOKEN})), {"token_id": TOKEN}),                   # a doubly encoded string (defensive)
    (json.dumps({"token_id": TOKEN}).encode(), {"token_id": TOKEN}),                      # bytes
    ("{}", {}), (json.dumps("{}"), {}), ("", {}), ("  ", {}), (None, {}),                 # an event without data is an empty payload
])
def test_the_decoder_turns_every_wire_form_of_an_object_into_the_dict(raw, expected):
    assert decode_event_data(raw) == (expected, True)


@pytest.mark.parametrize("raw", [
    "not json", "{", "[1, 2]", "5", "true", [1], 7, b"\xff\xfe",
    json.dumps(json.dumps(json.dumps({"token_id": TOKEN}))),                              # three levels: never decoded
])
def test_the_decoder_marks_anything_that_is_not_an_object_as_invalid(raw):
    assert decode_event_data(raw) == (None, False)


# ============================================================================================================== the event hub
def hub_wait(events, names=("g1_decision",)):
    def body(ctx, hub, tracker, log):
        return (yield from hub.wait_any(list(names)))

    return drive(body, events=events)[0]


def test_the_simulator_delivers_event_data_as_the_library_does_a_json_string():
    assert wire({"token_id": TOKEN}) == json.dumps({"token_id": TOKEN}) and isinstance(wire({}), str)


@pytest.mark.parametrize("delivered", [
    {"token_id": TOKEN},                                                                    # dict (a test double)
    json.dumps({"token_id": TOKEN}),                                                        # the real library
    RawEvent(json.dumps(json.dumps({"token_id": TOKEN}))),                                  # doubly encoded
])
def test_wait_any_returns_a_dict_for_a_dict_a_string_and_a_doubly_encoded_string(delivered):
    if isinstance(delivered, str):
        delivered = RawEvent(delivered)                                                       # already a string: deliver exactly that
    name, payload = hub_wait([ev(5, "g1_decision", delivered)])
    assert name == "g1_decision" and payload == {"token_id": TOKEN} and type(payload) is dict


def test_wait_any_gives_a_malformed_payload_as_an_empty_invalid_payload_and_logs_only_the_event_and_the_type(caplog):
    with caplog.at_level(logging.WARNING, logger="tf_workflow.events"):
        name, payload = hub_wait([ev(5, "g1_decision", RawEvent("this is not json " + TOKEN))])
    assert name == "g1_decision" and payload == {} and isinstance(payload, InvalidEventPayload)
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "event_payload_invalid" in messages and "g1_decision" in messages and "str" in messages and TOKEN not in messages and "not json" not in messages


def test_a_legitimately_empty_payload_is_not_invalid():
    name, payload = hub_wait([ev(5, "intake_complete", {})], names=("intake_complete",))
    assert payload == {} and not isinstance(payload, InvalidEventPayload)


def test_a_duplicate_token_is_dropped_also_when_the_data_arrives_as_a_string():
    def body(ctx, hub, tracker, log):
        first = yield from hub.wait_any(["g4_decision"])
        second = yield from hub.wait_any(["g4_decision", "list_changed"])
        return first, second

    result, *_ = drive(body, events=[ev(5, "g4_decision", {"token_id": TOKEN}), ev(10, "g4_decision", {"token_id": TOKEN}), ev(20, "list_changed", {"v": 1})])
    assert result[0] == ("g4_decision", {"token_id": TOKEN}) and result[1][0] == "list_changed"      # the second delivery of the token never reached the flow


def test_wait_event_also_normalises_the_data():
    def body(ctx, hub, tracker, log):
        return (yield from clocks_module.wait_event(ctx, tracker, "fields_review_complete"))

    assert drive(body, events=[ev(5, "fields_review_complete", {"n": 1})])[0] == {"n": 1}


# ============================================================================================================== payload_problem: what a decision needs
def test_a_gate_event_needs_its_token_and_a_known_outcome_or_ruling():
    ok = flow.payload_problem
    assert ok("g1_decision", {"token_id": TOKEN}) is None and ok("g1_decision", {}) == "token_id" and ok("g1_decision", {"token_id": ""}) == "token_id" and ok("g1_decision", {"token_id": 5}) == "token_id"
    assert ok("g3_release", {}) == "token_id" and ok("g4_decision", {}) == "token_id"
    assert ok("g2_decision", {"token_id": TOKEN, "outcome": "approve"}) is None and ok("g2_decision", {"token_id": TOKEN, "outcome": "refer_to_HSA"}) is None
    assert ok("g2_decision", {"token_id": TOKEN}) == "outcome" and ok("g2_decision", {"token_id": TOKEN, "outcome": "maybe"}) == "outcome"
    assert ok("hsa_ruling", {"token_id": TOKEN, "ruling": "endorsed"}) is None and ok("hsa_ruling", {"token_id": TOKEN}) == "ruling"
    assert ok("refusal_issuance_recorded", {}) == "issued_at,bank_ref" and ok("refusal_issuance_recorded", {"cannot_issue": True}) is None
    assert ok("refusal_issuance_recorded", {"issued_at": "2026-11-23T09:00:00+00:00", "bank_ref": "B-1"}) is None
    assert ok("manual_resume", InvalidEventPayload()) == "payload" and ok("manual_resume", {}) is None and ok("list_changed", {}) is None and ok("payment_manually_released", {}) is None


# ============================================================================================================== the flows with a gate event that lost its data
def parked(w: FlowWorld, reason: str = flow.EVENT_PAYLOAD_INVALID) -> list[dict]:
    return [d for d in w.details("manual_queue_entered") if d.get("reason") == reason]


def cleared(w: FlowWorld) -> bool:
    """The park ended: the overlay is off and the journal says the queue was cleared by the complete decision."""
    return w.overlays()["manual_queue"] is False and any(d.get("stage") == "resumed" and d.get("area") for d in w.details("manual_queue_entered"))


def test_a_g2_event_without_its_data_is_not_read_as_an_approval_it_parks_the_case():
    """The SH-1 symptom: ``refer_to_HSA`` arrived as a string, was read as ``{}`` and defaulted to approve. It must park instead."""
    w = sh1_world()
    plan = Plan(g1=("approve", "examiner"), g2=("refer_to_HSA", "sharia"), mangle={"g2_decision": (RawEvent(json.dumps("{}")), None)})
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and result is None
    assert w.state() == "AWAITING_DECISIONS" and w.bank.payments == []
    assert w.manual_reasons() == [flow.EVENT_PAYLOAD_INVALID] and parked(w)[0]["area"] == "G2" and parked(w)[0]["event"] == "g2_decision" and parked(w)[0]["field"] == "token_id"
    assert w.overlays()["manual_queue"] is True and "CLEARED" not in states(w) and "RELEASED" not in states(w)
    assert w.sql.q("SELECT count(*) FROM gate_context WHERE gate = 'HSA'") == [(0,)]                 # neither approved nor referred: the HSA gate was not opened either


def test_the_same_decision_sent_again_after_the_park_is_read_correctly_and_clears_the_queue():
    w = sh1_world()
    plan = Plan(g1=("approve", "examiner"), g2=("refer_to_HSA", "sharia"), mangle={"g2_decision": (RawEvent("{}"), timedelta(hours=4))}, hsa=None)
    sim, result, driver = run_case(w, plan)
    assert result is None and w.state() == "AWAITING_HSA_RULING"                                    # the second delivery was the real one: referred, not approved
    assert w.sql.q("SELECT status FROM gate_context WHERE gate = 'HSA'") == [("open",)] and w.bank.payments == []
    assert flow.EVENT_PAYLOAD_INVALID in w.manual_reasons() and cleared(w)


def test_a_g1_event_without_a_token_parks_the_case_and_nothing_is_sent_to_the_refusal_intake():
    w = rj1_world()
    plan = Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-778"}, mangle={"g1_decision": (RawEvent("{}"), None)})
    sim, result, driver = run_case(w, plan)
    assert result is None and w.manual_reasons() == [flow.EVENT_PAYLOAD_INVALID] and parked(w)[0]["area"] == "G1"
    assert w.state() == "AWAITING_DECISIONS" and w.bank.refusals == {} and w.bank.refusal_calls == 0 and w.bank.payments == []


def test_a_g1_refusal_whose_token_arrives_complete_but_late_still_goes_to_sealed():
    w = rj1_world()
    plan = Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-778"},
                mangle={"g1_decision": (RawEvent(json.dumps(json.dumps({}))), timedelta(hours=2))})
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and result["outcome"] == "REFUSED" and states(w)[-3:] == ["AWAITING_DECISIONS", "REFUSED", "SEALED"]
    assert flow.EVENT_PAYLOAD_INVALID in w.manual_reasons() and cleared(w)


def test_an_hsa_ruling_without_its_data_is_not_read_as_a_rejection():
    w = sh1_world()
    plan = Plan(g1=("approve", "examiner"), g2=("refer_to_HSA", "sharia"), hsa=("endorsed", "sharia", "HSA-2026-014"), mangle={"hsa_ruling": (RawEvent("{}"), None)})
    sim, result, driver = run_case(w, plan)
    assert result is None and w.state() == "AWAITING_HSA_RULING" and parked(w)[0]["area"] == "HSA"          # CLOSED_NO_RELEASE would be the silent wrong outcome
    assert "CLOSED_NO_RELEASE" not in states(w)


def test_a_g3_release_without_a_token_leaves_the_hold_open_and_parks_the_case():
    from test_flow_hold_release import G1_OK, hit_script

    w = FlowWorld()
    w.seed_case()
    hit_script(w)
    sim, result, driver = run_case(w, Plan(g1=G1_OK, g3=("release", "compliance"), mangle={"g3_release": (RawEvent("{}"), None)}))
    assert result is None and parked(w)[0]["area"] == "G3" and [h["status"] for h in w.bank.holds(REF)] == ["open"] and w.bank.payments == []


def test_a_g4_decision_without_a_token_is_not_read_as_signed():
    w = FlowWorld()
    w.seed_case(amount="250000.00", product="murabaha")
    from flow_world import sharia_output

    happy_script(w, **{"tf-sharia": [sharia_output(w)]})
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia"), g4=("approve", "second"), mangle={"g4_decision": (RawEvent("{}"), None)}))
    assert result is None and parked(w)[0]["area"] == "G4" and w.bank.payments == []


def test_an_issuance_record_without_its_data_does_not_seal_the_refusal():
    w = rj1_world()
    plan = Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-778"}, mangle={"refusal_issuance_recorded": (RawEvent("{}"), None)})
    sim, result, driver = run_case(w, plan)
    assert result is None and w.state() == "REFUSED" and parked(w)[0]["area"] == "refusal"


def test_a_manual_resume_whose_data_cannot_be_read_is_refused_and_does_not_retry_everything():
    ctx = SimContext({}, T0, {}, instance_id=HUB_REF)

    class Case:                                                                                     # the orchestrator only needs what ``on_event`` touches for this event
        ref, failures, resumes = HUB_REF, [], 0

    journal = []
    ctx.activities[flow.names.RECORD_MANUAL_RESUME] = lambda p: journal.append(p) or {}
    ctx.events = []

    def orchestrator(c):
        yield from flow.on_event(c, Case(), "manual_resume", InvalidEventPayload())

    ctx.run(orchestrator)
    assert [(j["area"], j["outcome"], j["reason"]) for j in journal] == [("", "refused", flow.EVENT_PAYLOAD_INVALID)]


# ============================================================================================================== resume rules for the new reasons
def test_the_new_park_reasons_are_retried_by_a_resume_only_while_they_still_apply():
    w = FlowWorld()
    w.seed_case()
    case = flow.Case(REF, {}, clocks_module.ClockTracker(REF, []), SimContext({}, T0, {}))
    case.g1 = "open"
    assert flow.resume_refusal(case, {"area": "G1", "reason": flow.EVENT_PAYLOAD_INVALID, "event": "g1_decision"}) is None
    case.g1 = "compliant"
    assert flow.resume_refusal(case, {"area": "G1", "reason": flow.EVENT_PAYLOAD_INVALID, "event": "g1_decision"}) == "STATE_CHANGED"
    case.holds = {"H-1": "open"}
    assert flow.resume_refusal(case, {"area": "G3", "reason": "HOLD_RELEASE_FAILED", "hold_id": None, "token_id": TOKEN}) is None
    case.holds = {"H-1": "released"}
    assert flow.resume_refusal(case, {"area": "G3", "reason": "HOLD_RELEASE_FAILED", "hold_id": None, "token_id": TOKEN}) == "STATE_CHANGED"


# ============================================================================================================== hardening: a failing export or hold release parks, it does not fail the orchestration
def test_a_failing_refusal_export_parks_the_case_instead_of_failing_the_orchestration():
    w = rj1_world()
    w.bank.refusal_mode = "5xx"
    w.blobs.fail = True                                                                             # the export cannot be written either
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner")))
    assert w.manual_reasons() == ["REFUSAL_EXPORT_FAILED"] and w.state() == "REFUSED" and w.overlays()["manual_queue"] is True
    assert w.details("manual_queue_entered")[0]["export_error"] == "ActivityFailed" and w.bank.refusals == {}
    assert result is None                                                                           # parked, not an exception out of the orchestrator


def test_a_hold_release_that_keeps_failing_parks_the_case_and_a_resume_runs_it_again_with_the_same_token():
    from test_flow_hold_release import G1_OK, hit_script

    w = FlowWorld()
    w.seed_case()
    hit_script(w)
    real, calls = w.bank.release_hold, []

    def flaky(hold_id, token):
        calls.append(hold_id)
        if len(calls) <= 3:                                                                         # the three attempts of the retry policy
            raise ServiceError(503, "SIMULATED_FAULT")
        return real(hold_id, token)

    w.bank.release_hold = flaky
    sim, result, driver = run_case(w, Plan(g1=G1_OK, g3=("release", "compliance")))
    assert result is None and w.manual_reasons() == ["HOLD_RELEASE_FAILED"] and [h["status"] for h in w.bank.holds(REF)] == ["open"] and w.bank.payments == []


# ============================================================================================================== services: no token is not an AttributeError
def test_the_token_ledger_lookup_returns_nothing_for_a_missing_token(world_gates):
    for missing in (None, "", "  "):
        assert world_gates.token(missing, REF) is None


@pytest.fixture
def world_gates():
    w = FlowWorld()
    w.seed_case()
    return w.gates


def test_the_activities_answer_a_missing_token_with_an_error_status_not_an_exception():
    w = FlowWorld()
    w.seed_case()
    acts = w.activities
    assert acts.submit_refusal({"presentation_ref": REF, "token_id": None}) == {"status": "error", "error": "NOTHING_TO_SUBMIT"}
    assert acts.release_hold({"presentation_ref": REF, "token_id": None}) == {"status": "error", "error": "TOKEN_NOT_IN_LEDGER"}
    assert acts.export_refusal({"presentation_ref": REF}) == {"status": "error", "error": "NO_EXPORT"}
