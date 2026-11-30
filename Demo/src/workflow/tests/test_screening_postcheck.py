"""A21 (HP-1 G1 diagnosis): the screening post-check on an output with no engine run, and a check that cannot read its output.

The stored outputs of presentation PRS-20261125-27B9A7 were: ``status: blocked``, ``screening_status: error``, ``run: null``, ``engine_results: []``, two ``tool_error`` issues (the
simulator refused ``origin_country`` and ``currency`` of the goods item). ``_tf_screening`` read ``out["run"]["run_id"]`` and raised ``TypeError``; the guarded step ran the same model call
3 times (2 s and 6 s pauses) and the case parked as ``AGENT_STEP_FAILED`` with the cause hidden."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import support
from runtime.post_checks import run_post_checks
from support import message, sdk_response
from test_runtime import REF, request, valid_output

ENV = {"presentation_ref": REF, "step_id": "STEP-SCR-01"}
ISSUES = [{"type": "tool_error", "detail": "classify_goods returned INVALID_ARGUMENTS for goods[0] (customer text: Qasr Al Noor)"},
          {"type": "tool_error", "detail": "submit_screening returned INVALID_ARGUMENTS"}]


class NoStore:
    """A store that fails the test when the check asks it anything: with no engine run there is nothing to ask."""

    def __getattr__(self, name):
        raise AssertionError(f"the check must not call store.{name} when the agent reported no engine run")


def blocked_output(world, **kw):
    out = valid_output(world, "tf-screening", status="blocked", screening_status="error", run=None, engine_results=[], issues=ISSUES)
    out["step_id"] = ENV["step_id"]
    out.update(kw)
    return out


def test_the_stored_output_with_no_run_is_a_defined_failed_check_and_does_not_touch_the_store(world):
    checks = run_post_checks("tf-screening", ENV, blocked_output(world), NoStore())
    assert checks.passed is False
    assert [f["code"] for f in checks.failures] == ["SCREENING_BLOCKED"] and checks.correction_items == []          # not correctable: a correction turn cannot create a run
    detail = checks.failures[0]["detail"]
    assert "no engine run" in detail and "status blocked" in detail and "screening_status error" in detail and "tool_error" in detail
    assert "Qasr" not in detail and "INVALID_ARGUMENTS" not in detail                                              # the model's issue text (document data) never goes into the check


@pytest.mark.parametrize("status, code", [("blocked", "SCREENING_BLOCKED"), ("needs_human", "SCREENING_NEEDS_HUMAN"), ("completed", "SCREENING_NO_RUN"), ("pending", "SCREENING_NO_RUN")])
def test_the_code_follows_the_reported_status(world, status, code):
    checks = run_post_checks("tf-screening", ENV, blocked_output(world, status=status), NoStore())
    assert [f["code"] for f in checks.failures] == [code]


def test_a_complete_run_with_an_empty_run_id_is_no_run(world):
    out = blocked_output(world, status="completed", screening_status="complete")
    out["run"] = {**valid_output(world, "tf-screening")["run"], "run_id": ""}
    assert [f["code"] for f in run_post_checks("tf-screening", ENV, out, NoStore()).failures] == ["SCREENING_NO_RUN"]


def test_a_pending_run_is_still_not_compared_with_anything(world):
    out = blocked_output(world, status="pending", screening_status="pending")
    checks = run_post_checks("tf-screening", ENV, out, NoStore())
    assert checks.passed is True and checks.failures == []


def test_a_run_id_the_engine_has_no_record_of_is_a_failed_check_not_a_crash(world):
    out = blocked_output(world, status="completed", screening_status="complete")
    out["run"] = {**valid_output(world, "tf-screening")["run"], "run_id": "SR-NOPE"}
    store = SimpleNamespace(screening_run=lambda rid: None)
    assert [f["code"] for f in run_post_checks("tf-screening", ENV, out, store).failures] == ["SCREENING_RUN_UNKNOWN"]


def test_a_reported_run_is_still_compared_with_the_engine_record(world):
    out = blocked_output(world, status="completed", screening_status="complete", engine_results=[
        {"entity_ref": "P-04", "entity_type": "party", "result": "no_match", "score": None, "list_entry_ref": None}])
    out["run"] = {**valid_output(world, "tf-screening")["run"], "run_id": "SR-1"}
    record = {"run_id": "SR-1", "results": [{"entity_ref": "P-04", "result": "no_match"}]}
    store = SimpleNamespace(screening_run=lambda rid: record, hold_exists=lambda ref: False)
    assert run_post_checks("tf-screening", ENV, out, store).passed is True
    record["results"] = [{"entity_ref": "P-04", "result": "potential_match"}]
    store.place_hold_failsafe = lambda ref, rid: None
    assert [f["code"] for f in run_post_checks("tf-screening", ENV, out, store).failures] == ["RESULTS_MISREPORTED", "HOLD_FAILSAFE"]


# ---------------------------------------------------------------------------------------------- an unexpected shape is a failed check, never a retried exception
def test_any_shape_defect_in_a_check_is_the_failed_check_post_check_crashed(world):
    out = blocked_output(world, status="completed", screening_status="complete")
    out["run"] = {**valid_output(world, "tf-screening")["run"], "run_id": "SR-1"}
    for record in ({"run_id": "SR-1"}, {"run_id": "SR-1", "results": None}, {"run_id": "SR-1", "results": [{"entity_ref": "E1"}]}):
        store = SimpleNamespace(screening_run=lambda rid, r=record: r)
        checks = run_post_checks("tf-screening", ENV, out, store)
        assert checks.passed is False and [f["code"] for f in checks.failures] == ["POST_CHECK_CRASHED"], record
        assert checks.failures[0]["detail"].startswith("tf-screening check: ") and "_tf_screening:" in checks.failures[0]["detail"]
    for exc in (TypeError("x"), KeyError("k"), IndexError("i"), AttributeError("a")):
        def boom(rid, e=exc):
            raise e
        assert [f["code"] for f in run_post_checks("tf-screening", ENV, out, SimpleNamespace(screening_run=boom)).failures] == ["POST_CHECK_CRASHED"]


def test_a_service_or_network_error_is_not_swallowed_so_it_keeps_its_retry(world):
    out = blocked_output(world, status="completed", screening_status="complete")
    out["run"] = {**valid_output(world, "tf-screening")["run"], "run_id": "SR-1"}

    def down(rid):
        raise ConnectionError("down")
    with pytest.raises(ConnectionError):
        run_post_checks("tf-screening", ENV, out, SimpleNamespace(screening_run=down))


def test_the_other_checks_have_the_same_protection(world):
    """tf-release reads ``submission``: a store that answers the wrong shape fails the check instead of raising."""
    env = {"presentation_ref": REF, "step_id": "STEP-X-01"}
    out = valid_output(world, "tf-release")
    out["submission"] = {"submitted": True, "submission_ref": None, "result": "accepted", "refusal_reason_code": None}

    def wrong(ref):
        raise TypeError("'NoneType' object is not subscriptable")
    checks = run_post_checks("tf-release", env, out, SimpleNamespace(payment_submitted=wrong))
    assert [f["code"] for f in checks.failures] == ["POST_CHECK_CRASHED"] and "tf-release check: TypeError" in checks.failures[0]["detail"]


# ---------------------------------------------------------------------------------------------- the whole step: one model call, then the case parks with the real reason
def screening_request(world):
    return request(world, agent_name="tf-screening", envelope=dict(ENV))


def acts_with(world, napped):
    from tf_workflow.activities.handlers import WorkflowActivities

    ops = SimpleNamespace(proposal_summary=lambda agent, ref: {"screening_status": "error"})
    return WorkflowActivities(world.runner, world.docs, world.repo, ops, sleep=napped.append)


def test_the_guarded_step_makes_one_model_call_and_returns_the_failed_check_as_data(world):
    world.store._facts = SimpleNamespace()                               # no store call is expected: an attribute error here would be a defect of the check
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(blocked_output(world)), rid=f"resp_{i}") for i in range(3)]
    napped: list[float] = []
    out = acts_with(world, napped).run_agent_step_guarded(screening_request(world))
    assert out["outcome"] == "proposal" and out["checks_passed"] is False and out["failed_checks"] == ["SCREENING_BLOCKED"] and out["status"] == "blocked"
    assert len(world.gateway.calls) == 1 and napped == []                # was 3 calls with pauses of 2 s and 6 s
    saved = json.loads(world.sql.q("SELECT post_checks_json FROM agent_proposal")[0][0])
    assert saved["passed"] is False and saved["failures"][0]["code"] == "SCREENING_BLOCKED"
    assert "agent_step_completed" in [e[1] for e in world.emitted] and "agent_step_failed" not in [e[1] for e in world.emitted]


def test_a_crashing_check_of_the_guarded_step_is_one_model_call_not_three(world):
    out = blocked_output(world, status="completed", screening_status="complete")
    out["run"] = {**valid_output(world, "tf-screening")["run"], "run_id": "SR-1"}
    world.store._facts = SimpleNamespace(screening_run=lambda rid: {"run_id": rid})          # no "results": KeyError inside the check
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(out), rid=f"resp_{i}") for i in range(3)]
    napped: list[float] = []
    res = acts_with(world, napped).run_agent_step_guarded(screening_request(world))
    assert res["outcome"] == "proposal" and res["failed_checks"] == ["POST_CHECK_CRASHED"] and len(world.gateway.calls) == 1 and napped == []


def test_a_transient_check_error_still_gets_the_three_guarded_attempts(world):
    out = blocked_output(world, status="completed", screening_status="complete")
    out["run"] = {**valid_output(world, "tf-screening")["run"], "run_id": "SR-1"}

    def down(rid):
        raise ConnectionError("down")
    world.store._facts = SimpleNamespace(screening_run=down)
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(out), rid=f"resp_{i}") for i in range(3)]
    napped: list[float] = []
    res = acts_with(world, napped).run_agent_step_guarded(screening_request(world))
    assert res["outcome"] == "failed" and res["error"] == "ConnectionError" and len(world.gateway.calls) == 3 and napped == [2.0, 6.0]
