"""Case reads: the role projections (interfaces section 6.4) and the tipping-off sweep of every route the relationship manager can reach (WF-5)."""

from __future__ import annotations

import json
import re
import uuid

import pytest

import support
from tfdemo_common.tipping_off import find_terms
from workbench_api import roles as R
from workbench_api.routes import ROUTES

NEUTRAL = {"In review", "Settled", "Discrepancies notified", "Closed"}
DOC = str(uuid.uuid4())

EXAM_OUTPUT = {"status": "completed", "findings": [
    {"finding_id": "F1", "category": "amount", "severity": "major", "requirement": "UCP 600 18(b)", "observed": "Invoice amount exceeds the credit", "reasoning": "r", "ucp_citation": {"source": "UCP", "clause": "18(b)", "passage_id": "P1"},
     "isbp_citation": {"source": "ISBP", "clause": "C1", "passage_id": "P2"}, "other_citations": [], "confidence": 0.9, "notice_text": "n", "examiner_hint": "h", "document_ids": [DOC]}], "citation_check": {"runs": 1, "all_valid": True, "findings_removed": 0}}
SHARIA_OUTPUT = {"status": "completed", "sequence_check": {"result": "passed", "rule_set_version": "1", "failed_or_incomplete_rules": []}, "memo": {"template_version": "1", "title": "Memo", "sections": [{"heading": "A", "body_markdown": "text"}]}}
SCREENING_OUTPUT = {"screening_status": "potential_match", "engine_results": [{"entity_ref": "E1", "result": "potential_match", "score": 0.91}], "compliance_explanation": "sanctions list potential match on a party"}
RELEASE_OUTPUT = {"preconditions": {"state_cleared": True}, "instruction": {"creditor_agent_bic": "TESTAEXX"}, "fee_quote_id": "FQ-1", "submission": {"submitted": False}}


def seed(env) -> None:
    db = env.db
    db.case("PRS-1", "UNDER_EXAMINATION", hold=1)
    db.document("PRS-1", DOC)
    db.proposal("PRS-1", "tf-examination", EXAM_OUTPUT)
    db.proposal("PRS-1", "tf-sharia", SHARIA_OUTPUT)
    db.proposal("PRS-1", "tf-screening", SCREENING_OUTPUT)
    db.proposal("PRS-1", "tf-release", RELEASE_OUTPUT)
    db.gate("PRS-1", "G1")
    db.token("PRS-1", "G1", "earlier-examiner")
    db.clock("PRS-1", "escalation_2", "2026-11-20 05:00:00.000", "2026-11-20 05:00:01.000")


def get(env, path: str, *roles: str, **kw):
    return env.client.get(path, headers=support.bearer(env.tokens.user(*roles, **kw)))


@pytest.mark.parametrize("state,expected", [
    ("RECEIVED", "In review"), ("EXTRACTED", "In review"), ("UNDER_EXAMINATION", "In review"), ("AWAITING_DECISIONS", "In review"), ("AWAITING_HSA_RULING", "In review"), ("CLEARED", "In review"),
    ("RELEASED", "Settled"), ("REFUSED", "Discrepancies notified"), ("CLOSED_NO_RELEASE", "Closed"), ("SEALED", "Closed"),
])
def test_rm_sees_the_neutral_status_only(env, state, expected):
    env.db.case("PRS-9", state)
    body = get(env, "/api/presentations/PRS-9", R.RM).json()
    assert body == {"presentation_ref": "PRS-9", "status": expected}


@pytest.mark.parametrize("overlay", [{"hold": 1}, {"stopped": 1}, {"manual": 1}])
def test_every_overlay_reads_in_review_for_the_rm(env, overlay):
    env.db.case("PRS-9", "RELEASED", **overlay)
    assert get(env, "/api/presentations/PRS-9", R.RM).json()["status"] == "In review"
    assert get(env, "/api/presentations", R.RM).json() == {"presentations": [{"presentation_ref": "PRS-9", "status": "In review"}]}


def test_rm_list_and_detail_have_no_other_fields_and_no_counts(env):
    seed(env)
    env.db.case("PRS-2", "SEALED")
    listing = get(env, "/api/presentations", R.RM).json()
    assert set(listing) == {"presentations"}
    assert all(set(p) == {"presentation_ref", "status"} for p in listing["presentations"]) and {p["status"] for p in listing["presentations"]} <= NEUTRAL
    assert set(get(env, "/api/presentations/PRS-1", R.RM).json()) == {"presentation_ref", "status"}
    me = get(env, "/api/me", R.RM).json()
    assert me["roles"] == [R.RM] and me["capabilities"] == ["cases"]


def test_a_second_role_never_widens_the_rm_projection(env):
    seed(env)
    body = get(env, "/api/presentations/PRS-1", R.RM, R.AUDITOR).json()
    assert set(body) == {"presentation_ref", "status"}
    assert all(set(p) == {"presentation_ref", "status"} for p in get(env, "/api/presentations", R.RM, R.AUDITOR).json()["presentations"])


def test_rm_notice_feed_is_filtered_even_if_a_row_leaks_wording(env):
    rm = support.oid_for(R.RM)
    env.db.case("PRS-1")
    env.db.notice(rm, "PRS-1", R.RM, subject="Sanctions screening hold on case", body="Potential match; G3 release pending AML review")
    env.db.notice(rm, "PRS-1", R.COMPLIANCE)                        # not addressed to the RM's role: never returned
    feed = get(env, "/api/notices", R.RM).json()["notices"]
    assert all(find_terms(json.dumps(n), strict_gates=True) == frozenset() for n in feed), feed
    assert all(n["recipient_role"] == R.RM for n in feed)


def test_unknown_case_is_a_generic_404_for_the_rm(env):
    for ref in ("PRS-404", "bad ref", "x" * 40):
        response = env.client.get(f"/api/presentations/{ref}", headers=support.bearer(env.tokens.user(R.RM)))
        assert response.status_code == 404 and response.json() == {"error": "NOT_FOUND"}


SAMPLE = {"ref": "PRS-1", "document_id": DOC, "page": "1", "field_id": DOC, "finding_id": "F1", "agent": "extraction", "instruction_id": "PAY-1", "list_name": "SYN-LIST"}


def concrete(path: str) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: SAMPLE[m.group(1)], path.replace("**", "credits"))


def test_tipping_off_sweep_over_every_route_for_the_rm(env):
    """S9: every response, error body, header value and count the RM can obtain on any route is free of restricted terms, whatever the case holds."""
    seed(env)
    env.db.notice(support.oid_for(R.RM), "PRS-1", R.RM, subject="Case update", body="Case PRS-1 is in review")
    env.db.journal("PRS-1", [("hold_placed", "wf")])
    token = support.bearer(env.tokens.user(R.RM))
    reachable = 0
    for spec in ROUTES:
        response = env.client.request(spec.method, concrete(spec.path), headers=token, **({"json": {}} if spec.method in ("POST", "PUT") else {}))
        text = response.text + " ".join(f"{k}: {v}" for k, v in response.headers.items() if k.lower() not in ("content-security-policy", "permissions-policy"))
        assert find_terms(text, strict_gates=True) == frozenset(), (spec.method, spec.path, response.status_code, find_terms(text, strict_gates=True))
        if R.RM in spec.roles:
            reachable += 1
            assert response.status_code == 200, (spec.path, response.text)
        else:
            assert response.status_code == 403 and response.json() == {"error": "ROLE_NOT_ALLOWED"}
    assert reachable == 5            # me, notices, system status, list, detail
    assert env.backends.named("workflow_event") == [] and env.backends.named("approval_sign") == []
    for spec in ROUTES:
        if R.RM in spec.roles:
            pass


def test_rm_reachable_routes_are_exactly_the_neutral_ones():
    assert {s.path for s in ROUTES if R.RM in s.roles} == {"/api/me", "/api/notices", "/api/system/status", "/api/presentations", "/api/presentations/{ref}"}


# ---------------------------------------------------------------------- the other personas
def sections(env, role: str) -> set[str]:
    return set(get(env, "/api/presentations/PRS-1", role).json())


def test_role_projection_sections(env):
    seed(env)
    optional = {"documents", "review", "findings", "memo", "compliance", "signers", "payment"}
    expect = {R.TRADEOPS: {"documents", "review"}, R.EXAMINER: {"documents", "review", "findings"}, R.TEAM_LEAD: {"documents", "review", "findings"}, R.HEAD: {"documents", "review", "findings", "memo", "signers", "payment"},
              R.SHARIA: {"memo", "signers"}, R.COMPLIANCE: {"compliance", "signers"}, R.APPROVER2: {"signers", "payment"}, R.PAYMENTS: {"payment"},
              R.AUDITOR: {"documents", "review", "findings", "memo", "compliance", "signers", "payment"}, R.MODEL_OWNER: set()}
    for role, wanted in expect.items():
        assert sections(env, role) & optional == wanted, role


def test_screening_detail_reaches_only_compliance_and_the_auditor(env):
    seed(env)
    for role in R.ALL_PERSONAS:
        text = get(env, "/api/presentations/PRS-1", role).text
        assert ("potential_match" in text) == (role in (R.COMPLIANCE, R.AUDITOR)), role


def test_signed_tokens_never_expose_the_jws_or_nonce(env):
    seed(env)
    text = get(env, "/api/presentations/PRS-1", R.AUDITOR).text + get(env, "/api/replay/PRS-1", R.AUDITOR).text
    assert "token_jws" not in text and "nonce" not in text


def test_usd_equivalent_uses_the_exact_g4_limit(env):
    env.db.case("PRS-A", amount="367250.00", currency="AED")
    env.db.case("PRS-B", amount="367250.01", currency="AED")
    env.db.case("PRS-C", amount="100000.00", currency="USD")
    env.db.case("PRS-D", amount="1.00", currency="XXX")
    a, b, c, d = (get(env, f"/api/presentations/PRS-{x}", R.PAYMENTS).json()["usd_equivalent"] for x in "ABCD")
    assert (a["requires_g4"], b["requires_g4"], c["requires_g4"], d["requires_g4"]) == (False, True, False, None)
    assert a["amount"] == "100000.00" and a["label"] == "synthetic, not a market rate" and a["limit_usd"] == "100000"


def test_banking_day_and_days_to_issue_by_use_the_calendar(env):
    env.db.case("PRS-1", presentation_date="2026-11-18", issue_by="2026-11-25 13:00:00.000")
    body = get(env, "/api/presentations/PRS-1", R.HEAD).json()
    # support.NOW = 2027-01-15 UTC: far past the dates, so the count is a real banking-day count, not a demo clock
    assert isinstance(body["banking_day"], int) and body["banking_day"] > 5 and body["banking_days_to_issue_by"] < 0


def test_open_gate_flags_follow_role_and_signer_history(env):
    seed(env)
    g4 = env.db.gate("PRS-1", "G4")
    ok = {g["gate"]: g for g in get(env, "/api/presentations/PRS-1", R.APPROVER2).json()["open_gates"]}
    assert ok["G4"]["can_sign"] is True and ok["G4"]["gate_id"] == g4 and ok["G1"]["can_sign"] is False
    env.db.token("PRS-1", "G2", R.APPROVER2)                                    # the same person already signed G2
    blocked = {g["gate"]: g for g in get(env, "/api/presentations/PRS-1", R.APPROVER2).json()["open_gates"]}
    assert blocked["G4"]["can_sign"] is False and blocked["G4"]["blocked_reason"] == "PRIOR_SIGNER"


def test_every_section_is_read_from_the_proposals_the_workflow_stores_under_the_tf_names(env):
    """Regression (CS22 HP-1): the workflow stores ``tf.agent_proposal.agent_name`` as ``tf-examination`` and so on; the case view looked for ``examination`` and showed no finding, so G1 never opened."""
    seed(env)
    examiner = get(env, "/api/presentations/PRS-1", R.EXAMINER).json()
    assert [f["finding_id"] for f in examiner["findings"]] == ["F1"] and examiner["findings"][0]["decision"] is None
    auditor = get(env, "/api/presentations/PRS-1", R.AUDITOR).json()
    assert auditor["memo"]["memo"]["title"] == "Memo" and auditor["compliance"]["screening_status"] == "potential_match"
    assert auditor["payment"]["fee_quote_id"] == "FQ-1" and [f["finding_id"] for f in auditor["findings"]] == ["F1"]


def test_both_agent_name_forms_resolve_to_the_same_proposal(env):
    from workbench_api import cases
    rows = [{"agent": "tf-examination", "n": 1}, {"agent": "tf-sharia", "n": 2}, {"agent": "examination", "n": 3}, {"agent": "tf-examination", "n": 4}]
    for asked in ("examination", "tf-examination"):
        assert cases._proposal(rows, asked)["n"] == 4                      # the latest of either form
    assert cases._proposal(rows, "sharia")["n"] == 2 and cases._proposal(rows, "tf-sharia")["n"] == 2
    assert cases._proposal(rows, "release") is None and cases._proposal([], "tf-examination") is None
    assert cases.agent_key("tf-examination") == "examination" and cases.agent_key("examination") == "examination" and cases.agent_key(None) == ""


def test_an_examiner_sees_the_finding_a_tf_examination_proposal_holds_and_can_decide_it(env):
    """The finding reaches the examiner's view, the decision is recorded against it and the merged view shows the decision (the path the HP-1 run could not take)."""
    env.db.case("PRS-1", "AWAITING_DECISIONS")
    env.db.proposal("PRS-1", "tf-examination", EXAM_OUTPUT)
    body = get(env, "/api/presentations/PRS-1", R.EXAMINER, who="examiner-1").json()
    assert [f["finding_id"] for f in body["findings"]] == ["F1"]
    token = env.tokens.user(R.EXAMINER, who="examiner-1")
    response = env.client.put("/api/presentations/PRS-1/findings/F1", headers=support.bearer(token), json={"action": "accept"})
    assert response.status_code == 200, response.text
    (args, kwargs), = env.backends.named("workflow_finding_decision")
    assert args == ("PRS-1", "F1", {"action": "accept"}) and kwargs == {"user_token": token}
    env.db.finding_decision("PRS-1", "F1", "accept", "examiner-1")             # the workflow records it; the merged view then shows it
    decided = get(env, "/api/presentations/PRS-1", R.EXAMINER, who="examiner-1").json()["findings"][0]
    assert decided["decision"]["action"] == "accept"


def test_findings_show_the_second_examiner_requirement_after_an_edit(env):
    seed(env)
    env.db.finding_decision("PRS-1", "F1", "edit", "maker")
    mine = get(env, "/api/presentations/PRS-1", R.EXAMINER, who="maker").json()["findings"][0]
    other = get(env, "/api/presentations/PRS-1", R.EXAMINER, who="checker").json()["findings"][0]
    assert mine["needs_second_examiner"] and mine["edited_by_me"] and other["needs_second_examiner"] and not other["edited_by_me"]


def test_the_editor_stays_the_editor_in_the_view_after_another_examiners_later_decision(env):
    seed(env)
    env.db.finding_decision("PRS-1", "F1", "edit", "maker", at="2026-11-19 10:30:00.000")
    env.db.finding_decision("PRS-1", "F1", "accept", "checker", at="2026-11-19 10:40:00.000")
    mine = get(env, "/api/presentations/PRS-1", R.EXAMINER, who="maker").json()["findings"][0]
    other = get(env, "/api/presentations/PRS-1", R.EXAMINER, who="checker").json()["findings"][0]
    assert mine["decision"]["action"] == "accept" and mine["needs_second_examiner"] and mine["edited_by_me"]        # the same rule as the signing check: any edit ever
    assert other["needs_second_examiner"] and not other["edited_by_me"]


def test_list_awaiting_me_and_overlay_visibility(env):
    seed(env)
    env.db.case("PRS-2")
    env.db.gate("PRS-2", "G3")
    own = get(env, "/api/presentations?awaiting=me", R.EXAMINER).json()["presentations"]
    assert [p["presentation_ref"] for p in own] == ["PRS-1"] and own[0]["awaiting_my_signature"] == ["G1"]
    assert get(env, "/api/presentations?awaiting=me", R.COMPLIANCE).json()["presentations"][0]["presentation_ref"] == "PRS-2"
    assert get(env, "/api/presentations?awaiting=me", R.PAYMENTS).json()["presentations"] == []


def test_every_non_rm_response_is_the_projection_not_the_row(env):
    seed(env)
    for role in (R.TRADEOPS, R.EXAMINER, R.AUDITOR):
        body = get(env, "/api/presentations/PRS-1", role).json()
        assert body["presentation_ref"] == "PRS-1" and "scenario_id" not in body and "recipient_oid" not in json.dumps(body)
