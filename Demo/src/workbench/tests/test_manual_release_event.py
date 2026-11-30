"""RL-3, the workbench side of the manual release: after the payment hub releases an exception item the workbench raises ``payment_manually_released`` to the workflow, so the case completes (the workflow
re-reads the hub before it acts: see ``Demo/src/workflow/tests/test_flow_manual_payment.py``). A refused or failed event is reported, never hidden; a repeat after a lost event raises it again."""

from __future__ import annotations

import support
from workbench_api import roles as R
from workbench_api.backends import UpstreamError

INSTRUCTION = "6f1c2a3e-0b7d-4c55-9a41-2f7d3f0b9a10"


def auth(env, *roles):
    return support.bearer(env.tokens.user(*roles))


def hub_released(env, ref="PRS-1"):
    env.backends.responses["pay_manual_release"] = {"submission_ref": INSTRUCTION, "status": "accepted", "refusal_reason_code": "", "refusal_detail": "", "presentation_ref": ref}


def test_a_manual_release_raises_the_event_for_the_released_instruction_after_the_hub_answered(env):
    hub_released(env)
    response = env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, R.PAYMENTS))
    assert response.status_code == 200
    assert response.json()["workflow_event"] == {"status": "raised", "workflow": {"accepted": True}} and response.json()["presentation_ref"] == "PRS-1"
    assert [c[0] for c in env.backends.calls if c[0] in ("pay_manual_release", "workflow_event")] == ["pay_manual_release", "workflow_event"]        # the hub first, the event only afterwards
    (args, kwargs), = env.backends.named("workflow_event")
    assert args == ("PRS-1", "payment_manually_released", {"instruction_id": INSTRUCTION}) and kwargs == {}                  # no approver identity travels with the event: the workflow re-reads the hub


def test_no_event_is_raised_when_the_hub_refuses_or_names_no_presentation(env):
    env.backends.fail["pay_manual_release"] = UpstreamError(409, "STILL_BLOCKED")
    assert env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, R.PAYMENTS)).json() == {"error": "STILL_BLOCKED"}
    assert env.backends.named("workflow_event") == []
    env.backends.fail.clear()
    env.backends.responses["pay_manual_release"] = {"status": "accepted", "submission_ref": INSTRUCTION, "presentation_ref": "bad ref!"}
    assert env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, R.PAYMENTS)).status_code == 200
    assert env.backends.named("workflow_event") == []


def test_a_workflow_that_refuses_or_is_down_is_reported_and_the_release_is_not_undone(env):
    hub_released(env)
    for refusal in (UpstreamError(409, "NOT_RELEASED"), UpstreamError(502, "UPSTREAM_ERROR"), UpstreamError(409, "CASE_CLOSED")):
        env.backends.fail["workflow_event"] = refusal
        response = env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, R.PAYMENTS))
        assert response.status_code == 200 and response.json()["workflow_event"] == {"status": "not_raised", "code": refusal.code}
        assert response.json()["submission_ref"] == INSTRUCTION


def test_a_repeat_after_a_lost_event_raises_it_again_from_the_hubs_own_released_list(env):
    env.backends.fail["pay_manual_release"] = UpstreamError(409, "ALREADY_RELEASED")
    env.backends.responses["sim_get"] = {"exceptions": [{"instruction_id": "someone-else", "presentation_ref": "PRS-9", "status": "released"},
                                                        {"instruction_id": INSTRUCTION.upper(), "presentation_ref": "PRS-1", "status": "released"}]}
    response = env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, R.PAYMENTS))
    assert response.status_code == 200 and response.json()["status"] == "already_released" and response.json()["workflow_event"]["status"] == "raised"
    assert env.backends.named("sim_get")[0][0] == ("pay", "/pay/exceptions", {"status": "released"})
    (args, _), = env.backends.named("workflow_event")
    assert args == ("PRS-1", "payment_manually_released", {"instruction_id": INSTRUCTION})


def test_a_repeat_for_an_instruction_the_hub_does_not_list_stays_the_hubs_refusal(env):
    env.backends.fail["pay_manual_release"] = UpstreamError(409, "ALREADY_RELEASED")
    env.backends.responses["sim_get"] = {"exceptions": []}
    response = env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, R.PAYMENTS))
    assert response.status_code == 409 and response.json() == {"error": "ALREADY_RELEASED"} and env.backends.named("workflow_event") == []
    env.backends.fail["sim_get"] = UpstreamError(502, "UPSTREAM_ERROR")
    assert env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, R.PAYMENTS)).status_code == 409
    assert env.backends.named("workflow_event") == []


def test_only_payments_operations_can_raise_it(env):
    hub_released(env)
    for role in (R.EXAMINER, R.COMPLIANCE, R.AUDITOR, R.RM, R.HEAD, R.TEAM_LEAD):
        assert env.client.post(f"/api/payments/{INSTRUCTION}/manual-release", headers=auth(env, role)).status_code == 403
    assert env.backends.named("pay_manual_release") == [] and env.backends.named("workflow_event") == []
