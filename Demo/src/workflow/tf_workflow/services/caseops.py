"""The business operations behind the Durable activities: envelopes, gates, holds, the refusal path, release, sealing and notices.

Each method is one unit of work an activity performs: it is idempotent where Durable can replay it, writes its workflow event and journal entry with its change, and returns a small JSON-able
result for the orchestrator. Business refusals come back as data (``{"status": "error", "error": CODE}``); only transient faults (network, 5xx) raise, so the retry policy applies to those
and never to a refusal. The orchestrator (deterministic, no I/O) decides what each result means.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from runtime import envelope as envelopes
from tfdemo_common.fx import FxTable
from tfdemo_common.hashing import evidence_hash
from tfdemo_common.sql import rows_as_dicts
from tfdemo_common.tipping_off import find_terms

from . import gatelogic, rules
from ..config import DEFAULT_G4_MAX_REOPENS
from .casedata import CaseData, parse_dt
from .clients import ApprovalClient, BankClient, BlobStore, ServiceError
from .db import Db
from .events import EventRecorder
from .gates import GateStore
from .notices import NoticeService
from .presentations import PresentationRepo

ESCALATION_ROLES = ["ExamTeamLead", "HeadTradeOps"]
REOPEN_SLACK = timedelta(seconds=60)          # clock skew allowed between the Durable timer that woke the orchestrator and this activity's own clock
CLOCK_KIND_NOTICE = {"issue_by": "breach", "handoff_target": "handoff", "freeze": "hold_clock", "eocn": "hold_clock"}
SEAL_OUTCOMES = ("RELEASED", "REFUSED", "CLOSED_NO_RELEASE")


class CaseOps:
    def __init__(self, *, db: Db, data: CaseData, gates: GateStore, presentations: PresentationRepo, events: EventRecorder, bank: BankClient, approvals: ApprovalClient, notices: NoticeService,
                 blobs: BlobStore | None, versions: Mapping[str, str] | None = None, clock: Callable[[], datetime] | None = None, g4_max_reopens: int = DEFAULT_G4_MAX_REOPENS) -> None:
        self._db, self._data, self._gates, self._presentations, self._events = db, data, gates, presentations, events
        self._bank, self._approvals, self._notices, self._blobs = bank, approvals, notices, blobs
        self._versions = dict(versions or {})
        self._g4_max_reopens = g4_max_reopens                      # TF_G4_MAX_REOPENS
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ envelopes (built from stored data only)
    def build_envelope(self, p: Mapping[str, Any]) -> dict[str, Any]:
        ref, agent, step = p["presentation_ref"], p["agent"], p["step_id"]
        pin = self._versions.get(agent, "")
        pres = self._data.presentation(ref)
        if pres is None:
            return {"unavailable": "PRESENTATION_NOT_FOUND"}
        if agent == "tf-examination":
            credit = self._data.credit_terms(pres["credit_ref"])
            fields = self._data.fields(ref)
            snapshot = self._data.latest_snapshot("rulebook")
            if credit is None:
                return {"unavailable": "CREDIT_NOT_FOUND"}
            if not fields:
                return {"unavailable": "NO_EXTRACTED_FIELDS"}
            if snapshot is None:
                return {"unavailable": "RULEBOOK_NOT_SEEDED"}
            try:
                calendar = self._data.calendar(pres["place"])
                pre = rules.compute_prechecks(calendar=calendar, presentation_date=pres["presentation_date"], credit=credit, fields=fields, transport_documents=self._data.transport_documents(fields))
            except Exception as exc:                                     # calendar not covering the dates, unreadable master data: the case goes to a person, not to a guess
                return {"unavailable": "PRECHECKS_UNAVAILABLE", "detail": type(exc).__name__}
            return {"envelope": envelopes.examination_envelope(ref, step, credit_ref=pres["credit_ref"], corpus_snapshot_id=snapshot, prechecks=pre, correction=p.get("correction"), agent_version_expected=pin)}
        if agent == "tf-sharia":
            snapshot = self._data.latest_snapshot("sharia")
            if snapshot is None:
                return {"unavailable": "SHARIA_CORPUS_NOT_SEEDED"}
            return {"envelope": envelopes.sharia_envelope(ref, step, corpus_snapshot_id=snapshot, correction=p.get("correction"), agent_version_expected=pin)}
        if agent == "tf-screening":
            fields = self._data.fields(ref)
            entities = rules.complete_goods_units(envelopes.screening_entities(fields), fields)       # unit and currency of the goods from the stored extraction (SC-5: the price band needs both)
            if not any(entities.values()):
                return {"unavailable": "NO_ENTITIES"}
            return {"envelope": envelopes.screening_envelope(ref, step, moment=p.get("moment", "presentation"), entities=entities, agent_version_expected=pin)}
        if agent == "tf-release":
            case = self._data.approved_case_row(ref)
            if case is None:
                return {"unavailable": "NO_APPROVED_CASE"}
            return {"envelope": envelopes.release_envelope(ref, step, settlement_ref=case["settlement_ref"] or f"STL-{ref}", agent_version_expected=pin)}
        if agent == "tf-supervisor":
            return {"envelope": envelopes.supervisor_envelope(ref, step, agent_version_expected=pin)}
        return {"unavailable": "UNKNOWN_AGENT"}

    def create_approved_case(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """Record the approved case at the CLEARED transition (sim-trade-finance owns ``tfs.approved_case``; nothing else writes it). The release agent, the payment hub and
        ``get_approved_case`` read it. The service recomputes the USD amount and the G4 requirement and verifies the gate tokens from the ledger itself; the workflow sends only what it holds."""
        ref = p["presentation_ref"]
        pres = self._data.presentation(ref)
        if pres is None:
            return {"status": "error", "error": "PRESENTATION_NOT_FOUND"}
        body = {"presentation_ref": ref, "credit_ref": pres["credit_ref"], "amount": format(pres["amount"], "f"), "currency": pres["currency"], "settlement_ref": f"STL-{ref}"}
        payee = rules.presentation_instructions(self._data.fields(ref))       # the presented settlement instruction (draft payee), untrusted text for the release agent; omitted when there is none
        if payee:
            body["instructions_presentation"] = payee
        reply = self._bank.create_approved_case(body)
        if reply.status in (200, 201):
            return {"status": "created" if reply.status == 201 else "exists", "settlement_ref": body["settlement_ref"]}
        return {"status": "error", "error": reply.code or f"HTTP_{reply.status}"}

    def case_facts(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """What the orchestrator needs to plan the case: the product and whether the payment needs a second approval (G4), from the stored amount and the synthetic FX table."""
        ref = p["presentation_ref"]
        pres = self._data.presentation(ref)
        credit = self._data.credit_terms(pres["credit_ref"]) if pres else None
        if pres is None or credit is None:
            return {"error": "CREDIT_NOT_FOUND"}
        case = self._data.approved_case_row(ref)
        limit = self._data.settings().get("G4_LIMIT_USD", "100000")
        fx = FxTable.from_rows(self._data.fx_rows())
        try:
            g4 = bool(case["g4_required"]) if case and case.get("g4_required") is not None else fx.requires_g4(pres["amount"], pres["currency"], limit)
        except Exception:
            return {"error": "CURRENCY_UNKNOWN"}
        return {"product": str(credit["product"]), "murabaha": credit["product"] == "murabaha", "g4_required": g4,
                "handoff_target_by": pres["handoff_target_by"].isoformat() if pres["handoff_target_by"] else None}

    # ------------------------------------------------------------------ gates
    def open_gate(self, p: Mapping[str, Any]) -> dict[str, Any]:
        ref, gate = p["presentation_ref"], p["gate"]
        pres = self._data.presentation(ref)
        plan = self._plan_gate(ref, gate, p, pres)
        if "error" in plan:
            return {"status": "error", "error": plan["error"]}
        deadline: datetime | None = plan["deadline"]
        reply = self._approvals.open_gate(ref, gate, plan["evidence_hash"], deadline=None if deadline is None else deadline.isoformat(), allowed=plan["allowed"])
        if not reply.ok:
            return {"status": "error", "error": reply.code or "GATE_NOT_OPENED"}
        gate_id = str(reply.body["gate_id"]).lower()
        reopen = p.get("reopen")
        self._gates.record_gate(ref, gate_id=gate_id, gate=gate, evidence_hash=plan["evidence_hash"], expected_aud=plan["aud"], allowed=plan["allowed"], outcome=plan.get("outcome"),
                                subject_ref=plan.get("subject_ref"), deadline=deadline, extra=reopen)
        self._notices.notify(ref, kind="gate_reopened" if reopen else "gate_opened", gate=gate, roles=[gatelogic.gate_role(gate)], deadline_at=deadline or pres["issue_by"])
        return {"status": "opened", "gate_id": gate_id, "gate": gate, "evidence_hash": plan["evidence_hash"], "outcome": plan.get("outcome"), "deadline": None if deadline is None else deadline.isoformat()}

    def reopen_g4(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """The fee quote behind the open G4 gate ran out before the second approver signed: obtain a fresh quote and open a NEW G4 gate (the previous one is cancelled, so a token signed on it
        is refused as ``GATE_NOT_OPEN``; approval-service closes its own copy of the expired gate when the new one is opened). The journal entry of the new gate says which gate it replaces,
        which re-open this is and why; SecondApprover gets a ``gate_reopened`` notice. Idempotent for a retried activity (a cancelled gate without a successor is simply opened again).

        Answers ``{"status": "opened", ...}``; ``{"status": "decided"}`` when a G4 token was already accepted (nothing to re-open: its event is on the way); ``{"status": "limit", "max": n}``
        when this would be re-open number ``n + 1`` of an automatic re-open (``TF_G4_MAX_REOPENS``; nothing is changed); ``{"status": "error", "error": CODE}`` otherwise (no G4 gate, the
        gate is not yet due, no fee quote, approval-service refusal): the orchestrator fails closed into the manual queue. ``manual_resume: true`` (a person with step-up asked for it from
        the manual queue) is not counted against the automatic limit; the number of such requests is bounded separately (``TF_MANUAL_RESUME_MAX``)."""
        ref = p["presentation_ref"]
        g4 = [g for g in self._gates.gates(ref) if g["gate"] == "G4"]
        if any(g["status"] == "decided" for g in g4):
            return {"status": "decided"}
        manual = bool(p.get("manual_resume"))
        if not manual and int(p.get("reopen_no") or 1) > self._g4_max_reopens:
            return {"status": "limit", "max": self._g4_max_reopens}
        current = next((g for g in reversed(g4) if g["status"] == "open"), None)
        if current is not None:
            due = current["deadline_at"]
            if due is not None and due > self._clock() + REOPEN_SLACK:
                return {"status": "error", "error": "G4_NOT_EXPIRED"}                    # re-opening a live gate would strand a signature that is still good
            self._gates.cancel_gate(current["gate_id"])
            previous = current["gate_id"]
        else:
            previous = next((g["gate_id"] for g in reversed(g4) if g["status"] == "cancelled"), None)
            if previous is None:
                return {"status": "error", "error": "NO_G4_GATE"}
        return self.open_gate({"presentation_ref": ref, "gate": "G4", "reopen": {"reopened": True, "reason": "manual_resume" if manual else "fee_quote_expired", "previous_gate_id": previous,
                                                                                  "reopen_no": int(p.get("reopen_no") or 1)}})

    def record_manual_resume(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """Journal what the orchestrator did with a ``manual_resume`` request (``outcome``: ``resumed`` or ``refused`` with a ``reason`` code) and, when nothing else is waiting for a person,
        take the manual-queue overlay off before the failed step runs again (a second failure puts it back with its own entry). The event type is ``manual_queue_entered`` with ``stage`` (the
        journal's event list is closed; the same pattern as ``manual_handoff_attested``). Idempotent for a replayed activity: the overlay is only changed when it is on."""
        ref, area, outcome = p["presentation_ref"], str(p.get("area") or ""), str(p["outcome"])
        stage = "resumed" if outcome == "resumed" else "resume_refused"
        detail = {"stage": stage, "area": area[:48], **({"reason": str(p["reason"])[:64]} if p.get("reason") else {}), **({"resume_no": int(p["resume_no"])} if p.get("resume_no") else {})}
        with self._db.tx() as cur:
            self._events.record(cur, ref, "manual_queue_entered", detail=detail)
        cleared = False
        if outcome == "resumed" and p.get("clear_overlay"):
            cleared = self._presentations.set_overlay(ref, "manual_queue", False, reason="manual_resume", event_type="manual_queue_entered", detail={"stage": "cleared", "area": area[:48]})
        return {"recorded": True, "overlay_cleared": cleared}

    def _plan_gate(self, ref: str, gate: str, p: Mapping[str, Any], pres: Mapping[str, Any]) -> dict[str, Any]:
        if gate == "G1":
            proposal = self._data.proposal(ref, "tf-examination")
            if proposal is None:
                return {"error": "NO_EXAMINATION"}
            findings = list(proposal["output"].get("findings", []))
            decisions = self._data.finding_decisions(ref)
            if gatelogic.undecided(findings, decisions):
                return {"error": "FINDINGS_UNDECIDED"}
            try:
                plan = gatelogic.g1_plan(presentation_ref=ref, credit_ref=pres["credit_ref"], presentation_date=pres["presentation_date"].isoformat(), issue_by=pres["issue_by"], findings=findings,
                                         decisions=decisions, document_ids=sorted({f["document_id"] for f in self._data.fields(ref)}), examination_step=proposal["step_id"])
            except gatelogic.RestrictedContent:
                return {"error": "REFUSAL_RESTRICTED_CONTENT"}
            return {**plan, "deadline": pres["issue_by"]}
        if gate == "G2":
            proposal = self._data.proposal(ref, "tf-sharia")
            if proposal is None:
                return {"error": "NO_SHARIA_MEMO"}
            return {"evidence_hash": gatelogic.memo_digest(ref, proposal), "allowed": ["approve", "refer_to_HSA"], "aud": "workflow", "deadline": pres["issue_by"]}
        if gate == "HSA":
            proposal = self._data.proposal(ref, "tf-sharia")
            g2 = next((g for g in self._gates.gates(ref) if g["gate"] == "G2" and g["status"] == "decided"), None)
            if proposal is None or g2 is None:
                return {"error": "NO_REFERRAL"}
            deviations = [str(d.get("deviation_id")) for d in proposal["output"].get("deviations", [])]
            return {"evidence_hash": gatelogic.referral_digest(ref, g2["evidence_hash"], deviations), "allowed": ["endorsed", "rejected"], "aud": "workflow", "deadline": pres["issue_by"]}
        if gate == "G3":
            holds = [h for h in self._bank.holds(ref) if h["status"] == "open" and h["hold_id"] == p.get("hold_id")]
            if not holds:
                return {"error": "HOLD_NOT_OPEN"}
            hold = holds[0]
            eocn = next((parse_dt(c["due_at"]) for c in hold.get("clocks", []) if c["clock_type"] == "eocn"), None)
            return {"evidence_hash": hold["evidence_hash"], "allowed": ["release"], "aud": "hold-release", "subject_ref": hold["hold_id"], "deadline": eocn}
        if gate == "G4":
            quote_id = self._fee_quote_id(ref)
            if not quote_id:
                return {"error": "FEE_QUOTE_UNAVAILABLE"}
            intent = self._bank.payment_intent(ref, quote_id)
            if not intent.ok:
                return {"error": intent.code or "NO_PAYMENT_INTENT"}
            return {"evidence_hash": intent.body["g4_evidence_hash"], "allowed": ["approve"], "aud": "payment", "subject_ref": quote_id, "deadline": parse_dt(intent.body["fee_quote_expires_at"])}
        return {"error": "UNKNOWN_GATE"}

    def _fee_quote_id(self, ref: str) -> str | None:
        """The fee quote the G4 approval binds: the unexpired quote of the presentation, else a new one from the trade-finance fee service (``POST /tf/fee-quotes``, callable by
        ``Svc.Workflow``; it reuses an unexpired quote and issues a fresh one once the last expired, which is what a re-opened G4 needs). A refusal or an error of that call (403, 5xx) answers
        ``None``: G4 is not opened and the case goes to the manual queue (fail closed)."""
        quote = self._data.latest_fee_quote(ref)
        if quote is not None and quote["expires_at"] > self._clock():
            return str(quote["fee_quote_id"])
        case = self._data.approved_case_row(ref)
        if case is None:
            return None
        reply = self._bank.fee_quote(ref, case["settlement_ref"] or f"STL-{ref}")
        return str(reply.body["fee_quote_id"]) if reply.ok and reply.body.get("fee_quote_id") else None

    # ------------------------------------------------------------------ holds (screening, G3)
    def sync_holds(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """Read the holds core banking reports, register new ones (event, HOLD overlay, the 24 h and 5-working-day clocks live from the match) and list the open ones."""
        ref = p["presentation_ref"]
        holds = self._bank.holds(ref)
        new, open_holds = [], []
        for h in holds:
            added = self._gates.add_hold_clocks(ref, h)
            if added:
                with self._db.tx() as cur:
                    self._events.record(cur, ref, "hold_placed", detail={"hold_id": h["hold_id"], "reason_code": h["reason_code"], "status": h["status"]})
                new.append(h["hold_id"])
            if h["status"] == "open":
                open_holds.append({"hold_id": h["hold_id"], "evidence_hash": h["evidence_hash"],
                                   "clocks": [{"name": f"{c['clock_type']}:{h['hold_id']}", "kind": "hold_" + c["clock_type"], "due_at": parse_dt(c["due_at"]).isoformat()} for c in h.get("clocks", [])]})
        self._presentations.set_overlay(ref, "hold", bool(open_holds), reason="open hold" if open_holds else "no open hold")
        return {"new": new, "open": open_holds, "any": bool(holds)}

    def release_hold(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """G3: hand the signed ``hold-release`` token to core banking, which verifies it itself (signature, audience, evidence, ledger, SoD, nonce). Release only by Compliance."""
        ref = p["presentation_ref"]
        token = self._gates.token(p.get("token_id"), ref)
        if token is None:
            return {"status": "error", "error": "TOKEN_NOT_IN_LEDGER"}
        hold = next((h for h in self._bank.holds(ref) if h["evidence_hash"] == str(token["evidence_hash"]).strip().lower()), None)
        if hold is None:
            return {"status": "error", "error": "HOLD_NOT_FOUND"}
        if hold["status"] == "released":
            return {"status": "released", "hold_id": hold["hold_id"], "already": True}
        reply = self._bank.release_hold(hold["hold_id"], token["token_jws"])
        if not reply.ok:
            return {"status": "error", "error": reply.code or "RELEASE_REFUSED", "hold_id": hold["hold_id"]}
        with self._db.tx() as cur:
            self._events.record(cur, ref, "hold_released", detail={"hold_id": hold["hold_id"], "token_id": str(token["token_id"]).lower()})
        remaining = [h for h in self._bank.holds(ref) if h["status"] == "open"]
        self._presentations.set_overlay(ref, "hold", bool(remaining), reason="hold released" if not remaining else "another hold is open")
        return {"status": "released", "hold_id": hold["hold_id"], "remaining": len(remaining)}

    # ------------------------------------------------------------------ the refusal path (G1 refusal, intake, issuance)
    def submit_refusal(self, p: Mapping[str, Any]) -> dict[str, Any]:
        ref = p["presentation_ref"]
        token = self._gates.token(p.get("token_id"), ref)
        pres = self._data.presentation(ref)
        proposal = self._data.proposal(ref, "tf-examination")
        if token is None or pres is None or proposal is None:
            return {"status": "error", "error": "NOTHING_TO_SUBMIT"}
        findings = list(proposal["output"].get("findings", []))
        approved = gatelogic.approved_findings(findings, self._data.finding_decisions(ref))
        try:
            package = gatelogic.build_refusal_package(presentation_ref=ref, credit_ref=pres["credit_ref"], presentation_date=pres["presentation_date"].isoformat(), issue_by=pres["issue_by"], approved=approved)
        except gatelogic.RestrictedContent:
            return {"status": "blocked", "error": "RESTRICTED_CONTENT"}                  # nothing leaves the bank; never redacted
        sha = evidence_hash(package)
        if sha != str(token["evidence_hash"]).strip().lower():
            return {"status": "error", "error": "PACKAGE_DIFFERS_FROM_SIGNED"}
        self._gates.save_refusal(ref, refusal_id=package["refusal_id"], package=package, sha256=sha, g1_token_id=str(token["token_id"]).lower())
        current = self._gates.refusal(ref)
        if current and current["status"] == "accepted":
            return {"status": "accepted", "duplicate": True, "refusal_id": package["refusal_id"]}
        attempts = int(current["attempts"] if current else 0) + 1
        self._gates.update_refusal(ref, attempts=attempts)
        reply = self._bank.submit_refusal(package, token["token_jws"], self._data.editor_oids(ref))      # a 5xx raises: the retry policy applies
        self._gates.update_refusal(ref, last_http_status=reply.status, last_reason=reply.code or None)
        if reply.status in (200, 201):
            self._gates.update_refusal(ref, status="accepted", accepted_at=self._clock())
            with self._db.tx() as cur:
                self._events.record(cur, ref, "refusal_submitted", detail={"stage": "intake", "refusal_id": package["refusal_id"], "result": reply.body.get("status", "accepted"), "attempts": attempts})
            return {"status": "accepted", "refusal_id": package["refusal_id"], "duplicate": reply.status == 200}
        self._gates.update_refusal(ref, status="rejected")
        return {"status": "rejected", "error": reply.code or f"HTTP_{reply.status}"}

    def export_refusal(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """Persistent intake failure: a signed export for the trade operations officer's manual handoff. 'Signed' = the package together with the G1 token that binds its digest."""
        ref = p["presentation_ref"]
        refusal, token = self._gates.refusal(ref), self._gates.token(p.get("token_id"), ref)
        if refusal is None or token is None or self._blobs is None:
            return {"status": "error", "error": "NO_EXPORT"}
        body = {"export_version": "refusal-export/1", "presentation_ref": ref, "exported_at": self._clock().isoformat(), "reason": str(p.get("reason", ""))[:100], "package": refusal["package"],
                "package_sha256": refusal["package_sha256"], "g1_token": token["token_jws"], "g1_token_id": str(token["token_id"]).lower()}
        data = json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        name = f"{ref}/refusal-export-{sha[:16]}.json"
        self._blobs.put("exports", name, data)
        self._gates.update_refusal(ref, status="manual", export_blob=name)
        with self._db.tx() as cur:
            self._events.record(cur, ref, "refusal_submitted", detail={"stage": "manual_export", "export_sha256": sha, "reason": body["reason"]})
        return {"status": "exported", "blob": name, "sha256": sha}

    def record_issuance(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """``refusal_issuance_recorded``: the officer's record that the notice went out (or that it cannot). Delivered to the intake, idempotent."""
        ref = p["presentation_ref"]
        refusal = self._gates.refusal(ref)
        if refusal is None:
            return {"status": "error", "error": "NO_REFUSAL"}
        if p.get("cannot_issue"):
            record = {"cannot_issue": True}
        else:
            try:
                issued_at = parse_dt(p["issued_at"])
            except (TypeError, ValueError):
                return {"status": "error", "error": "ISSUED_AT_INVALID"}               # a parked case with a stable code, not an activity failure that retries three times
            # the intake takes an ISO 8601 instant in UTC with a ``Z`` suffix: whatever offset or spelling the officer's client used, it is sent normalised (the same instant)
            record = {"issued_at": issued_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "bank_ref": p["bank_ref"]}
        if refusal["status"] == "accepted":                                          # the intake holds the package: deliver the record there
            reply = self._bank.record_issuance(refusal["refusal_id"], record)
            if not reply.ok:
                return {"status": "error", "error": reply.code or "ISSUANCE_REFUSED"}
        changes: dict[str, Any] = {"cannot_issue": bool(p.get("cannot_issue"))}
        if not p.get("cannot_issue"):
            changes.update(issued_at=issued_at, bank_ref=str(p["bank_ref"])[:64])
        self._gates.update_refusal(ref, **changes)
        with self._db.tx() as cur:
            self._events.record(cur, ref, "refusal_submitted", detail={"stage": "issuance", "cannot_issue": bool(p.get("cannot_issue")), "delivered_to_intake": refusal["status"] == "accepted"})
        return {"status": "recorded"}

    # ------------------------------------------------------------------ release (payment)
    def record_release(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """The release agent's submission was accepted by the payment hub: ``payment_submitted`` and the state RELEASED."""
        ref = p["presentation_ref"]
        with self._db.tx() as cur:
            self._events.record(cur, ref, "payment_submitted", foundry_run_id=p.get("run_id"), detail={"submission_ref": str(p.get("submission_ref") or "")[:96], "manual": bool(p.get("manual"))})
        return self._presentations.transition(ref, "RELEASED", reason="payment accepted by the hub", expect_from=p.get("expect_from", "CLEARED"), run_id=p.get("run_id"))

    def payment_state(self, p: Mapping[str, Any]) -> dict[str, Any]:
        released = [i for i in self._bank.payment_state(p["presentation_ref"]) if str(i.get("status")) == "released"]
        return {"released": bool(released), "submission_ref": str(released[0].get("instruction_id") or released[0].get("submission_ref") or "") if released else None}

    # ------------------------------------------------------------------ notices for clocks
    def fire_hold_clock(self, ref: str, hold_id: str, clock_type: str, *, caught_up: bool, due_at: datetime) -> dict[str, Any]:
        return self._gates.fire_hold_clock(ref, hold_id, clock_type, caught_up=caught_up, due_at=due_at)

    def notify_clock(self, p: Mapping[str, Any]) -> dict[str, Any]:
        ref, clock = p["presentation_ref"], str(p["clock"])
        pres = self._data.presentation(ref)
        if pres is None:
            return {"created": 0}
        name = clock.split(":", 1)[0]
        open_gates = [g for g in self._gates.gates(ref) if g["status"] == "open"]
        if name in ("freeze", "eocn"):
            roles, gate, kind, deadline = ["Compliance.Officer"], "G3", "hold_clock", parse_dt(p.get("due_at")) or pres["issue_by"]
        elif name == "handoff_target":
            roles, gate, kind, deadline = ["TradeOps.Officer"], "G1", "handoff", pres["handoff_target_by"] or pres["issue_by"]
        else:
            roles, gate = ESCALATION_ROLES, (open_gates[0]["gate"] if open_gates else "G1")
            kind, deadline = ("breach" if name == "issue_by" else "escalation"), pres["issue_by"]
        return self._notices.notify(ref, kind=kind, gate=gate, roles=roles, deadline_at=deadline)

    # ------------------------------------------------------------------ sealing
    def seal(self, p: Mapping[str, Any]) -> dict[str, Any]:
        """Write the decision record to the evidence container with its hash, then SEALED. Idempotent: a sealed presentation returns its record (a retry never writes a second one)."""
        ref, outcome = p["presentation_ref"], p["outcome"]
        if outcome not in SEAL_OUTCOMES:
            return {"status": "error", "error": "UNKNOWN_OUTCOME"}
        existing = self._gates.decision_record(ref)
        if existing is not None:
            self._presentations.transition(ref, "SEALED", reason=f"sealed after {outcome}")
            return {"status": "sealed", "sha256": str(existing["sha256"]).strip(), "blob": existing["blob_name"], "already": True}
        if self._blobs is None:
            raise ServiceError(0, "EVIDENCE_STORE_NOT_CONFIGURED")
        record = self._decision_record(ref, outcome)
        data = json.dumps(record, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        sha = hashlib.sha256(data).hexdigest()
        name = f"{ref}/decision-record-{sha[:16]}.json"
        self._blobs.put("evidence", name, data)
        self._gates.save_decision_record(ref, record_id=str(uuid.uuid4()), blob_name=name, sha256=sha)
        with self._db.tx() as cur:
            self._events.record(cur, ref, "sealed", detail={"outcome": outcome, "record_sha256": sha, "blob": name})
        self._presentations.transition(ref, "SEALED", reason=f"sealed after {outcome}")
        return {"status": "sealed", "sha256": sha, "blob": name}

    def _decision_record(self, ref: str, outcome: str) -> dict[str, Any]:
        pres = self._data.presentation(ref)
        fields = self._data.fields(ref)
        with self._db.tx() as cur:
            cur.execute("SELECT event_type, occurred_at, actor, caught_up, foundry_run_id, detail_json FROM wf.workflow_event WHERE presentation_ref = ? ORDER BY event_id", (ref,))
            events = [{"event_type": r["event_type"], "occurred_at": str(r["occurred_at"]), "actor": r["actor"], "caught_up": r["caught_up"], "foundry_run_id": r["foundry_run_id"],
                       "detail": json.loads(r["detail_json"]) if r["detail_json"] else None} for r in rows_as_dicts(cur)]
            cur.execute("SELECT clock_type, due_at, fired_at, caught_up FROM wf.clock WHERE presentation_ref = ? ORDER BY due_at", (ref,))
            clocks = [{"clock": r["clock_type"], "due_at": str(r["due_at"]), "fired_at": r["fired_at"] and str(r["fired_at"]), "caught_up": r["caught_up"]} for r in rows_as_dicts(cur)]
            cur.execute("SELECT kind, gate, recipient_role, send_status, created_at FROM wf.notice WHERE presentation_ref = ? ORDER BY created_at", (ref,))
            notices = [{k: (str(v) if v is not None else None) for k, v in r.items()} for r in rows_as_dicts(cur)]
            cur.execute("SELECT step_id, agent_name, tool_name, arguments_sha256, approved, reason, decided_at FROM tf.tool_approval_log WHERE presentation_ref = ? ORDER BY decided_at", (ref,))
            approvals = [{k: (str(v) if v is not None else None) for k, v in r.items()} for r in rows_as_dicts(cur)]
            chain = self._events.chain(cur, ref)
        proposals = [{"step_id": r["step_id"], "agent": r["agent_name"], "agent_version": r["agent_version"], "instructions_sha256": r["instructions_sha256"], "output": r["output"], "post_checks": r["post_checks"],
                      "tokens": {"input": r["input_tokens"], "cached_input": r["cached_input_tokens"], "output": r["output_tokens"]}} for r in self._data.proposals(ref)]
        ledger = [{k: (str(v) if v is not None else None) for k, v in t.items()} for t in self._gates.ledger(ref)]
        refusal = self._gates.refusal(ref)
        return {
            "record_version": "decision-record/1", "presentation_ref": ref, "outcome": outcome, "sealed_at": self._clock().isoformat(),
            "presentation": {"credit_ref": pres["credit_ref"], "presentation_date": pres["presentation_date"].isoformat(), "place": pres["place"], "amount": str(pres["amount"]), "currency": pres["currency"],
                             "issue_by": pres["issue_by"].isoformat() if pres["issue_by"] else None, "supervisor_risk": pres["supervisor_risk"]},
            "extracted_data": [{"document_id": f["document_id"], "declared_type": f["declared_type"], "field_id": f["field_id"], "value": f["value_text"], "review_status": f["review_status"]} for f in fields],
            "proposals": proposals, "finding_decisions": [{k: (str(v) if v is not None else None) for k, v in d.items()} for d in self._data.finding_decisions(ref).values()],
            "gates": [{"gate": g["gate"], "gate_id": g["gate_id"], "status": g["status"], "evidence_hash": g["evidence_hash"], "decided_token_id": g["decided_token_id"], "outcome": g["outcome"]} for g in self._gates.gates(ref)],
            "approval_tokens": ledger, "tool_approvals": approvals, "clock_events": clocks, "hold_clocks": [{"hold_id": c["hold_id"], "clock": c["clock_type"], "due_at": c["due_at"].isoformat(),
                                                                                                    "fired_at": c["fired_at"].isoformat() if c["fired_at"] else None} for c in self._gates.hold_clocks(ref)],
            "notices": notices, "events": events, "journal": chain,
            "refusal": None if refusal is None else {"refusal_id": refusal["refusal_id"], "package_sha256": refusal["package_sha256"], "status": refusal["status"], "attempts": refusal["attempts"],
                                                       "issued_at": str(refusal["issued_at"]) if refusal["issued_at"] else None, "bank_ref": refusal["bank_ref"], "cannot_issue": refusal["cannot_issue"]},
            "model_conversations": {"policy": "deleted after the record is sealed (FR-AGT-05); the proposals above are the model's outputs"},
        }

    def delete_conversations(self, runner_delete: Callable[[str], int], p: Mapping[str, Any]) -> int:
        return runner_delete(p["presentation_ref"])

    def proposal_summary(self, agent: str, ref: str) -> dict[str, Any]:
        """What the orchestrator plans with after an agent step, read from the saved proposal (counts and statuses only)."""
        proposal = self._data.proposal(ref, agent)
        out = proposal["output"] if proposal else {}
        if agent == "tf-examination":
            return {"findings": len(out.get("findings", []))}
        if agent == "tf-sharia":
            return {"deviations": len(out.get("deviations", [])), "sequence": (out.get("sequence_check") or {}).get("result")}
        if agent == "tf-screening":
            return {"screening_status": out.get("screening_status"), "hold_requested": bool((out.get("actions") or {}).get("hold_requested"))}
        if agent == "tf-release":
            submission = out.get("submission") or {}
            return {"submitted": bool(submission.get("submitted")), "submission_result": submission.get("result"), "submission_ref": submission.get("submission_ref"),
                    "refusal_reason_code": submission.get("refusal_reason_code")}
        return {}
