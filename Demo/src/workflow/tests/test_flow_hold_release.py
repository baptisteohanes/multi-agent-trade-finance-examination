"""SC (screening, holds, G3), RL (release, G4, settlement) and the approved-case record, on the real orchestrator, activities and approval-service; only the outside world is simulated."""

from __future__ import annotations

from datetime import timedelta

import pytest

from flow_world import NOW, REF, USERS, FlowWorld, Plan, Refused, screening_output, sharia_output, run_case
from test_flow import happy_script, sh1_world, states, tokens
from tf_workflow.api.events import EventRefused

G1_OK = ("approve", "examiner")


def hit_script(w: FlowWorld, **kw) -> None:
    happy_script(w, **{"tf-screening": [screening_output(w, hits=("P-01",), place_hold=True), screening_output(w, "RUN-2", moment="pre_release")], **kw})


# ============================================================================================================== the approved-case record (the workflow is its only writer)
def test_the_approved_case_is_recorded_once_at_the_cleared_transition_before_the_release_step():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert len(w.bank.approved_calls) == 1
    body = w.bank.approved_calls[0]
    assert set(body) == {"presentation_ref", "credit_ref", "amount", "currency", "settlement_ref"} and body["settlement_ref"] == "STL-PRS-1" and body["credit_ref"] == "LC-1"
    assert [e for a, e in w.runner.calls if a == "tf-release"][0]["settlement_ref"] == "STL-PRS-1"                    # the release step reads the record the workflow wrote


def test_nothing_is_recorded_while_a_murabaha_case_is_parked_at_the_hsa():
    w = sh1_world()
    run_case(w, Plan(g1=G1_OK, g2=("refer_to_HSA", "sharia")))
    assert w.state() == "AWAITING_HSA_RULING" and w.bank.approved_calls == []


def test_nothing_is_recorded_while_a_hold_is_open():
    w = FlowWorld()
    w.seed_case()
    hit_script(w)
    run_case(w, Plan(g1=G1_OK))
    assert w.bank.approved_calls == [] and w.state() != "CLEARED"


@pytest.mark.parametrize("mode", ["403", "404", "409", "422"])
def test_a_refused_approved_case_record_goes_to_the_manual_queue_and_nothing_is_released(mode):
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    w.bank.approved_case_mode = mode
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert result is None and w.state() != "CLEARED" and w.bank.payments == [] and w.manual_reasons() == ["APPROVED_CASE_NOT_RECORDED:APPROVED_CASE_REFUSED"]


# ============================================================================================================== SC: screening hits, holds, G3
def test_sc1_a_potential_match_places_a_hold_that_only_a_compliance_officer_releases_at_g3():
    w = FlowWorld()
    w.seed_case()
    hit_script(w)
    sim, result, driver = run_case(w, Plan(g1=G1_OK, g3=("release", "compliance")))
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert [h["status"] for h in w.bank.holds(REF)] == ["released"]
    assert tokens(w)["G3"] == [("hold-release", USERS["compliance"]["oid"])]
    assert w.sql.q("SELECT clock_type FROM hold_clock ORDER BY clock_type") == [("eocn",), ("freeze",)]                 # both regulatory clocks ran from the match
    assert len(w.bank.payments) == 1 and w.overlays()["hold"] is False


def test_sc1_the_payment_is_never_instructed_while_the_hold_is_open():
    w = FlowWorld()
    w.seed_case()
    hit_script(w)
    sim, result, driver = run_case(w, Plan(g1=G1_OK))                                                                  # nobody releases the hold
    assert result is None and w.bank.payments == [] and w.overlays()["hold"] is True
    assert [h["status"] for h in w.bank.holds(REF)] == ["open"] and w.state() == "AWAITING_DECISIONS"
    assert "freeze" in [d.get("clock") for d in w.details("escalation_fired")] and "eocn" in [d.get("clock") for d in w.details("breach_fired")]      # the clocks fire against the open hold; nothing else changes


def test_sc10_only_the_compliance_role_can_sign_g3_and_the_g3_signer_cannot_then_sign_g2_of_the_same_case():
    w = FlowWorld()
    w.seed_case(product="murabaha")
    hit_script(w, **{"tf-sharia": [sharia_output(w)]})
    plan = Plan(g1=G1_OK, g3=("release", "dual"), g2=("approve", "sharia"), first_try={"G3": [("examiner", "ROLE_MISMATCH")], "G2": [("dual", "SAME_PERSON_G2_G3")]})     # G3 opens first, so the order is G3 then G2
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert sorted(driver.refusals) == [("G2", "dual", "SAME_PERSON_G2_G3"), ("G3", "examiner", "ROLE_MISMATCH")]


def test_a_screening_run_that_could_not_complete_never_clears_the_case():
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-screening": [screening_output(w, status="completed", screening_status="pending", seed=False)]})
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert result is None and w.bank.payments == [] and w.state() != "CLEARED" and w.overlays()["manual_queue"] is True


# ============================================================================================================== RL: G4 and settlement
def test_rl1_without_the_second_approval_no_payment_is_instructed_and_the_case_waits_at_g4():
    w = FlowWorld()
    w.seed_case(amount="250000.00")
    happy_script(w)
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert result is None and w.bank.payments == [] and w.sql.q("SELECT status FROM approval_gate WHERE gate = 'G4' ORDER BY opened_at, gate_id")[-1] == ("open",)
    assert w.state() == "CLEARED"                                                                                      # nobody signed: the quote ran out and G4 was re-opened until the limit (test_flow_g4_reopen)


def test_rl1b_a_person_who_signed_an_earlier_gate_cannot_sign_g4():
    w = FlowWorld()
    w.seed_case(amount="250000.00")
    happy_script(w)
    plan = Plan(g1=("approve", "everything"), g4=("approve", "second"), first_try={"G4": [("everything", "PRIOR_SIGNER")]})
    sim, result, driver = run_case(w, plan)
    assert driver.errors == [] and driver.refusals == [("G4", "everything", "PRIOR_SIGNER")] and result["outcome"] == "RELEASED"


def test_rl1c_a_g4_step_up_older_than_five_minutes_is_refused_by_the_approval_service():
    w = FlowWorld()
    w.seed_case(amount="250000.00")
    happy_script(w)
    run_case(w, Plan(g1=G1_OK))
    w.now = NOW + timedelta(minutes=10)                                                                                # inside the G4 gate's life (the quote's TTL)
    with pytest.raises(Refused) as exc:
        w.sign(REF, "G4", "approve", "second", auth_age=301)
    assert exc.value.code == "STALE_AUTH" and w.sql.q("SELECT count(*) FROM approval_token WHERE gate = 'G4'") == [(0,)]
    assert w.sign(REF, "G4", "approve", "second", auth_age=299)


def test_rl5_a_g4_decision_whose_evidence_moved_after_signing_is_refused_by_the_workflow_and_spends_no_nonce():
    w = FlowWorld()
    w.seed_case(amount="250000.00")
    happy_script(w)
    run_case(w, Plan(g1=G1_OK))
    w.now = NOW + timedelta(minutes=10)
    token = w.sign(REF, "G4", "approve", "second")
    w.sql.raw.execute("UPDATE gate_context SET evidence_hash = ? WHERE gate = 'G4'", ("0" * 64,))                    # the evidence moved after the token was signed
    w.sql.raw.commit()
    before = w.sql.q("SELECT count(*) FROM used_nonce")
    with pytest.raises(EventRefused) as exc:
        w.event(REF, "g4_decision", {"token_id": token})
    assert exc.value.code in ("EVIDENCE_MISMATCH", "LEDGER_MISMATCH") and w.sql.q("SELECT count(*) FROM used_nonce") == before


def test_rl3_a_payment_hub_refusal_is_a_manual_queue_entry_never_a_silent_release():
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    w.bank.hub_refusal = "SANCTIONS_SCREENING_REQUIRED"
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert result is None or result.get("outcome") != "RELEASED"
    assert w.state() != "RELEASED" and w.overlays()["manual_queue"] is True


def test_rl_a_fee_quote_the_workflow_may_not_fetch_fails_closed_and_opens_no_g4():
    w = FlowWorld()
    w.seed_case(amount="250000.00")
    happy_script(w)
    w.bank.fee_quote_forbidden = True
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert result is None and w.sql.q("SELECT count(*) FROM approval_gate WHERE gate = 'G4'") == [(0,)] and w.bank.payments == []
    assert any("FEE_QUOTE_UNAVAILABLE" in str(r) for r in w.manual_reasons())
