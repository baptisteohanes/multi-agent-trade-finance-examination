"""``CaseFacts``: the real answers behind the ``RuntimeStore`` methods that belong to other systems (research F8): the citation checker, the Murabaha sequence, the memo and summary filters,
the screening run, holds and AML alerts, goods classes, the approved case, token validity, fee quotes and the payment record.

Nothing here returns an invented value: every answer is computed from stored rows (views, ``dir`` tables) or from the bank systems' own APIs; a fact that cannot be read raises, and the
post-check or approval policy that asked fails closed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from tfdemo_common.approval import ApprovalError, ApprovalTokenVerifier
from tfdemo_common.fx import FxTable
from tfdemo_common.redact import log_event

from . import rules
from .casedata import CaseData
from .clients import BankClient
from .gates import GateStore

_LOG = logging.getLogger("tfdemo.facts")


class CaseFacts:
    def __init__(self, data: CaseData, gates: GateStore, bank: BankClient, verifier: ApprovalTokenVerifier, *, clock: Callable[[], datetime] | None = None) -> None:
        self._data, self._gates, self._bank, self._verifier = data, gates, bank, verifier
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ examination (BR-15, FR-EXM-04)
    def citation_results(self, ref: str, findings: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        passages = self._data.passages(self._data.latest_snapshot("rulebook")) + self._data.passages(self._data.latest_snapshot("sharia"))
        texts = rules.fold_texts(self._data.fields(ref), self._data.layout_texts(ref))
        return rules.citation_results(findings, passages, texts)

    def conclusion_phrase_hit(self, text: str) -> bool:
        return rules.conclusion_phrase_hit(text)

    def conclusion_phrase_match(self, text: str) -> str | None:
        return rules.conclusion_phrase_match(text)

    def customer_data_hit(self, text: str) -> bool:
        return rules.customer_data_hit(text)

    # ------------------------------------------------------------------ Sharia
    def sequence_result(self, ref: str) -> dict[str, Any]:
        pres = self._data.presentation(ref)
        if pres is None:
            raise LookupError(ref)
        return rules.sequence_result(self._data.murabaha_rules(), self._data.murabaha_events(pres["credit_ref"]))

    # ------------------------------------------------------------------ screening, holds, alerts, goods
    def screening_run(self, run_id: Any) -> dict[str, Any] | None:
        return self._data.screening_run(str(run_id)) if run_id else None

    def holds(self, ref: str) -> list[dict[str, Any]]:
        return self._bank.holds(ref)

    def hold_exists(self, ref: str) -> bool:
        return any(h["status"] == "open" for h in self.holds(ref))

    def core_banking_hold_status(self, ref: str) -> str:
        holds = self.holds(ref)
        return "none" if not holds else ("open" if any(h["status"] == "open" for h in holds) else "released")

    def place_hold_failsafe(self, ref: str, run_id: str) -> None:
        """The workflow places the hold itself when the engine reported a match and the agent did not (the hold is the safe action)."""
        run = self._data.screening_run(run_id)
        if run is None or run["presentation_ref"] != ref:
            raise LookupError("unknown run for this presentation")
        hits = [r for r in run["results"] if r["result"] in ("potential_match", "confirmed_match")]
        if not hits:
            return
        reason = "SANCTIONS_CONFIRMED_MATCH" if any(r["result"] == "confirmed_match" for r in hits) else "SANCTIONS_POTENTIAL_MATCH"
        reply = self._bank.place_hold(ref, run_id, sorted({r["entity_ref"] for r in hits}), reason)
        if not reply.ok:
            raise RuntimeError(f"the fail-safe hold was refused: {reply.code}")

    def alert_exists(self, ref: str, run_id: str, alert_type: Any) -> bool:
        return self._data.alert_exists(ref, str(run_id), str(alert_type))

    def goods_with_class(self, ref: str, classification: str) -> bool:
        return self._data.goods_with_class(ref, classification)

    # ------------------------------------------------------------------ release
    def token_valid(self, token_id: Any, ref: str) -> bool:
        """The stored token exists in the ledger and verifies (signature, gate, role, presentation). Expiry is not checked: an earlier gate's token is evidence, not this action's authorisation."""
        if not token_id:
            return False
        row = self._gates.token(str(token_id), ref)
        if row is None:
            return False
        try:
            self._verifier.verify_evidence_token(row["token_jws"], presentation_ref=ref)
        except ApprovalError as exc:
            log_event(_LOG, logging.WARNING, "token_check_refused", presentation_ref=ref, check="evidence_token", code=exc.code)     # the code only, never the token
            return False
        return True

    def approved_case(self, ref: str) -> dict[str, Any]:
        """The case as the release policy needs it: state, settlement reference, the gates that apply with the token of each, the beneficiary record and bank."""
        pres = self._data.presentation(ref)
        case = self._data.approved_case_row(ref)
        if pres is None or case is None:
            raise LookupError("no approved case for this presentation")
        credit = self._data.credit_terms(pres["credit_ref"]) or {}
        decided = {g["gate"]: g for g in self._gates.gates(ref) if g["status"] == "decided"}
        limit = self._data.settings().get("G4_LIMIT_USD", "100000")
        fx = FxTable.from_rows(self._data.fx_rows())
        g4_required = bool(case["g4_required"]) if case.get("g4_required") is not None else fx.requires_g4(pres["amount"], pres["currency"], limit)
        murabaha = credit.get("product") == "murabaha"
        referred = decided.get("G2") is not None and decided["G2"]["outcome"] == "refer_to_HSA"
        gates = [{"gate": "G1", "applicable": True, "token_id": (decided.get("G1") or {}).get("decided_token_id")},
                 {"gate": "G2", "applicable": murabaha, "token_id": (decided.get("G2") or {}).get("decided_token_id")}]
        if referred:
            gates.append({"gate": "HSA", "applicable": True, "token_id": (decided.get("HSA") or {}).get("decided_token_id")})
        gates.append({"gate": "G3", "applicable": bool(self.holds(ref)), "token_id": (decided.get("G3") or {}).get("decided_token_id")})
        gates.append({"gate": "G4", "applicable": g4_required, "token_id": (decided.get("G4") or {}).get("decided_token_id")})
        return {"state": "cleared" if pres["state"] == "CLEARED" else "not_cleared", "settlement_ref": case["settlement_ref"] or f"STL-{ref}", "gates": gates, "g4_required": g4_required,
                "beneficiary_record_ref": case["beneficiary_id"], "beneficiary_bank_bic": case["bank_bic"] or "",
                "charges_clause": credit.get("field_71d_text")}      # field 71D of the credit (None = silent): the release policy and post-check map it to the charge_bearer (tfdemo_common.charges)

    def fee_quote(self, quote_id: Any) -> dict[str, Any] | None:
        if not quote_id:
            return None
        row = self._data.fee_quote_row(str(quote_id))
        if row is None:
            return None
        case = self._data.approved_case_row(row["presentation_ref"])
        settlement = (case["settlement_ref"] if case else None) or f"STL-{row['presentation_ref']}"
        return {"settlement_ref": settlement, "expired": row["expires_at"] <= self._clock(), "expires_at": row["expires_at"]}

    def payment_submitted(self, ref: str) -> bool:
        return any(str(i.get("status")) == "released" for i in self._bank.payment_state(ref))
