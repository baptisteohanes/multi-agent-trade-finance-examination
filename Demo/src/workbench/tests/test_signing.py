"""Gate signing: step-up, role per gate, segregation of duties (G1 maker-checker, G2/G3, G4), the forwarded user token, HSA parking and ruling, and the workflow events."""

from __future__ import annotations

import json
import uuid

import pytest

import support
from workbench_api import roles as R
from workbench_api.backends import UpstreamError

DOC = str(uuid.uuid4())
FINDINGS = {"status": "completed", "findings": [{"finding_id": "F1", "category": "amount", "severity": "major", "requirement": "r", "observed": "o", "reasoning": "x", "ucp_citation": None, "isbp_citation": None,
                                                 "other_citations": [], "confidence": 0.9, "notice_text": "n", "examiner_hint": "h", "document_ids": [DOC]}]}


def sign(env, ref, gate, role, *, who=None, body=None, auth_time_ago=10):
    token = env.tokens.user(role, who=who, auth_time_ago=auth_time_ago)
    response = env.client.post(f"/api/presentations/{ref}/gates/{gate}/sign", headers=support.bearer(token), json=body or {})
    return response, token


def open_gate(env, gate, ref="PRS-1", state="AWAITING_DECISIONS"):
    if not env.db.conn.execute("SELECT 1 FROM wf.presentation WHERE presentation_ref = ?", (ref,)).fetchone():
        env.db.case(ref, state)
    return env.db.gate(ref, gate)


GATE_CASES = [
    ("G1", R.EXAMINER, "approve", "g1_decision", {}),
    ("G1", R.EXAMINER, "refuse", "g1_decision", {}),
    ("G2", R.SHARIA, "approve", "g2_decision", {"outcome": "approve"}),
    ("G2", R.SHARIA, "refer_to_HSA", "g2_decision", {"outcome": "refer_to_HSA"}),
    ("G3", R.COMPLIANCE, "release", "g3_release", {}),
    ("G4", R.APPROVER2, "approve", "g4_decision", {}),
]


@pytest.mark.parametrize("gate,role,decision,event,extra", GATE_CASES)
def test_signing_goes_to_the_approval_service_with_the_users_token_then_raises_the_event(env, gate, role, decision, event, extra):
    gid = open_gate(env, gate)
    token_id = str(uuid.uuid4())
    env.backends.responses["approval_sign"] = {"token_id": token_id}
    response, user_token = sign(env, "PRS-1", gate, role, body={"gate_id": gid, "decision": decision})
    assert response.status_code == 200, response.text
    assert response.json()["token_id"] == token_id and response.json()["event"] == event
    (args, kwargs), = env.backends.named("approval_sign")
    # review condition: the body names the gate, the decision and the gate id only; the signer is whoever the forwarded token says
    assert args[0] == {"presentation_ref": "PRS-1", "gate": gate, "decision": decision, "gate_id": gid}
    assert kwargs["user_token"] == user_token
    assert not any("oid" in k or "upn" in k or "approver" in k for k in args[0])
    (eargs, _), = env.backends.named("workflow_event")
    assert eargs == ("PRS-1", event, {"token_id": token_id, **extra})


def test_hsa_ruling_needs_a_reference_and_sends_ruling_and_reference(env):
    gid = open_gate(env, "HSA", state="AWAITING_HSA_RULING")
    missing, _ = sign(env, "PRS-1", "HSA", R.SHARIA, body={"gate_id": gid, "decision": "endorsed"})
    assert missing.status_code == 422 and missing.json() == {"error": "HSA_REFERENCE_REQUIRED"} and env.backends.calls == []
    token_id = str(uuid.uuid4())
    env.backends.responses["approval_sign"] = {"token_id": token_id}
    ok, _ = sign(env, "PRS-1", "HSA", R.SHARIA, body={"gate_id": gid, "decision": "rejected", "hsa_reference": "HSA/2026/17"})
    assert ok.status_code == 200
    (eargs, _), = env.backends.named("workflow_event")
    assert eargs == ("PRS-1", "hsa_ruling", {"token_id": token_id, "ruling": "rejected", "hsa_reference": "HSA/2026/17"})
    (args, _), = env.backends.named("approval_sign")
    assert "hsa_reference" not in args[0]


def test_hsa_reference_is_refused_on_other_gates(env):
    gid = open_gate(env, "G2")
    response, _ = sign(env, "PRS-1", "G2", R.SHARIA, body={"gate_id": gid, "decision": "approve", "hsa_reference": "X"})
    assert response.status_code == 422 and env.backends.calls == []


def test_g3_offers_release_only_and_g2_two_outcomes(env):
    gid3, gid2 = open_gate(env, "G3"), open_gate(env, "G2")
    for gate, role, gid, bad in (("G3", R.COMPLIANCE, gid3, "keep_hold"), ("G3", R.COMPLIANCE, gid3, "approve"), ("G2", R.SHARIA, gid2, "release"), ("G2", R.SHARIA, gid2, "reject")):
        response, _ = sign(env, "PRS-1", gate, role, body={"gate_id": gid, "decision": bad})
        assert response.status_code == 422 and response.json() == {"error": "INVALID_DECISION"}
    assert env.backends.calls == []


def test_step_up_is_enforced_before_anything_is_called(env):
    gid = open_gate(env, "G1")
    for ago in (400, 3600, None):
        response, _ = sign(env, "PRS-1", "G1", R.EXAMINER, body={"gate_id": gid, "decision": "approve"}, auth_time_ago=ago)
        assert response.status_code == 403 and response.json() == {"error": "STALE_AUTH"}
    assert env.backends.calls == []


@pytest.mark.parametrize("gate,right,wrongs", [("G1", R.EXAMINER, [R.SHARIA, R.COMPLIANCE, R.APPROVER2, R.TRADEOPS, R.HEAD]), ("G2", R.SHARIA, [R.EXAMINER, R.COMPLIANCE, R.APPROVER2]),
                                               ("HSA", R.SHARIA, [R.EXAMINER, R.TEAM_LEAD]), ("G3", R.COMPLIANCE, [R.SHARIA, R.EXAMINER, R.APPROVER2, R.HEAD]), ("G4", R.APPROVER2, [R.EXAMINER, R.COMPLIANCE, R.SHARIA, R.HEAD])])
def test_each_gate_is_signed_by_its_own_role_only(env, gate, right, wrongs):
    gid = open_gate(env, gate)
    for role in wrongs:
        response, _ = sign(env, "PRS-1", gate, role, body={"gate_id": gid, "decision": "approve"})
        assert response.status_code == 403 and response.json() == {"error": "ROLE_NOT_ALLOWED"}
    assert env.backends.calls == []


def test_the_team_lead_signs_g1_through_the_examiner_role_and_not_as_a_checker_of_their_own_edit(env):
    gid = open_gate(env, "G1")
    env.db.proposal("PRS-1", "tf-examination", FINDINGS)
    env.db.finding_decision("PRS-1", "F1", "edit", "examiner-a")
    own, _ = sign(env, "PRS-1", "G1", R.EXAMINER, who="examiner-a", body={"gate_id": gid, "decision": "refuse"})
    assert own.status_code == 403 and own.json() == {"error": "SELF_APPROVAL"} and env.backends.named("approval_sign") == []
    lead, _ = sign(env, "PRS-1", "G1", R.TEAM_LEAD, who="lead", body={"gate_id": gid, "decision": "refuse"})
    assert lead.status_code == 403                                               # the lead's token must hold Examiner, not only ExamTeamLead
    both = env.tokens.user(R.TEAM_LEAD, R.EXAMINER, who="lead")
    ok = env.client.post("/api/presentations/PRS-1/gates/G1/sign", headers=support.bearer(both), json={"gate_id": gid, "decision": "refuse"})
    assert ok.status_code == 200 and len(env.backends.named("approval_sign")) == 1


def test_a_later_accept_of_an_edited_finding_by_another_examiner_does_not_clear_the_editor(env):
    gid = open_gate(env, "G1")
    env.db.finding_decision("PRS-1", "F1", "edit", "examiner-a", at="2026-11-19 10:30:00.000")
    env.db.finding_decision("PRS-1", "F1", "accept", "examiner-b", at="2026-11-19 10:40:00.000")      # the latest decision is another examiner's accept; the approval service still counts ANY edit ever (B1)
    refused, _ = sign(env, "PRS-1", "G1", R.EXAMINER, who="examiner-a", body={"gate_id": gid, "decision": "approve"})
    assert refused.status_code == 403 and refused.json() == {"error": "SELF_APPROVAL"} and env.backends.named("approval_sign") == []
    ok, _ = sign(env, "PRS-1", "G1", R.EXAMINER, who="examiner-b", body={"gate_id": gid, "decision": "approve"})        # the one who only accepted is not the maker
    assert ok.status_code == 200


def test_an_edit_of_any_finding_of_the_case_blocks_the_editor_whatever_is_decided_later(env):
    gid = open_gate(env, "G1")
    env.db.finding_decision("PRS-1", "F1", "edit", "examiner-a", at="2026-11-19 10:30:00.000")
    env.db.finding_decision("PRS-1", "F1", "reject", "examiner-a", at="2026-11-19 10:35:00.000")      # the editor's own later reject does not undo the edit either
    env.db.finding_decision("PRS-1", "F2", "accept", "examiner-b", at="2026-11-19 10:40:00.000")
    refused, _ = sign(env, "PRS-1", "G1", R.EXAMINER, who="examiner-a", body={"gate_id": gid, "decision": "refuse"})
    assert refused.status_code == 403 and refused.json() == {"error": "SELF_APPROVAL"} and env.backends.named("approval_sign") == []


def test_sod_block_compares_oids_case_insensitively_over_every_edit_row():
    from workbench_api import cases
    rows = [{"finding_id": "F1", "action": "edit", "editor_oid": "AAAA-1"}, {"finding_id": "F1", "action": "accept", "editor_oid": "bbbb-2"}]
    assert cases.sod_block("G1", "aaaa-1", [], rows) == "SELF_APPROVAL" and cases.sod_block("G1", "AAAA-1", [], rows) == "SELF_APPROVAL"
    assert cases.sod_block("G1", "bbbb-2", [], rows) is None


def test_the_same_person_cannot_sign_g2_and_g3(env):
    open_gate(env, "G2")
    gid3 = env.db.gate("PRS-1", "G3")
    env.db.token("PRS-1", "G2", "person")
    response, _ = sign(env, "PRS-1", "G3", R.COMPLIANCE, who="person", body={"gate_id": gid3, "decision": "release"})
    assert response.status_code == 403 and response.json() == {"error": "SAME_PERSON_G2_G3"} and env.backends.named("approval_sign") == []
    other, _ = sign(env, "PRS-1", "G3", R.COMPLIANCE, who="someone-else", body={"gate_id": gid3, "decision": "release"})
    assert other.status_code == 200


def test_g4_approver_is_not_any_earlier_signer(env):
    open_gate(env, "G1")
    gid4 = env.db.gate("PRS-1", "G4")
    env.db.token("PRS-1", "G1", "examiner-a")
    env.db.token("PRS-1", "G2", "sharia-a")
    env.db.token("PRS-1", "G3", "compliance-a")
    for who in ("examiner-a", "sharia-a", "compliance-a"):            # holding the SecondApprover role in addition (the optional -GrantExtraRole toggle) does not help
        response, _ = sign(env, "PRS-1", "G4", R.APPROVER2, who=who, body={"gate_id": gid4, "decision": "approve"})
        assert response.status_code == 403 and response.json() == {"error": "PRIOR_SIGNER"}
    assert env.backends.named("approval_sign") == []
    fresh, _ = sign(env, "PRS-1", "G4", R.APPROVER2, who="approver-b", body={"gate_id": gid4, "decision": "approve"})
    assert fresh.status_code == 200


def test_sod_comparison_is_by_oid_not_by_upn(env):
    open_gate(env, "G1")
    gid4 = env.db.gate("PRS-1", "G4")
    env.db.token("PRS-1", "G1", "examiner-a")
    # same person under another UPN: the token carries the same oid
    token = env.tokens.user(R.APPROVER2, who="examiner-a", upn="renamed.person@example.test")
    response = env.client.post("/api/presentations/PRS-1/gates/G4/sign", headers=support.bearer(token), json={"gate_id": gid4, "decision": "approve"})
    assert response.status_code == 403 and response.json() == {"error": "PRIOR_SIGNER"}
    # a different person that happens to share the UPN of the earlier signer is not blocked
    other = env.tokens.user(R.APPROVER2, who="approver-z", upn="examiner-a@example.test")
    assert env.client.post("/api/presentations/PRS-1/gates/G4/sign", headers=support.bearer(other), json={"gate_id": gid4, "decision": "approve"}).status_code == 200


def test_refusals_of_the_approval_service_are_relayed_with_their_reason(env):
    gid = open_gate(env, "G2")
    for code in ("SELF_APPROVAL", "STALE_AUTH", "SAME_PERSON_G2_G3", "PRIOR_SIGNER", "GATE_NOT_OPEN"):
        env.backends.fail["approval_sign"] = UpstreamError(403, code)
        response, _ = sign(env, "PRS-1", "G2", R.SHARIA, body={"gate_id": gid, "decision": "approve"})
        assert response.status_code == 403 and response.json() == {"error": code}
        assert env.backends.named("workflow_event") == []                  # no event without a stored signature


def test_no_open_gate_and_a_changed_gate_are_conflicts(env):
    env.db.case("PRS-1")
    response, _ = sign(env, "PRS-1", "G2", R.SHARIA, body={"gate_id": str(uuid.uuid4()), "decision": "approve"})
    assert response.status_code == 409 and response.json() == {"error": "NO_OPEN_GATE"}
    open_gate(env, "G2")
    stale, _ = sign(env, "PRS-1", "G2", R.SHARIA, body={"gate_id": str(uuid.uuid4()), "decision": "approve"})
    assert stale.status_code == 409 and stale.json() == {"error": "GATE_CHANGED"} and env.backends.calls == []
    closed = env.db.gate("PRS-1", "G3", status="signed")
    done, _ = sign(env, "PRS-1", "G3", R.COMPLIANCE, body={"gate_id": closed, "decision": "release"})
    assert done.status_code == 409 and done.json() == {"error": "NO_OPEN_GATE"}


def test_unknown_case_and_malformed_bodies(env):
    nothing, _ = sign(env, "PRS-404", "G2", R.SHARIA, body={"gate_id": str(uuid.uuid4()), "decision": "approve"})
    assert nothing.status_code == 404
    gid = open_gate(env, "G2")
    for body in ({}, {"gate_id": "x", "decision": "approve"}, {"gate_id": gid, "decision": "approve", "approver_oid": str(uuid.uuid4())}, {"gate_id": gid, "decision": "approve", "role": "ShariaBoard"}):
        assert sign(env, "PRS-1", "G2", R.SHARIA, body=body)[0].status_code == 422
    assert env.backends.calls == []


def test_a_signed_decision_whose_event_failed_can_be_raised_again_without_a_new_signature(env):
    gid = open_gate(env, "G2")
    token_id = str(uuid.uuid4())
    env.backends.responses["approval_sign"] = {"token_id": token_id}
    env.backends.fail["workflow_event"] = UpstreamError(502, "UPSTREAM_UNAVAILABLE")
    failed, _ = sign(env, "PRS-1", "G2", R.SHARIA, who="sharia-a", body={"gate_id": gid, "decision": "approve"})
    assert failed.status_code == 502 and failed.json()["error"] == "EVENT_NOT_RAISED" and failed.json()["token_id"] == token_id
    env.db.put("apr.v_token_public", token_id=token_id, gate_id=gid, presentation_ref="PRS-1", gate="G2", aud="workflow", decision="approve", approver_oid=support.oid_for("sharia-a"),
               approver_upn="sharia-a@example.test", role=R.SHARIA, signed_at="2026-11-19 10:00:00.000")            # what the approval service stored
    env.backends.fail.clear()
    again, _ = sign(env, "PRS-1", "G2", R.SHARIA, who="sharia-a", body={"gate_id": gid, "decision": "approve", "token_id": token_id})
    assert again.status_code == 200 and len(env.backends.named("approval_sign")) == 1 and len(env.backends.named("workflow_event")) == 2
    foreign, _ = sign(env, "PRS-1", "G2", R.SHARIA, who="sharia-b", body={"gate_id": gid, "decision": "approve", "token_id": token_id})
    assert foreign.status_code == 403 and foreign.json() == {"error": "TOKEN_NOT_YOURS"}
    wrong_decision, _ = sign(env, "PRS-1", "G2", R.SHARIA, who="sharia-a", body={"gate_id": gid, "decision": "refer_to_HSA", "token_id": token_id})
    assert wrong_decision.status_code == 403
    unknown, _ = sign(env, "PRS-1", "G2", R.SHARIA, who="sharia-a", body={"gate_id": gid, "decision": "approve", "token_id": str(uuid.uuid4())})
    assert unknown.status_code == 403


def test_a_malformed_approval_answer_is_not_trusted(env):
    gid = open_gate(env, "G2")
    env.backends.responses["approval_sign"] = {"token_id": "not-a-guid"}
    response, _ = sign(env, "PRS-1", "G2", R.SHARIA, body={"gate_id": gid, "decision": "approve"})
    assert response.status_code == 502 and env.backends.named("workflow_event") == []


def test_the_workflow_refusing_the_event_is_reported_with_the_token(env):
    gid = open_gate(env, "G3")
    env.backends.responses["approval_sign"] = {"token_id": (tid := str(uuid.uuid4()))}
    env.backends.fail["workflow_event"] = UpstreamError(409, "WRONG_STATE")
    response, _ = sign(env, "PRS-1", "G3", R.COMPLIANCE, body={"gate_id": gid, "decision": "release"})
    assert response.status_code == 409 and response.json()["error"] == "EVENT_NOT_RAISED" and response.json()["upstream"] == "WRONG_STATE" and response.json()["token_id"] == tid


def test_a_refused_event_is_logged_with_the_upstream_status_and_code(env, caplog):
    """HP-1: the workbench answered EVENT_NOT_RAISED and logged nothing about the upstream refusal, so UNKNOWN_KID was invisible in the telemetry."""
    gid = open_gate(env, "G1")
    env.backends.responses["approval_sign"] = {"token_id": (tid := str(uuid.uuid4()))}
    env.backends.fail["workflow_event"] = UpstreamError(403, "UNKNOWN_KID")
    caplog.set_level("INFO")
    response, _ = sign(env, "PRS-1", "G1", R.EXAMINER, body={"gate_id": gid, "decision": "approve"})
    assert response.status_code == 403 and response.json()["upstream"] == "UNKNOWN_KID"
    logged = [r for r in caplog.records if r.getMessage() == "gate_event_not_raised"]
    assert len(logged) == 1 and logged[0].levelname == "WARNING"
    assert logged[0].fields == {"presentation_ref": "PRS-1", "gate": "G1", "event_name": "g1_decision", "token_id": tid, "upstream_status": 403, "upstream": "UNKNOWN_KID"}


def test_the_auditor_and_the_rm_can_never_sign(env):
    gid = open_gate(env, "G2")
    for role in (R.AUDITOR, R.RM, R.HEAD):
        response, _ = sign(env, "PRS-1", "G2", role, body={"gate_id": gid, "decision": "approve"})
        assert response.status_code == 403
    assert env.backends.calls == []


def test_log_lines_do_not_carry_the_token(env, caplog):
    gid = open_gate(env, "G2")
    caplog.set_level("INFO")
    response, token = sign(env, "PRS-1", "G2", R.SHARIA, body={"gate_id": gid, "decision": "approve"})
    assert response.status_code == 200
    assert token not in caplog.text and "Bearer" not in caplog.text
