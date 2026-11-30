"""External events, finding decisions and the screening list-change notice of the workflow HTTP API (interfaces 6.2, 4.3, 18).

``POST /api/presentations/{ref}/events/{event}`` is how a human decision reaches the orchestrator, AFTER the approval service has recorded the signed token. The workflow does not trust that:
it resolves ``token_id`` to the stored compact JWS and verifies it itself against ITS OWN record of the gate (``wf.gate_context``: the evidence hash it computed, the audience and
the decisions it expects), in this order: signature (Key Vault public key by ``kid``), audience, expiry, presentation, gate and role, evidence hash, the signer set rebuilt from every verified
token of the presentation, segregation of duties (editor is not approver for G1, G2 and G3 never one person, G4 none of the earlier signers), and the single-use nonce in ``wf.used_nonce``,
in the same transaction that closes the gate and writes the event. Only then is the event raised to the orchestrator.

A delivery whose token was already accepted answers 200 ``duplicate`` and raises the event again (the first raise may not have been confirmed); the orchestrator drops a token it has handled.
Every refusal is a stable reason code; nothing here echoes a token.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from tfdemo_common.approval import ApprovalError, ApprovalTokenVerifier, SqlNonceStore
from tfdemo_common.auth import UserIdentity
from tfdemo_common.tipping_off import find_terms

from ..config import DEFAULT_MANUAL_RESUME_MAX
from ..services.casedata import CaseData
from ..services.clients import BankClient, ServiceError
from ..services.db import Db
from ..services.docs_client import DocsClient
from ..services.events import EventRecorder
from ..services.gatelogic import hsa_ruling_digest
from ..services.gates import GateStore

EVENT_GATE = {"g1_decision": "G1", "g2_decision": "G2", "hsa_ruling": "HSA", "g3_release": "G3", "g4_decision": "G4"}
OTHER_EVENTS = ("intake_complete", "fields_review_complete", "refusal_issuance_recorded", "manual_handoff_attested", "payment_manually_released")
GUID = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
HSA_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{2,63}$")
REASON_CODE = re.compile(r"^[A-Z0-9_]{2,32}$")
AREA = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
AREA_AGENT = {"extraction": "extraction", "tf-examination": "examination", "tf-sharia": "sharia", "tf-screening": "screening", "tf-release": "release", "release": "release"}     # area -> kill-switch agent
FINAL_STATES = ("SEALED", "RELEASED", "CLOSED_NO_RELEASE")
SKEW_SECONDS = 60
FORBIDDEN_STATUS = {"SELF_APPROVAL": 403, "PRIOR_SIGNER": 403, "SAME_PERSON_G2_G3": 403, "ROLE_MISMATCH": 403, "NONCE_USED": 409}


class EventRefused(Exception):
    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.status, self.code, self.detail = status, code, detail


class Outcome:
    """An API answer plus the events to raise to orchestrations: ``(instance_id, event_name, payload)``."""

    def __init__(self, status: int, body: dict[str, Any], raises: list[tuple[str, str, dict[str, Any]]] | None = None) -> None:
        self.status, self.body, self.raises = status, body, raises or []


class EventService:
    def __init__(self, db: Db, data: CaseData, gates: GateStore, events: EventRecorder, docs: DocsClient, bank: BankClient, key_provider: Any, *,
                 clock: Callable[[], datetime] | None = None, epoch: Callable[[], float] | None = None, manual_resume_max: int = DEFAULT_MANUAL_RESUME_MAX) -> None:
        self._db, self._data, self._gates, self._events, self._docs, self._bank, self._keys = db, data, gates, events, docs, bank, key_provider
        self._resume_max = manual_resume_max                                         # TF_MANUAL_RESUME_MAX
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._epoch = epoch or (lambda: self._clock().timestamp())

    # ------------------------------------------------------------------ manual resume (from the manual queue)
    def manual_resume(self, ref: str, user: UserIdentity | None, body: Mapping[str, Any]) -> Outcome:
        """``POST /api/presentations/{ref}/manual-resume``: HeadTradeOps or ExamTeamLead (role and step-up were checked from the forwarded user token by the route registry) asks for what
        failed to run again. Refused unless the case is in the manual queue, open and not stopped, and the named agent is running (kill switch layer 1); at most ``TF_MANUAL_RESUME_MAX``
        requests per presentation. The request is journaled with the person's ``oid`` before the event is raised; the orchestration decides what can be retried and journals that too."""
        if user is None:
            raise EventRefused(401, "MISSING_USER_ASSERTION")
        if set(body) - {"area", "note"}:
            raise EventRefused(422, "VALIDATION", "area and note only")
        area, note = body.get("area"), body.get("note")
        if area is not None and not (isinstance(area, str) and AREA.match(area)):
            raise EventRefused(422, "VALIDATION", "area")
        if note is not None:
            if not isinstance(note, str) or not note.strip() or len(note) > 200:
                raise EventRefused(422, "VALIDATION", "note")
            if find_terms(note, strict_gates=True):
                raise EventRefused(422, "RESTRICTED_CONTENT")
        pres = self._data.presentation(ref)
        if pres is None:
            raise EventRefused(404, "NOT_FOUND")
        if pres["state"] in FINAL_STATES:
            raise EventRefused(409, "CASE_CLOSED")
        if not pres["manual_queue_overlay"]:
            raise EventRefused(409, "NOT_IN_MANUAL_QUEUE")
        if pres["stopped_overlay"]:
            raise EventRefused(409, "CASE_STOPPED")
        agent = AREA_AGENT.get(area or "")
        if agent is not None and not self._agent_running(agent):
            raise EventRefused(409, "AGENT_STOPPED", agent)                          # kill switch layer 1: a stopped agent is not run again by a retry
        try:
            oid = str(uuid.UUID(user.oid)).lower()
        except (ValueError, AttributeError):
            raise EventRefused(403, "IDENTITY_INCOMPLETE") from None
        with self._db.tx() as cur:
            cur.execute("SELECT count(*) FROM wf.workflow_event WHERE presentation_ref = ? AND event_type = 'manual_queue_entered' AND detail_json LIKE ?", (ref, '%"stage":"resume_requested"%'))
            used = int(cur.fetchone()[0])
            if used >= self._resume_max:
                raise EventRefused(409, "MANUAL_RESUME_LIMIT", f"{self._resume_max} requests per presentation")
            number = used + 1
            self._events.record(cur, ref, "manual_queue_entered", actor=oid, detail={"stage": "resume_requested", "area": area or "", "resume_no": number, **({"note": note.strip()} if note else {})})
        return Outcome(202, {"status": "accepted", "event": "manual_resume", "resume_no": number, "remaining": self._resume_max - number},
                       [(ref, "manual_resume", {"area": area or None, "resume_no": number})])

    def _agent_running(self, agent: str) -> bool:
        with self._db.tx() as cur:
            cur.execute("SELECT enabled FROM tf.agent_switch WHERE agent_name = ?", (agent,))
            row = cur.fetchone()
        return bool(row and row[0])                                                  # no switch row is treated as stopped, as the kill-switch list does

    # ------------------------------------------------------------------ events
    def handle(self, ref: str, event: str, body: Mapping[str, Any]) -> Outcome:
        pres = self._data.presentation(ref)
        if pres is None:
            raise EventRefused(404, "NOT_FOUND")
        if event not in EVENT_GATE and event not in OTHER_EVENTS:
            raise EventRefused(404, "UNKNOWN_EVENT")
        if pres["state"] in FINAL_STATES:
            raise EventRefused(409, "CASE_CLOSED")
        if event == "intake_complete":
            return self._intake_complete(ref, pres, body)
        if event == "fields_review_complete":
            return self._fields_review_complete(ref, pres, body)
        if event == "refusal_issuance_recorded":
            return self._issuance(ref, pres, body)
        if event == "manual_handoff_attested":
            return self._handoff_attested(ref, pres)
        if event == "payment_manually_released":
            return self._payment_manually_released(ref, body)
        return self._gate_event(ref, event, body)

    def _intake_complete(self, ref: str, pres: Mapping[str, Any], body: Mapping[str, Any]) -> Outcome:
        """The documents are registered: the orchestration (which waits at RECEIVED, awaiting documents, with the clocks running) may analyse them. Raised by the workbench when TradeOps submits for
        examination after the uploads, and automatically after a register-from-pack. It carries nothing and writes nothing (the journal's event list is closed and a second ``RECEIVED`` entry would
        read as a state change): the orchestration records its own transitions. Only while the case is RECEIVED, so it cannot be raised late; a repeat while the case is still RECEIVED raises the
        event again (idempotent: the orchestrator consumes it once and never waits for it again)."""
        if body:
            raise EventRefused(422, "VALIDATION", "no fields are accepted")
        if pres["state"] != "RECEIVED":
            raise EventRefused(409, "NOT_AWAITING_INTAKE")
        return Outcome(202, {"status": "accepted", "event": "intake_complete"}, [(ref, "intake_complete", {})])

    def _fields_review_complete(self, ref: str, pres: Mapping[str, Any], body: Mapping[str, Any]) -> Outcome:
        if body:
            raise EventRefused(422, "VALIDATION", "no fields are accepted")
        if pres["state"] != "EXTRACTED":
            raise EventRefused(409, "NOT_AWAITING_REVIEW")
        try:
            status = self._docs.review_status(ref)
        except ServiceError as exc:
            raise EventRefused(503, "REVIEW_STATUS_UNAVAILABLE", f"docs-service {exc.status}") from None
        if not status.get("complete"):
            raise EventRefused(409, "FIELDS_NOT_REVIEWED")                         # every field of every document needs its own review row: no bulk confirm
        return Outcome(202, {"status": "accepted", "event": "fields_review_complete"}, [(ref, "fields_review_complete", {})])

    def _issuance(self, ref: str, pres: Mapping[str, Any], body: Mapping[str, Any]) -> Outcome:
        if pres["state"] != "REFUSED":
            raise EventRefused(409, "NOT_AWAITING_ISSUANCE")
        keys = set(body)
        if body.get("cannot_issue") is True and keys == {"cannot_issue"}:
            payload: dict[str, Any] = {"cannot_issue": True}
        elif keys == {"issued_at", "bank_ref"}:
            try:
                issued = datetime.fromisoformat(str(body["issued_at"]).replace("Z", "+00:00"))
            except ValueError:
                raise EventRefused(422, "VALIDATION", "issued_at") from None
            ref_text = str(body["bank_ref"])
            if not re.match(r"^[A-Za-z0-9._/-]{1,64}$", ref_text) or find_terms(ref_text, strict_gates=True):
                raise EventRefused(422, "VALIDATION", "bank_ref")
            payload = {"issued_at": (issued if issued.tzinfo else issued.replace(tzinfo=timezone.utc)).isoformat(), "bank_ref": ref_text}
        else:
            raise EventRefused(422, "VALIDATION", "issued_at and bank_ref, or cannot_issue")
        return Outcome(202, {"status": "accepted", "event": "refusal_issuance_recorded"}, [(ref, "refusal_issuance_recorded", payload)])

    def _handoff_attested(self, ref: str, pres: Mapping[str, Any]) -> Outcome:
        """Evidence, not approval: the officer states that the manual export was handed over. It changes no state and opens no gate."""
        refusal = self._gates.refusal(ref)
        if refusal is None or refusal["status"] != "manual":
            raise EventRefused(409, "NO_MANUAL_HANDOFF")
        with self._db.tx() as cur:
            self._events.record(cur, ref, "refusal_submitted", detail={"stage": "manual_handoff_attested", "export_blob": refusal["export_blob"]})
        return Outcome(202, {"status": "recorded", "event": "manual_handoff_attested"})

    def _payment_manually_released(self, ref: str, body: Mapping[str, Any]) -> Outcome:
        """The workbench says payments operations released an instruction by hand. The workflow does not take its word: it re-reads the payment hub (``Svc.Workflow``) and accepts only when the hub
        shows a released instruction of this presentation (and, when the body names an instruction, that very one). The hub is the only trust anchor: the case's own release state is not checked
        here beyond the closed-case guard in ``handle`` (``CASE_CLOSED``); the orchestrator re-reads the hub again before it records the release, whatever the case is waiting on, so a released
        instruction the hub holds is the one fact the case follows (the engine record wins)."""
        if set(body) - {"instruction_id"}:
            raise EventRefused(422, "VALIDATION", "instruction_id only")
        named = body.get("instruction_id")
        if named is not None and not (isinstance(named, str) and GUID.match(named)):
            raise EventRefused(422, "VALIDATION", "instruction_id")
        try:
            instructions = self._bank.payment_state(ref)
        except ServiceError:
            raise EventRefused(503, "PAYMENT_STATE_UNAVAILABLE") from None
        released = [i for i in instructions if str(i.get("status")) == "released"]
        if not released:
            raise EventRefused(409, "NOT_RELEASED")
        if named is not None and str(named).lower() not in {str(i.get("instruction_id", "")).lower() for i in released}:
            raise EventRefused(409, "INSTRUCTION_NOT_RELEASED")
        return Outcome(202, {"status": "accepted", "event": "payment_manually_released"}, [(ref, "payment_manually_released", {})])

    # ------------------------------------------------------------------ the five gate events (independent verification)
    def _gate_event(self, ref: str, event: str, body: Mapping[str, Any]) -> Outcome:
        gate = EVENT_GATE[event]
        token_id, decision, payload = self._parse_gate_body(event, body)
        row = self._gates.token(token_id, ref)
        if row is None:
            raise EventRefused(404, "TOKEN_UNKNOWN")
        token_id = str(row["token_id"]).lower()
        if event == "g1_decision":
            decision = str(row["decision"])                                          # approve or refuse: whichever the gate was opened for (checked against the gate below)
        context = self._context_for(ref, gate, row)
        if context is None:
            decided = next((g for g in self._gates.gates(ref) if g["decided_token_id"] == token_id), None)
            if decided is not None:                                                  # the first delivery was accepted: confirm and raise again (the orchestrator drops a handled token)
                return Outcome(200, {"status": "duplicate", "event": event}, [(ref, event, payload)])
            raise EventRefused(409, "GATE_NOT_OPEN")
        if row["gate"] != gate or str(row["aud"]) != context["expected_aud"]:
            raise EventRefused(422, "TOKEN_DOES_NOT_FIT_GATE")
        if str(row["decision"]) != decision or decision not in context["allowed"]:
            raise EventRefused(422, "DECISION_MISMATCH")
        expected = context["evidence_hash"]
        if gate == "HSA":
            with_reference = hsa_ruling_digest(context["evidence_hash"], decision, str(body["hsa_reference"]))
            expected = with_reference if str(row["evidence_hash"]).lower() == with_reference else context["evidence_hash"]   # the signer may have bound the reference or not; either is verified exactly
        verifier = ApprovalTokenVerifier(self._keys, audience=context["expected_aud"], clock=self._epoch, skew_seconds=SKEW_SECONDS)
        ledger = [t["token_jws"] for t in self._gates.ledger(ref)]
        try:
            with self._db.tx() as cur:
                claims = verifier.authorise(row["token_jws"], presentation_ref=ref, gate=gate, expected_evidence_hash=expected, stored_tokens=ledger, nonce_store=SqlNonceStore(cur, "wf.used_nonce"),
                                            finding_editor_oids=self._data.editor_oids(ref) if gate == "G1" else (), require_in_ledger=True)
                if str(row["approver_oid"]).lower() != str(claims.approver_oid).lower() or str(row["evidence_hash"]).lower() != str(claims.evidence_hash).lower():
                    raise EventRefused(409, "LEDGER_MISMATCH")               # the ledger row and the signed claims must agree; the transaction rolls back, so no nonce is spent
                self._gates.mark_decided(cur, context["gate_id"], token_id, decision)
                detail = {"gate": gate, "gate_id": context["gate_id"], "decision": decision, "token_id": token_id}
                if gate == "HSA":                                                     # the reference is bound to the ruling by the workflow's own record digest (the signature may not carry it)
                    detail.update(hsa_reference=str(body["hsa_reference"]).strip(), ruling_record_digest=hsa_ruling_digest(context["evidence_hash"], decision, str(body["hsa_reference"])))
                self._events.record(cur, ref, "gate_decided", actor=claims.approver_oid, detail=detail)
        except ApprovalError as exc:
            if exc.code == "NONCE_USED":
                return Outcome(200, {"status": "duplicate", "event": event}, [(ref, event, payload)])
            raise EventRefused(FORBIDDEN_STATUS.get(exc.code, 403), exc.code) from None
        return Outcome(202, {"status": "accepted", "event": event}, [(ref, event, payload)])

    def _parse_gate_body(self, event: str, body: Mapping[str, Any]) -> tuple[str, str, dict[str, Any]]:
        allowed = {"g1_decision": {"token_id"}, "g3_release": {"token_id"}, "g4_decision": {"token_id"}, "g2_decision": {"token_id", "outcome"}, "hsa_ruling": {"token_id", "ruling", "hsa_reference"}}[event]
        if set(body) != allowed:
            raise EventRefused(422, "VALIDATION", ", ".join(sorted(allowed)))
        token_id = str(body["token_id"])
        if not GUID.match(token_id):
            raise EventRefused(422, "VALIDATION", "token_id")
        if event == "g2_decision":
            if body["outcome"] not in ("approve", "refer_to_HSA"):
                raise EventRefused(422, "VALIDATION", "outcome")
            return token_id, str(body["outcome"]), {"token_id": token_id.lower(), "outcome": body["outcome"]}
        if event == "hsa_ruling":
            reference = str(body["hsa_reference"]).strip()
            if body["ruling"] not in ("endorsed", "rejected") or not HSA_REFERENCE.match(reference):
                raise EventRefused(422, "VALIDATION", "ruling and a non-empty hsa_reference")
            return token_id, str(body["ruling"]), {"token_id": token_id.lower(), "ruling": body["ruling"], "hsa_reference": reference}
        decision = {"g1_decision": None, "g3_release": "release", "g4_decision": "approve"}[event]
        return token_id, decision or "", {"token_id": token_id.lower()}

    def _context_for(self, ref: str, gate: str, row: Mapping[str, Any]) -> dict[str, Any] | None:
        """The open gate this token belongs to: for G3 the hold whose digest the token covers (a presentation can have several holds), otherwise the one open gate of that kind."""
        opened = [g for g in self._gates.gates(ref) if g["gate"] == gate and g["status"] == "open"]
        if gate == "G3":
            opened = [g for g in opened if g["evidence_hash"] == str(row["evidence_hash"]).strip().lower()]
        return opened[0] if opened else None

    # ------------------------------------------------------------------ finding decisions (G1 maker side)
    # FR-APR-07 is enforced in two places by oid: here (the editor of a finding cannot ACCEPT it; further edits and a reject stay allowed because neither approves anything) and at the G1
    # signature (the approval service, the token verification above and the refusal intake refuse ANY editor of the case).
    def decide_finding(self, ref: str, finding_id: str, user: UserIdentity | None, body: Mapping[str, Any]) -> Outcome:
        if user is None:
            raise EventRefused(401, "MISSING_USER_ASSERTION")
        pres = self._data.presentation(ref)
        if pres is None:
            raise EventRefused(404, "NOT_FOUND")
        if pres["state"] in FINAL_STATES + ("REFUSED",):
            raise EventRefused(409, "CASE_CLOSED")
        action = body.get("action")
        if set(body) - {"action", "reason_code", "edited_text"} or action not in ("accept", "edit", "reject"):
            raise EventRefused(422, "VALIDATION", "action: accept, edit or reject")
        reason = body.get("reason_code")
        edited = body.get("edited_text")
        if action == "edit":
            if not isinstance(edited, str) or not edited.strip() or len(edited) > 1000:
                raise EventRefused(422, "VALIDATION", "edited_text")
            if find_terms(edited, strict_gates=True):
                raise EventRefused(422, "RESTRICTED_CONTENT")                            # the wording could leave the bank in a refusal notice: never accepted, never redacted
        elif edited is not None:
            raise EventRefused(422, "VALIDATION", "edited_text is only for an edit")
        if action == "reject" and not (isinstance(reason, str) and REASON_CODE.match(reason)):
            raise EventRefused(422, "VALIDATION", "reason_code")
        if reason is not None and not (isinstance(reason, str) and REASON_CODE.match(reason)):
            raise EventRefused(422, "VALIDATION", "reason_code")
        proposal = self._data.proposal(ref, "tf-examination")
        if proposal is None:
            raise EventRefused(409, "NO_EXAMINATION")
        findings = [str(f["finding_id"]) for f in proposal["output"].get("findings", [])]
        if finding_id not in findings:
            raise EventRefused(404, "UNKNOWN_FINDING")
        try:
            oid = str(uuid.UUID(user.oid)).lower()
        except (ValueError, AttributeError):
            raise EventRefused(403, "IDENTITY_INCOMPLETE") from None
        if action == "accept" and oid in self._data.finding_edit_oids(ref, finding_id):
            raise EventRefused(403, "SELF_APPROVAL")                                     # FR-APR-07: the editor of a finding cannot accept it (any earlier edit by the same oid). Before the lock check so the answer does not depend on whether G1 has opened yet
        if any(g["gate"] == "G1" for g in self._gates.gates(ref)):
            raise EventRefused(409, "DECISIONS_LOCKED")                                  # the G1 evidence was computed from these decisions
        with self._db.tx() as cur:
            cur.execute("INSERT INTO wf.finding_decision (decision_id, presentation_ref, finding_id, action, editor_oid, editor_upn, reason_code, edited_text, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (str(uuid.uuid4()), ref, finding_id, action, oid, (user.upn or "")[:256], reason, edited, self._clock().astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")))
        decisions = self._data.finding_decisions(ref)
        all_decided = all(f in decisions for f in findings)
        raises = [(ref, "findings_decided", {})] if all_decided else []
        return Outcome(201, {"finding_id": finding_id, "action": action, "all_decided": all_decided}, raises)

    # ------------------------------------------------------------------ list change (screening, SC-8)
    def list_changed(self, body: Mapping[str, Any]) -> Outcome:
        if set(body) - {"publisher", "version_no", "entry_ref", "changed_at"} or not all(isinstance(body.get(k), str) and 0 < len(body[k]) <= 64 for k in ("publisher", "version_no", "entry_ref")):
            raise EventRefused(422, "VALIDATION")
        open_refs = self._data.open_presentations()
        payload = {"publisher": body["publisher"], "version_no": body["version_no"]}
        return Outcome(202, {"status": "accepted", "presentations": len(open_refs)}, [(r, "list_changed", payload) for r in open_refs])
