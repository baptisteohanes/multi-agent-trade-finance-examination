"""The state machine end to end under the simulated Durable context: the real orchestrator, activities, event API, approval service and post-checks; fakes for the outside world.

Scenario families in this file: HP (happy paths and the limit), RJ (examination, refusal, maker-checker, intake faults), SH (Sharia referral, HSA ruling, resume and close).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

import pytest

from flow_world import (D1, D2, REF, USERS, FlowWorld, Plan, examination_output, extraction_output, finding, release_output, run_case, screening_output, sharia_output,
                        supervisor_output)
from tf_workflow.api.events import EventRefused
from tfdemo_common.auth import UserIdentity
from tfdemo_common.hashing import evidence_hash
from tf_workflow.services.gatelogic import hsa_ruling_digest


def happy_script(w: FlowWorld, **kw) -> None:
    w.runner.script = {"tf-extraction": [extraction_output(w)], "tf-examination": [examination_output(w)], "tf-screening": [screening_output(w)], "tf-release": [release_output(w)],
                       "tf-supervisor": [supervisor_output(w) for _ in range(8)]}
    w.runner.script.update(kw)


def states(w: FlowWorld, ref: str = REF) -> list[str]:
    return [d["to"] for d in w.details("state_changed", ref)]


def tokens(w: FlowWorld) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = {}
    for gate, aud, oid in w.sql.q("SELECT gate, aud, approver_oid FROM approval_token ORDER BY signed_at, token_id"):
        out.setdefault(gate, []).append((aud, oid))
    return out


# ============================================================================================================== HP: happy paths and the limit
def test_hp1_compliant_non_murabaha_below_the_limit_goes_to_released_and_sealed():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner")))
    assert driver.errors == [] and result["outcome"] == "RELEASED" and result["phase_outcome"] == "sealed"
    assert states(w) == ["RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "CLEARED", "RELEASED", "SEALED"]
    assert [p["status"] for p in w.bank.payments] == ["released"] and len(w.bank.payments) == 1
    assert w.sql.q("SELECT count(*) FROM gate_context WHERE gate IN ('G2','G3','G4')") == [(0,)]                 # no G2, G3 or G4 on this path
    record = w.sql.q("SELECT blob_name, sha256 FROM decision_record")[0]
    assert ("evidence", record[0]) in w.blobs.objects
    assert hashlib.sha256(w.blobs.objects[("evidence", record[0])]).hexdigest() == record[1]                      # the record in Blob has the hash the table holds
    assert w.runner.deleted == [REF]                                                                              # conversations deleted at seal
    assert w.overlays() == {"hold": False, "stopped": False, "manual_queue": False}
    assert tokens(w) == {"G1": [("workflow", USERS["examiner"]["oid"])]}


def test_hp2_murabaha_above_the_limit_needs_g1_g2_and_g4_by_the_second_approver():
    w = FlowWorld()
    w.seed_case(amount="250000.00", product="murabaha")
    happy_script(w, **{"tf-sharia": [sharia_output(w)]})
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia"), g4=("approve", "second")))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert states(w)[-4:] == ["AWAITING_DECISIONS", "CLEARED", "RELEASED", "SEALED"]
    assert {g: [a for a, _ in t] for g, t in tokens(w).items()} == {"G1": ["workflow"], "G2": ["workflow"], "G4": ["payment"]}
    assert tokens(w)["G4"][0][1] == USERS["second"]["oid"] and len(w.bank.payments) == 1
    assert [e for a, e in w.runner.calls if a == "tf-release"][0]["settlement_ref"] == "STL-PRS-1"


@pytest.mark.parametrize("amount, currency, g4", [("350000.00", "AED", False), ("95000.00", "EUR", True), ("367250.00", "AED", False), ("367250.01", "AED", True), ("100000.00", "USD", False),
                                                  ("100000.01", "USD", True)])
def test_hp3_hp4_the_g4_requirement_follows_the_usd_equivalent_with_the_synthetic_fx_table(amount, currency, g4):
    w = FlowWorld()
    w.seed_case(amount=amount, currency=currency)
    happy_script(w)
    plan = Plan(g1=("approve", "examiner"), g4=("approve", "second") if g4 else None)
    _, result, driver = run_case(w, plan)
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert bool(w.sql.q("SELECT count(*) FROM gate_context WHERE gate = 'G4'")[0][0]) is g4
    assert ("G4" in tokens(w)) is g4


def test_the_step_lease_of_the_examination_and_sharia_steps_pins_the_demo_rulebook_snapshot():
    w = FlowWorld()
    w.seed_case(product="murabaha")
    happy_script(w, **{"tf-sharia": [sharia_output(w)]})
    leases = {}
    original = w.store.open_lease

    def spy(ref, step, agent, version, mode, *, pins, minutes):
        leases[agent] = dict(pins)
        original(ref, step, agent, version, mode, pins=pins, minutes=minutes)

    w.store.open_lease = spy                                            # the real runner path is exercised below; the scripted runner skips leases
    from runtime.invoke_agent import AgentStepRunner

    runner = AgentStepRunner(w.store, w.gateway, w.registry, lambda *a: None)
    for agent in ("tf-examination", "tf-sharia", "tf-screening", "tf-release"):
        entry = w.store.registry_entry(agent, "")
        assert (entry["pins"]["corpus_snapshot"] == "rb-demo-2026-11") is (agent in ("tf-examination", "tf-sharia"))
    w.gateway.responses = []
    try:
        runner.run({"agent_name": "tf-examination", "mode": "live", "envelope": {"presentation_ref": REF, "step_id": "STEP-EXM-01", "corpus_snapshot_id": "rb-demo-2026-11"}})
    except Exception:
        pass                                                            # no scripted Foundry response: the lease was already opened, which is what matters here
    assert leases["tf-examination"]["corpus_snapshot"] == "rb-demo-2026-11"
    assert w.sql.q("SELECT corpus_snapshot FROM step_lease WHERE agent_name = 'tf-examination'") == [("rb-demo-2026-11",)]


# ============================================================================================================== fields review (the examination input is frozen by the event)
def test_fields_review_complete_is_refused_until_docs_service_reports_complete_and_cannot_be_raised_twice():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    run_case(w, Plan(review=False))
    assert w.state() == "EXTRACTED"
    w.docs.review_complete = False
    with pytest.raises(EventRefused) as exc:
        w.event(REF, "fields_review_complete", {})
    assert exc.value.status == 409 and exc.value.code == "FIELDS_NOT_REVIEWED"                                  # no bulk confirm: docs-service decides
    w.docs.review_complete = True
    assert w.event(REF, "fields_review_complete", {}).status == 202
    w.sql.raw.execute("UPDATE workflow_state SET state = 'UNDER_EXAMINATION'")                                    # the orchestration accepted it
    w.sql.raw.commit()
    with pytest.raises(EventRefused) as again:
        w.event(REF, "fields_review_complete", {})
    assert again.value.code == "NOT_AWAITING_REVIEW"                                                            # the input is frozen: a second event is refused


def test_nothing_is_analysed_before_intake_complete_and_the_case_waits_at_received_without_a_manual_queue_entry():
    """The intake race: the documents are registered after the presentation, so the orchestration waits (state RECEIVED) for ``intake_complete`` instead of analysing an empty case."""
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    _, result, _ = run_case(w, Plan(intake=False), clocks=[])                                                   # no clock instant: nothing moves simulated time, the flow just waits
    assert result is None and w.state() == "RECEIVED" and w.runner.calls == []
    assert w.overlays()["manual_queue"] is False and w.manual_reasons() == []                                  # not NO_DOCUMENTS: nothing was analysed
    out = w.event(REF, "intake_complete", {})
    assert out.status == 202 and out.raises == [(REF, "intake_complete", {})]
    assert w.event(REF, "intake_complete", {}).status == 202                                                    # idempotent while the case is still RECEIVED
    with pytest.raises(EventRefused) as body:
        w.event(REF, "intake_complete", {"documents": 2})
    assert body.value.status == 422 and body.value.code == "VALIDATION"


def test_intake_complete_then_runs_the_whole_flow_and_is_refused_once_the_case_has_moved_on():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    _, result, driver = run_case(w, Plan(g1=("approve", "examiner")))                                           # the driver raises intake_complete at RECEIVED
    assert driver.errors == [] and result["outcome"] == "RELEASED" and "manual_queue_entered" not in w.event_types()
    with pytest.raises(EventRefused) as closed:
        w.event(REF, "intake_complete", {})
    assert closed.value.code == "CASE_CLOSED"
    w.sql.raw.execute("UPDATE workflow_state SET state = 'EXTRACTED'")                                           # a case that has moved past intake refuses a late submission
    w.sql.raw.commit()
    with pytest.raises(EventRefused) as late:
        w.event(REF, "intake_complete", {})
    assert late.value.status == 409 and late.value.code == "NOT_AWAITING_INTAKE"


def test_the_intake_wait_is_bounded_by_the_clock_plan_and_the_clock_is_not_paused():
    """The five-banking-day clock starts at registration: the first instant that comes before intake completes sends the case to the manual queue (the escalation fires with it, as always); a
    late ``intake_complete`` clears the overlay, is journaled, and the case then runs normally."""
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    first = min(datetime.fromisoformat(c["due_at"]) for c in w.start_result["clocks"] if datetime.fromisoformat(c["due_at"]) > w.now)
    late = first - w.now + timedelta(hours=2)
    _, result, driver = run_case(w, Plan(intake=False, at_state={"RECEIVED": [(late, "intake_complete", {})]}, g1=("approve", "examiner")))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    types = w.event_types()
    assert types.index("escalation_fired") < types.index("manual_queue_entered")                                # the clock fired first, and was not held back by the missing intake
    assert w.manual_reasons()[0] == "INTAKE_NOT_COMPLETED" and w.details("manual_queue_entered")[0]["area"] == "intake"
    assert [(d["stage"], d["area"]) for d in w.details("manual_queue_entered") if "stage" in d] == [("resumed", "intake"), ("cleared", "intake")]
    assert w.overlays()["manual_queue"] is False
    assert states(w)[:2] == ["RECEIVED", "EXTRACTED"]


def test_an_escalated_intake_can_be_resumed_by_a_person_with_manual_resume():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    first = min(datetime.fromisoformat(c["due_at"]) for c in w.start_result["clocks"] if datetime.fromisoformat(c["due_at"]) > w.now)
    later = first - w.now + timedelta(hours=2)
    _, result, driver = run_case(w, Plan(intake=False, at_state={"RECEIVED": [(later, "manual_resume", {"area": "intake", "resume_no": 1})]}, g1=("approve", "examiner")))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert w.manual_reasons()[0] == "INTAKE_NOT_COMPLETED" and w.overlays()["manual_queue"] is False


def test_an_unreachable_docs_service_is_a_503_never_a_pass():
    from tf_workflow.services.docs_client import ServiceError

    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    run_case(w, Plan(review=False))

    def down(ref):
        raise ServiceError(0, "ConnectionError")

    w.docs.review_status = down
    with pytest.raises(EventRefused) as exc:
        w.event(REF, "fields_review_complete", {})
    assert exc.value.status == 503


# ============================================================================================================== RJ: examination, refusal and maker-checker
def rj1_world(**kw) -> FlowWorld:
    w = FlowWorld()
    w.seed_case(on_board="2026-10-22", **kw)
    w.runner.script = {"tf-extraction": [extraction_output(w)], "tf-examination": [examination_output(w, [finding(w)])], "tf-screening": [screening_output(w)],
                       "tf-supervisor": [supervisor_output(w) for _ in range(8)]}
    return w


def test_rj1_a_late_presentation_is_a_precheck_fail_a_finding_and_the_refusal_path_to_sealed():
    w = rj1_world()
    plan = Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-778"})
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and result["outcome"] == "REFUSED"
    assert states(w)[-3:] == ["AWAITING_DECISIONS", "REFUSED", "SEALED"]
    exam_env = next(e for a, e in w.runner.calls if a == "tf-examination")
    pre = {p["check_id"]: p["result"] for p in exam_env["prechecks"]["results"]}
    assert pre["PC-PRESENTATION-PERIOD"] == "fail" and pre["PC-EXPIRY"] == "pass"                               # the workflow computed it; the agent must raise the finding
    package = w.bank.refusals[REF]["package"]
    assert package["discrepancies"][0]["category"] == "dates_and_periods" and package["discrepancies"][0]["clause"] == "UCP600 Art. 14(c)"
    assert w.sql.q("SELECT aud, evidence_hash FROM approval_token WHERE gate = 'G1'")[0] == ("notice", evidence_hash(package))   # the token binds exactly the package that was sent
    assert w.bank.issuance["RF-PRS-1"] == {"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-778"}                 # sent to the intake as UTC with a ``Z`` suffix (Fix B, belt and braces with the intake's own parsing)
    assert w.sql.q("SELECT status, bank_ref FROM refusal_submission") == [("accepted", "REF-778")]
    assert w.bank.payments == [] and w.runner.deleted == [REF]


def test_rj8_a_rejected_finding_with_a_reason_code_takes_the_compliant_path():
    w = FlowWorld()
    w.seed_case()
    f = finding(w, "F-01", category="goods_description", doc=D1, quote="Industrial hydraulic pumps", passage="UCP600-14d", clause="Art. 14(d)")
    happy_script(w, **{"tf-examination": [examination_output(w, [f])]})
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("reject", "examiner")}, g1=("approve", "examiner")))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert w.sql.q("SELECT action, reason_code FROM finding_decision") == [("reject", "MINOR_TYPO")] and w.bank.refusals == {}


def test_rj9_three_discrepancies_are_one_refusal_package_listing_each_once():
    w = FlowWorld()
    w.seed_case(on_board="2026-10-22")
    fs = [finding(w, "F-01"), finding(w, "F-02", category="amounts_and_tolerances", doc=D1, quote="invoice total USD 126,000.00", passage="UCP600-30", clause="Art. 30", notice="The invoice total exceeds the credit amount."),
          finding(w, "F-03", category="transport_terms", doc=D2, quote="discharge Jebel Ali", notice="The port of discharge differs from the credit.")]
    w.runner.script = {"tf-extraction": [extraction_output(w)], "tf-examination": [examination_output(w, fs)], "tf-screening": [screening_output(w)], "tf-supervisor": [supervisor_output(w)] * 8}
    plan = Plan(findings={"F-01": ("accept", "examiner"), "F-02": ("accept", "examiner"), "F-03": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"cannot_issue": True})
    _, result, driver = run_case(w, plan)
    assert driver.errors == [] and result["outcome"] == "REFUSED"
    assert sorted(d["code"] for d in w.bank.refusals[REF]["package"]["discrepancies"]) == ["F-01", "F-02", "F-03"]
    assert w.bank.issuance["RF-PRS-1"] == {"cannot_issue": True}


def test_rj12_the_editor_cannot_approve_the_checker_can_and_both_identities_are_recorded():
    w = rj1_world()
    plan = Plan(findings={"F-01": ("edit", "examiner")}, g1=("refuse", "examlead"), first_try={"G1": [("examiner", "SELF_APPROVAL")]}, issuance={"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-1"})
    sim, result, driver = run_case(w, plan)
    assert driver.refusals == [("G1", "examiner", "SELF_APPROVAL")] and driver.errors == [] and result["outcome"] == "REFUSED"
    assert w.sql.q("SELECT editor_oid FROM finding_decision") == [(USERS["examiner"]["oid"],)]                   # the maker
    assert tokens(w)["G1"] == [("notice", USERS["examlead"]["oid"])]                                              # the checker
    assert w.bank.refusals[REF]["editors"] == [USERS["examiner"]["oid"]]                                          # the intake checks the same rule itself
    assert w.bank.refusals[REF]["package"]["discrepancies"][0]["description"] == "The presentation was made after the period allowed by the credit."


def test_rj12_the_editor_cannot_accept_their_own_edit_per_finding_but_can_edit_again_or_reject_and_another_examiner_can_accept():
    w = rj1_world()
    run_case(w, Plan(review=True, findings={}, g1=None))                                                          # AWAITING_DECISIONS, no decision yet, G1 not open
    edit = {"action": "edit", "edited_text": "The presentation was made after the period allowed by the credit."}
    assert w.event_service.decide_finding(REF, "F-01", w.user("examiner"), edit).status == 201
    rows = w.sql.q("SELECT count(*) FROM finding_decision")
    with pytest.raises(EventRefused) as exc:
        w.event_service.decide_finding(REF, "F-01", w.user("examiner"), {"action": "accept"})
    assert exc.value.status == 403 and exc.value.code == "SELF_APPROVAL" and w.sql.q("SELECT count(*) FROM finding_decision") == rows            # refused, nothing stored
    upper = UserIdentity(oid=USERS["examiner"]["oid"].upper(), upn=USERS["examiner"]["upn"], roles=frozenset(USERS["examiner"]["roles"]), auth_time=int(w.now.timestamp()) - 10)
    with pytest.raises(EventRefused) as exc2:
        w.event_service.decide_finding(REF, "F-01", upper, {"action": "accept"})
    assert exc2.value.code == "SELF_APPROVAL"                                                                                                    # compared by oid, case-insensitively
    assert w.event_service.decide_finding(REF, "F-01", w.user("examiner"), edit).status == 201                                                    # more maker work is allowed
    assert w.event_service.decide_finding(REF, "F-01", w.user("examiner"), {"action": "reject", "reason_code": "MINOR_TYPO"}).status == 201       # a reject approves nothing
    with pytest.raises(EventRefused) as exc3:
        w.event_service.decide_finding(REF, "F-01", w.user("examiner"), {"action": "accept"})
    assert exc3.value.code == "SELF_APPROVAL"                                                                                                    # the latest decision is now a reject, but the editor stays the editor
    assert w.event_service.decide_finding(REF, "F-01", w.user("examlead"), {"action": "accept"}).status == 201                                    # another Examiner may accept
    with pytest.raises(EventRefused) as exc4:
        w.event_service.decide_finding(REF, "F-01", w.user("examiner"), {"action": "accept"})
    assert exc4.value.code == "SELF_APPROVAL"                                                                                                    # still refused after someone else's later decision


def test_the_self_accept_refusal_does_not_depend_on_whether_g1_has_opened_yet():
    w = rj1_world()
    run_case(w, Plan(findings={"F-01": ("edit", "examiner")}, g1=None))                                         # the edit completed the decisions: G1 is open
    assert w.open_gate_id(REF, "G1")
    with pytest.raises(EventRefused) as own:
        w.event_service.decide_finding(REF, "F-01", w.user("examiner"), {"action": "accept"})
    assert own.value.status == 403 and own.value.code == "SELF_APPROVAL"                                        # not 409 DECISIONS_LOCKED: the answer is the same in the race window and after it
    with pytest.raises(EventRefused) as other:
        w.event_service.decide_finding(REF, "F-01", w.user("examlead"), {"action": "accept"})
    assert other.value.status == 409 and other.value.code == "DECISIONS_LOCKED"                                 # everyone else is locked out once G1 exists


def test_the_workflow_verifies_the_token_itself_a_forged_ledger_row_is_refused_and_consumes_nothing():
    w = rj1_world()
    run_case(w, Plan(findings={"F-01": ("edit", "examiner")}, g1=None))
    assert w.state() == "AWAITING_DECISIONS"
    gate_id = w.open_gate_id(REF, "G1")
    token = w.sign(REF, "G1", "refuse", "examlead")
    w.sql.raw.execute("UPDATE approval_token SET approver_oid = ? WHERE token_id = ?", (USERS["examiner"]["oid"], token))      # the maker's identity forged into the ledger row
    w.sql.raw.commit()
    with pytest.raises(EventRefused) as exc:
        w.event(REF, "g1_decision", {"token_id": token})
    assert exc.value.status in (403, 409)                                                                         # the signed claims still say examlead; the ledger row no longer agrees
    w.sql.raw.execute("UPDATE approval_token SET approver_oid = ? WHERE token_id = ?", (USERS["examlead"]["oid"], token))
    w.sql.raw.commit()
    assert w.event(REF, "g1_decision", {"token_id": token}).status == 202                                         # restored: accepted, and only now is the nonce spent
    assert w.sql.q("SELECT count(*) FROM used_nonce") == [(1,)] and w.gates.gate(gate_id)["status"] == "decided"


# ---- intake faults (RJ-11): retry on 5xx only; persistent failure and rejection go to the manual queue with a signed export; a restricted package never leaves
def rj_plan(**kw) -> Plan:
    return Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), **kw)


def test_rj11_a_5xx_from_the_intake_is_retried_and_the_second_try_succeeds():
    w = rj1_world()
    w.bank.refusal_5xx_first = 1
    _, result, driver = run_case(w, rj_plan(issuance={"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-1"}))
    assert result["outcome"] == "REFUSED" and w.bank.refusal_calls == 2 and w.manual_reasons() == []


def test_rj11_a_persistent_5xx_goes_to_the_manual_queue_with_a_signed_export_and_an_attested_handoff():
    w = rj1_world()
    w.bank.refusal_mode = "5xx"
    sim, result, driver = run_case(w, rj_plan())
    assert w.manual_reasons() == ["REFUSAL_HANDOFF_FAILED"] and w.bank.refusals == {}
    name, data = next((n, d) for (c, n), d in w.blobs.objects.items() if c == "exports")
    export = json.loads(data)
    assert export["package_sha256"] == evidence_hash(export["package"]) and export["g1_token"].count(".") == 2          # the package with the token that binds it
    assert w.sql.q("SELECT status, export_blob FROM refusal_submission") == [("manual", name)]
    out = w.event(REF, "manual_handoff_attested", {})                                                                 # evidence, not approval
    assert out.status == 202 and "manual_handoff_attested" in [d.get("stage") for d in w.details("refusal_submitted")]
    assert w.state() != "SEALED" and result["outcome"] if "outcome" in (result or {}) else True                        # only the officer's issuance record ends the case


def test_rj11_a_rejected_package_is_exported_and_never_resent():
    w = rj1_world()
    w.bank.refusal_mode = "rejected"
    run_case(w, rj_plan())
    assert w.manual_reasons() == ["REFUSAL_REJECTED"] and w.bank.refusal_calls == 1 and any(c == "exports" for c, _ in w.blobs.objects)


def test_rj11_restricted_wording_in_the_package_stops_everything_nothing_leaves_nothing_is_redacted():
    w = rj1_world()
    run_case(w, Plan(findings={"F-01": ("edit", "examiner")}, g1=None))
    w.sql.raw.execute("UPDATE finding_decision SET edited_text = 'The applicant is under investigation for the delay.'")    # a bypass of the API filter, to prove the second line of defence
    w.sql.raw.commit()
    before = w.sql.q("SELECT count(*) FROM approval_gate")
    out = w.ops.open_gate({"presentation_ref": REF, "gate": "G1"})
    assert out == {"status": "error", "error": "REFUSAL_RESTRICTED_CONTENT"} and w.bank.refusals == {} and w.sql.q("SELECT count(*) FROM approval_gate") == before


def test_an_edit_with_restricted_wording_is_refused_at_the_api_and_never_stored():
    w = rj1_world()
    run_case(w, Plan(review=True, findings={}, g1=None))
    with pytest.raises(EventRefused) as exc:
        w.event_service.decide_finding(REF, "F-01", w.user("examiner"), {"action": "edit", "edited_text": "Please note the compliance investigation"})
    assert exc.value.code == "RESTRICTED_CONTENT" and w.sql.q("SELECT count(*) FROM finding_decision") == [(0,)]


def test_the_refusal_waits_for_the_issuance_record_with_the_handoff_target_and_issue_by_clocks_running():
    w = rj1_world()
    sim, result, driver = run_case(w, rj_plan())                      # nobody records the issuance: the case parks at REFUSED while the clocks run to the end
    assert result is None and w.state() == "REFUSED"
    fired = [d["clock"] for d in w.details("escalation_fired")] + [d["clock"] for d in w.details("breach_fired")]
    assert "handoff_target" not in fired                                                                                # handed over before its target: the clock was dropped
    assert fired[-1] == "issue_by" and w.sql.q("SELECT supervisor_risk FROM workflow_state") == [("high",)]


def test_a_refusal_that_cannot_be_handed_over_in_time_fires_the_handoff_target_before_issue_by():
    w = rj1_world()
    w.bank.refusal_mode = "5xx"
    run_case(w, rj_plan())
    clocks = [d["clock"] for d in w.details("escalation_fired")] + [d["clock"] for d in w.details("breach_fired")]
    assert "handoff_target" in clocks and clocks.index("handoff_target") < clocks.index("issue_by")


# ---- examination correction turns
def test_a_correctable_post_check_failure_gets_exactly_one_correction_turn_in_the_same_step():
    w = FlowWorld()
    w.seed_case(on_board="2026-10-22")
    happy_script(w, **{"tf-examination": [examination_output(w, [finding(w, passage="UCP600-NOPE")]), examination_output(w, [finding(w)])]})
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"cannot_issue": True}))
    exams = [e for a, e in w.runner.calls if a == "tf-examination"]
    assert len(exams) == 2 and exams[1]["step_id"] == exams[0]["step_id"] and exams[0]["correction"] is None
    assert exams[1]["correction"]["attempt"] == 1 and exams[1]["correction"]["failed_checks"][0]["code"] == "CITATION"
    assert result["outcome"] == "REFUSED" and w.manual_reasons() == []


def test_a_second_failure_after_the_correction_turn_goes_to_the_manual_queue():
    w = FlowWorld()
    w.seed_case(on_board="2026-10-22")
    bad = finding(w, passage="UCP600-NOPE")
    happy_script(w, **{"tf-examination": [examination_output(w, [bad]), examination_output(w, [bad])]})
    run_case(w, Plan(g1=None))
    assert w.manual_reasons() == ["POST_CHECKS_FAILED"] and len([1 for a, _ in w.runner.calls if a == "tf-examination"]) == 2 and w.sql.q("SELECT count(*) FROM gate_context") == [(0,)]


def test_a_quote_that_is_not_in_the_document_is_an_invalid_citation_the_agent_must_fix():
    w = FlowWorld()
    w.seed_case(on_board="2026-10-22")
    happy_script(w, **{"tf-examination": [examination_output(w, [finding(w, quote="The goods were shipped from Rotterdam")]), examination_output(w, [finding(w)])]})
    run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"cannot_issue": True}))
    assert len([1 for a, _ in w.runner.calls if a == "tf-examination"]) == 2
    assert [e for a, e in w.runner.calls if a == "tf-examination"][1]["correction"]["failed_checks"][0]["code"] == "CITATION"


def test_a_precheck_that_failed_but_no_finding_raised_is_a_correctable_failure():
    w = FlowWorld()
    w.seed_case(on_board="2026-10-22")
    happy_script(w, **{"tf-examination": [examination_output(w, []), examination_output(w, [finding(w)])]})
    run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"cannot_issue": True}))
    assert [e for a, e in w.runner.calls if a == "tf-examination"][1]["correction"]["failed_checks"][0]["code"] == "PRECHECK_NOT_RAISED"


# ============================================================================================================== SH: Sharia referral, HSA ruling
def sh1_world(**kw) -> FlowWorld:
    w = FlowWorld()
    w.seed_case(product="murabaha", amount="90000.00", murabaha_order=("PROMISE", "PURCHASE", "SALE", "POSSESSION"), **kw)
    happy_script(w, **{"tf-sharia": [sharia_output(w, sequence="failed", deviations=["DEV-1"])]})
    return w


def test_sh1_sale_before_possession_is_referred_to_the_hsa_and_parks_with_payment_blocked_and_clocks_running():
    w = sh1_world()
    plan = Plan(g1=("approve", "examiner"), g2=("refer_to_HSA", "sharia"), delay={"HSA": timedelta(days=3)})
    sim, result, driver = run_case(w, plan)
    assert result is None and w.state() == "AWAITING_HSA_RULING" and w.bank.payments == []
    assert w.sql.q("SELECT status FROM gate_context WHERE gate = 'HSA'") == [("open",)]
    assert "escalation_fired" in w.event_types()                                                                       # the clocks kept running while parked
    sharia_env = next(e for a, e in w.runner.calls if a == "tf-sharia")
    assert sharia_env["product"] == "murabaha" and sharia_env["memo_template_version"] == "memo-v1" and sharia_env["corpus_snapshot_id"] == "rb-demo-2026-11"


def test_sh6_an_endorsed_ruling_with_a_reference_resumes_the_case_which_is_released_only_after_all_gates():
    w = sh1_world()
    plan = Plan(g1=("approve", "examiner"), g2=("refer_to_HSA", "sharia"), hsa=("endorsed", "sharia", "HSA-2026-014"))
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert states(w)[-6:] == ["AWAITING_DECISIONS", "AWAITING_HSA_RULING", "AWAITING_DECISIONS", "CLEARED", "RELEASED", "SEALED"]
    assert [a for a, _ in tokens(w)["HSA"]] == ["workflow"]
    hsa_gate = w.sql.q("SELECT evidence_hash FROM gate_context WHERE gate = 'HSA'")[0][0]
    from tf_workflow.services.gatelogic import hsa_ruling_digest

    assert w.sql.q("SELECT evidence_hash FROM approval_token WHERE gate = 'HSA'") == [(hsa_ruling_digest(hsa_gate, "endorsed", "HSA-2026-014"),)]
    assert len(w.bank.payments) == 1 and w.sql.q("SELECT count(*) FROM used_nonce") == [(3,)]


def test_sh7_a_rejected_ruling_closes_the_murabaha_leg_with_no_payment_instruction():
    w = sh1_world()
    plan = Plan(g1=("approve", "examiner"), g2=("refer_to_HSA", "sharia"), hsa=("rejected", "sharia", "HSA-2026-015"))
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and result["outcome"] == "CLOSED_NO_RELEASE"
    assert states(w)[-2:] == ["CLOSED_NO_RELEASE", "SEALED"] and "AWAITING_HSA_RULING" in states(w) and w.bank.payments == [] and tokens(w).get("G4") is None
    assert [e for a, e in w.runner.calls if a == "tf-release"] == []                                                  # the release agent never ran


def test_an_hsa_ruling_without_a_reference_is_refused_at_the_event_api_and_the_workbench_sign_body_has_no_reference():
    w = sh1_world()
    run_case(w, Plan(g1=("approve", "examiner"), g2=("refer_to_HSA", "sharia"), hsa=None))
    token = w.sign(REF, "HSA", "endorsed", "sharia", hsa_reference=None)                                           # the workbench's four-field sign body: no reference in it
    for bad in ("", "  ", "x"):
        with pytest.raises(EventRefused) as e2:
            w.event(REF, "hsa_ruling", {"token_id": token, "ruling": "endorsed", "hsa_reference": bad})
        assert e2.value.code == "VALIDATION"
    assert w.event(REF, "hsa_ruling", {"token_id": token, "ruling": "endorsed", "hsa_reference": "HSA-2026-021"}).status == 202   # the reference is bound by the workflow's record digest
    detail = w.details("gate_decided")[-1]
    assert detail["hsa_reference"] == "HSA-2026-021" and detail["ruling_record_digest"] == hsa_ruling_digest(w.sql.q("SELECT evidence_hash FROM gate_context WHERE gate = 'HSA'")[0][0], "endorsed", "HSA-2026-021")


def test_hsa_digest_golden():
    assert hsa_ruling_digest("a" * 64, "endorsed", "HSA-2027-014") == "e56969a62f4c50ed9b90a50684bb3cc715263d3fa26b0b7ba291e1f9bc782424"      # the same vector the approval service pins


def test_sh2_a_missing_possession_event_is_an_incomplete_sequence_and_a_misreported_result_is_a_failed_check():
    w = FlowWorld()
    w.seed_case(product="murabaha", murabaha_order=("PROMISE", "PURCHASE", "SALE"))
    happy_script(w, **{"tf-sharia": [sharia_output(w, sequence="passed")]})                                          # the agent says passed; the rules say incomplete
    run_case(w, Plan(g1=("approve", "examiner")))
    assert w.manual_reasons() == ["POST_CHECKS_FAILED"] and w.details("manual_queue_entered")[0]["checks"] == ["SEQUENCE_MISREPORTED"]
    assert w.facts.sequence_result(REF)["result"] == "incomplete"


def test_a_screening_output_with_no_run_parks_the_case_as_screening_blocked_after_one_model_call():
    """HP-1 G1: the screening agent reported ``blocked`` / ``error`` / ``run: null`` because a tool refused its call. The check used to crash on ``run: null``, the guarded step repeated the
    model call and the case parked as AGENT_STEP_FAILED. Now: one call, a defined failed check, and the manual-queue reason is the real one."""
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-screening": [screening_output(w, status="blocked", screening_status="error")]})
    run_case(w, Plan(g1=("approve", "examiner")))
    assert w.manual_reasons() == ["SCREENING_BLOCKED"] and w.details("manual_queue_entered")[0]["checks"] == ["SCREENING_BLOCKED"]
    assert len([1 for a, _ in w.runner.calls if a == "tf-screening"]) == 1 and w.runner.errors == []


def test_a_sharia_memo_that_states_a_conclusion_gets_a_correction_turn():
    w = FlowWorld()
    w.seed_case(product="murabaha")
    happy_script(w, **{"tf-sharia": [sharia_output(w, memo_body="In our opinion the transaction is Sharia compliant."), sharia_output(w)]})
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia")))
    assert result["outcome"] == "RELEASED" and len([1 for a, _ in w.runner.calls if a == "tf-sharia"]) == 2
    assert [e for a, e in w.runner.calls if a == "tf-sharia"][1]["correction"]["failed_checks"][0]["code"] == "CONCLUSION_IN_MEMO"
    assert [e for a, e in w.runner.calls if a == "tf-sharia"][1]["correction"]["failed_checks"][0]["detail"] == 'Sequence of events: "In our opinion"'      # SH-6: the correction names the phrase (the earliest in the text), not only the heading


def test_sh6_a_memo_that_only_says_a_fatwa_passage_was_not_retrieved_is_not_a_conclusion():
    """SH-6 (run 20261126T150309Z): "a specific AAOIFI or fatwa passage ... was not retrieved" parked the Sharia track after the correction turn. Mentioning the word is not giving a fatwa."""
    w = FlowWorld()
    w.seed_case(product="murabaha")
    body = "Sequence consistent with the rules; a specific AAOIFI or fatwa passage on this exact wording was not retrieved in the snapshot, citing the bank's fatwas as BANK_FATWA FTW-2024-07."
    happy_script(w, **{"tf-sharia": [sharia_output(w, memo_body=body)]})
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia")))
    assert result["outcome"] == "RELEASED" and len([1 for a, _ in w.runner.calls if a == "tf-sharia"]) == 1 and w.manual_reasons() == []


def test_sc10_a_memo_that_says_the_goods_classification_is_pending_and_permissibility_is_not_stated_is_not_a_conclusion():
    """SC-10 (run 20261126T150309Z): tf-sharia runs in parallel with screening, so the classification is always pending; hedged "are permissible" sentences parked 2 of 4 Murabaha memos."""
    w = FlowWorld()
    w.seed_case(product="murabaha")
    body = ("Goods classification is pending, so it is not yet confirmed that the goods are permissible under AAOIFI SS 8.\n- Pending confirmation that the goods are permissible.\n"
            "This memo does not state whether the goods are permissible.")
    happy_script(w, **{"tf-sharia": [sharia_output(w, memo_body=body)]})
    sim, result, driver = run_case(w, Plan(g1=("approve", "examiner"), g2=("approve", "sharia")))
    assert result["outcome"] == "RELEASED" and len([1 for a, _ in w.runner.calls if a == "tf-sharia"]) == 1 and w.manual_reasons() == []


def test_sh8_the_release_policy_refuses_a_murabaha_without_a_valid_g2_token():
    from runtime.approval_policies import decide_approval

    w = FlowWorld()
    w.seed_case(product="murabaha")
    run_case(w, Plan(review=False))
    w.sql.raw.execute("UPDATE workflow_state SET state = 'CLEARED'")
    w.sql.raw.commit()
    assert w.ops.create_approved_case({"presentation_ref": REF})["status"] == "created"                                  # the record the workflow writes at CLEARED
    d = decide_approval(w.store, "live", "tf-release", REF, "submit_payment_instruction", {"presentation_ref": REF, "settlement_ref": "STL-PRS-1", "fee_quote_id": "x", "creditor_record_ref": "BEN-1",
                                                                                              "creditor_agent_bic": "BANKAEXX"})
    assert d.approve is False and "G2" in d.reason and "G1" in d.reason
