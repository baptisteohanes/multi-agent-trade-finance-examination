"""``manual_resume``: HeadTradeOps or ExamTeamLead asks, from the manual queue, for the failed step to run again (a fresh conversation, from the case's own checkpoint).

Real orchestrator, activities, event API, approval service and post-checks under the simulated Durable context; only the outside world is simulated. The scripted person of ``flow_world``
is extended by ``Resumer``, which raises the request through the workflow API the way the workbench does (role and step-up are the route registry's job: see ``test_api.py``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from flow_world import REF, USERS, Driver, FlowWorld, Plan, Step, examination_output, extraction_output, run_case
from test_flow import happy_script
from test_flow_g4_reopen import G1_OK, g4_gates, g4_world, run_with
from test_container import ENV
from tf_workflow.api.events import EventRefused
from tf_workflow.api.routes import RESUME_ROLES, build_registry
from tf_workflow.config import DEFAULT_G4_MAX_REOPENS, DEFAULT_MANUAL_RESUME_MAX, WorkflowConfig, bounded_int
from tf_workflow.orchestration import presentation as flow
from tfdemo_common.config import ConfigError


class Resumer(Driver):
    """Raises ``manual_resume`` as ``persona`` once the case sits in the manual queue (``times`` times at most, one per wait). ``before`` runs just before each request (a test flips a switch)."""

    def __init__(self, world: FlowWorld, plan: Plan, *, area: str | None = None, persona: str = "head", times: int = 1, before=None) -> None:
        super().__init__(world, plan)
        self.area, self.persona, self.times, self.before = area, persona, times, before
        self.asked: list[dict] = []
        self.refused: list[str] = []

    def respond(self, sim) -> bool:
        did = super().respond(sim)
        answered = len([s for s in stages(self.w) if s in ("resumed", "resume_refused")])
        if len(self.asked) + len(self.refused) < self.times and len(self.asked) == answered and self.w.overlays(self.ref)["manual_queue"]:      # one request at a time: the next waits for the answer
            if self.before:
                self.before(self)
            body = {"area": self.area} if self.area else {}
            try:
                out = self.w.event_service.manual_resume(self.ref, self.w.user(self.persona), body)
            except EventRefused as exc:
                self.refused.append(exc.code)
                return did
            self.asked.append(out.body)
            self.inject(sim, out, "resume")
            did = True
        return did


def stages(w: FlowWorld) -> list[str]:
    return [d["stage"] for d in w.details("manual_queue_entered") if "stage" in d]


def step_ids(w: FlowWorld, agent: str) -> list[str]:
    return [e["step_id"] for a, e in w.runner.calls if a == agent]


def boom() -> Step:
    return Step(RuntimeError("Foundry 424"))


def failing_exam_world() -> FlowWorld:
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-examination": [boom(), boom(), boom(), examination_output(w)]})        # the guarded step tries three times: all three fail
    return w


# ============================================================================================================== the failed step runs again and the case goes on
def test_a_failed_examination_step_runs_again_in_a_fresh_conversation_and_the_case_is_released():
    w = failing_exam_world()
    driver = Resumer(w, Plan(g1=G1_OK))
    sim, result = run_with(w, driver)
    assert driver.refused == [] and driver.asked == [{"status": "accepted", "event": "manual_resume", "resume_no": 1, "remaining": 2}]
    assert result["outcome"] == "RELEASED" and len(w.bank.payments) == 1
    assert step_ids(w, "tf-examination")[-1] == "STEP-EXM-51" and step_ids(w, "tf-examination")[0] == "STEP-EXM-01"     # a NEW step id: the runner opens a new conversation for it
    assert step_ids(w, "tf-extraction") == ["STEP-EXT-01"] and step_ids(w, "tf-screening") == ["STEP-SCR-01"]            # nothing that already completed ran again
    assert stages(w) == ["resume_requested", "resumed", "cleared"] and w.overlays()["manual_queue"] is False


def test_the_request_is_journaled_with_the_person_and_the_area_and_the_outcome_with_the_resume_number():
    w = failing_exam_world()
    run_with(w, Resumer(w, Plan(g1=G1_OK), area="tf-examination", persona="examlead"))
    rows = w.sql.q("SELECT actor, detail_json FROM workflow_event WHERE presentation_ref = ? AND event_type = 'manual_queue_entered' ORDER BY event_id", (REF,))
    by_stage = {json.loads(d)["stage"]: (a, json.loads(d)) for a, d in rows if d and "stage" in d}
    assert by_stage["resume_requested"][0] == USERS["examlead"]["oid"] and by_stage["resume_requested"][1] == {"stage": "resume_requested", "area": "tf-examination", "resume_no": 1}
    assert by_stage["resumed"][1] == {"stage": "resumed", "area": "tf-examination", "resume_no": 1} and by_stage["cleared"][1] == {"reason": "manual_resume", "stage": "cleared", "area": "tf-examination"}
    assert w.sql.q("SELECT count(*) FROM journal WHERE presentation_ref = ?", (REF,))[0][0] >= len(rows)                      # every entry is in the hash chain too


def test_a_step_that_fails_again_goes_back_to_the_manual_queue_and_a_second_resume_finishes_it():
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-examination": [boom()] * 6 + [examination_output(w)]})
    driver = Resumer(w, Plan(g1=G1_OK), times=2)
    sim, result = run_with(w, driver)
    assert [a["resume_no"] for a in driver.asked] == [1, 2] and result["outcome"] == "RELEASED"
    assert step_ids(w, "tf-examination")[-1] == "STEP-EXM-52"                                                                # the second request is the second step id
    assert stages(w) == ["resume_requested", "resumed", "cleared", "resume_requested", "resumed", "cleared"]               # the first run failed and put the overlay back on; the second cleared it
    assert w.manual_reasons().count("AGENT_STEP_FAILED") == 2


def test_a_failed_extraction_parks_the_case_with_its_clocks_and_a_resume_runs_the_extraction_again():
    w = FlowWorld()
    w.seed_case()
    happy_script(w, **{"tf-extraction": [boom(), boom(), boom(), extraction_output(w)]})
    driver = Resumer(w, Plan(g1=G1_OK), area="extraction")
    sim, result = run_with(w, driver)
    assert driver.refused == [] and result["outcome"] == "RELEASED"
    assert step_ids(w, "tf-extraction")[-1] == "STEP-EXT-51" and w.manual_reasons()[0] == "AGENT_STEP_FAILED"
    assert w.details("manual_queue_entered")[0]["area"] == "extraction" and stages(w) == ["resume_requested", "resumed", "cleared"]


def test_a_resume_that_names_no_failed_area_is_refused_by_the_orchestration_and_journaled():
    w = failing_exam_world()
    driver = Resumer(w, Plan(g1=G1_OK), area="G3")                                                                          # nothing failed there
    run_with(w, driver)
    assert driver.asked and "refused" not in driver.refused and stages(w)[:2] == ["resume_requested", "resume_refused"]
    assert [d for d in w.details("manual_queue_entered") if d.get("stage") == "resume_refused"][0]["reason"] == "NOTHING_TO_RESUME"
    assert w.state() == "AWAITING_DECISIONS" and w.overlays()["manual_queue"] is True and w.bank.payments == []                # the case stays where it was


# ============================================================================================================== kill switch and gate states are respected
def test_a_stopped_agent_is_not_run_again_by_a_resume_that_names_it():
    w = failing_exam_world()

    def stop(_: Resumer) -> None:
        w.sql.raw.execute("UPDATE agent_switch SET enabled = 0 WHERE agent_name = 'examination'")
        w.sql.raw.commit()

    driver = Resumer(w, Plan(g1=G1_OK), area="tf-examination", before=stop)
    run_with(w, driver)
    assert driver.refused == ["AGENT_STOPPED"] and driver.asked == []
    assert step_ids(w, "tf-examination") == ["STEP-EXM-01"] * 3 and w.state() == "AWAITING_DECISIONS" and w.overlays()["manual_queue"] is True


def test_without_an_area_a_stopped_agent_sends_the_step_straight_back_and_a_re_armed_one_runs():
    w = failing_exam_world()
    toggles = []

    def flip(d: Resumer) -> None:
        enabled = 0 if not toggles else 1
        toggles.append(enabled)
        w.sql.raw.execute("UPDATE agent_switch SET enabled = ? WHERE agent_name = 'examination'", (enabled,))
        w.sql.raw.commit()

    driver = Resumer(w, Plan(g1=G1_OK), times=2, before=flip)
    sim, result = run_with(w, driver)
    assert toggles == [0, 1] and "agent stopped" in w.manual_reasons() and result["outcome"] == "RELEASED"                  # layer 1 is checked by the step itself, so the first retry fails at once


def test_the_resume_decisions_per_area_respect_the_state_of_the_gates_and_the_payment():
    case = SimpleNamespace(exam="done", sharia="n/a", screening="done", g1="open", g2="manual", holds={"H-1": "manual", "H-2": "open"}, g4="manual", release="manual_payment", refusal="manual",
                           state="SEAL_PENDING")

    def refusal(area: str, reason: str, **extra) -> str | None:
        return flow.resume_refusal(case, {"area": area, "reason": reason, "moment": None, "hold_id": extra.get("hold_id")})

    assert refusal("tf-examination", "AGENT_STEP_FAILED") == "STATE_CHANGED"                    # the track completed since: nothing to retry
    assert refusal("G1", "G1_NOT_OPENED:X") == "STATE_CHANGED"                                  # the gate is open: never opened twice
    assert refusal("G2", "G2_NOT_OPENED:X") is None and refusal("HSA", "HSA_NOT_OPENED:X") is None
    assert refusal("G3", "G3_NOT_OPENED:X", hold_id="H-1") is None and refusal("G3", "G3_NOT_OPENED:X", hold_id="H-2") == "STATE_CHANGED"
    assert refusal("G3", "HOLD_RELEASE_REFUSED:SELF_APPROVAL", hold_id="H-1") == "NOT_RESUMABLE"   # a refused signature is signed again by a person, not retried by the workflow
    assert refusal("G4", "G4_REOPEN_FAILED:X") is None
    assert refusal("tf-release", "RELEASE_REFUSED") == "NOT_RESUMABLE"                          # the payment hub refused: payments operations decide
    assert refusal("refusal", "REFUSAL_REJECTED") == "NOT_RESUMABLE" and refusal("refusal", "REFUSAL_HANDOFF_FAILED") is None
    assert refusal("seal", "SEAL_FAILED") is None and refusal("conversations", "CONVERSATION_DELETE_FAILED") == "NOT_RESUMABLE"
    case.release, case.state = "manual", "SEALED"
    assert refusal("tf-release", "AGENT_STEP_FAILED") is None and refusal("seal", "SEAL_FAILED") == "STATE_CHANGED"
    assert flow.resume_refusal(case, {"area": "tf-screening", "reason": "ENVELOPE_NO_ENTITIES", "moment": "list_change", "hold_id": None}) is None    # a failed re-screen leaves the track done


# ============================================================================================================== G4: the quote limit, the setting and the resume
def test_a_manual_resume_re_opens_g4_after_the_automatic_limit_and_the_case_is_released():
    w = g4_world()

    class AfterResume(Resumer):
        def respond(self, sim) -> bool:
            self.plan.g4 = ("approve", "second") if len(g4_gates(self.w)) >= DEFAULT_G4_MAX_REOPENS + 2 else None            # sign only the gate the resume opened
            return super().respond(sim)

    driver = AfterResume(w, Plan(g1=G1_OK), area="G4")
    sim, result = run_with(w, driver)
    assert driver.refused == [] and driver.errors == [] and result["outcome"] == "RELEASED" and len(w.bank.payments) == 1
    assert [s for s, _ in g4_gates(w)] == ["cancelled"] * (DEFAULT_G4_MAX_REOPENS + 1) + ["decided"]
    reopens = [d for d in w.details("gate_opened") if d.get("reopened")]
    assert [d["reason"] for d in reopens] == ["fee_quote_expired"] * DEFAULT_G4_MAX_REOPENS + ["manual_resume"] and reopens[-1]["reopen_no"] == DEFAULT_G4_MAX_REOPENS + 1
    assert w.manual_reasons()[0] == "G4_QUOTE_EXPIRED_REOPEN_LIMIT" and w.overlays()["manual_queue"] is False


@pytest.mark.parametrize("limit", [0, 1, 2])
def test_the_g4_reopen_limit_is_a_setting_read_where_the_re_open_happens(limit):
    w = g4_world()
    w.ops._g4_max_reopens = limit
    run_case(w, Plan(g1=G1_OK))
    assert [s for s, _ in g4_gates(w)] == ["cancelled"] * limit + ["open"]
    assert w.manual_reasons() == ["G4_QUOTE_EXPIRED_REOPEN_LIMIT"] and [d["reopen_no"] for d in w.details("gate_opened") if d.get("reopened")] == list(range(1, limit + 1))


def test_the_activity_answers_limit_without_touching_the_gates():
    w = g4_world()
    run_case(w, Plan(g1=G1_OK))
    before = g4_gates(w)
    assert w.activities.reopen_g4({"presentation_ref": REF, "reopen_no": DEFAULT_G4_MAX_REOPENS + 1}) == {"status": "limit", "max": DEFAULT_G4_MAX_REOPENS}
    assert g4_gates(w) == before


def test_the_orchestrator_default_equals_the_setting_default_and_the_settings_are_read_from_the_environment():
    assert flow.G4_MAX_REOPENS == DEFAULT_G4_MAX_REOPENS == 3 and DEFAULT_MANUAL_RESUME_MAX == 3
    base = {k: v for k, v in ENV.items() if not k.startswith(("TF_G4", "TF_MANUAL"))}
    cfg = WorkflowConfig.from_env(base)
    assert (cfg.g4_max_reopens, cfg.manual_resume_max) == (3, 3)
    cfg = WorkflowConfig.from_env({**base, "TF_G4_MAX_REOPENS": "5", "TF_MANUAL_RESUME_MAX": "2"})
    assert (cfg.g4_max_reopens, cfg.manual_resume_max) == (5, 2)
    assert WorkflowConfig.from_env({**base, "TF_G4_MAX_REOPENS": "0"}).g4_max_reopens == 0 and WorkflowConfig.from_env({**base, "TF_G4_MAX_REOPENS": " "}).g4_max_reopens == 3
    for key, bad in (("TF_G4_MAX_REOPENS", "11"), ("TF_G4_MAX_REOPENS", "-1"), ("TF_G4_MAX_REOPENS", "three"), ("TF_MANUAL_RESUME_MAX", "0"), ("TF_MANUAL_RESUME_MAX", "11")):
        with pytest.raises(ConfigError):
            WorkflowConfig.from_env({**base, key: bad})                                                                       # an invalid value stops the start-up, it is never clamped
    assert bounded_int({"K": "7"}, "K", 1, 0, 10) == 7


# ============================================================================================================== the API: who, when, how often
def in_manual_queue(w: FlowWorld) -> None:
    w.repo.set_overlay(REF, "manual_queue", True, reason="AGENT_STEP_FAILED", event_type="manual_queue_entered", detail={"area": "tf-examination"})


def refused(w: FlowWorld, user, body) -> tuple[int, str]:
    with pytest.raises(EventRefused) as exc:
        w.event_service.manual_resume(REF, user, body)
    return exc.value.status, exc.value.code


def test_the_api_refuses_what_is_not_in_the_manual_queue_what_is_closed_and_what_is_not_valid():
    w = FlowWorld()
    w.seed_case()
    head = w.user("head")
    assert refused(w, head, {}) == (409, "NOT_IN_MANUAL_QUEUE")
    assert refused(w, None, {}) == (401, "MISSING_USER_ASSERTION")
    in_manual_queue(w)
    for body in ({"area": "bad area!"}, {"area": 5}, {"extra": 1}, {"note": ""}, {"note": "x" * 201}, {"note": 3}):
        assert refused(w, head, body) == (422, "VALIDATION"), body
    with pytest.raises(EventRefused) as e404:
        w.event_service.manual_resume("PRS-NOPE", head, {})
    assert e404.value.status == 404
    w.sql.raw.execute("UPDATE workflow_state SET stopped_overlay = 1")
    w.sql.raw.commit()
    assert refused(w, head, {}) == (409, "CASE_STOPPED")
    w.sql.raw.execute("UPDATE workflow_state SET stopped_overlay = 0, state = 'SEALED'")
    w.sql.raw.commit()
    assert refused(w, head, {}) == (409, "CASE_CLOSED")
    assert w.event_types().count("manual_queue_entered") == 1                                                               # nothing was journaled by a refusal (only the overlay entry above)


def test_the_api_accepts_a_request_journals_it_and_raises_the_event_and_counts_the_bound():
    w = FlowWorld()
    w.seed_case()
    in_manual_queue(w)
    w.event_service._resume_max = 2
    out = w.event_service.manual_resume(REF, w.user("head"), {"area": "tf-examination", "note": "model deployment was down"})
    assert out.status == 202 and out.raises == [(REF, "manual_resume", {"area": "tf-examination", "resume_no": 1})] and out.body["remaining"] == 1
    entry = [d for d in w.details("manual_queue_entered") if d.get("stage") == "resume_requested"][0]
    assert entry == {"stage": "resume_requested", "area": "tf-examination", "resume_no": 1, "note": "model deployment was down"}
    assert w.event_service.manual_resume(REF, w.user("examlead"), {}).raises == [(REF, "manual_resume", {"area": None, "resume_no": 2})]
    assert refused(w, w.user("head"), {}) == (409, "MANUAL_RESUME_LIMIT")                                                   # bounded per presentation
    assert len([d for d in w.details("manual_queue_entered") if d.get("stage") == "resume_requested"]) == 2


def test_the_api_refuses_a_stopped_agent_and_a_request_without_a_valid_identity():
    w = FlowWorld()
    w.seed_case()
    in_manual_queue(w)
    w.sql.raw.execute("UPDATE agent_switch SET enabled = 0 WHERE agent_name = 'release'")
    w.sql.raw.commit()
    assert refused(w, w.user("head"), {"area": "tf-release"}) == (409, "AGENT_STOPPED") and refused(w, w.user("head"), {"area": "release"}) == (409, "AGENT_STOPPED")
    assert w.event_service.manual_resume(REF, w.user("head"), {"area": "tf-examination"}).status == 202                      # another agent is running
    bad = SimpleNamespace(oid="not-a-guid", upn="x@example.test", roles=frozenset({"HeadTradeOps"}), auth_time=0)
    assert refused(w, bad, {}) == (403, "IDENTITY_INCOMPLETE")


def test_the_route_needs_the_head_or_the_team_lead_with_step_up_and_the_workbench_app_token():
    assert RESUME_ROLES == ["HeadTradeOps", "ExamTeamLead"]
    route = build_registry().match("POST", "/api/presentations/PRS-1/manual-resume")
    assert route is not None and route.step_up_seconds == 300 and route.forwarded_user_roles == frozenset(RESUME_ROLES) and route.allowed_roles == frozenset({"Svc.Workbench"})
