"""What each gate covers and how the workflow knows it (interfaces 7.1; Details section 6): the evidence hash the workflow opens a gate with, the decisions it expects and the audience the
token must carry. Pure functions over stored data: the workflow computes the hash itself and compares a signed token with it, so the approval service's gate row is never the authority.

| Gate | Decisions (audience) | Evidence hash covers |
|---|---|---|
| G1 compliant | ``approve`` (workflow) | the presentation digest: documents and the examiner's finding decisions (all rejected or none raised) |
| G1 refusal | ``refuse`` (notice) | SHA-256 of the canonical refusal package built ONLY from the approved findings |
| G2 | ``approve`` or ``refer_to_HSA`` (workflow) | the board memo digest (memo, sequence check, deviations) |
| HSA | ``endorsed`` or ``rejected`` (workflow) | the referral digest; the ruling token covers exactly it, or (when the signer sent the reference) it plus the ruling and ``hsa_reference`` (``hsa_ruling_digest``); the reference is always mandatory in the ``hsa_ruling`` event and is bound to the ruling by the workflow's own record digest |
| G3 | ``release`` (hold-release) | the hold digest core banking publishes |
| G4 | ``approve`` (payment) | the payment hub's ``g4_evidence_hash`` (instruction hash and fee-quote id) |
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Sequence

from tfdemo_common.approval import GATE_ROLE
from tfdemo_common.hashing import evidence_hash
from tfdemo_common.tipping_off import find_terms

REFUSAL_SCHEMA = "refusal-package-v1"
DISPOSITION = "held_pending_presenter_instructions"           # UCP 600 Art. 16(c)
GATE_DECISIONS: Mapping[str, Mapping[str, str]] = {
    "G1": {"approve": "workflow", "refuse": "notice"}, "G2": {"approve": "workflow", "refer_to_HSA": "workflow"},
    "HSA": {"endorsed": "workflow", "rejected": "workflow"}, "G3": {"release": "hold-release"}, "G4": {"approve": "payment"},
}


class RestrictedContent(Exception):
    """A string that would leave the bank in a refusal package carries a restricted term. Nothing is sent and nothing is redacted: the case goes to the manual queue."""


def hsa_ruling_digest(gate_evidence_hash: str, ruling: str, hsa_reference: str) -> str:
    """Evidence hash of an HSA ruling token: the referral digest, the ruling and the reference. Identical to ``approval_service.service.hsa_ruling_digest`` (a golden vector pins both)."""
    return evidence_hash({"gate_evidence_hash": gate_evidence_hash.lower(), "hsa_reference": hsa_reference.strip(), "ruling": ruling})


def gate_role(gate: str) -> str:
    return GATE_ROLE[gate]


# ------------------------------------------------------------------------------------------------ G1
def approved_findings(findings: Sequence[Mapping[str, Any]], decisions: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The findings the examiner approved (``accept``, or ``edit`` with the edited wording), in the order of the proposal. A rejected finding is dropped; an undecided one is not approved."""
    out = []
    for f in findings:
        d = decisions.get(str(f["finding_id"]))
        if d is None or d["action"] == "reject":
            continue
        text = (d.get("edited_text") if d["action"] == "edit" and d.get("edited_text") else f.get("notice_text")) or f.get("category", "")
        out.append({**f, "action": d["action"], "final_text": str(text)})
    return out


def undecided(findings: Sequence[Mapping[str, Any]], decisions: Mapping[str, Mapping[str, Any]]) -> list[str]:
    return [str(f["finding_id"]) for f in findings if str(f["finding_id"]) not in decisions]


def build_refusal_package(*, presentation_ref: str, credit_ref: str, presentation_date: str, issue_by: datetime, approved: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The refusal package (``refusal-package-v1``, the allow-list schema of the intake): built only from approved findings, every string checked with the multilingual tipping-off filter."""
    items = []
    for f in approved:
        cite = (f.get("ucp_citation") or {}) if (f.get("ucp_citation") or {}).get("clause") else (f.get("isbp_citation") or f.get("ucp_citation") or {})
        clause = f"{cite.get('source', '')} {cite.get('clause', '')}".strip() or "UCP600"
        docs = list(f.get("document_ids") or [])
        items.append({"code": str(f["finding_id"])[:48], "category": str(f.get("category") or "other")[:48], "description": str(f["final_text"])[:1000], "clause": clause[:200],
                      "document_ref": str(docs[0])[:64] if docs else presentation_ref})
    package = {"schema_version": REFUSAL_SCHEMA, "refusal_id": f"RF-{presentation_ref}"[:64], "presentation_ref": presentation_ref, "credit_ref": credit_ref, "presentation_date": presentation_date,
               "discrepancies": items, "document_disposition": DISPOSITION, "issue_by": issue_by.isoformat()}
    strings = [package["credit_ref"], package["refusal_id"], package["presentation_ref"]] + [v for i in items for v in i.values()]
    if any(find_terms(s, strict_gates=True) for s in strings):
        raise RestrictedContent()
    return package


def g1_plan(*, presentation_ref: str, credit_ref: str, presentation_date: str, issue_by: datetime, findings: Sequence[Mapping[str, Any]], decisions: Mapping[str, Mapping[str, Any]],
            document_ids: Sequence[str], examination_step: str) -> dict[str, Any]:
    """The G1 gate as it must be opened: ``{outcome, allowed, aud, evidence_hash, package?}``. Raises ``RestrictedContent`` when the refusal package would carry restricted wording."""
    approved = approved_findings(findings, decisions)
    if approved:
        package = build_refusal_package(presentation_ref=presentation_ref, credit_ref=credit_ref, presentation_date=presentation_date, issue_by=issue_by, approved=approved)
        return {"outcome": "refusal", "allowed": ["refuse"], "aud": "notice", "evidence_hash": evidence_hash(package), "package": package, "approved_ids": [str(f["finding_id"]) for f in approved]}
    digest = evidence_hash({"kind": "compliant_signoff", "presentation_ref": presentation_ref, "examination_step": examination_step, "documents": sorted(str(d) for d in document_ids),
                            "findings": sorted((str(f["finding_id"]), decisions[str(f["finding_id"])]["action"]) for f in findings if str(f["finding_id"]) in decisions)})
    return {"outcome": "compliant", "allowed": ["approve"], "aud": "workflow", "evidence_hash": digest, "package": None, "approved_ids": []}


# ------------------------------------------------------------------------------------------------ G2 and HSA
def memo_digest(presentation_ref: str, proposal: Mapping[str, Any]) -> str:
    """The board memo digest: what the ShariaBoard member read when deciding (memo, sequence check and deviations of the proposal; never the usage or the run id)."""
    out = proposal["output"]
    return evidence_hash({"presentation_ref": presentation_ref, "step_id": proposal["step_id"], "memo": out.get("memo"), "sequence_check": out.get("sequence_check"),
                          "deviations": sorted(str(d.get("deviation_id")) for d in out.get("deviations", []))})


def referral_digest(presentation_ref: str, g2_evidence_hash: str, deviation_ids: Sequence[str]) -> str:
    return evidence_hash({"kind": "hsa_referral", "presentation_ref": presentation_ref, "memo_digest": g2_evidence_hash.lower(), "deviation_ids": sorted(deviation_ids)})
