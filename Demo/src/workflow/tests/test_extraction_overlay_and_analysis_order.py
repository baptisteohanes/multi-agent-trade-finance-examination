"""Two orchestration behaviours fixed after the second GPT-6-sol critical run (20261128T084040Z):

* RJ-12: an extraction that ends ``needs_human`` with its fields saved puts the case in the manual queue (``EXTRACTION_NEEDS_HUMAN``) and the flow goes on. The overlay was never taken off, so the case
  stayed in the manual queue through the examination, the gates and the release. The completed field review (the examiner confirms, edits or rejects every field) answers that escalation: the
  overlay is taken off then, with its own journal entry. Documents routed to the examiner keep it.
* Sharia: the Sharia agent reads the goods classification that the screening agent creates, so in a Murabaha case screening runs first (the examination runs with the Sharia agent, after it).
"""

from __future__ import annotations

from datetime import timedelta

from flow_world import REF, FlowWorld, Plan, extraction_output, run_case, sharia_output
from test_flow import happy_script, states
from test_orchestration import T0, Recorder, d, run
from tf_workflow.activities import names
from tf_workflow.orchestration.presentation import EXTRACTION_REVIEWED

NEEDS_HUMAN = {"outcome": "proposal", "status": "needs_human", "checks_passed": True, "failed_checks": [], "correction_needed": [], "run_id": "r"}
COMPLETED = {**NEEDS_HUMAN, "status": "completed"}


# ---------------------------------------------------------------------------------------------- the extraction overlay, orchestration level
class Reviewed(Recorder):
    """The flow of ``Recorder`` up to the review: the examiner finishes it at once (``fields_review_complete``), and the case facts then fail so that the flow parks there (a ``Deadlock``)."""

    def table(self):
        table = super().table()

        def case_facts(payload):
            self.log.append((names.CASE_FACTS, payload))
            return {"error": "STOP_HERE"}

        table[names.CASE_FACTS] = case_facts
        return table


def run_reviewed(rec: Reviewed):
    return run(rec, [], events=[(T0 + timedelta(hours=1), "fields_review_complete", {})])


def overlay_reasons(rec: Reviewed) -> list[str]:
    """The manual-queue reasons the extraction phase set (the stub that stops the flow after the review parks the case with its own ``CASE_FACTS_`` reason: left out)."""
    return [p["reason"] for p in rec.payloads(names.SET_OVERLAY) if not p["reason"].startswith("CASE_FACTS_")]


def test_a_needs_human_extraction_is_cleared_from_the_manual_queue_when_the_field_review_is_complete_and_before_the_examination_starts():
    rec = Reviewed(step=NEEDS_HUMAN)
    run_reviewed(rec)
    log = [(n, p) for n, p in rec.log if n in (names.SET_OVERLAY, names.RECORD_TRANSITION, names.RECORD_MANUAL_RESUME, names.CASE_FACTS)]
    assert [n for n, _ in log][:5] == [names.SET_OVERLAY, names.RECORD_TRANSITION, names.RECORD_MANUAL_RESUME, names.RECORD_TRANSITION, names.CASE_FACTS]
    assert log[0][1]["reason"] == "EXTRACTION_NEEDS_HUMAN" and log[1][1]["to_state"] == "EXTRACTED"                              # parked, and the flow went on
    assert log[2][1] == {"presentation_ref": "PRS-SIM", "area": "extraction", "outcome": "resumed", "reason": EXTRACTION_REVIEWED, "resume_no": None, "clear_overlay": True}
    assert log[3][1]["to_state"] == "UNDER_EXAMINATION"                                                                         # off before the examination, not at some later gate


def test_the_overlay_stays_while_the_field_review_is_not_complete():
    rec = Reviewed(step=NEEDS_HUMAN)
    run(rec, [])                                                                                                                 # nobody finishes the review
    assert overlay_reasons(rec) == ["EXTRACTION_NEEDS_HUMAN"] and rec.payloads(names.RECORD_MANUAL_RESUME) == []


def test_a_completed_extraction_has_no_overlay_to_clear():
    rec = Reviewed(step=COMPLETED)
    run_reviewed(rec)
    assert overlay_reasons(rec) == [] and rec.payloads(names.RECORD_MANUAL_RESUME) == [] and names.CASE_FACTS in rec.names()


def test_documents_routed_to_the_examiner_keep_the_manual_queue_overlay_after_the_review_even_with_a_needs_human_extraction():
    other = "22222222-0000-4000-8000-000000000002"
    rec = Reviewed(documents=[d(), d(other, shields="flagged")], route=[other], step=NEEDS_HUMAN)
    run_reviewed(rec)
    assert overlay_reasons(rec) == ["DOCUMENTS_ROUTED_TO_EXAMINER", "EXTRACTION_NEEDS_HUMAN"]
    assert rec.payloads(names.RECORD_MANUAL_RESUME) == [] and names.CASE_FACTS in rec.names()                                   # the flow went on; the routed document's overlay is not the review's to clear


def test_a_needs_human_extraction_after_a_manual_resume_is_cleared_by_the_review_too():
    """The first extraction failed (parked, the person resumed), the second one ends needs_human: the overlay of the second is what the review clears."""
    rec = Reviewed(steps=[{**COMPLETED, "checks_passed": False, "failed_checks": ["FIELD_RULES_REFUSED"], "correction_needed": []}, NEEDS_HUMAN])
    events = [(T0 + timedelta(hours=1), "manual_resume", {"area": "extraction", "resume_no": 1}), (T0 + timedelta(hours=2), "fields_review_complete", {})]
    run(rec, [], events=events)
    resumes = rec.payloads(names.RECORD_MANUAL_RESUME)
    assert [(p["area"], p["reason"]) for p in resumes] == [("extraction", None), ("extraction", EXTRACTION_REVIEWED)] and all(p["clear_overlay"] for p in resumes)


# ---------------------------------------------------------------------------------------------- the extraction overlay, full flow
def needs_human_extraction(w: FlowWorld):
    step = extraction_output(w)
    inner = step.output

    def build(env, tools):
        out = inner(env, tools)
        out["status"] = "needs_human"
        return out
    step.output = build
    return step


def test_a_needs_human_extraction_case_runs_to_release_and_leaves_the_manual_queue_when_the_review_is_complete():
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-extraction": [needs_human_extraction(w)]})
    _, result, driver = run_case(w, Plan(g1=("approve", "examiner")))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert w.overlays()["manual_queue"] is False
    entries = w.details("manual_queue_entered")
    assert [(e.get("reason"), e.get("stage")) for e in entries] == [("EXTRACTION_NEEDS_HUMAN", None), (EXTRACTION_REVIEWED, "resumed"), ("manual_resume", "cleared")]
    kinds = w.event_types()
    first_resume = [i for i, k in enumerate(kinds) if k == "manual_queue_entered"][1]
    assert states(w)[:3] == ["RECEIVED", "EXTRACTED", "UNDER_EXAMINATION"] and w.details("state_changed")[2]["to"] == "UNDER_EXAMINATION"
    assert kinds.index("state_changed", first_resume) > first_resume                                                              # cleared, then UNDER_EXAMINATION is recorded


def test_the_overlay_of_a_needs_human_extraction_is_still_on_while_the_examiner_has_not_finished_the_review():
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-extraction": [needs_human_extraction(w)]})
    _, result, _ = run_case(w, Plan(review=False))
    assert result is None and w.state() == "EXTRACTED" and w.overlays()["manual_queue"] is True


# ---------------------------------------------------------------------------------------------- goods classification before the Sharia agent
def murabaha_world(*, amount: str = "90000.00") -> FlowWorld:
    w = FlowWorld()
    w.seed_case(product="murabaha", amount=amount)
    happy_script(w, **{"tf-sharia": [sharia_output(w)]})
    return w


def analysis_order(w: FlowWorld) -> list[str]:
    return [a for a, _ in w.runner.calls if a in ("tf-examination", "tf-sharia", "tf-screening")]


def test_in_a_murabaha_case_screening_runs_before_the_sharia_agent_so_the_goods_classification_exists_when_it_reads_it():
    w = murabaha_world()
    _, result, driver = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia")))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    order = analysis_order(w)
    assert order.index("tf-screening") < order.index("tf-sharia") and order.index("tf-screening") < order.index("tf-examination")
    assert order == ["tf-screening", "tf-examination", "tf-sharia"]                                                               # the examination runs with the Sharia agent, after screening


def test_the_sequencing_does_not_change_the_gates_or_the_final_state():
    w = murabaha_world(amount="250000.00")
    _, result, driver = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia"), g4=("approve", "second")))
    assert driver.errors == [] and result["outcome"] == "RELEASED" and states(w)[-4:] == ["AWAITING_DECISIONS", "CLEARED", "RELEASED", "SEALED"]
    assert w.sql.q("SELECT gate FROM gate_context ORDER BY gate") == [("G1",), ("G2",), ("G4",)] and w.manual_reasons() == []


def test_a_case_without_a_murabaha_leg_keeps_one_parallel_group_and_its_order():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    _, result, _ = run_case(w, Plan(g1=("approve", "examiner")))
    assert result["outcome"] == "RELEASED" and analysis_order(w) == ["tf-examination", "tf-screening"]


def test_the_sharia_agent_still_runs_when_screening_could_not_complete_and_the_screening_track_parks():
    w = murabaha_world()
    w.sql.raw.execute("UPDATE agent_switch SET enabled = 0 WHERE agent_name = 'screening'")                                     # layer 1: the screening agent is stopped
    w.sql.raw.commit()
    _, result, _ = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia")))
    assert result is None and analysis_order(w) == ["tf-screening", "tf-examination", "tf-sharia"]                               # screening answered manual_queue, the others still ran
    assert "agent stopped" in w.manual_reasons()


def test_the_analysis_groups_are_a_function_of_the_product_only():
    from tf_workflow.orchestration.presentation import analysis_groups

    assert analysis_groups(["tf-examination", "tf-sharia", "tf-screening"], True) == [["tf-screening"], ["tf-examination", "tf-sharia"]]
    assert analysis_groups(["tf-examination", "tf-screening"], False) == [["tf-examination", "tf-screening"]]


def test_the_orchestration_is_replay_deterministic_for_a_murabaha_case_the_same_history_gives_the_same_trace():
    traces = []
    for _ in range(2):
        w = murabaha_world()
        sim, _, _ = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia")))
        traces.append(sim.trace)
    assert traces[0] == traces[1] and ("AllTask", "") in traces[0]
