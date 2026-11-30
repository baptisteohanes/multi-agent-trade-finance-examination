from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from durable_sim import Deadlock, SimContext
from tf_workflow.activities import names
from tf_workflow.orchestration.clocks import ClockTracker, run_clocks_only, wait_event
from tf_workflow.orchestration.presentation import presentation_orchestrator

UTC = timezone.utc
T0 = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
REF = "PRS-SIM"
D1 = "11111111-0000-4000-8000-000000000001"


def clock(name, kind, due, fired=False):
    return {"name": name, "kind": kind, "due_at": due.isoformat(), "fired": fired}


def plan(now=T0, days=(2, 3, 4, 5)):
    out = []
    for n in days:
        due = now + timedelta(days=n - 3)         # day 3 is "now + 0": days 2 are in the past, 4 and 5 in the future
        out.append(clock("issue_by" if n == 5 else f"escalation_{n}", "breach" if n == 5 else "escalation", due))
    return out


def d(ident=D1, *, malware="clean", shields="clean", layout="ready"):
    return {"document_id": ident, "declared_type": "commercial_invoice", "malware_scan": malware, "prompt_shields": shields, "layout_status": layout}


class Recorder:
    """Activities for the simulator: they record every call and answer from a table."""

    def __init__(self, documents=None, route=None, step=None, step_error=None, analyse_error=None, steps=None):
        self.log = []
        self.documents = [d()] if documents is None else documents
        self.route = route or []
        self.step = step or {"outcome": "proposal", "status": "completed", "checks_passed": True, "failed_checks": [], "correction_needed": [], "run_id": "resp_1"}
        self.steps = list(steps or [])                       # scripted results, one per agent-step call (the last one repeats); ``step`` answers when there is no script
        self.step_error, self.analyse_error = step_error, analyse_error

    def table(self):
        def rec(name, fn):
            def run(payload):
                self.log.append((name, payload))
                return fn(payload)
            return run

        def analyse(p):
            if self.analyse_error:
                raise self.analyse_error
            return {"presentation_ref": p["presentation_ref"], "complete": not self.route, "route_to_examiner": self.route, "documents": self.documents}

        def agent(p):
            if self.step_error:
                raise self.step_error
            if self.steps:
                return self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
            return self.step

        return {
            names.ANALYSE_DOCUMENTS: rec(names.ANALYSE_DOCUMENTS, analyse), names.RUN_AGENT_STEP: rec(names.RUN_AGENT_STEP, agent),
            names.RECORD_TRANSITION: rec(names.RECORD_TRANSITION, lambda p: {"state": p["to_state"], "changed": True}), names.SET_OVERLAY: rec(names.SET_OVERLAY, lambda p: {"changed": True}),
            names.RECORD_CLOCK_FIRED: rec(names.RECORD_CLOCK_FIRED, lambda p: {"recorded": True}), names.NOTIFY_CLOCK: rec(names.NOTIFY_CLOCK, lambda p: {"created": 0}),
            names.RECORD_MANUAL_RESUME: rec(names.RECORD_MANUAL_RESUME, lambda p: {"recorded": True, "overlay_cleared": bool(p.get("clear_overlay"))}),
        }

    def names(self):
        return [n for n, _ in self.log if n != names.NOTIFY_CLOCK]

    def payloads(self, name):
        return [p for n, p in self.log if n == name]


def run(rec: Recorder, clocks, *, now=T0, events=None, intake=True, **inp):
    """Drive the orchestrator. It first waits for ``intake_complete`` (raised at ``now`` unless ``intake`` is False or a time or None), then, after EXTRACTED, for ``fields_review_complete`` (a person); the simulator reports that nothing can happen any more as ``Deadlock``: the flow is parked
    there, which is what this file asserts (the later states are driven in ``test_flow.py`` with the real activities)."""
    raised = list(events or [])
    if intake:
        raised.append((now if intake is True else intake, "intake_complete", {}))
    ctx = SimContext({"presentation_ref": REF, "clocks": clocks, **inp}, now, rec.table(), events=raised, instance_id=REF)
    try:
        result = ctx.run(presentation_orchestrator)
    except Deadlock:
        result = None
    return ctx, result


# ---------------------------------------------------------------------------------------------- intake: the documents follow the registration
def test_the_orchestration_waits_for_intake_complete_before_it_analyses_anything():
    rec = Recorder()
    _, result = run(rec, [], intake=False)
    assert result is None and rec.names() == []                                  # no analyse, no overlay: not NO_DOCUMENTS, the flow is simply waiting at RECEIVED


def test_intake_complete_released_after_a_delay_starts_the_analysis_then_and_the_clocks_ran_meanwhile():
    rec = Recorder()
    ctx, _ = run(rec, [clock("escalation_2", "escalation", T0 + timedelta(hours=3)), clock("issue_by", "breach", T0 + timedelta(days=3))], intake=T0 + timedelta(hours=5))
    fired = rec.payloads(names.RECORD_CLOCK_FIRED)
    assert [(p["clock"], p["caught_up"]) for p in fired][0] == ("escalation_2", False)
    assert rec.names()[:3] == [names.RECORD_CLOCK_FIRED, names.SET_OVERLAY, names.RECORD_MANUAL_RESUME]          # bounded: the escalation instant closed the intake window first
    assert rec.names().index(names.ANALYSE_DOCUMENTS) > rec.names().index(names.RECORD_MANUAL_RESUME)


def test_the_intake_window_closing_puts_the_case_in_the_manual_queue_once_and_a_late_intake_complete_clears_it():
    rec = Recorder()
    run(rec, [clock("escalation_2", "escalation", T0 + timedelta(hours=3)), clock("escalation_3", "escalation", T0 + timedelta(days=1)), clock("issue_by", "breach", T0 + timedelta(days=3))],
        intake=T0 + timedelta(days=2))
    overlays = rec.payloads(names.SET_OVERLAY)
    assert overlays[0] == {"presentation_ref": REF, "overlay": "manual_queue", "on": True, "reason": "INTAKE_NOT_COMPLETED", "event_type": "manual_queue_entered",
                           "detail": {"area": "intake", "deadline": (T0 + timedelta(hours=3)).isoformat()}}
    assert len([o for o in overlays if o["reason"] == "INTAKE_NOT_COMPLETED"]) == 1                              # the second instant does not enter the manual queue again
    resumed = rec.payloads(names.RECORD_MANUAL_RESUME)
    assert resumed == [{"presentation_ref": REF, "area": "intake", "outcome": "resumed", "reason": None, "resume_no": None, "clear_overlay": True}]
    assert [p["clock"] for p in rec.payloads(names.RECORD_CLOCK_FIRED)][:2] == ["escalation_2", "escalation_3"]
    assert rec.names().count(names.RUN_AGENT_STEP) == 1                                                          # then extraction runs as usual


def test_a_manual_resume_of_area_intake_goes_on_with_the_registered_documents_and_another_area_is_refused():
    rec = Recorder()
    run(rec, [clock("escalation_2", "escalation", T0 + timedelta(hours=3)), clock("issue_by", "breach", T0 + timedelta(days=3))], intake=False,
        events=[(T0 + timedelta(hours=4), "manual_resume", {"area": "G1", "resume_no": 1}), (T0 + timedelta(hours=5), "manual_resume", {"area": "intake", "resume_no": 2})])
    resumes = rec.payloads(names.RECORD_MANUAL_RESUME)
    assert [(p["area"], p["outcome"], p["reason"], p["resume_no"]) for p in resumes] == [("G1", "refused", "NOTHING_TO_RESUME", 1), ("intake", "resumed", None, 2)]
    assert resumes[1]["clear_overlay"] is True and rec.names().count(names.RUN_AGENT_STEP) == 1


def test_a_back_dated_case_whose_clocks_are_all_past_has_no_intake_bound_and_waits_without_a_manual_queue_entry():
    rec = Recorder()
    _, result = run(rec, [clock("escalation_2", "escalation", T0 - timedelta(days=4)), clock("issue_by", "breach", T0 - timedelta(days=1))], intake=False)
    assert result is None and rec.payloads(names.SET_OVERLAY) == []


# ---------------------------------------------------------------------------------------------- RECEIVED to EXTRACTED (HP-1 path)
def test_hp1_path_analyse_then_extraction_step_then_extracted():
    rec = Recorder()
    ctx, result = run(rec, [])
    assert rec.names() == [names.ANALYSE_DOCUMENTS, names.RUN_AGENT_STEP, names.RECORD_TRANSITION]
    step = rec.payloads(names.RUN_AGENT_STEP)[0]
    assert step["agent_name"] == "tf-extraction" and step["mode"] == "live" and step["instance_id"] == REF
    env = step["envelope"]
    assert env["task"] == "extract_presentation" and env["step_id"] == "STEP-EXT-01" and env["documents"] == [{"document_id": D1, "declared_type": "commercial_invoice"}]
    assert env["catalogue_version"] == "fields-v1" and "agent_version_expected" not in env
    assert rec.payloads(names.RECORD_TRANSITION)[0] == {"presentation_ref": REF, "to_state": "EXTRACTED", "expect_from": "RECEIVED", "reason": "extraction completed", "run_id": "resp_1"}
    assert result is None                              # parked at EXTRACTED: the examiner has not reviewed the fields yet


def test_the_agent_version_pin_flows_into_the_request_and_the_envelope():
    rec = Recorder()
    run(rec, [], agent_versions={"tf-extraction": "4"})
    step = rec.payloads(names.RUN_AGENT_STEP)[0]
    assert step["agent_version"] == "4" and step["envelope"]["agent_version_expected"] == "4"


def test_infected_and_flagged_documents_are_routed_to_the_examiner_and_not_sent_to_the_agent():
    other = "22222222-0000-4000-8000-000000000002"
    docs = [d(), d(other, malware="infected", layout="pending", shields="pending"), d("33333333-0000-4000-8000-000000000003", shields="flagged")]
    rec = Recorder(documents=docs, route=[other, "33333333-0000-4000-8000-000000000003"])
    _, result = run(rec, [])
    overlay = rec.payloads(names.SET_OVERLAY)[0]
    assert overlay["overlay"] == "manual_queue" and overlay["on"] and overlay["reason"] == "DOCUMENTS_ROUTED_TO_EXAMINER" and overlay["event_type"] == "manual_queue_entered"
    assert [x["document_id"] for x in rec.payloads(names.RUN_AGENT_STEP)[0]["envelope"]["documents"]] == [D1]
    assert rec.payloads(names.RECORD_TRANSITION)[0]["to_state"] == "EXTRACTED"


def test_when_no_document_is_processable_no_agent_step_runs():
    rec = Recorder(documents=[d(malware="infected", layout="pending", shields="pending")], route=[D1])
    _, result = run(rec, [])
    assert names.RUN_AGENT_STEP not in rec.names() and result is None            # parked for a manual_resume (no orchestration result: the instance waits)
    assert names.RECORD_TRANSITION not in rec.names()


def test_no_documents_goes_to_the_manual_queue():
    rec = Recorder(documents=[])
    run(rec, [])
    assert rec.payloads(names.SET_OVERLAY)[0]["reason"] == "NO_DOCUMENTS" and names.RUN_AGENT_STEP not in rec.names()


@pytest.mark.parametrize("kwargs, reason", [
    ({"analyse_error": RuntimeError("docs down")}, "DOCUMENT_ANALYSIS_FAILED"),
    ({"step_error": RuntimeError("Foundry 424")}, "AGENT_STEP_FAILED"),
    ({"step": {"outcome": "manual_queue", "reason": "agent stopped"}}, "agent stopped"),
    ({"step": {"outcome": "proposal", "status": "completed", "checks_passed": False, "failed_checks": ["NOT_SAVED"], "correction_needed": [], "run_id": "r"}}, "POST_CHECKS_FAILED"),
    ({"step": {"outcome": "proposal", "status": "blocked", "checks_passed": True, "failed_checks": [], "correction_needed": [], "run_id": "r"}}, "EXTRACTION_BLOCKED"),
])
def test_every_failure_ends_in_the_manual_queue_never_in_extracted(kwargs, reason):
    rec = Recorder(**kwargs)
    _, result = run(rec, [])
    assert rec.payloads(names.SET_OVERLAY)[-1]["reason"] == reason
    assert all(p["to_state"] != "EXTRACTED" for p in rec.payloads(names.RECORD_TRANSITION)) and result is None       # parked at RECEIVED until a manual_resume (see test_flow_manual_resume.py)
    assert rec.payloads(names.SET_OVERLAY)[-1]["detail"]["area"] == "extraction"


def unsaved(detail=D1):
    return {"outcome": "proposal", "status": "completed", "checks_passed": False, "failed_checks": ["NOT_SAVED"], "correction_needed": [{"code": "NOT_SAVED", "detail": detail}], "run_id": "resp_bad"}


def test_hp2_a_not_saved_extraction_gets_one_correction_turn_naming_the_document_and_then_extracts():
    ok = {"outcome": "proposal", "status": "completed", "checks_passed": True, "failed_checks": [], "correction_needed": [], "run_id": "resp_fixed"}
    rec = Recorder(steps=[unsaved(), ok])
    _, result = run(rec, [])
    steps = rec.payloads(names.RUN_AGENT_STEP)
    assert len(steps) == 2 and rec.names() == [names.ANALYSE_DOCUMENTS, names.RUN_AGENT_STEP, names.RUN_AGENT_STEP, names.RECORD_TRANSITION]
    first, second = steps[0]["envelope"], steps[1]["envelope"]
    assert "correction" not in first and second["correction"] == {"attempt": 1, "failed_checks": [{"code": "NOT_SAVED", "detail": D1}]}
    assert second["step_id"] == first["step_id"] == "STEP-EXT-01" and second["documents"] == first["documents"]                 # same step id: the same conversation, the post-check compares the same step
    assert {k: v for k, v in second.items() if k != "correction"} == first and steps[1]["agent_name"] == "tf-extraction"
    assert rec.payloads(names.RECORD_TRANSITION)[0]["to_state"] == "EXTRACTED" and rec.payloads(names.RECORD_TRANSITION)[0]["run_id"] == "resp_fixed" and rec.payloads(names.SET_OVERLAY) == []


def test_hp2_a_second_not_saved_parks_the_case_as_post_checks_failed_after_exactly_one_correction():
    rec = Recorder(steps=[unsaved(), unsaved()])
    _, result = run(rec, [])
    assert len(rec.payloads(names.RUN_AGENT_STEP)) == 2 and result is None
    overlay = rec.payloads(names.SET_OVERLAY)[-1]
    assert overlay["reason"] == "POST_CHECKS_FAILED" and overlay["detail"]["checks"] == ["NOT_SAVED"] and overlay["detail"]["area"] == "extraction"
    assert all(p["to_state"] != "EXTRACTED" for p in rec.payloads(names.RECORD_TRANSITION))


@pytest.mark.parametrize("failed", [["INVALID_ID"], ["NOT_SAVED", "FIELD_RULES_REFUSED"], ["FIELD_RULES_REFUSED"]])
def test_hp2_only_a_pure_not_saved_failure_earns_the_correction_turn(failed):
    bad = {"outcome": "proposal", "status": "completed", "checks_passed": False, "failed_checks": failed, "correction_needed": [], "run_id": "r"}
    rec = Recorder(steps=[bad])
    run(rec, [])
    assert len(rec.payloads(names.RUN_AGENT_STEP)) == 1 and rec.payloads(names.SET_OVERLAY)[-1]["reason"] == "POST_CHECKS_FAILED"


def test_hp2_a_failure_of_the_correction_turn_itself_goes_to_the_manual_queue():
    class Boom(Recorder):
        def table(self):
            t = super().table()
            first = t[names.RUN_AGENT_STEP]
            calls = []

            def run_step(p):
                calls.append(p)
                if len(calls) >= 2:
                    raise RuntimeError("Foundry 424")
                return first(p)

            t[names.RUN_AGENT_STEP] = run_step
            return t

    rec = Boom(steps=[unsaved()])
    run(rec, [])
    assert rec.payloads(names.SET_OVERLAY)[-1]["reason"] == "AGENT_STEP_FAILED"


def test_needs_human_extracts_and_flags_the_manual_queue_overlay():
    rec = Recorder(step={"outcome": "proposal", "status": "needs_human", "checks_passed": True, "failed_checks": [], "correction_needed": [], "run_id": "r"})
    run(rec, [])
    assert rec.payloads(names.SET_OVERLAY)[0]["reason"] == "EXTRACTION_NEEDS_HUMAN" and rec.payloads(names.RECORD_TRANSITION)[0]["to_state"] == "EXTRACTED"


def unsaved_needs_human(detail=D1):
    """What the S1 post-check returns for a ``needs_human`` output with one clean document that has no saved extraction (CS22 SH-6)."""
    return {**unsaved(detail), "status": "needs_human", "run_id": "resp_nh"}


def test_s1_needs_human_with_an_unsaved_clean_document_gets_the_correction_turn_and_then_extracts_without_the_overlay():
    ok = {"outcome": "proposal", "status": "completed", "checks_passed": True, "failed_checks": [], "correction_needed": [], "run_id": "resp_fixed"}
    rec = Recorder(steps=[unsaved_needs_human(), ok])
    run(rec, [])
    steps = rec.payloads(names.RUN_AGENT_STEP)
    assert len(steps) == 2 and rec.names() == [names.ANALYSE_DOCUMENTS, names.RUN_AGENT_STEP, names.RUN_AGENT_STEP, names.RECORD_TRANSITION]
    assert steps[1]["envelope"]["correction"] == {"attempt": 1, "failed_checks": [{"code": "NOT_SAVED", "detail": D1}]} and steps[1]["envelope"]["step_id"] == steps[0]["envelope"]["step_id"]
    assert rec.payloads(names.RECORD_TRANSITION)[0]["to_state"] == "EXTRACTED" and rec.payloads(names.SET_OVERLAY) == []


def test_s1_a_needs_human_that_stays_unsaved_after_the_correction_parks_post_checks_failed_never_extracted():
    rec = Recorder(steps=[unsaved_needs_human(), unsaved_needs_human()])
    _, result = run(rec, [])
    assert len(rec.payloads(names.RUN_AGENT_STEP)) == 2 and result is None
    overlay = rec.payloads(names.SET_OVERLAY)[-1]
    assert overlay["reason"] == "POST_CHECKS_FAILED" and overlay["detail"]["checks"] == ["NOT_SAVED"] and overlay["detail"]["area"] == "extraction"
    assert all(p["to_state"] != "EXTRACTED" for p in rec.payloads(names.RECORD_TRANSITION))


# ---------------------------------------------------------------------------------------------- clocks: catch-up and chained timers
def test_catch_up_fires_past_instants_immediately_with_caught_up_true_then_waits_for_the_rest():
    """WF-1: presentation date 3 banking days ago, G1 pending: escalations of days 2 and 3 fire on start (caught_up), the day-4 chained timer follows."""
    rec = Recorder()
    clocks = [clock("escalation_2", "escalation", T0 - timedelta(days=2)), clock("escalation_3", "escalation", T0 - timedelta(hours=1)),
              clock("escalation_4", "escalation", T0 + timedelta(days=1)), clock("issue_by", "breach", T0 + timedelta(days=2))]
    ctx, _ = run(rec, clocks)
    fired = [(p["clock"], p["caught_up"]) for p in rec.payloads(names.RECORD_CLOCK_FIRED)]
    assert fired == [("escalation_2", True), ("escalation_3", True), ("escalation_4", False), ("issue_by", False)]
    assert rec.names()[:2] == [names.RECORD_CLOCK_FIRED, names.RECORD_CLOCK_FIRED]          # before anything else happens
    assert ctx.now >= T0 + timedelta(days=2)                                               # the later instants were waited for with timers, not skipped


def test_a_back_dated_presentation_fires_every_past_instant_including_the_breach_immediately():
    """WF-1b: date 6 banking days ago: escalations 2 to 4 and the day-5 breach fire at once."""
    rec = Recorder()
    clocks = [clock("escalation_2", "escalation", T0 - timedelta(days=4)), clock("escalation_3", "escalation", T0 - timedelta(days=3)),
              clock("escalation_4", "escalation", T0 - timedelta(days=2)), clock("issue_by", "breach", T0 - timedelta(days=1))]
    ctx, _ = run(rec, clocks)
    assert [(p["clock"], p["caught_up"]) for p in rec.payloads(names.RECORD_CLOCK_FIRED)] == [("escalation_2", True), ("escalation_3", True), ("escalation_4", True), ("issue_by", True)]
    assert ctx.timers == [] and ctx.now == T0                                              # nothing left to wait for


def test_timers_are_chained_in_links_of_at_most_five_days_and_nothing_fires_at_a_link():
    rec = Recorder()
    target = T0 + timedelta(days=12)
    ctx, _ = run(rec, [clock("issue_by", "breach", target)])
    chain = [t for t in ctx.timers if not t.cancelled]                                     # the first link of the intake wait was cancelled when intake completed
    assert [round((t.fire_at - T0).total_seconds() / 86400, 3) for t in chain] == [5.0, 10.0, 12.0]
    assert all(t.fire_at - prev <= timedelta(days=5) for prev, t in zip([T0] + [x.fire_at for x in chain], chain))
    assert [p["clock"] for p in rec.payloads(names.RECORD_CLOCK_FIRED)] == ["issue_by"] and ctx.now == target


def test_already_fired_instants_are_not_fired_again_on_restart():
    rec = Recorder()
    clocks = [clock("escalation_2", "escalation", T0 - timedelta(days=2), fired=True), clock("escalation_3", "escalation", T0 - timedelta(days=1))]
    run(rec, clocks)
    assert [p["clock"] for p in rec.payloads(names.RECORD_CLOCK_FIRED)] == ["escalation_3"]


def test_a_clock_that_becomes_due_during_the_flow_fires_with_caught_up_false():
    rec = Recorder()
    ctx, _ = run(rec, [clock("escalation_2", "escalation", T0 + timedelta(hours=3))])
    assert rec.payloads(names.RECORD_CLOCK_FIRED) == [{"presentation_ref": REF, "clock": "escalation_2", "due_at": (T0 + timedelta(hours=3)).isoformat(), "caught_up": False}]


# ---------------------------------------------------------------------------------------------- an orphaned instance (its case was deleted) ends Completed, with no notice and no agent step
class OrphanRecorder(Recorder):
    """``record_clock_fired`` answers ``orphaned`` for the clocks in ``orphaned`` (what the activity returns when the case is gone); every other firing is a normal ``recorded: True``."""

    def __init__(self, orphaned, **kw):
        super().__init__(**kw)
        self.orphaned = set(orphaned)

    def table(self):
        table = super().table()

        def fired(p):
            self.log.append((names.RECORD_CLOCK_FIRED, p))
            return {"recorded": False, "orphaned": True} if p["clock"] in self.orphaned else {"recorded": True}

        table[names.RECORD_CLOCK_FIRED] = fired
        return table


ORPHANED = {"presentation_ref": REF, "phase_outcome": "orphaned", "outcome": None, "state": None}


def test_an_orphaned_start_up_catch_up_completes_the_instance_before_anything_else():
    rec = OrphanRecorder({"escalation_2"})
    ctx, result = run(rec, [clock("escalation_2", "escalation", T0 - timedelta(days=2)), clock("issue_by", "breach", T0 + timedelta(days=2))])
    assert result == ORPHANED
    assert [n for n, _ in rec.log] == [names.RECORD_CLOCK_FIRED]                                   # no notice, no analysis, no agent step, no overlay
    assert ctx.timers == []                                                                        # and nothing is left to wait for


def test_an_orphaned_firing_while_the_flow_waits_for_intake_completes_the_instance():
    rec = OrphanRecorder({"escalation_2"})
    _, result = run(rec, [clock("escalation_2", "escalation", T0 + timedelta(hours=3)), clock("issue_by", "breach", T0 + timedelta(days=3))], intake=False)
    assert result == ORPHANED and [n for n, _ in rec.log] == [names.RECORD_CLOCK_FIRED]


def test_an_orphaned_firing_while_the_flow_waits_for_the_examiner_completes_the_instance_with_no_notice_and_no_supervisor_step():
    rec = OrphanRecorder({"escalation_2"})
    _, result = run(rec, [clock("escalation_2", "escalation", T0 + timedelta(hours=3)), clock("issue_by", "breach", T0 + timedelta(days=3))])
    assert result == ORPHANED
    assert rec.names().count(names.RUN_AGENT_STEP) == 1 and rec.names()[-1] == names.RECORD_CLOCK_FIRED       # extraction ran before the case was found gone; nothing runs after the firing
    assert names.NOTIFY_CLOCK not in [n for n, _ in rec.log]


def test_an_orphaned_hold_clock_firing_completes_the_instance_too():
    rec = OrphanRecorder({"freeze:HLD-1"})
    _, result = run(rec, [clock("freeze:HLD-1", "hold_freeze", T0 + timedelta(hours=3)), clock("issue_by", "breach", T0 + timedelta(days=3))], intake=False)
    assert result == ORPHANED and [n for n, _ in rec.log] == [names.RECORD_CLOCK_FIRED]


def test_a_normal_firing_still_notifies_and_the_instance_keeps_running():
    rec = OrphanRecorder(set())
    _, result = run(rec, [clock("escalation_2", "escalation", T0 + timedelta(hours=3)), clock("issue_by", "breach", T0 + timedelta(days=3))])
    assert result is None                                                                          # parked at the examiner's review, as before (a Deadlock of the simulator)
    assert names.NOTIFY_CLOCK in [n for n, _ in rec.log] and [p["clock"] for p in rec.payloads(names.RECORD_CLOCK_FIRED)][:1] == ["escalation_2"]


# ---------------------------------------------------------------------------------------------- waiting for events while clocks keep running
def wait_flow(clocks_raw, ctx_events, **kw):
    from tf_workflow.orchestration.clocks import ClockTracker, wait_event

    got = {}

    def flow(ctx):
        tracker = ClockTracker(REF, clocks_raw)
        yield from tracker.fire_due(ctx, caught_up=True)
        got["payload"] = yield from wait_event(ctx, tracker, "fields_review_complete")
        return "done"

    rec = Recorder()
    ctx = SimContext({}, T0, rec.table(), events=ctx_events, instance_id=REF)
    ctx.run(flow)
    return ctx, rec, got


def test_an_event_that_arrives_before_the_next_clock_wins_and_cancels_the_timer():
    ctx, rec, got = wait_flow([clock("escalation_2", "escalation", T0 + timedelta(days=2))], [(T0 + timedelta(hours=5), "fields_review_complete", {"x": 1})])
    assert got["payload"] == {"x": 1} and rec.payloads(names.RECORD_CLOCK_FIRED) == [] and ctx.timers[0].cancelled and ctx.now == T0 + timedelta(hours=5)


def test_a_clock_fires_on_time_while_the_flow_waits_for_a_human_and_the_event_still_arrives():
    ctx, rec, got = wait_flow([clock("escalation_2", "escalation", T0 + timedelta(days=2)), clock("issue_by", "breach", T0 + timedelta(days=4))],
                              [(T0 + timedelta(days=3), "fields_review_complete", {"note": "ok"})])
    assert got["payload"] == {"note": "ok"}
    assert [p["clock"] for p in rec.payloads(names.RECORD_CLOCK_FIRED)] == ["escalation_2"]         # the day-4 breach is after the event: not fired yet
    assert rec.payloads(names.RECORD_CLOCK_FIRED)[0]["caught_up"] is False


def test_with_no_pending_clock_the_flow_waits_for_the_event_alone_and_a_missing_event_is_a_deadlock_in_the_simulator():
    ctx, rec, got = wait_flow([], [(T0 + timedelta(days=9), "fields_review_complete", {"n": 1})])
    assert got["payload"] == {"n": 1} and ctx.timers == []
    with pytest.raises(Deadlock):
        wait_flow([], [])


def test_no_wall_clock_is_read_by_the_orchestrators():
    """Orchestrators are deterministic: the only clock is context.current_utc_datetime. And no demo clock exists anywhere in the package (Details 13 S1)."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    for rel in ("tf_workflow/orchestration/presentation.py", "tf_workflow/orchestration/clocks.py"):
        text = (root / rel).read_text(encoding="utf-8")
        code = "\n".join(line.split("#")[0] for line in text.splitlines())
        assert not re.search(r"datetime\.(now|utcnow)|time\.time|time\.sleep|random|uuid", code), rel
    banned = re.compile(r"demo[_ ]clock|DEMO_CLOCK|fake_now|time[_ ]travel|speed[_ ]?up|fast[_ ]forward", re.I)
    for path in list((root / "tf_workflow").rglob("*.py")) + list((root / "runtime").rglob("*.py")) + [root / "function_app.py"]:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            assert not banned.search(line) or "no demo clock" in line.lower() or "There is NO demo clock" in line, f"{path.name}:{n}"
