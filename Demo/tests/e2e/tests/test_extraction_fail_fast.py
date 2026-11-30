"""RC-3 of the CS22 the final deployment diagnosis: the runner fails fast on an extraction that cannot finish, and never starts a rerun while the previous attempt's agent step is still in flight.

The fake estate polls with a virtual clock; a wait that runs to its 1020 s timeout reads the case tens of thousands of times, so "failed fast" is asserted as a small number of estate calls."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tfe2e import steps as S
from tfe2e.config import RunConfig

FAST = 200                       # estate calls: a wait that failed fast needs a handful of polls, a full 1020 s wait needs thousands


def run_hp1(world, **kw):
    w = world(**kw)
    return w, w.runner(["HP-1"])


# ---------------------------------------------------------------------------------------------------------------- fail fast
def test_an_extracted_case_with_no_field_and_the_needs_human_overlay_fails_at_once_with_extraction_empty(world):
    w, r = run_hp1(world)
    w.estate.extraction_empty = True
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "deterministic" and len(res.attempts) == 1          # no rerun: the same input gives the same empty result
    assert res.reason.startswith("EXTRACTION_EMPTY") and "EXTRACTION_NEEDS_HUMAN" in res.reason and "review.total 0" in res.reason
    assert len(w.estate.cases) == 1 and len(w.estate.calls) < FAST


@pytest.mark.parametrize("reason", ["AGENT_STEP_FAILED", "DOCUMENT_ANALYSIS_FAILED"])
def test_a_case_parked_in_the_manual_queue_during_extraction_fails_at_once_and_quotes_the_reason(world, reason):
    w, r = run_hp1(world)
    w.estate.extraction_parked = reason
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "deterministic" and len(res.attempts) == 1          # AGENT_STEP_FAILED stays deterministic: a rerun meets the same ~4 min cut
    assert res.reason.startswith("EXTRACTION_BLOCKED") and f"reason {reason}" in res.reason
    assert len(w.estate.cases) == 1 and len(w.estate.calls) < FAST


@pytest.mark.parametrize("codes", [["NOT_SAVED"], ["CITATION", "COMPLETENESS"], ["CONCLUSION_IN_MEMO", "DEVIATION_NOT_REFERRED", "PRECHECK_NOT_RAISED"]])
def test_a_post_check_park_on_model_output_is_classed_model_dependent_and_rerun_once_with_the_codes_recorded(world, codes):
    w, r = run_hp1(world)
    w.estate.extraction_parked, w.estate.extraction_parked_checks = "POST_CHECKS_FAILED", codes                  # the model never recovers: the rerun parks too
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "model-dependent" and len(res.attempts) == 2 and len(w.estate.cases) == 2
    assert "rerun_of" not in res.attempts[0]
    assert res.attempts[1]["rerun_of"] == "model-output-post-check" and res.attempts[1]["check_codes"] == codes and "check_codes_observable" not in res.attempts[1]
    assert 180.0 not in w.clock.slept                                                                         # no cool-down: that belongs to the throttled rerun


def test_a_post_check_park_passes_on_the_rerun_once_the_model_answers_right(world):
    w, r = run_hp1(world)
    w.estate.extraction_parked, w.estate.extraction_parked_checks, w.estate.extraction_parked_runs = "POST_CHECKS_FAILED", ["NOT_SAVED"], 1
    r.run()
    res = r.results[0]
    assert res.status == "PASS", (res.status, res.reason)
    assert [a["outcome"] for a in res.attempts] == ["aborted", "ran"] and res.attempts[1]["rerun_of"] == "model-output-post-check"


def test_a_post_check_park_whose_codes_cannot_be_seen_is_classed_by_the_reason_alone_and_says_so(world):
    w, r = run_hp1(world)
    w.estate.extraction_parked = "POST_CHECKS_FAILED"                                                           # the event carries no ``checks``
    r.run()
    res = r.results[0]
    assert res.classification == "model-dependent" and len(res.attempts) == 2 and "check codes not observable" in res.reason
    assert res.attempts[1]["rerun_of"] == "model-output-post-check" and res.attempts[1]["check_codes"] is None and res.attempts[1]["check_codes_observable"] is False


@pytest.mark.parametrize("codes", [["POST_CHECK_CRASHED"], ["NOT_SAVED", "FIELD_RULES_REFUSED"], ["SCREENING_BLOCKED"], ["DEPENDENCY_UNAVAILABLE"]])
def test_a_post_check_park_with_a_check_that_does_not_judge_model_output_is_deterministic_and_not_rerun(world, codes):
    w, r = run_hp1(world)
    w.estate.extraction_parked, w.estate.extraction_parked_checks = "POST_CHECKS_FAILED", codes
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "deterministic" and len(res.attempts) == 1 and len(w.estate.cases) == 1
    assert f"checks {', '.join(codes)}" in res.reason


def test_no_rerun_switches_the_post_check_rerun_off_too(world):
    w, r = run_hp1(world)
    w.cfg.rerun_model_dependent = w.cfg.rerun_throttled = 0
    w.estate.extraction_parked, w.estate.extraction_parked_checks = "POST_CHECKS_FAILED", ["NOT_SAVED"]
    r.run()
    assert len(r.results[0].attempts) == 1


def test_the_model_output_check_codes_are_the_ones_that_judge_what_the_model_wrote():
    assert {"NOT_SAVED", "CONCLUSION_IN_MEMO", "CITATION", "COMPLETENESS", "PRECHECK_NOT_RAISED", "DEVIATION_NOT_REFERRED"} <= S.MODEL_OUTPUT_CHECK_CODES
    assert not S.MODEL_OUTPUT_CHECK_CODES & {"POST_CHECK_CRASHED", "DEPENDENCY_UNAVAILABLE", "NO_CHECKS_DEFINED", "FIELD_RULES_REFUSED", "CHARGE_BEARER_UNMAPPABLE", "SCREENING_BLOCKED", "HOLD_FAILSAFE"}
    assert S.park_kind("POST_CHECKS_FAILED", None) == "model-output-post-check" and S.park_kind("POST_CHECKS_FAILED", ["CITATION"]) == "model-output-post-check"
    assert S.park_kind("POST_CHECKS_FAILED", ["CITATION", "POST_CHECK_CRASHED"]) == "unexpected-answer" and S.park_kind("AGENT_STEP_FAILED", None) == "unexpected-answer"
    assert S.check_codes([{"code": "CITATION", "detail": 1}, "NOT_SAVED"]) == ["CITATION", "NOT_SAVED"] and S.check_codes([]) is None and S.check_codes(None) is None


@pytest.mark.parametrize("reason", ["MODEL_RATE_LIMITED", "MODEL_CAPACITY_BUSY"])
def test_a_saturated_model_deployment_is_classed_throttled_and_is_rerun_once_after_a_cool_down(world, reason):
    w, r = run_hp1(world)
    w.estate.extraction_parked = reason                                                                       # the model never recovers: the rerun parks too
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "throttled" and len(res.attempts) == 2 and f"reason {reason}" in res.reason       # one rerun at most
    assert len(w.estate.cases) == 2
    assert 180.0 in w.clock.slept                                                                             # the cool-down came before the rerun
    assert "rerun_of" not in res.attempts[0] and res.attempts[1]["rerun_of"] == "throttled" and res.attempts[1]["cooldown_s"] == 180.0


def test_a_throttled_scenario_passes_on_the_rerun_once_the_model_has_recovered(world):
    w, r = run_hp1(world)
    w.estate.extraction_parked = "MODEL_RATE_LIMITED"
    w.estate.extraction_parked_runs = 1                                                                       # only the first presentation meets the 429s
    r.run()
    res = r.results[0]
    assert res.status == "PASS", (res.status, res.reason)
    assert [a["outcome"] for a in res.attempts] == ["aborted", "ran"] and res.attempts[1]["rerun_of"] == "throttled"
    assert res.attempts[0]["presentation_ref"] != res.attempts[1]["presentation_ref"]                         # both presentation references are recorded


def test_the_throttled_cool_down_is_configurable_and_scaled_by_the_wait_scale(world):
    w, r = run_hp1(world)
    w.cfg.throttled_cooldown_s, w.cfg.wait_scale = 60.0, 0.5
    w.estate.extraction_parked = "MODEL_RATE_LIMITED"
    r.run()
    assert 30.0 in w.clock.slept and 180.0 not in w.clock.slept and r.results[0].attempts[1]["cooldown_s"] == 30.0


def test_no_rerun_switches_the_throttled_rerun_off_too(world):
    from tfe2e import cli

    args = cli.build_parser().parse_args(["run", "--config", "x.json", "--no-rerun", "--throttled-cooldown", "30"])
    assert args.no_rerun and args.throttled_cooldown == 30.0
    w, r = run_hp1(world)
    w.cfg.rerun_model_dependent = w.cfg.rerun_throttled = 0                                                   # what make_config does for --no-rerun
    w.estate.extraction_parked = "MODEL_RATE_LIMITED"
    r.run()
    assert len(r.results[0].attempts) == 1 and 180.0 not in w.clock.slept


def test_the_agent_waits_cover_the_worst_case_of_a_throttled_but_succeeding_step_and_the_release_wait_chains_on_it():
    worst = S.PRE_BUDGET_HOLD_S + S.AGENT_STEP_BUDGET_S + S.FINAL_CALL_S                                       # hold before the first 429 + the 600 s budget + the final successful call
    assert worst == 970.0 and S.AGENT_STEP_WAIT_S == worst + S.WAIT_MARGIN_S == 1020.0 and S.EXTRACTION_WAIT_S == S.AGENT_STEP_WAIT_S
    assert S.DEFAULT_TIMEOUTS["extraction"] == S.DEFAULT_TIMEOUTS["agents"] == S.DEFAULT_TIMEOUTS["release"] == 1020.0
    assert S.DEFAULT_TIMEOUTS["gate"] == 600.0 and S.DEFAULT_TIMEOUTS["seal"] == 360.0                          # gate and seal waits are not model calls: unchanged
    assert S.DEFAULT_TIMEOUTS["extraction"] > S.AGENT_STEP_BUDGET_S and RunConfig().rerun_settle_timeout > 0 and RunConfig().rerun_throttled == 1 and RunConfig().throttled_cooldown_s == 180.0


def test_every_wait_is_scaled_by_the_wait_scale(world):
    w = world()
    ctx = S.ScenarioContext(w.cfg, w.api, w.seed, w.clock, w.runner(["HP-1"]).scenarios[0], w.catalog, S.PresentationRun("HP-1", "main", "HP-1"))
    assert ctx.timeout("extraction") == 1020.0 and ctx.timeout("release") == 1020.0
    w.cfg.wait_scale = 0.5
    assert ctx.timeout("extraction") == 510.0 and ctx.timeout("agents") == 510.0 and ctx.timeout("release") == 510.0 and ctx.timeout("gate") == 300.0


def ctx_with(reason: str | None):
    return SimpleNamespace(run=SimpleNamespace(notes={"manual_queue_reason": reason}))


def view(state, total, parked):
    return {"state": state, "review": {"total": total}, "overlays": {"manual_queue": parked}}


def test_the_needs_human_overlay_with_extracted_fields_is_a_normal_partial_extraction_and_the_review_goes_on():
    stop = S.extraction_stop(ctx_with("EXTRACTION_NEEDS_HUMAN"))
    assert stop(view("EXTRACTED", 4, True)) is None
    assert stop(view("RECEIVED", 0, False)) is None                                                            # still analysing: nothing to decide yet


def test_an_extracted_case_with_no_field_and_no_reason_is_empty_only_after_a_grace_of_polls():
    stop = S.extraction_stop(ctx_with(None))
    assert stop(view("EXTRACTED", 0, False)) is None and stop(view("EXTRACTED", 0, False)) is None            # the read model may lag the state
    out = stop(view("EXTRACTED", 0, False))
    assert isinstance(out, S.StepAbort) and str(out).startswith("EXTRACTION_EMPTY") and out.kind == "unexpected-answer"


def test_the_grace_counter_restarts_when_a_field_appears_or_the_case_is_still_at_received():
    stop = S.extraction_stop(ctx_with(None))
    assert stop(view("EXTRACTED", 0, False)) is None and stop(view("EXTRACTED", 0, False)) is None
    assert stop(view("EXTRACTED", 2, False)) is None                                                           # fields arrived
    assert stop(view("EXTRACTED", 0, False)) is None and stop(view("EXTRACTED", 0, False)) is None
    assert stop(view("RECEIVED", 0, False)) is None
    assert stop(view("EXTRACTED", 0, False)) is None


def test_a_terminal_reason_wins_even_when_fields_were_saved_and_a_throttle_reason_is_classed_throttled():
    out = S.extraction_stop(ctx_with("POST_CHECKS_FAILED"))(view("RECEIVED", 3, True))
    assert isinstance(out, S.StepAbort) and out.kind == "model-output-post-check" and "POST_CHECKS_FAILED" in str(out)       # codes not observable here: by the reason alone
    out = S.extraction_stop(ctx_with("AGENT_STEP_FAILED"))(view("RECEIVED", 3, True))
    assert isinstance(out, S.StepAbort) and out.kind == "unexpected-answer" and "AGENT_STEP_FAILED" in str(out)
    out = S.extraction_stop(ctx_with("MODEL_RATE_LIMITED"))(view("RECEIVED", 0, True))
    assert out.kind == "throttled"


def test_a_review_gate_that_stays_shut_on_a_document_without_extraction_is_extraction_incomplete_not_harness(world):
    w, r = run_hp1(world)
    w.estate.extraction_awaiting = True                                                                        # the agent saved all but the last document (needs_human)
    r.run()
    res = r.results[0]
    case = next(iter(w.estate.cases.values()))
    assert res.status == "FAIL" and res.classification == "deterministic" and len(res.attempts) == 1          # a rerun meets a model that may do it again: not the runner's call
    assert res.reason.startswith("EXTRACTION_INCOMPLETE") and case.awaiting_extraction[0] in res.reason and "needs_human" in res.reason
    assert res.classification != "harness" and "completing the field review" not in res.reason
    assert len(w.estate.calls) < FAST * 10


def test_a_409_review_incomplete_with_nothing_awaiting_keeps_the_generic_reason(world):
    w, r = run_hp1(world)
    w.estate.mutations.discard("bulk-confirm")
    case_state = {}
    original = w.estate._complete_review

    def always_incomplete(c):
        case_state["n"] = case_state.get("n", 0) + 1
        return 409, {"error": "REVIEW_INCOMPLETE", "pending": 0}, None

    w.estate._complete_review = always_incomplete
    r.run()
    res = r.results[0]
    assert case_state and res.status == "FAIL" and "EXTRACTION_INCOMPLETE" not in res.reason and "completing the field review: HTTP 409 REVIEW_INCOMPLETE" in res.reason
    w.estate._complete_review = original


# ---------------------------------------------------------------------------------------------------------------- no rerun while the previous attempt's agent step is in flight
def test_a_rerun_is_not_started_while_the_previous_attempts_agent_step_is_still_in_flight(world):
    w, r = run_hp1(world)
    w.cfg.wait_scale = 0.05                                                                                    # the extraction wait times out after 51 virtual seconds
    w.cfg.rerun_settle_timeout = 20.0
    w.estate.hang_extraction = 1
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "timing" and len(res.attempts) == 1
    assert "RERUN_NOT_STARTED" in res.reason and "agent step tf-extraction (STEP-EXT-01) started and has not finished" in res.reason and "still in flight" in res.reason
    assert len(w.estate.cases) == 1                                                                            # no second presentation registered


def test_the_rerun_waits_for_the_step_to_settle_and_then_runs(world):
    w, r = run_hp1(world)
    w.cfg.wait_scale = 0.05
    w.cfg.rerun_settle_timeout = 300.0
    w.estate.hang_extraction = 1
    w.estate.settle_hung_after_replays = 4                                                                     # the step fails for good after a few reads of the case's replay
    r.run()
    res = r.results[0]
    assert len(res.attempts) == 2 and res.status == "PASS", (res.status, res.reason)
    assert len(w.estate.cases) == 2 and not w.estate.hung


def test_agent_step_in_flight_reads_the_replay_and_knows_the_durable_retry_gap(world):
    w = world()
    r = w.runner(["HP-1"])
    ctx = S.ScenarioContext(w.cfg, w.api, w.seed, w.clock, r.scenarios[0], w.catalog, S.PresentationRun("HP-1", "main", "HP-1"))
    assert S.agent_step_in_flight(ctx) is None                                                                 # no case yet
    w.estate.hang_extraction = 1
    S.ACTIONS["register_presentation"].handler(ctx, {"step": 1, "actor": "tradeops", "action": "register_presentation"})
    assert "started and has not finished" in (S.agent_step_in_flight(ctx) or "")
    case = w.estate.cases[ctx.run.ref]
    w.estate._event(case, "agent_step_failed", {"agent": "tf-extraction", "step_id": "STEP-EXT-01"})
    assert "Durable is still retrying" in (S.agent_step_in_flight(ctx) or "")                                  # failed, but no manual queue yet: the next attempt is coming
    case.overlays["manual_queue"] = True
    assert S.agent_step_in_flight(ctx) is None                                                                 # parked: nothing runs any more


# ---------------------------------------------------------------------------------------------------------------- a case the workflow could not read an event of
@pytest.mark.parametrize("scenario", ["HP-1", "RJ-1"])
def test_an_event_payload_invalid_park_fails_the_scenario_at_once_instead_of_waiting_out_the_timeout(world, scenario):
    w = world()
    w.estate.mutations.add("payload-invalid")
    r = w.runner([scenario])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and "EVENT_PAYLOAD_INVALID" in res.reason and "waiting cannot help" in res.reason
    assert res.classification == "deterministic" and len(res.attempts) == 1                                  # a defect is not rerun
    assert len(w.estate.calls) < FAST * 10 and 1020.0 not in w.clock.slept and sum(w.clock.slept) < 600       # nothing waited out a 1020 s or 600 s timeout


@pytest.mark.parametrize("reason", ["ISSUANCE_NOT_RECORDED:INVALID_ARGUMENTS", "ISSUANCE_NOT_RECORDED:HTTP_500", "ISSUANCE_NOT_RECORDED"])
def test_an_issuance_not_recorded_park_fails_the_scenario_at_once_and_is_not_rerun(world, reason):
    w = world()
    w.estate.mutations.add("payload-invalid")                                                                # the fake parks at the first gate decision with the reason below
    w.estate.gate_park_reason = reason
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and reason in res.reason and "waiting cannot help" in res.reason and "issuance record" in res.reason
    assert res.classification == "deterministic" and len(res.attempts) == 1
    assert len(w.estate.calls) < FAST * 10 and 1020.0 not in w.clock.slept and sum(w.clock.slept) < 600


def test_the_fail_fast_reasons_are_exactly_the_defects_no_scenario_expects():
    assert S.DEFECT_REASONS == {"EVENT_PAYLOAD_INVALID"} and S.DEFECT_REASON_PREFIXES == ("ISSUANCE_NOT_RECORDED",)
    assert S.is_defect_reason("EVENT_PAYLOAD_INVALID") and S.is_defect_reason("ISSUANCE_NOT_RECORDED:X") and not S.is_defect_reason("POST_CHECKS_FAILED") and not S.is_defect_reason(None)


# ---------------------------------------------------------------------------------------------------------------- concurrency default
def test_the_runner_concurrency_defaults_to_one_and_the_override_still_works():
    from tfe2e import cli

    assert RunConfig().concurrency == 1
    assert RunConfig().validate(need_estate=False) == []
    args = cli.build_parser().parse_args(["run", "--config", "does-not-matter.json", "--concurrency", "3"])
    assert args.concurrency == 3
    assert RunConfig(concurrency=4).validate(need_estate=False) == [] and RunConfig(concurrency=5).validate(need_estate=False) != []
