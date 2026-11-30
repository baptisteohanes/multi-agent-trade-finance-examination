"""Focused unit tests of ``services/gatelogic.py``: what each gate covers, the refusal package and the digests the workflow compares signed tokens with (pure functions over stored data)."""

from __future__ import annotations

import copy
from datetime import datetime, timezone

import pytest

from tf_workflow.services import gatelogic
from tfdemo_common.hashing import evidence_hash
from tfdemo_common.tipping_off import find_terms

ISSUE_BY = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)


def finding(fid="F-1", *, category="dates_and_periods", notice="The presentation was made after the period allowed by the credit.", docs=("D-2",), ucp=("UCP600", "Art. 14(c)"), isbp=None):
    return {"finding_id": fid, "category": category, "notice_text": notice, "document_ids": list(docs),
            "ucp_citation": {"source": ucp[0], "clause": ucp[1], "passage_id": "UCP600-14c"} if ucp else {}, "isbp_citation": ({"source": isbp[0], "clause": isbp[1]} if isbp else {})}


def decision(action="accept", edited=None):
    return {"action": action, "edited_text": edited}


def plan(findings, decisions, **kw):
    return gatelogic.g1_plan(presentation_ref="PRS-1", credit_ref="LC-1", presentation_date="2026-11-20", issue_by=ISSUE_BY, findings=findings, decisions=decisions,
                             document_ids=kw.pop("document_ids", ["D-2", "D-1"]), examination_step=kw.pop("examination_step", "STEP-EXM-01"))


# ------------------------------------------------------------------------------------------------ the table of decisions and audiences
def test_each_gate_offers_exactly_its_decisions_with_the_audience_of_the_token():
    assert gatelogic.GATE_DECISIONS == {
        "G1": {"approve": "workflow", "refuse": "notice"}, "G2": {"approve": "workflow", "refer_to_HSA": "workflow"}, "HSA": {"endorsed": "workflow", "rejected": "workflow"},
        "G3": {"release": "hold-release"}, "G4": {"approve": "payment"},
    }


def test_the_role_of_a_gate_is_the_one_the_approval_library_holds():
    assert [gatelogic.gate_role(g) for g in ("G1", "G2", "HSA", "G3", "G4")] == ["Examiner", "ShariaBoard", "ShariaBoard", "Compliance.Officer", "SecondApprover"]
    with pytest.raises(KeyError):
        gatelogic.gate_role("G9")


# ------------------------------------------------------------------------------------------------ findings and decisions
def test_approved_findings_keep_the_order_of_the_proposal_and_drop_rejected_and_undecided_ones():
    fs = [finding("F-1"), finding("F-2"), finding("F-3"), finding("F-4")]
    out = gatelogic.approved_findings(fs, {"F-1": decision("accept"), "F-2": decision("reject"), "F-4": decision("edit", "Edited wording.")})
    assert [f["finding_id"] for f in out] == ["F-1", "F-4"]
    assert out[0]["final_text"] == fs[0]["notice_text"] and out[0]["action"] == "accept"
    assert out[1]["final_text"] == "Edited wording." and out[1]["action"] == "edit"


def test_an_edit_without_text_falls_back_to_the_proposed_notice_and_then_to_the_category():
    assert gatelogic.approved_findings([finding()], {"F-1": decision("edit", "")})[0]["final_text"] == finding()["notice_text"]
    assert gatelogic.approved_findings([finding(notice="")], {"F-1": decision("accept")})[0]["final_text"] == "dates_and_periods"


def test_undecided_lists_the_findings_the_examiner_has_not_decided_yet():
    fs = [finding("F-1"), finding("F-2"), finding("F-3")]
    assert gatelogic.undecided(fs, {"F-2": decision()}) == ["F-1", "F-3"] and gatelogic.undecided(fs, {f["finding_id"]: decision() for f in fs}) == [] and gatelogic.undecided([], {}) == []


# ------------------------------------------------------------------------------------------------ the refusal package
def test_the_refusal_package_is_built_only_from_approved_findings_in_the_allow_list_shape():
    approved = gatelogic.approved_findings([finding("F-1", docs=("D-2", "D-3"), isbp=("ISBP821", "A14"))], {"F-1": decision()})
    package = gatelogic.build_refusal_package(presentation_ref="PRS-1", credit_ref="LC-1", presentation_date="2026-11-20", issue_by=ISSUE_BY, approved=approved)
    assert set(package) == {"schema_version", "refusal_id", "presentation_ref", "credit_ref", "presentation_date", "discrepancies", "document_disposition", "issue_by"}
    assert package["schema_version"] == "refusal-package-v1" and package["refusal_id"] == "RF-PRS-1" and package["document_disposition"] == "held_pending_presenter_instructions"
    assert package["issue_by"] == "2026-11-27T13:00:00+00:00"
    assert package["discrepancies"] == [{"code": "F-1", "category": "dates_and_periods", "description": finding()["notice_text"], "clause": "UCP600 Art. 14(c)", "document_ref": "D-2"}]


def test_the_clause_falls_back_to_isbp_and_then_to_ucp600_and_the_document_to_the_presentation():
    isbp_only = gatelogic.approved_findings([finding(ucp=None, isbp=("ISBP821", "A14"), docs=())], {"F-1": decision()})
    item = gatelogic.build_refusal_package(presentation_ref="PRS-1", credit_ref="LC-1", presentation_date="2026-11-20", issue_by=ISSUE_BY, approved=isbp_only)["discrepancies"][0]
    assert item["clause"] == "ISBP821 A14" and item["document_ref"] == "PRS-1"
    nothing = gatelogic.approved_findings([finding(ucp=None, isbp=None)], {"F-1": decision()})
    assert gatelogic.build_refusal_package(presentation_ref="PRS-1", credit_ref="LC-1", presentation_date="2026-11-20", issue_by=ISSUE_BY, approved=nothing)["discrepancies"][0]["clause"] == "UCP600"


def test_long_strings_are_cut_to_the_limits_of_the_intake():
    long = gatelogic.approved_findings([finding("F-" + "9" * 80, category="c" * 90, notice="n" * 2000)], {"F-" + "9" * 80: decision()})
    item = gatelogic.build_refusal_package(presentation_ref="PRS-1", credit_ref="LC-1", presentation_date="2026-11-20", issue_by=ISSUE_BY, approved=long)["discrepancies"][0]
    assert len(item["code"]) == 48 and len(item["category"]) == 48 and len(item["description"]) == 1000


def test_a_restricted_term_anywhere_in_the_package_blocks_it_and_nothing_is_redacted():
    assert find_terms("The beneficiary is under sanctions screening", strict_gates=True)
    for bad in ({"notice": "The beneficiary is under sanctions screening."}, {"category": "sanctions screening"}):
        approved = gatelogic.approved_findings([finding(**bad)], {"F-1": decision()})
        with pytest.raises(gatelogic.RestrictedContent):
            gatelogic.build_refusal_package(presentation_ref="PRS-1", credit_ref="LC-1", presentation_date="2026-11-20", issue_by=ISSUE_BY, approved=approved)
    edited = gatelogic.approved_findings([finding()], {"F-1": decision("edit", "A hold was placed on the funds.")})
    with pytest.raises(gatelogic.RestrictedContent):
        gatelogic.build_refusal_package(presentation_ref="PRS-1", credit_ref="LC-1", presentation_date="2026-11-20", issue_by=ISSUE_BY, approved=edited)


def test_the_package_is_deterministic_so_its_digest_is_the_evidence_hash_of_the_refusal_gate():
    fs, ds = [finding("F-1"), finding("F-2", category="document_missing")], {"F-1": decision(), "F-2": decision()}
    a, b = plan(fs, ds), plan(copy.deepcopy(fs), copy.deepcopy(ds))
    assert a["evidence_hash"] == b["evidence_hash"] == evidence_hash(a["package"]) and len(a["evidence_hash"]) == 64


# ------------------------------------------------------------------------------------------------ G1 plan
def test_g1_with_approved_findings_is_a_refusal_gate_for_the_notice_audience():
    p = plan([finding("F-1"), finding("F-2")], {"F-1": decision(), "F-2": decision("reject")})
    assert (p["outcome"], p["allowed"], p["aud"]) == ("refusal", ["refuse"], "notice") and p["approved_ids"] == ["F-1"] and p["package"]["discrepancies"][0]["code"] == "F-1"


def test_g1_with_no_finding_or_only_rejected_ones_is_a_compliant_sign_off_for_the_workflow_audience():
    for fs, ds in (([], {}), ([finding()], {"F-1": decision("reject")})):
        p = plan(fs, ds)
        assert (p["outcome"], p["allowed"], p["aud"], p["package"], p["approved_ids"]) == ("compliant", ["approve"], "workflow", None, [])


def test_the_compliant_digest_covers_the_documents_the_examination_step_and_the_decisions_and_nothing_else():
    base = plan([finding()], {"F-1": decision("reject")})["evidence_hash"]
    assert plan([finding()], {"F-1": decision("reject")}, document_ids=["D-1", "D-2"])["evidence_hash"] == base                                    # the order of documents does not matter
    assert plan([finding()], {"F-1": decision("reject")}, document_ids=["D-2", "D-1"])["evidence_hash"] == base
    assert plan([finding()], {"F-1": decision("reject")}, document_ids=["D-1"])["evidence_hash"] != base
    assert plan([finding()], {"F-1": decision("reject")}, examination_step="STEP-EXM-02")["evidence_hash"] != base
    assert plan([finding("F-1"), finding("F-2")], {"F-1": decision("reject")})["evidence_hash"] == base                                          # an undecided finding is not in the digest (G1 never opens with one) ...
    assert plan([finding("F-1"), finding("F-2")], {"F-1": decision("reject"), "F-2": decision("reject")})["evidence_hash"] != base              # ... a decided one is


def test_a_changed_decision_changes_the_refusal_digest():
    one = plan([finding()], {"F-1": decision()})["evidence_hash"]
    assert plan([finding()], {"F-1": decision("edit", "The credit had expired when the documents were presented.")})["evidence_hash"] != one


def test_g1_raises_restricted_content_for_a_package_that_cannot_leave_the_bank():
    with pytest.raises(gatelogic.RestrictedContent):
        plan([finding(notice="The beneficiary is under sanctions screening.")], {"F-1": decision()})


# ------------------------------------------------------------------------------------------------ G2 and HSA digests
PROPOSAL = {"step_id": "STEP-SHA-01", "output": {"memo": {"sections": ["a"]}, "sequence_check": {"result": "passed"}, "deviations": [{"deviation_id": "DV-2"}, {"deviation_id": "DV-1"}], "usage": {"tokens": 5}}}


def test_the_memo_digest_covers_the_memo_the_sequence_check_and_the_deviations_but_never_the_usage_or_run():
    base = gatelogic.memo_digest("PRS-1", PROPOSAL)
    other = copy.deepcopy(PROPOSAL)
    other["output"]["usage"] = {"tokens": 9000}
    other["output"]["deviations"].reverse()
    assert gatelogic.memo_digest("PRS-1", other) == base                                                       # the order of deviations and the usage do not matter
    for mutate in (lambda p: p["output"].update(memo={"sections": ["b"]}), lambda p: p["output"].update(sequence_check={"result": "failed"}),
                   lambda p: p["output"]["deviations"].append({"deviation_id": "DV-3"}), lambda p: p.update(step_id="STEP-SHA-02")):
        changed = copy.deepcopy(PROPOSAL)
        mutate(changed)
        assert gatelogic.memo_digest("PRS-1", changed) != base
    assert gatelogic.memo_digest("PRS-2", PROPOSAL) != base


def test_the_referral_digest_binds_the_presentation_the_memo_digest_and_the_deviations_in_any_order():
    base = gatelogic.referral_digest("PRS-1", "A" * 64, ["DV-2", "DV-1"])
    assert gatelogic.referral_digest("PRS-1", "a" * 64, ["DV-1", "DV-2"]) == base                              # case of the hash and the order of the deviations are folded
    assert gatelogic.referral_digest("PRS-1", "b" * 64, ["DV-1", "DV-2"]) != base and gatelogic.referral_digest("PRS-2", "a" * 64, ["DV-1", "DV-2"]) != base
    assert gatelogic.referral_digest("PRS-1", "a" * 64, ["DV-1"]) != base


def test_the_hsa_ruling_digest_binds_the_ruling_and_the_reference_and_is_pinned_by_a_golden_vector():
    gate_hash = "a" * 64
    ruling = gatelogic.hsa_ruling_digest(gate_hash, "endorsed", "HSA-2026-04")
    assert ruling == gatelogic.hsa_ruling_digest(gate_hash.upper(), "endorsed", "  HSA-2026-04 ")             # the hash is lower-cased and the reference stripped
    assert ruling != gatelogic.hsa_ruling_digest(gate_hash, "rejected", "HSA-2026-04") and ruling != gatelogic.hsa_ruling_digest(gate_hash, "endorsed", "HSA-2026-05")
    assert ruling == evidence_hash({"gate_evidence_hash": gate_hash, "hsa_reference": "HSA-2026-04", "ruling": "endorsed"})
