"""Role projections of a case (interfaces section 6.4) and the server-side pre-checks of gate signing (interfaces section 18).

``rm_view`` is the only thing a relationship manager ever receives about a presentation: the reference and a neutral status (``tfdemo_common.tipping_off``). ``case_view`` builds the view of every
other persona from the sections that persona may see (``roles.SECTION_ROLES``); a section the caller's roles do not list is not even loaded. The signing pre-checks here give the SPA a fast
refusal with the same reason codes as the approval service; they never replace it: the approval service and the acting systems decide again from the verified tokens.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, Mapping

from tfdemo_common.calendar import CalendarCoverageError
from tfdemo_common.fx import SYNTHETIC_LABEL, UnknownCurrency
from tfdemo_common.tipping_off import rm_projection

from . import roles as R
from .repository import TERMINAL_STATES, Reads, to_date


def is_rm_only(roles: Iterable[str]) -> bool:
    """The restricted audience: an RM token never receives anything but the neutral projection, even if a second role were ever attached to it."""
    return R.RM in set(roles)


def rm_view(case: Mapping[str, Any]) -> dict[str, str]:
    return rm_projection(case["presentation_ref"], case["state"], hold=case["hold"], stopped=case["stopped"], manual_queue=case["manual_queue"])


def can_see(section: str, roles: Iterable[str]) -> bool:
    return bool(set(R.SECTION_ROLES[section]) & set(roles))


def latest_decisions(decisions: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    latest: dict[str, Mapping[str, Any]] = {}
    for d in decisions:                                   # ordered by decided_at ascending: the last row of a finding wins
        latest[d["finding_id"]] = d
    return latest


def sod_block(gate: str, caller_oid: str, tokens: Iterable[Mapping[str, Any]], decisions: Iterable[Mapping[str, Any]]) -> str | None:
    """A reason code when ``caller_oid`` may not sign ``gate`` of this presentation, else ``None`` (all comparisons by ``oid``, never UPN)."""
    caller = caller_oid.lower()
    signed = [t for t in tokens]
    if gate == "G1":
        if any(d["action"] == "edit" and str(d["editor_oid"]).lower() == caller for d in decisions):
            return "SELF_APPROVAL"                        # the editor of a finding cannot sign G1: ANY edit row of the caller on ANY finding of the case counts, not just the latest decision (approval-service repository.py, workflow casedata.editor_oids)
    elif gate == "G3":
        if any(t["gate"] == "G2" and t["approver_oid"] == caller for t in signed):
            return "SAME_PERSON_G2_G3"
    elif gate == "G2":
        if any(t["gate"] == "G3" and t["approver_oid"] == caller for t in signed):
            return "SAME_PERSON_G2_G3"
    elif gate == "G4":
        if any(t["approver_oid"] == caller for t in signed):
            return "PRIOR_SIGNER"                        # G4 approver is not any earlier signer of the presentation
    return None


def banking_day(db: Reads, case: Mapping[str, Any], today: date) -> dict[str, Any]:
    """Banking day number of today for the case (day 0 = presentation day) and the banking days left to ``issue_by``; ``None`` when the calendar does not cover the dates."""
    out: dict[str, Any] = {"banking_day": None, "banking_days_to_issue_by": None}
    pday = to_date(case["presentation_date"])
    calendar = db.calendar(case["place"]) if pday else None
    if calendar is None or pday is None:
        return out
    try:
        out["banking_day"] = calendar.banking_days_since(pday, today)
        issue = case.get("issue_by")
        if issue:
            due = calendar.local_date(datetime.fromisoformat(issue.replace("Z", "+00:00")))
            out["banking_days_to_issue_by"] = calendar.banking_days_since(today, due) if due >= today else -calendar.banking_days_since(due, today)
    except (CalendarCoverageError, ValueError):
        pass
    return out


def usd_equivalent(db: Reads, case: Mapping[str, Any]) -> dict[str, Any]:
    fx = db.fx()
    limit = Decimal(db.settings().get("G4_LIMIT_USD", "100000"))
    try:
        usd = fx.to_usd(case["amount"], case["currency"])
        return {"amount": str(usd), "currency": "USD", "label": SYNTHETIC_LABEL, "limit_usd": str(limit), "requires_g4": fx.requires_g4(case["amount"], case["currency"], limit)}
    except (UnknownCurrency, ValueError, TypeError):
        return {"amount": None, "currency": "USD", "label": SYNTHETIC_LABEL, "limit_usd": str(limit), "requires_g4": None}


AGENT_PREFIX = "tf-"          # the workflow stores a proposal under the Foundry agent name ("tf-examination"); the kill switch and the role table use the short name ("examination")


def agent_key(name: Any) -> str:
    """The short agent name (``examination``) of either form: ``tf-examination`` as ``tf.agent_proposal.agent_name`` holds it, or ``examination``. Anything else is returned unchanged."""
    text = str(name or "")
    return text[len(AGENT_PREFIX):] if text.startswith(AGENT_PREFIX) else text


def _proposal(proposals: Iterable[Mapping[str, Any]], agent: str) -> Mapping[str, Any] | None:
    """The latest proposal of one agent; ``agent`` may be given in either form (``examination`` or ``tf-examination``), and so may the stored name."""
    wanted = agent_key(agent)
    found = [p for p in proposals if agent_key(p["agent"]) == wanted]
    return found[-1] if found else None


def merged_findings(proposals: list[Mapping[str, Any]], decisions: list[Mapping[str, Any]], caller_oid: str) -> list[dict[str, Any]]:
    exam = _proposal(proposals, "examination")
    decisions = list(decisions)
    latest = latest_decisions(decisions)
    me = caller_oid.lower()
    out = []
    for f in (exam or {}).get("output", {}).get("findings", []) or []:
        d = latest.get(f.get("finding_id"))
        edits = [x for x in decisions if x["finding_id"] == f.get("finding_id") and x["action"] == "edit"]        # every edit row of this finding, not only the latest decision
        out.append({
            "finding_id": f.get("finding_id"), "category": f.get("category"), "severity": f.get("severity"), "requirement": f.get("requirement"), "observed": f.get("observed"),
            "reasoning": f.get("reasoning"), "ucp_citation": f.get("ucp_citation"), "isbp_citation": f.get("isbp_citation"), "other_citations": f.get("other_citations") or [],
            "confidence": f.get("confidence"), "notice_text": f.get("notice_text"), "examiner_hint": f.get("examiner_hint"), "document_ids": f.get("document_ids") or [],
            "decision": None if d is None else {"action": d["action"], "reason_code": d["reason_code"], "edited_text": d["edited_text"], "decided_at": d["decided_at"], "editor_upn": d["editor_upn"]},
            "edited_by_me": any(str(x["editor_oid"]).lower() == me for x in edits),
            "needs_second_examiner": bool(edits),            # RJ-12: an edited finding is approved at G1 by another Examiner (the team lead holds Examiner)
        })
    return out


def review_fields_from_docs(listing: Mapping[str, Any], labels: Mapping[tuple[str, str], str]) -> list[dict[str, Any]]:
    """The review screen's fields from the document service's ``review-fields`` answer, in the workbench's own shape (flat list in document order; one row per field)."""
    out: list[dict[str, Any]] = []
    for doc in listing.get("documents") or []:
        doc_id, doc_type = str(doc.get("document_id", "")).lower(), doc.get("document_type") or None
        for f in doc.get("fields") or []:
            present = bool(f.get("present", True))
            box = f.get("bbox") or None
            out.append({
                "field_row_id": str(f.get("extracted_field_id", "")).lower(), "document_id": doc_id, "document_type": doc_type, "field_id": f.get("field_id"),
                "label": labels.get((f.get("field_id"), doc_type), f.get("field_id")), "page": f.get("page") or None, "present": present, "absent": not present,
                "value": f.get("value") if present else None, "original": f.get("original_text") or None, "translation": f.get("translation") or None,
                "transliteration": f.get("transliteration") or None, "value_type": f.get("value_type") or None, "currency": f.get("currency") or None, "unit": f.get("unit") or None,
                "calendar": f.get("calendar") or None, "bbox": box if isinstance(box, list) and len(box) == 4 else None, "confidence": f.get("confidence"),
                "reason_codes": [c for c in str(f.get("reason_codes") or "").split(",") if c], "review_status": f.get("review_status", "pending"),
                "low_confidence": bool(f.get("low_confidence")), "review_count": int(f.get("review_count") or 0),
            })
    return out


def reopen_links(gates: Iterable[Mapping[str, Any]], events: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Re-opened gates by gate id, from the journal entries the workflow wrote when it re-opened a gate (``gate_opened`` with ``reopened``, ``reason``, ``previous_gate_id`` and ``reopen_no``) and
    the gates table (what became of the previous gate: ``expired`` once approval-service closed it). A signature on the previous gate is never accepted; the new gate has its own deadline."""
    by_id = {g["gate_id"]: g for g in gates}
    out: dict[str, dict[str, Any]] = {}
    for e in events:
        d = e.get("detail") or {}
        if e.get("event_type") != "gate_opened" or d.get("reopened") is not True:
            continue
        gate_id, previous_id = str(d.get("gate_id") or "").lower(), str(d.get("previous_gate_id") or "").lower()
        previous = by_id.get(previous_id)
        out[gate_id] = {"gate": d.get("gate"), "reopen_no": d.get("reopen_no") if isinstance(d.get("reopen_no"), int) else None, "reason": str(d.get("reason") or "")[:48] or None, "reopened_at": e.get("at"),
                        "previous_gate_id": previous_id or None, "previous_status": previous["status"] if previous else None, "previous_deadline": previous["deadline"] if previous else None,
                        "previous_closed_at": previous["closed_at"] if previous else None}
    return out


def case_view(db: Reads, roles: Iterable[str], caller_oid: str, case: Mapping[str, Any], today: date) -> dict[str, Any]:
    """The projection of one case for a non-RM persona. Sections the roles may not see are omitted entirely."""
    roles = set(roles)
    ref = case["presentation_ref"]
    view: dict[str, Any] = {k: case[k] for k in ("presentation_ref", "credit_ref", "presentation_date", "place", "amount", "currency", "state", "supervisor_risk", "state_since", "issue_by", "handoff_target_by")}
    view["terminal"] = case["state"] in TERMINAL_STATES
    if can_see("overlays", roles):
        view["overlays"] = {"hold": case["hold"], "stopped": case["stopped"], "manual_queue": case["manual_queue"]}
    if can_see("clocks", roles):
        view["clocks"] = db.clocks(ref)
        view.update(banking_day(db, case, today))
    view["usd_equivalent"] = usd_equivalent(db, case)

    tokens = db.tokens(ref)
    decisions = db.finding_decisions(ref)
    proposals = db.proposals(ref) if any(can_see(s, roles) for s in ("findings", "memo", "compliance", "payment")) else []

    gates = []
    open_gates = db.gates(ref, open_only=True)
    links = reopen_links(db.gates(ref), db.events(ref)) if open_gates else {}
    for g in open_gates:
        mine = R.GATE_ROLE.get(g["gate"]) in roles
        block = sod_block(g["gate"], caller_oid, tokens, decisions) if mine else None
        gates.append({"gate": g["gate"], "gate_id": g["gate_id"], "required_role": g["required_role"], "opened_at": g["opened_at"], "deadline": g["deadline"], "evidence_hash": g["evidence_hash"],
                      "can_sign": mine and block is None, "blocked_reason": block, "reopen": links.get(g["gate_id"])})
    view["open_gates"] = gates

    if can_see("documents", roles):
        docs = db.documents(ref)
        view["documents"] = docs
        fields = db.fields(ref)
        view["review"] = {"total": len(fields), "reviewed": sum(1 for f in fields if f["review_status"] != "pending"), "pending": sum(1 for f in fields if f["review_status"] == "pending")}
    if can_see("findings", roles):
        view["findings"] = merged_findings(proposals, decisions, caller_oid)
    if can_see("memo", roles):
        sharia = _proposal(proposals, "sharia")
        view["memo"] = None if sharia is None else {"agent_version": sharia["agent_version"], "created_at": sharia["created_at"], **_pick(sharia["output"], ("status", "sequence_check", "goods_classification", "structure_observations", "deviations", "sharia_flags", "memo", "questions_for_board"))}
    if can_see("compliance", roles):
        screening = _proposal(proposals, "screening")
        view["compliance"] = None if screening is None else {"agent_version": screening["agent_version"], "created_at": screening["created_at"], **_pick(screening["output"], ("screening_status", "screening_moment", "run", "engine_results", "tbml_flags", "edd_routing", "actions", "compliance_explanation", "uncertainties"))}
    if can_see("signers", roles):
        view["signers"] = [{k: t[k] for k in ("gate", "decision", "approver_upn", "role", "signed_at")} for t in tokens]
    if can_see("payment", roles):
        release = _proposal(proposals, "release")
        view["payment"] = None if release is None else {"created_at": release["created_at"], **_pick(release["output"], ("preconditions", "instruction", "fee_quote_id", "submission", "conflicts"))}
    return view


def _pick(source: Mapping[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    return {k: source.get(k) for k in keys}
