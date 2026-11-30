"""The release path after CS22 HP-1 ``RELEASE_NOT_SUBMITTED``.

* The ``charge_bearer`` of the payment instruction follows from the credit's charges clause (MT700 field 71D), by one deterministic rule (``tfdemo_common.charges``): the workflow's approval policy
  refuses a different bearer BEFORE the call, and the post-check proves the reported instruction AFTER it. A credit with no clause gets the stated default SHAR.
* A manual resume of the release step starts a FRESH agent conversation: each attempt has its own step id, derived from the orchestration state, so a replay builds the same ids.

Real orchestrator, activities, approval policy and post-checks under the simulated Durable context; only the outside world is simulated.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from flow_world import REF, FlowWorld, Plan, release_output, run_case
from test_flow import happy_script
from test_flow_g4_reopen import G1_OK, run_with
from test_flow_manual_resume import Resumer, stages, step_ids
from runtime.approval_policies import decide_approval
from runtime.post_checks import run_post_checks
from tf_workflow.orchestration import presentation as flow
from tfdemo_common import charges
from tfdemo_common.approval import ApprovalTokenVerifier  # noqa: F401  (the flow world builds the verifier; imported so a missing vendored copy fails here)

CLAUSE = {
    "shared": "ALL BANKING CHARGES OUTSIDE THE ISSUING BANK'S COUNTRY ARE FOR THE BENEFICIARY'S ACCOUNT",
    "applicant": "ALL CHARGES ARE FOR THE APPLICANT'S ACCOUNT",
    "beneficiary": "ALL CHARGES ARE FOR THE BENEFICIARY'S ACCOUNT",
    "contradictory": "ALL CHARGES ARE FOR THE ACCOUNT OF THE APPLICANT AND THE BENEFICIARY",
}


def approvals(w: FlowWorld) -> list[tuple[int, str]]:
    return [(a, r) for a, r in w.sql.q("SELECT approved, reason FROM tool_approval_log WHERE tool_name = 'submit_payment_instruction' ORDER BY decided_at, approval_request_id")]


def cleared_world(clause: str | None, **script) -> FlowWorld:
    w = FlowWorld()
    w.seed_case(charges=clause)
    happy_script(w, **script)
    return w


# ============================================================================================================== clause -> bearer, end to end through the policy
@pytest.mark.parametrize("clause, bearer", [(CLAUSE["shared"], "SHAR"), (CLAUSE["applicant"], "DEBT"), (CLAUSE["beneficiary"], "CRED"), (None, "SHAR"), ("", "SHAR")])
def test_the_case_facts_carry_the_credits_clause_and_a_release_with_the_bearer_it_gives_goes_through(clause, bearer):
    w = cleared_world(clause)
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert result["outcome"] == "RELEASED" and len(w.bank.payments) == 1
    assert w.facts.approved_case(REF)["charges_clause"] == clause                                              # read from the credit through wf.v_credit_terms
    assert approvals(w) == [(1, f"all applicable approvals valid, no open hold, references match, charge_bearer {bearer}")]
    assert w.manual_reasons() == []


@pytest.mark.parametrize("clause, mapped, sent", [(None, "SHAR", "CRED"), (CLAUSE["shared"], "SHAR", "DEBT"), (CLAUSE["applicant"], "DEBT", "SHAR"), (CLAUSE["beneficiary"], "CRED", "SHAR")])
def test_an_instruction_with_another_bearer_than_the_credit_gives_is_refused_before_it_runs(clause, mapped, sent):
    w = cleared_world(clause, **{"tf-release": [release_output(FlowWorld(), charge_bearer=sent)]})
    w.runner.script["tf-release"] = [release_output(w, charge_bearer=sent)]
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert w.bank.payments == [] and (result is None or result["outcome"] != "RELEASED")                   # nothing reached the hub
    [(approved, reason)] = approvals(w)
    assert approved == 0 and reason.startswith("CHARGE_BEARER_MISMATCH") and f"gives {mapped}" in reason and f"says {sent}" in reason


def test_a_clause_that_cannot_be_mapped_is_refused_for_every_bearer_and_never_defaulted():
    for sent in ("SHAR", "CRED", "DEBT"):
        w = cleared_world(CLAUSE["contradictory"])
        w.runner.script["tf-release"] = [release_output(w, charge_bearer=sent)]
        run_case(w, Plan(g1=G1_OK))
        assert w.bank.payments == [], sent
        assert [r.split(":")[0] for _, r in approvals(w)] == ["CHARGE_BEARER_UNMAPPABLE"], sent


def test_the_policy_decides_from_the_case_data_not_from_the_agents_output():
    """The policy reads the clause through the store (the case database), so an agent that claims another clause in its own output changes nothing."""
    case = {"state": "cleared", "settlement_ref": "STL-PRS-1", "gates": [], "beneficiary_record_ref": "BEN-1", "beneficiary_bank_bic": "BANKAEXX", "charges_clause": CLAUSE["applicant"]}
    store = SimpleNamespace(approved_case=lambda ref: case, token_valid=lambda *a: True, core_banking_hold_status=lambda ref: "none", fee_quote=lambda q: {"settlement_ref": "STL-PRS-1", "expired": False},
                            payment_submitted=lambda ref: False)
    args = {"presentation_ref": REF, "settlement_ref": "STL-PRS-1", "fee_quote_id": "q", "creditor_record_ref": "BEN-1", "creditor_agent_bic": "BANKAEXX", "charge_bearer": "DEBT"}
    assert decide_approval(store, "live", "tf-release", REF, "submit_payment_instruction", args).approve is True
    assert decide_approval(store, "live", "tf-release", REF, "submit_payment_instruction", {**args, "charge_bearer": "SHAR"}).approve is False
    assert decide_approval(store, "live", "tf-release", REF, "submit_payment_instruction", {k: v for k, v in args.items() if k != "charge_bearer"}).approve is False     # a missing bearer
    case["charges_clause"] = None                                                                                # a credit that went silent: the stated default
    assert decide_approval(store, "live", "tf-release", REF, "submit_payment_instruction", {**args, "charge_bearer": "SHAR"}).approve is True
    del case["charges_clause"]                                                                                   # a case view without the key is a silent credit, not a crash
    assert decide_approval(store, "live", "tf-release", REF, "submit_payment_instruction", {**args, "charge_bearer": "SHAR"}).approve is True


# ============================================================================================================== the post-check on the reported instruction
def release_out(world: FlowWorld, *, bearer: str | None, submitted: bool = True, result: str = "accepted") -> dict:
    from flow_world import sample

    out = sample(world.registry.get("tf-release").output_schema()["schema"])
    out.update(presentation_ref=REF, step_id="STEP-REL-01", status="completed", fee_quote_id=None,
               submission={"submitted": submitted, "submission_ref": None, "result": result, "refusal_reason_code": "OPEN_HOLD" if result == "refused" else None},
               instruction=None if bearer is None else {**sample(world.registry.get("tf-release").output_schema()["schema"]["properties"]["instruction"]), "charge_bearer": bearer})
    return out


def store_for(clause: str | None, *, hub_released: bool = True) -> SimpleNamespace:
    return SimpleNamespace(payment_submitted=lambda ref: hub_released, approved_case=lambda ref: {"charges_clause": clause})


ENV = {"presentation_ref": REF, "step_id": "STEP-REL-01"}


@pytest.mark.parametrize("clause, bearer, codes", [
    (CLAUSE["shared"], "SHAR", []), (CLAUSE["applicant"], "DEBT", []), (CLAUSE["beneficiary"], "CRED", []), (None, "SHAR", []),
    (None, "CRED", ["CHARGE_BEARER_MISMATCH"]), (CLAUSE["applicant"], "SHAR", ["CHARGE_BEARER_MISMATCH"]), (CLAUSE["beneficiary"], "DEBT", ["CHARGE_BEARER_MISMATCH"]),
    (CLAUSE["contradictory"], "SHAR", ["CHARGE_BEARER_UNMAPPABLE"]),
])
def test_the_release_post_check_compares_the_reported_bearer_with_the_one_the_credit_gives(clause, bearer, codes):
    w = FlowWorld()
    checks = run_post_checks("tf-release", ENV, release_out(w, bearer=bearer), store_for(clause))
    assert [f["code"] for f in checks.failures] == codes and checks.passed is (not codes)
    assert not any(clause and clause in f["detail"] for f in checks.failures)                                    # the third-party clause text is never copied into a failure


def test_the_post_check_stays_silent_when_nothing_was_submitted_or_no_instruction_was_reported():
    w = FlowWorld()
    nothing = SimpleNamespace(payment_submitted=lambda ref: False)                                               # no approved_case: it must not even be read
    assert run_post_checks("tf-release", ENV, release_out(w, bearer="CRED", submitted=False, result="not_submitted"), nothing).passed is True
    assert run_post_checks("tf-release", ENV, release_out(w, bearer=None), store_for(CLAUSE["applicant"])).passed is True
    refused = run_post_checks("tf-release", ENV, release_out(w, bearer="SHAR", result="refused"), store_for(CLAUSE["applicant"], hub_released=False))
    assert [f["code"] for f in refused.failures] == ["CHARGE_BEARER_MISMATCH"]                                  # a refused instruction carried the wrong bearer too


def test_a_mismatched_bearer_that_went_out_parks_the_case_with_the_stable_code(monkeypatch):
    """Belt and braces: even if a wrong bearer was submitted (the policy is bypassed here), the post-check fails the step and the case parks as POST_CHECKS_FAILED with the code."""
    monkeypatch.setattr("runtime.approval_policies._submit_payment", lambda store, pres, args: SimpleNamespace(approve=True, reason="forced"))
    w = cleared_world(CLAUSE["applicant"])
    w.runner.script["tf-release"] = [release_output(w, charge_bearer="CRED")]
    run_case(w, Plan(g1=G1_OK))
    assert len(w.bank.payments) == 1 and w.manual_reasons() == ["POST_CHECKS_FAILED"]
    assert [c for d in w.details("manual_queue_entered") for c in d.get("checks", [])] == ["CHARGE_BEARER_MISMATCH"]


# ============================================================================================================== a manual resume of the release step is a fresh conversation
def parked_release_world() -> FlowWorld:
    """The HP-1 failure: the release agent stops (needs_human) without submitting, the case parks as RELEASE_NOT_SUBMITTED; the second attempt submits."""
    w = FlowWorld()
    w.seed_case(charges=CLAUSE["shared"])
    happy_script(w, **{"tf-release": [release_output(w, submit=False, status="needs_human"), release_output(w)]})
    return w


def test_a_resume_of_the_release_step_runs_it_under_a_new_step_id_and_the_case_is_released():
    w = parked_release_world()
    driver = Resumer(w, Plan(g1=G1_OK), area="tf-release")
    sim, result = run_with(w, driver)
    assert driver.refused == [] and result["outcome"] == "RELEASED" and len(w.bank.payments) == 1
    assert w.manual_reasons()[0] == "RELEASE_NOT_SUBMITTED"
    assert step_ids(w, "tf-release") == ["STEP-REL-01", "STEP-REL-51"]                                          # a NEW step id: the runner opens a new conversation for it
    assert stages(w) == ["resume_requested", "resumed", "cleared"] and w.overlays()["manual_queue"] is False
    assert [r[0] for r in w.sql.q("SELECT step_id FROM agent_proposal WHERE agent_name = 'tf-release' ORDER BY step_id")] == ["STEP-REL-01", "STEP-REL-51"]    # each attempt keeps its own proposal


def test_every_further_resume_gets_its_own_step_id():
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-release": [release_output(w, submit=False, status="needs_human"), release_output(w, submit=False, status="needs_human"), release_output(w)]})
    driver = Resumer(w, Plan(g1=G1_OK), area="tf-release", times=2)
    sim, result = run_with(w, driver)
    assert [a["resume_no"] for a in driver.asked] == [1, 2] and result["outcome"] == "RELEASED"
    assert step_ids(w, "tf-release") == ["STEP-REL-01", "STEP-REL-51", "STEP-REL-52"]


class FakeCtx:
    """The minimum of the Durable context ``release`` and ``retry_failure`` use: activity calls are recorded and answered by ``answer``. No clock, no randomness."""

    instance_id = "PRS-1"
    current_utc_datetime = None

    def __init__(self, answer) -> None:
        self.answer, self.calls = answer, []

    def call_activity_with_retry(self, name, retry, payload):
        self.calls.append((name, payload))
        return (name, payload)


def drive(gen, answer, ctx: FakeCtx):
    """Run a generator-style orchestration step the way Durable does: every yielded activity is answered from ``answer`` (a pure function of the activity and its payload)."""
    try:
        request = next(gen)
        while True:
            request = gen.send(answer(*request))
    except StopIteration as stop:
        return stop.value


def release_answers(name, payload):
    from tf_workflow.activities import names

    if name == names.BUILD_ENVELOPE:
        return {"envelope": {"presentation_ref": payload["presentation_ref"], "step_id": payload["step_id"], "task": "release_presentation"}}
    if name == names.RUN_AGENT_STEP_GUARDED:
        return {"outcome": "proposal", "status": "needs_human", "checks_passed": True, "summary": {"submitted": False, "submission_result": "not_submitted"}, "run_id": "resp_1"}
    if name == names.PAYMENT_STATE:
        return {"released": False}
    return {}


def three_attempts() -> list[str]:
    """First attempt, then two manual resumes (resume numbers 1 and 2) driven directly on the orchestration functions, as a replay would."""
    ctx = FakeCtx(release_answers)
    case = flow.Case(REF, {}, None, ctx)
    ids: list[str] = []
    for resume_no in (None, 1, 2):
        if resume_no is not None:
            failure = case.failures[-1]
            case.failures.remove(failure)
            drive(flow.retry_failure(ctx, case, failure, resume_no), release_answers, ctx)
            assert case.release == "cleared"
        drive(flow.release(ctx, case), release_answers, ctx)
        ids.append([p["step_id"] for n, p in ctx.calls if p.get("agent") == flow.RELEASE][-1])
        assert case.release == "manual" and case.failures[-1]["reason"] == "RELEASE_NOT_SUBMITTED"
    return ids


def test_the_release_step_id_is_a_function_of_the_orchestration_state_so_a_replay_builds_the_same_ids():
    first, second = three_attempts(), three_attempts()                                                           # two independent replays of the same history
    assert first == second == ["STEP-REL-01", "STEP-REL-51", "STEP-REL-52"]


def test_the_release_orchestration_reads_neither_the_clock_nor_a_random_source_to_choose_the_step():
    src = Path(flow.__file__).read_text(encoding="utf-8")
    body = src[src.index("def release(ctx"):src.index("def on_event(")]
    assert not re.search(r"\b(random|uuid|time\.|datetime\.now|utcnow|utc_now)\b", body), "the release step must stay replay-safe"
    assert "case.release_attempt" in body and flow.RESUME_STEP_BASE == 50


def test_the_other_agent_steps_already_use_a_new_step_id_per_resume():
    """Audit: the three tracks and the extraction use ``RESUME_STEP_BASE + resume_no`` on resume (tests in test_flow_manual_resume); release was the one that always used step 1."""
    src = Path(flow.__file__).read_text(encoding="utf-8")
    assert "case.step(area, RESUME_STEP_BASE + resume_no)" in src and "RESUME_STEP_BASE + (yield from park_until_resume" in src
    assert 'case.step(RELEASE, 1)' not in src
