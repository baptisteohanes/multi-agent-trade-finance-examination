"""An external event that arrives before the orchestrator waits for it, and what the flow does with it (Fix B, CS22).

azure-functions-durable 1.7.0 BUFFERS such an event in ``context.deferred_tasks[name]`` (``TaskOrchestrationExecutor.py:214``) and never removes it after a wait consumed it
(``DurableOrchestrationContext.py:792-794``): every later wait for the same name completes at once with the same old payload. A case parked after a failed issuance
(``ISSUANCE_NOT_RECORDED``) therefore re-waited for the issuance event, got the same payload again and looped (~1,600 iterations seen in the live run).

``durable_sim.SimContext`` now buffers early events exactly like the SDK (``_arrive``: a slot per name, never removed by the simulator), so the code WITHOUT the removal
(``clocks.forget_consumed_event``) reproduces the loop here. Mutation check: make ``forget_consumed_event`` a no-op and the tests marked [MUTATION] fail.
"""

from __future__ import annotations

import inspect
import json
import logging
from datetime import timedelta

import pytest

from durable_sim import Buffered, RawEvent, SimContext
from flow_world import REF, Plan, run_case
from test_event_payload import TOKEN, parked
from test_flow import happy_script, rj1_world, states
from test_unit_event_hub import REF as HUB_REF, T0, drive, ev
from tf_workflow.activities import names
from tf_workflow.orchestration import clocks as clocks_module
from tf_workflow.orchestration import presentation as flow

GOOD = {"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-OK"}
BAD = {"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-BAD"}


def issuance_calls(sim: SimContext) -> list[dict]:
    return [p for n, p in sim.calls if n == names.RECORD_ISSUANCE]


def refusal_world(**errors: str):
    w = rj1_world()
    w.bank.issuance_errors = {"REF-BAD": "INVALID_ARGUMENTS", **errors}
    return w


def raised_during_the_refusal_submission(w, payload, *, name: str = "refusal_issuance_recorded"):
    """The officer posts the issuance record while the orchestrator is still inside the activity that submitted the refusal: the event is in the history BEFORE the flow creates its wait
    (the SDK buffers it). This is how the live case got its event."""
    real = w.bank.submit_refusal

    def submit(*args, **kwargs):
        reply = real(*args, **kwargs)
        w.sim.events.append((w.sim.now, name, payload))
        return reply

    w.bank.submit_refusal = submit


def raised_during_the_g1_gate_opening(w, *deliveries):
    """The examiner signs G1 while the orchestrator is still inside the activity that opened the gate: ``deliveries`` are ``(payload or RawEvent, delay)`` raised in that order."""
    real = w.activities.open_gate

    def open_gate(payload):
        out = real(payload)
        if payload.get("gate") == "G1" and out.get("status") == "opened":
            token = w.sign(REF, "G1", "refuse", "examiner")
            good = next(p for _, n, p in w.event(REF, "g1_decision", {"token_id": token}).raises if n == "g1_decision")
            for kind, delay in deliveries:
                w.sim.events.append((w.sim.now + delay, "g1_decision", good if kind == "good" else RawEvent("{}")))
        return out

    w.activities.open_gate = open_gate


# ============================================================================================================== the event hub against the SDK's buffer
def test_the_simulator_buffers_an_early_event_like_the_sdk_and_keeps_it_until_the_flow_removes_it():
    def body(ctx, hub, tracker, log):
        # the flow without the removal: two waits for the same name, the first consumes the buffered copy, the second must NOT see it again
        first = yield ctx.task_any([ctx.wait_for_external_event("g4_decision")])
        second = yield ctx.task_any([ctx.wait_for_external_event("g4_decision")])
        return first.result, second.result, sorted(ctx.deferred_tasks)

    (first, second, slots), *_ = drive(body, events=[ev(0, "g4_decision", {"n": 1})])
    assert json.loads(first) == {"n": 1} and json.loads(second) == {"n": 1}            # the SDK's behaviour: the buffered copy answers every wait for the name
    assert slots == ["g4_decision"]


def test_an_early_event_is_consumed_exactly_once_by_the_hub_and_the_buffer_is_empty_afterwards():                            # [MUTATION]
    def body(ctx, hub, tracker, log):
        first = yield from hub.wait_any(["g4_decision"])
        second = yield from hub.wait_any(["g4_decision", "list_changed"])               # the next wait: only list_changed (at +20 min) may answer it
        return first, second, dict(ctx.deferred_tasks)

    (first, second, slots), ctx, *_ = drive(body, events=[ev(0, "g4_decision", {"n": 1}), ev(20, "list_changed", {"v": 1})])
    assert first == ("g4_decision", {"n": 1}) and second == ("list_changed", {"v": 1}) and slots == {}


def test_a_second_event_of_the_same_name_that_arrives_later_is_delivered_once_and_not_lost():                                # [MUTATION]
    def body(ctx, hub, tracker, log):
        first = yield from hub.wait_any(["g4_decision"])
        second = yield from hub.wait_any(["g4_decision"])
        third = yield from hub.wait_any(["g4_decision", "list_changed"])
        return first, second, third

    (first, second, third), *_ = drive(body, events=[ev(0, "g4_decision", {"n": 1}), ev(30, "g4_decision", {"n": 2}), ev(60, "list_changed", {"v": 1})])
    assert first[1] == {"n": 1} and second[1] == {"n": 2} and third[0] == "list_changed"


def test_wait_event_also_removes_the_buffered_copy():                                                                         # [MUTATION]
    def body(ctx, hub, tracker, log):
        first = yield from clocks_module.wait_event(ctx, tracker, "fields_review_complete")
        second = yield from clocks_module.wait_event(ctx, tracker, "fields_review_complete")
        return first, second

    result, ctx, *_ = drive(body, events=[ev(0, "fields_review_complete", {"n": 1}), ev(15, "fields_review_complete", {"n": 2})])
    assert result == ({"n": 1}, {"n": 2}) and ctx.deferred_tasks == {}


def test_only_the_copy_the_consumed_wait_started_with_is_removed():
    """A newer early event of the same name (buffered after the wait was created) is a different delivery: it stays for the next wait."""
    ctx = SimContext({}, T0, {})
    old = ctx.deferred_tasks["x"] = Buffered("old")
    seen = clocks_module.buffered_event(ctx, "x")
    newer = ctx.deferred_tasks["x"] = Buffered("newer")
    clocks_module.forget_consumed_event(ctx, "x", seen)
    assert ctx.deferred_tasks == {"x": newer} and seen is old
    clocks_module.forget_consumed_event(ctx, "x", clocks_module.buffered_event(ctx, "x"))
    assert ctx.deferred_tasks == {}
    clocks_module.forget_consumed_event(ctx, "x", None)                                 # a wait that started with no buffered copy removes nothing
    assert ctx.deferred_tasks == {}


def test_an_sdk_without_the_buffer_is_tolerated_with_one_structured_warning(monkeypatch, caplog):
    monkeypatch.setattr(clocks_module, "_BUFFER_DRIFT_WARNED", False)
    bare = object()                                                                     # no ``deferred_tasks`` attribute: SDK drift
    with caplog.at_level(logging.WARNING, logger="tf_workflow.events"):
        assert clocks_module.buffered_event(bare, "g1_decision") is None and clocks_module.buffered_event(bare, "g2_decision") is None
        clocks_module.forget_consumed_event(bare, "g1_decision", None)                  # no-op, no exception
    warnings = [r.getMessage() for r in caplog.records if "event_buffer_unavailable" in r.getMessage()]
    assert len(warnings) == 1 and "sdk_attribute=deferred_tasks" in warnings[0] and "event=g1_decision" in warnings[0]


def test_removing_the_buffered_copy_emits_no_action_and_is_replay_safe_by_construction():
    assert not inspect.isgeneratorfunction(clocks_module.forget_consumed_event) and not inspect.isgeneratorfunction(clocks_module.buffered_event)      # plain functions: nothing is yielded to the host


# ============================================================================================================== the flow: a failing issuance parks exactly once
def test_a_failing_issuance_record_parks_the_case_once_and_does_not_loop():                                                  # [MUTATION]
    w = refusal_world()
    raised_during_the_refusal_submission(w, BAD)
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner")))
    assert result is None and driver.errors == [] and w.state() == "REFUSED"
    assert len(issuance_calls(sim)) == 1 and w.bank.issuance_calls == 1                 # one attempt, not ~1,600
    entries = [d for d in w.details("manual_queue_entered") if str(d.get("reason", "")).startswith(flow.ISSUANCE_NOT_RECORDED)]
    assert len(entries) == 1 and entries[0]["reason"] == "ISSUANCE_NOT_RECORDED:INVALID_ARGUMENTS" and "repeat_blocked" not in entries[0] and overlay_entries(sim, flow.ISSUANCE_NOT_RECORDED) == 1
    assert w.overlays()["manual_queue"] is True and "issuance" not in str(w.bank.issuance)
    assert "refusal_issuance_recorded" not in sim.deferred_tasks                          # the consumed copy is gone


def test_a_valid_re_send_after_the_failed_record_ends_the_park_and_seals_the_refusal():                                      # [MUTATION]
    w = refusal_world()
    raised_during_the_refusal_submission(w, BAD)
    plan = Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), at_state={"REFUSED": [(timedelta(hours=2), "refusal_issuance_recorded", GOOD)]})
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and result is not None and result["outcome"] == "REFUSED" and states(w)[-2:] == ["REFUSED", "SEALED"]
    assert [p.get("bank_ref") for p in issuance_calls(sim)] == ["REF-BAD", "REF-OK"]    # the bad one once, then the NEW one (never the old payload again)
    assert w.bank.issuance["RF-PRS-1"]["bank_ref"] == "REF-OK" and w.bank.issuance_calls == 2
    assert w.overlays()["manual_queue"] is False and any(d.get("stage") == "resumed" and d.get("area") == "refusal" for d in w.details("manual_queue_entered"))
    assert sim.deferred_tasks == {}


def test_after_a_failed_record_a_manual_resume_does_not_hide_the_park_and_a_new_record_still_seals():
    """The park listens to a new record and to ``manual_resume`` (a resume of the issuance park is journaled as resumed, not as NOT_RESUMABLE)."""
    w = refusal_world()
    raised_during_the_refusal_submission(w, BAD)
    plan = Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"),
                at_state={"REFUSED": [(timedelta(hours=1), "manual_resume", {"area": "refusal"}), (timedelta(hours=3), "refusal_issuance_recorded", GOOD)]})
    sim, result, driver = run_case(w, plan)
    assert result is not None and result["outcome"] == "REFUSED" and states(w)[-1] == "SEALED"
    assert [p.get("bank_ref") for p in issuance_calls(sim)] == ["REF-BAD", "REF-OK"]
    journal = [d for d in w.details("manual_queue_entered") if d.get("area") == "refusal" and d.get("stage")]
    assert [d["stage"] for d in journal][:1] == ["resumed"]


# ============================================================================================================== the second line of defence: an SDK that keeps re-delivering
def test_if_the_sdk_buffer_could_not_be_cleared_the_repeat_guard_stops_the_loop_at_the_limit(monkeypatch):
    monkeypatch.setattr(clocks_module, "forget_consumed_event", lambda ctx, name, buffered: None)           # the removal is a no-op: what the old code did
    w = refusal_world()
    raised_during_the_refusal_submission(w, BAD)
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner")))
    assert result is None and driver.errors == [] and w.state() == "REFUSED"
    assert len(issuance_calls(sim)) == flow.REPEAT_LIMIT                                 # bounded: the same failing record three times, then the flow stops listening to it
    overlays = [p for n, p in sim.calls if n == names.SET_OVERLAY and str(p.get("reason", "")).startswith(flow.ISSUANCE_NOT_RECORDED)]
    assert len(overlays) == flow.REPEAT_LIMIT and overlays[-1]["detail"].get("repeat_blocked") is True and "repeat_blocked" not in overlays[0]["detail"]
    assert w.overlays()["manual_queue"] is True and w.bank.issuance == {}


def test_a_blocked_event_is_listened_to_again_after_a_manual_resume():
    case = flow.Case(REF, {}, clocks_module.ClockTracker(REF, []), SimContext({}, T0, {}))
    case.refusal = "submitted"
    for _ in range(flow.REPEAT_LIMIT - 1):
        assert case.note_repeat(flow.ISSUANCE_EVENT, GOOD) is False
    assert flow.ISSUANCE_EVENT in case.expected_events()
    assert case.note_repeat(flow.ISSUANCE_EVENT, GOOD) is True and flow.ISSUANCE_EVENT not in case.expected_events()
    assert flow.ISSUANCE_EVENT in case.expected_events(include_blocked=True)
    case.failures = [{"area": "refusal", "reason": "ISSUANCE_NOT_RECORDED:INVALID_ARGUMENTS", "moment": None, "hold_id": None, "event": flow.ISSUANCE_EVENT}]
    assert "manual_resume" in case.expected_events()

    ctx = SimContext({}, T0, {names.RECORD_MANUAL_RESUME: lambda p: {}})

    def orchestrator(c):
        yield from flow.resume(c, case, {"area": "refusal"})

    ctx.run(orchestrator)
    assert flow.ISSUANCE_EVENT in case.expected_events() and case.failures == [] and case.repeats == {}


def test_a_different_payload_or_a_good_delivery_resets_the_repeat_count():
    case = flow.Case(REF, {}, clocks_module.ClockTracker(REF, []), SimContext({}, T0, {}))
    case.note_repeat("g1_decision", {})
    case.note_repeat("g1_decision", {})
    assert case.note_repeat("g1_decision", {"token_id": TOKEN}) is False and case.repeats["g1_decision"][1] == 1          # another payload starts again
    case.note_repeat("g1_decision", {"token_id": TOKEN})
    case.settle("g1_decision")
    assert case.repeats == {} and case.blocked == set()


# ============================================================================================================== gate events
def refusal_gate_plan(**kw) -> Plan:
    return Plan(findings={"F-01": ("accept", "examiner")}, issuance=GOOD, **kw)                      # no ``g1``: the test signs G1 itself, early (``raised_during_the_g1_gate_opening``)


def test_an_early_gate_event_is_consumed_once_and_leaves_nothing_in_the_buffer():                                            # [MUTATION]
    w = rj1_world()
    raised_during_the_g1_gate_opening(w, ("good", timedelta(0)))
    sim, result, driver = run_case(w, refusal_gate_plan())
    assert driver.errors == [] and result["outcome"] == "REFUSED" and states(w)[-3:] == ["AWAITING_DECISIONS", "REFUSED", "SEALED"]
    assert sim.deferred_tasks == {}                                                      # g1_decision (and the others) were consumed once and removed


def test_an_early_gate_event_without_its_data_parks_once_and_a_complete_re_send_ends_the_park():                             # [MUTATION]
    w = rj1_world()
    raised_during_the_g1_gate_opening(w, ("bad", timedelta(0)), ("good", timedelta(hours=2)))
    sim, result, driver = run_case(w, refusal_gate_plan())
    assert driver.errors == [] and result is not None and result["outcome"] == "REFUSED" and states(w)[-1] == "SEALED"
    assert len(parked(w)) == 1 and parked(w)[0]["area"] == "G1" and "repeat_blocked" not in parked(w)[0] and overlay_entries(sim, flow.EVENT_PAYLOAD_INVALID) == 1     # one park, not a loop on the same invalid payload
    assert w.overlays()["manual_queue"] is False and any(d.get("stage") == "resumed" and d.get("area") == "G1" for d in w.details("manual_queue_entered"))
    assert sim.deferred_tasks == {}


def overlay_entries(sim: SimContext, reason: str) -> int:
    """How many times the flow sent the case to the manual queue for ``reason`` (the journal records the overlay once; every park is one activity call)."""
    return len([1 for n, p in sim.calls if n == names.SET_OVERLAY and p.get("on") and str(p.get("reason", "")).startswith(reason)])


def test_an_early_gate_event_without_its_data_and_no_re_send_parks_once_and_waits():                                         # [MUTATION]
    w = rj1_world()
    raised_during_the_g1_gate_opening(w, ("bad", timedelta(0)))
    sim, result, driver = run_case(w, refusal_gate_plan())
    assert result is None and w.state() == "AWAITING_DECISIONS" and len(parked(w)) == 1 and w.bank.refusals == {}
    assert overlay_entries(sim, flow.EVENT_PAYLOAD_INVALID) == 1                          # one park, not one per re-delivery of the same invalid payload


# ============================================================================================================== replay determinism
def run_trace():
    w = refusal_world()
    raised_during_the_refusal_submission(w, BAD)
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), at_state={"REFUSED": [(timedelta(hours=2), "refusal_issuance_recorded", GOOD)]}))
    return sim.trace, [n for n, _ in sim.calls if n != names.RECORD_CLOCK_FIRED], sorted(sim.deferred_tasks), result["outcome"]


def test_the_same_history_gives_the_same_commands_twice_the_removal_changes_no_command_order():
    first, second = run_trace(), run_trace()
    assert first == second and first[0] and first[3] == "REFUSED"


def test_the_removal_is_a_function_of_the_history_alone():
    """The slots are filled by the SDK from the history in order and emptied by the flow at fixed points: running the same flow twice leaves the same (empty) buffer, and a run
    interrupted and started again from the start (what a replay does) takes the same decisions."""
    a = run_trace()
    b = run_trace()
    assert a[2] == b[2] == []
    assert [n for n in a[1]].count(names.RECORD_ISSUANCE) == 2 == [n for n in b[1]].count(names.RECORD_ISSUANCE)


# ============================================================================================================== the activity: issued_at is sent to the intake in UTC with a Z
def parked_for_issuance():
    w = refusal_world()
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner")))
    assert result is None and w.state() == "REFUSED" and w.gates.refusal(REF)["status"] == "accepted"
    return w


@pytest.mark.parametrize("sent, expected", [
    ("2026-11-23T09:00:00Z", "2026-11-23T09:00:00Z"),
    ("2026-11-23T09:00:00+00:00", "2026-11-23T09:00:00Z"),
    ("2026-11-23T11:00:00+02:00", "2026-11-23T09:00:00Z"),                               # another offset: the same instant in UTC
    ("2026-11-23T09:00:00", "2026-11-23T09:00:00Z"),                                     # no offset: UTC
    ("2026-11-23 09:00:00", "2026-11-23T09:00:00Z"),
    ("2026-11-23T09:00:00.250000+00:00", "2026-11-23T09:00:00.250000Z"),
])
def test_issued_at_reaches_the_intake_normalised_to_utc_with_a_z(sent, expected):
    w = parked_for_issuance()
    assert w.activities.record_issuance({"presentation_ref": REF, "issued_at": sent, "bank_ref": "REF-OK"}) == {"status": "recorded"}
    assert w.bank.issuance["RF-PRS-1"] == {"issued_at": expected, "bank_ref": "REF-OK"}


def test_an_issued_at_that_is_not_a_date_is_an_error_status_not_an_activity_failure():
    w = parked_for_issuance()
    assert w.activities.record_issuance({"presentation_ref": REF, "issued_at": "yesterday", "bank_ref": "REF-OK"}) == {"status": "error", "error": "ISSUED_AT_INVALID"}
    assert w.bank.issuance_calls == 0 and w.bank.issuance == {}
