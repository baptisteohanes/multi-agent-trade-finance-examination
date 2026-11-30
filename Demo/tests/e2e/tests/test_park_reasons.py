"""RJ-12 of the second GPT-6-sol critical run (20261128T084040Z): the workflow does not block on ``EXTRACTION_NEEDS_HUMAN`` (the case goes on to the examination while the manual-queue overlay stays on), so
a runner wait for a later state or gate must not abort on that reason. A park that DOES block (any other reason) still aborts the wait at once, including one that comes after the non-blocking one
on the same overlay."""

from __future__ import annotations

import pytest

from tfe2e import steps as S


def registered_ctx(world):
    w = world()
    r = w.runner(["HP-1"])
    ctx = S.ScenarioContext(w.cfg, w.api, w.seed, w.clock, r.scenarios[0], w.catalog, S.PresentationRun("HP-1", "main", "HP-1"))
    S.ACTIONS["register_presentation"].handler(ctx, {"step": 1, "actor": "tradeops", "action": "register_presentation"})
    case = w.estate.cases[ctx.run.ref]
    return w, ctx, case


def park(w, case, reason, **detail):
    case.overlays["manual_queue"] = True
    w.estate._event(case, "manual_queue_entered", {"reason": reason, **detail})


def after_polls(n, then=None):
    """A predicate that is true on the ``n``-th poll; ``then(poll)`` runs on the polls before (a later event of the workflow)."""
    seen = {"n": 0}

    def predicate(v):
        seen["n"] += 1
        if then is not None:
            then(seen["n"])
        return seen["n"] >= n
    return predicate


def test_the_non_blocking_reasons_are_exactly_the_extraction_needs_human_overlay():
    assert S.NON_BLOCKING_PARK_REASONS == {"EXTRACTION_NEEDS_HUMAN"} and S.EXTRACTION_NEEDS_HUMAN in S.NON_BLOCKING_PARK_REASONS
    assert not S.NON_BLOCKING_PARK_REASONS & (S.DEFECT_REASONS | set(S.THROTTLE_REASONS))


def test_a_wait_keeps_waiting_through_the_extraction_needs_human_overlay_until_the_awaited_state_comes(world):
    w, ctx, case = registered_ctx(world)
    park(w, case, "EXTRACTION_NEEDS_HUMAN", agent="tf-extraction")
    v = ctx.wait_view("auditor", after_polls(6), "waiting for the examination", 600.0)                               # allow_manual_queue is False
    assert v is not None and ctx.run.notes["manual_queue_reason"] == "EXTRACTION_NEEDS_HUMAN"


def test_the_gate_wait_and_the_state_wait_do_not_abort_on_it_either(world):
    w, ctx, case = registered_ctx(world)
    park(w, case, "EXTRACTION_NEEDS_HUMAN", agent="tf-extraction")
    ctx.wait_view("auditor", after_polls(3), "waiting for state UNDER_EXAMINATION", 600.0, allow_manual_queue=False)
    case.state = "AWAITING_DECISIONS"
    assert ctx.wait_state(("AWAITING_DECISIONS",), "agents")["state"] == "AWAITING_DECISIONS"                         # wait_state is the same wait, allow_manual_queue False


@pytest.mark.parametrize("reason, kind", [("EXAMINATION_NEEDS_HUMAN", "unexpected-answer"), ("SCREENING_PENDING", "unexpected-answer"), ("SHARIA_NEEDS_HUMAN", "unexpected-answer"),
                                          ("AGENT_STEP_FAILED", "unexpected-answer"), ("POST_CHECKS_FAILED", "model-output-post-check"), ("DOCUMENTS_ROUTED_TO_EXAMINER", "unexpected-answer")])
def test_a_blocking_reason_still_aborts_the_wait_at_once(world, reason, kind):
    w, ctx, case = registered_ctx(world)
    park(w, case, reason)
    with pytest.raises(S.StepAbort) as e:
        ctx.wait_view("auditor", after_polls(1000), "waiting for the examination", 600.0)
    assert e.value.kind == kind and reason in str(e.value) and "entered MANUAL_QUEUE" in str(e.value)
    assert len(w.estate.calls) < 20                                                                                  # promptly: no timeout wait


def test_a_blocking_park_after_the_non_blocking_one_is_not_hidden_behind_it(world):
    """The overlay is the same (still on), the newest ``manual_queue_entered`` event names the new reason: the wait re-reads it each poll and aborts."""
    w, ctx, case = registered_ctx(world)
    park(w, case, "EXTRACTION_NEEDS_HUMAN", agent="tf-extraction")
    ctx.run.notes["manual_queue_reason"] = None
    with pytest.raises(S.StepAbort) as e:
        ctx.wait_view("auditor", after_polls(1000, then=lambda n: park(w, case, "EXAMINATION_NEEDS_HUMAN") if n == 3 else None), "waiting for the examination", 600.0)
    assert "EXAMINATION_NEEDS_HUMAN" in str(e.value) and ctx.run.notes["manual_queue_reason"] == "EXAMINATION_NEEDS_HUMAN"
    assert len(w.estate.calls) < 60


def test_a_defect_reason_after_the_non_blocking_one_fails_fast_too(world):
    w, ctx, case = registered_ctx(world)
    park(w, case, "EXTRACTION_NEEDS_HUMAN", agent="tf-extraction")
    with pytest.raises(S.StepAbort) as e:
        ctx.wait_view("auditor", after_polls(1000, then=lambda n: park(w, case, "EVENT_PAYLOAD_INVALID") if n == 2 else None), "waiting for G1", 600.0)
    assert "EVENT_PAYLOAD_INVALID" in str(e.value) and "waiting cannot help" in str(e.value)


def test_a_wait_that_never_gets_its_state_still_times_out_through_the_non_blocking_park(world):
    w, ctx, case = registered_ctx(world)
    park(w, case, "EXTRACTION_NEEDS_HUMAN", agent="tf-extraction")
    with pytest.raises(S.StepAbort) as e:
        ctx.wait_view("auditor", lambda v: False, "waiting for the examination", 30.0)
    assert e.value.kind == "timeout"


# ---------------------------------------------------------------------------------------------------------------- whole scenarios
@pytest.mark.parametrize("sticky", [True, False])
def test_a_scenario_whose_extraction_ended_needs_human_passes_whether_the_overlay_is_cleared_or_not(world, sticky):
    w = world()
    w.estate.extraction_needs_human, w.estate.extraction_overlay_sticky = True, sticky
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    case = next(iter(w.estate.cases.values()))
    assert res.status == "PASS", (res.status, res.reason)
    assert case.overlays["manual_queue"] is sticky and len(res.attempts) == 1 and len(w.estate.cases) == 1
