"""The payment hub's decision: every check is computed from rows and from verified signed tokens; nothing is trusted from the caller.

Checks, in this order (the first failure is the refusal reason; each is a stable code):

``SETTLEMENT_REF_MISMATCH``  the instruction's settlement reference is not the approved case's
``BENEFICIARY_UNVERIFIED`` / ``BENEFICIARY_MISMATCH``  the beneficiary record is missing or unverified; the creditor record or the creditor agent BIC differs from the verified record (RL-2)
``REMITTANCE_INVALID`` / ``RESTRICTED_CONTENT``  remittance text is more than the credit number and the presentation reference, or any outgoing text carries a restricted term
``ALREADY_SUBMITTED``        a payment for this presentation was already released
``OPEN_HOLD``                a hold is open in core banking (RL-3, SC-9)
``FEE_QUOTE_UNKNOWN`` / ``FEE_QUOTE_EXPIRED``  the quote is not the presentation's, or has expired (RL-3)
``LEDGER_TOKEN_INVALID``     a stored token does not verify (the signer set is rebuilt from verified tokens only: fail closed)
``G1_REQUIRED`` ``G2_REQUIRED`` ``HSA_RULING_REQUIRED`` ``HSA_REJECTED`` ``G3_REQUIRED``  gate evidence missing (SH-1, SH-7, SH-8)
``G4_REQUIRED``              above the USD limit with no G4 token (RL-1)
``EVIDENCE_MISMATCH`` ``AUDIENCE_MISMATCH`` ``ROLE_MISMATCH`` ``EXPIRED`` ``BAD_SIGNATURE`` ... ``PRIOR_SIGNER`` ``NONCE_USED`` ``EXP_EXCEEDS_QUOTE``  the G4 token failed (RL-1b, RL-4, RL-5)
``RESCREEN_UNAVAILABLE`` / ``RESCREEN_HIT``  the final message was not cleared by the screening engine (SC-7, RL-3)

Amount, currency and value date are filled here from the approved case and the banking calendar; the caller's request cannot change them.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

from tfdemo_common.approval import ApprovalClaims, ApprovalError, ApprovalTokenVerifier, PublicKeyProvider, Signer, SqlNonceStore, check_sod
from tfdemo_common.calendar import CalendarCoverageError
from tfdemo_common.fx import UnknownCurrency
from tfdemo_common.hashing import evidence_hash
from tfdemo_common.redact import log_event
from tfdemo_common.sql import is_integrity_error
from tfdemo_common.tipping_off import find_terms

from . import repository as repo
from .db import Db, dec, guid, iso, money, to_dt
from .screening import FinalScreening, ScreeningUnavailable

_LOG = logging.getLogger("tfdemo.paymenthub")
DETAIL = {
    "SETTLEMENT_REF_MISMATCH": "The settlement reference is not the approved case's.",
    "BENEFICIARY_UNVERIFIED": "The beneficiary record is missing or not verified.",
    "BENEFICIARY_MISMATCH": "The creditor record or the creditor agent differs from the verified beneficiary record.",
    "REMITTANCE_INVALID": "Remittance information may hold only the credit number and the presentation reference (at most 140 characters).",
    "RESTRICTED_CONTENT": "An outgoing text field carries content that must not leave the bank.",
    "ALREADY_SUBMITTED": "A payment for this presentation was already released.",
    "OPEN_HOLD": "A hold is open on this presentation.",
    "FEE_QUOTE_UNKNOWN": "The fee quote is not a quote of this presentation.",
    "FEE_QUOTE_EXPIRED": "The fee quote has expired.",
    "LEDGER_TOKEN_INVALID": "A stored approval token does not verify.",
    "G1_REQUIRED": "No valid first-level sign-off is on record.",
    "G2_REQUIRED": "A Murabaha payment needs a valid Sharia board decision.",
    "HSA_RULING_REQUIRED": "The case was referred to the Higher Sharia Authority and no ruling is on record.",
    "HSA_REJECTED": "The Higher Sharia Authority rejected the case.",
    "G3_REQUIRED": "A hold was placed and no valid release by the compliance officer is on record.",
    "G4_REQUIRED": "The amount is above the limit and no second approval is on record.",
    "RESCREEN_UNAVAILABLE": "The final payment message could not be screened.",
    "RESCREEN_HIT": "The final payment message was not cleared by the screening step.",
    "NONCE_USED": "The second approval was already used.",
}
G4_DETAIL = "The second approval was refused: "
HELD_CODES = frozenset({"OPEN_HOLD", "G3_REQUIRED", "RESCREEN_UNAVAILABLE", "RESCREEN_HIT"})     # compliance blocks are 'held'; the others are 'rejected'
_REST = re.compile(r"^[\s/,;:.\-]*$")


class HubError(Exception):
    def __init__(self, status: int, code: str, reason: str | None = None) -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code, self.reason = status, code, reason


class Refusal(Exception):
    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail or DETAIL.get(code, "The instruction was refused.")


@dataclass
class Case:
    case: Mapping[str, Any]
    lc: Mapping[str, Any] | None
    bene: Mapping[str, Any] | None
    holds: list[Mapping[str, Any]]
    ledger: list[Mapping[str, Any]]
    prior: list[Mapping[str, Any]]
    quote: Mapping[str, Any] | None
    amount: Decimal
    currency: str
    amount_usd: Decimal
    g4_required: bool
    value_date: str
    limit: Decimal

    @property
    def ref(self) -> str:
        return str(self.case["presentation_ref"])

    @property
    def settlement_ref(self) -> str:
        return self.case["settlement_ref"] or f"STL-{self.ref}"

    def intent(self, fee_quote_id: str | None) -> dict[str, Any]:
        """The payment as the hub fills it: nothing in it comes from the caller except the fee quote id, which is checked against the quote table."""
        return {"presentation_ref": self.ref, "settlement_ref": self.settlement_ref, "amount": money(self.amount), "currency": self.currency,
                "beneficiary_record_ref": self.case["beneficiary_id"], "beneficiary_bank_bic": str((self.bene or {}).get("bank_bic") or "").upper(), "fee_quote_id": fee_quote_id or ""}


def instruction_digest(intent: Mapping[str, Any]) -> str:
    return evidence_hash(intent)


def g4_evidence_hash(intent: Mapping[str, Any]) -> str:
    """The ``evidence_hash`` of a G4 ``payment`` token: the payment-instruction hash and the fee-quote id (interfaces section 7.1). The workflow opens the gate with this value."""
    return evidence_hash({"instruction_sha256": instruction_digest(intent), "fee_quote_id": intent["fee_quote_id"]})


class PaymentHubService:
    def __init__(self, db: Db, keys: PublicKeyProvider, screening: FinalScreening) -> None:
        self.db = db
        self._keys = keys
        self._screening = screening

    def _verifier(self) -> ApprovalTokenVerifier:
        return ApprovalTokenVerifier(self._keys, audience="payment", clock=lambda: self.db.now().timestamp())

    # ------------------------------------------------------------------ loading
    def _load(self, cur: Any, presentation_ref: str) -> Case:
        case = repo.approved_case(cur, presentation_ref)
        if case is None:
            raise HubError(404, "NO_APPROVED_CASE")
        settings = repo.settings(cur)
        currency = str(case["currency"]).strip()
        amount = dec(case["amount"])
        limit = dec(settings.get("G4_LIMIT_USD", "100000"))
        fx = repo.fx_table(cur)
        try:
            g4 = fx.requires_g4(amount, currency, limit)
            usd = fx.to_usd(amount, currency)
        except (UnknownCurrency, ValueError):
            raise HubError(422, "UNKNOWN_CURRENCY") from None
        try:
            cal = repo.calendar(cur, settings.get("DEFAULT_PLACE", "Dubai"))
            value_date = cal.on_or_after_banking_day(cal.local_date(self.db.now())).isoformat()
        except (LookupError, CalendarCoverageError):
            raise HubError(503, "CALENDAR_NOT_COVERED") from None
        return Case(case, repo.lc(cur, case["credit_ref"]), repo.beneficiary(cur, case["beneficiary_id"]), repo.holds(cur, presentation_ref), repo.ledger(cur, presentation_ref),
                    repo.instructions_of(cur, presentation_ref), None, amount, currency, usd, g4, value_date, limit)

    # ------------------------------------------------------------------ the decision
    def _gate_evidence(self, case: Case) -> tuple[list[tuple[Mapping[str, Any], ApprovalClaims]], list[Signer]]:
        """Every stored token verified (signature, gate, role, presentation) and the signer set built from them: a token that fails stops the decision (fail closed)."""
        verifier, verified = self._verifier(), []
        for row in case.ledger:
            try:
                verified.append((row, verifier.verify_evidence_token(str(row["token_jws"]), presentation_ref=case.ref)))
            except ApprovalError:
                raise Refusal("LEDGER_TOKEN_INVALID") from None
        return verified, [Signer(c.jti, c.gate, c.approver_oid, c.role, c.decision) for _, c in verified]

    def _decide(self, cur: Any, case: Case, body: Mapping[str, Any], *, now_ts: float) -> tuple[ApprovalClaims | None, str]:
        """Returns ``(g4_claims_or_None, instruction_sha)`` or raises :class:`Refusal`. Pure of side effects: the nonce is recorded later, in the transaction of the action."""
        quote = repo.fee_quote(cur, body["fee_quote_id"])
        intent = case.intent(body["fee_quote_id"])
        sha = instruction_digest(intent)
        if body["settlement_ref"] != case.settlement_ref:
            raise Refusal("SETTLEMENT_REF_MISMATCH")
        bene = case.bene
        if bene is None or not bool(bene["verified"]):
            raise Refusal("BENEFICIARY_UNVERIFIED")
        if body["creditor_record_ref"] != str(case.case["beneficiary_id"]) or str(body["creditor_agent_bic"]).strip().upper() != str(bene.get("bank_bic") or "").strip().upper():
            raise Refusal("BENEFICIARY_MISMATCH")
        remittance, credit_ref = str(body["remittance_information"]), str(case.case["credit_ref"])
        rest = re.sub(re.escape(case.ref), "", re.sub(re.escape(credit_ref), "", remittance, flags=re.I), flags=re.I)
        if len(remittance) > 140 or credit_ref.lower() not in remittance.lower() or case.ref.lower() not in remittance.lower() or not _REST.match(rest):
            raise Refusal("REMITTANCE_INVALID")
        outgoing = [remittance, *body["instruction_source_refs"], body["creditor_record_ref"], body["settlement_ref"]]
        if any(find_terms(str(t), strict_gates=True) for t in outgoing):
            raise Refusal("RESTRICTED_CONTENT")
        released = [i for i in case.prior if i["status"] == "released"]
        if released:                                                  # an identical resubmission is answered before the checks run (see ``_process``); anything else is refused
            raise Refusal("ALREADY_SUBMITTED")
        if repo.open_hold_count(cur, case.ref):
            raise Refusal("OPEN_HOLD")
        if quote is None or quote["presentation_ref"] != case.ref:
            raise Refusal("FEE_QUOTE_UNKNOWN")
        quote_expires = to_dt(quote["expires_at"])
        if quote_expires is None or quote_expires.timestamp() <= now_ts:
            raise Refusal("FEE_QUOTE_EXPIRED")

        verified, signers = self._gate_evidence(case)

        def gate_claims(gate: str, **match: Any) -> list[ApprovalClaims]:
            return [c for _, c in verified if c.gate == gate and all(getattr(c, k) == v for k, v in match.items())]

        if not gate_claims("G1", aud="workflow"):
            raise Refusal("G1_REQUIRED")
        hsa = gate_claims("HSA")
        if hsa and hsa[-1].decision == "rejected":
            raise Refusal("HSA_REJECTED")
        if case.lc is not None and case.lc["product"] == "murabaha":
            g2 = gate_claims("G2", aud="workflow")
            if not g2:
                raise Refusal("G2_REQUIRED")
            if g2[-1].decision == "refer_to_HSA" and not (hsa and hsa[-1].decision == "endorsed"):
                raise Refusal("HSA_RULING_REQUIRED")
            if g2[-1].decision not in ("approve", "refer_to_HSA"):
                raise Refusal("G2_REQUIRED")
        if case.holds:
            released_ids = {guid(h["release_token_id"]) for h in case.holds if h["status"] == "released" and h["release_token_id"] is not None}
            g3_ids = {c.jti for c in gate_claims("G3", aud="hold-release", decision="release")}
            if not released_ids or not released_ids <= g3_ids or any(h["status"] != "released" for h in case.holds):
                raise Refusal("G3_REQUIRED")
        if not case.g4_required:
            return None, sha
        return self._check_g4(cur, case, intent, verified, signers, quote_expires.timestamp()), sha

    def _check_g4(self, cur: Any, case: Case, intent: Mapping[str, Any], verified: list[tuple[Mapping[str, Any], ApprovalClaims]], signers: list[Signer], quote_expires_ts: float) -> ApprovalClaims:
        """The G4 token: any of the presentation's ``payment`` tokens, newest first; the first that verifies completely is the authorisation (signature, audience, expiry, role,
        evidence hash, expiry no later than the quote, the approver is none of the other signers, the nonce is unused). The error reported is the newest token's."""
        candidates = [(row, c) for row, c in reversed(verified) if c.gate == "G4" and c.aud == "payment"]
        if not candidates:
            raise Refusal("G4_REQUIRED")
        expected, verifier, first_error = g4_evidence_hash(intent), self._verifier(), None
        for row, _claims in candidates:
            try:
                claims = verifier.verify(str(row["token_jws"]), presentation_ref=case.ref, expected_evidence_hash=expected, gate="G4")
                if claims.exp > quote_expires_ts:
                    raise ApprovalError("EXP_EXCEEDS_QUOTE")
                if claims.decision != "approve":
                    raise ApprovalError("DECISION_NOT_APPROVE")
                check_sod(gate="G4", approver_oid=claims.approver_oid, signers=signers, exclude_token_id=claims.jti)
                if repo.nonce_used(cur, claims.nonce):
                    raise ApprovalError("NONCE_USED")
                return claims
            except ApprovalError as exc:
                first_error = first_error or exc.code
        raise Refusal(first_error or "G4_REQUIRED", G4_DETAIL + (first_error or "G4_REQUIRED") + ".")

    def _final_screen(self, case: Case, run_id: str) -> None:
        bene = case.bene or {}
        parties = [{"party_ref": "BENEFICIARY", "role": "beneficiary", "original_name": str(bene.get("name") or ""), "script": "", "normalised_name": "", "legal_form": "", "variants": [],
                    "country": str(bene.get("country") or "").strip(), "identifiers": []},
                   {"party_ref": "APPLICANT", "role": "applicant", "original_name": str((case.lc or {}).get("applicant_name") or ""), "script": "", "normalised_name": "", "legal_form": "", "variants": [],
                    "country": "", "identifiers": []}]
        if bene.get("bank_name"):
            parties.append({"party_ref": "BENEFICIARY_BANK", "role": "beneficiary_bank", "original_name": str(bene["bank_name"]), "script": "", "normalised_name": "", "legal_form": "", "variants": [],
                            "country": str(bene.get("country") or "").strip(), "identifiers": []})
        try:
            answer = self._screening.rescreen(presentation_ref=case.ref, run_id=run_id, parties=parties)
        except ScreeningUnavailable:
            raise Refusal("RESCREEN_UNAVAILABLE") from None
        if answer.get("status") != "complete" or answer.get("overall_outcome") is None:
            raise Refusal("RESCREEN_UNAVAILABLE")                    # pending is never a pass
        if answer["overall_outcome"] != "clear":
            raise Refusal("RESCREEN_HIT")

    # ------------------------------------------------------------------ submit and manual release
    def submit(self, body: Mapping[str, Any], *, agent: str) -> dict[str, Any]:
        """``submit_payment_instruction``: accepted when every check passes, otherwise a recorded refusal (an exception item). The answer is the tool contract's."""
        return self._process(dict(body), agent=agent, manual=None, resolver_oid=None)

    def manual_release(self, instruction_id: str, *, resolver_oid: str) -> dict[str, Any]:
        """The payments operations officer re-runs the same checks on a refused instruction (RL-3 exception list). It releases only when the checks now pass."""
        with self.db.tx() as cur:
            row = repo.instruction(cur, instruction_id)
            if row is None:
                raise HubError(404, "INSTRUCTION_NOT_FOUND")
            if row["status"] == "released":
                raise HubError(409, "ALREADY_RELEASED")
            if repo.open_exception(cur, instruction_id) is None:
                raise HubError(409, "NO_OPEN_EXCEPTION")
            request = json.loads(row["request_json"])
        result = self._process(request, agent=str(row["requested_by_agent"]), manual=row, resolver_oid=resolver_oid)
        if result["status"] != "accepted":
            raise HubError(409, "STILL_BLOCKED", result["refusal_reason_code"])
        return {**result, "presentation_ref": row["presentation_ref"]}          # the workbench raises payment_manually_released for this presentation (the workflow re-reads this hub before it acts)

    def _process(self, body: dict[str, Any], *, agent: str, manual: Mapping[str, Any] | None, resolver_oid: str | None) -> dict[str, Any]:
        ref = body["presentation_ref"]
        run_id = "FIN-" + uuid.uuid4().hex[:12]
        with self.db.tx() as cur:
            case = self._load(cur, ref)
            sha = instruction_digest(case.intent(body["fee_quote_id"]))
            released = [i for i in case.prior if i["status"] == "released"]
            if manual is None and any(str(i["instruction_sha256"]).strip() == sha for i in released):
                return {"submission_ref": guid(released[0]["instruction_id"]), "status": "accepted", "refusal_reason_code": "", "refusal_detail": ""}     # idempotent resubmission
            try:
                g4_claims, sha = self._decide(cur, case, body, now_ts=self.db.now().timestamp())
            except Refusal as refusal:
                return self._record_refusal(case, body, refusal, agent, manual)
        try:
            self._final_screen(case, run_id)
            return self._release(case, body, g4_claims, sha, run_id, agent, manual, resolver_oid)
        except Refusal as refusal:
            return self._record_refusal(case, body, refusal, agent, manual)
        except Exception as exc:
            if is_integrity_error(exc):
                return self._record_refusal(case, body, Refusal("NONCE_USED", G4_DETAIL + "NONCE_USED."), agent, manual)      # the nonce primary key stopped a concurrent use of the same token
            raise

    def _release(self, case: Case, body: Mapping[str, Any], claims: ApprovalClaims | None, sha: str, run_id: str, agent: str, manual: Mapping[str, Any] | None, resolver_oid: str | None) -> dict[str, Any]:
        """The action: the last checks that must be atomic with it (no hold appeared, the nonce is free) and the instruction written, in one transaction."""
        with self.db.tx() as cur:
            if repo.open_hold_count(cur, case.ref):
                raise Refusal("OPEN_HOLD")
            if claims is not None:
                try:
                    SqlNonceStore(cur, "pay.used_nonce").record(nonce=claims.nonce, token_id=claims.jti, presentation_ref=claims.presentation_ref, gate=claims.gate)
                except ApprovalError:
                    raise Refusal("NONCE_USED", G4_DETAIL + "NONCE_USED.") from None
            now = self.db.now()
            token_id = None if claims is None else claims.jti
            if manual is not None:
                if not repo.update_instruction(cur, str(manual["instruction_id"]), status="released", reason_code=None, detail=None, g4_token_id=token_id, rescreen_run_id=run_id,
                                               value_date=case.value_date, amount=case.amount, currency=case.currency, amount_usd=case.amount_usd, g4_required=case.g4_required):
                    raise HubError(409, "ALREADY_RELEASED")             # a concurrent manual release won: this transaction (nonce included) rolls back, nothing is written twice
                exc = repo.open_exception(cur, str(manual["instruction_id"]))
                if exc is not None:
                    repo.resolve_exception(cur, str(exc["exception_id"]), resolver_oid or "", now)
                instruction_id = guid(manual["instruction_id"])
            else:
                existing = [i for i in repo.instructions_of(cur, case.ref) if i["status"] == "released"]
                if existing:                                          # idempotent: the same instruction again returns the released one
                    return {"submission_ref": guid(existing[0]["instruction_id"]), "status": "accepted", "refusal_reason_code": "", "refusal_detail": ""}
                instruction_id = repo.insert_instruction(
                    cur, presentation_ref=case.ref, attempt_no=repo.next_attempt(cur, case.ref), amount=case.amount, currency=case.currency, amount_usd=case.amount_usd, g4_required=case.g4_required,
                    beneficiary_id=str(case.case["beneficiary_id"]), fee_quote_id=body["fee_quote_id"], instruction_sha=sha, g4_token_id=token_id, rescreen_run_id=run_id, agent=agent,
                    status="released", reason_code=None, detail=None, value_date=case.value_date, request=self._stored_request(body), now=now)
            log_event(_LOG, logging.INFO, "payment_released", presentation_ref=case.ref, instruction_id=instruction_id, g4=bool(claims), manual=manual is not None)
            return {"submission_ref": instruction_id, "status": "accepted", "refusal_reason_code": "", "refusal_detail": ""}

    @staticmethod
    def _stored_request(body: Mapping[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in body.items()}

    def _record_refusal(self, case: Case, body: Mapping[str, Any], refusal: Refusal, agent: str, manual: Mapping[str, Any] | None) -> dict[str, Any]:
        """Every refusal is an instruction row and an exception item for the payments operations list; the same refusal of the same instruction is not recorded twice."""
        status = "held" if refusal.code in HELD_CODES else "rejected"
        intent = case.intent(body["fee_quote_id"])
        sha = instruction_digest(intent)
        log_event(_LOG, logging.WARNING, "payment_refused", presentation_ref=case.ref, reason=refusal.code, manual=manual is not None)
        with self.db.tx() as cur:
            if manual is not None:
                if not repo.update_instruction(cur, str(manual["instruction_id"]), status=status, reason_code=refusal.code, detail=refusal.detail, g4_token_id=None, rescreen_run_id=None,
                                               value_date=case.value_date, amount=case.amount, currency=case.currency, amount_usd=case.amount_usd, g4_required=case.g4_required):
                    raise HubError(409, "ALREADY_RELEASED")             # the instruction was released meanwhile (concurrent manual release): the refusal never overwrites a released row
                exc = repo.open_exception(cur, str(manual["instruction_id"]))
                if exc is not None:
                    repo.update_exception_reason(cur, str(exc["exception_id"]), refusal.code)
                instruction_id = guid(manual["instruction_id"])
            else:
                same = next((i for i in repo.instructions_of(cur, case.ref) if i["status"] != "released" and str(i["instruction_sha256"]).strip() == sha and i["reason_code"] == refusal.code
                             and repo.open_exception(cur, str(i["instruction_id"])) is not None), None)
                if same is not None:
                    instruction_id = guid(same["instruction_id"])
                else:
                    instruction_id = repo.insert_instruction(
                        cur, presentation_ref=case.ref, attempt_no=repo.next_attempt(cur, case.ref), amount=case.amount, currency=case.currency, amount_usd=case.amount_usd,
                        g4_required=case.g4_required, beneficiary_id=str(case.case["beneficiary_id"]), fee_quote_id=body["fee_quote_id"], instruction_sha=sha, g4_token_id=None, rescreen_run_id=None,
                        agent=agent, status=status, reason_code=refusal.code, detail=refusal.detail, value_date=case.value_date, request=self._stored_request(body), now=self.db.now())
                    repo.insert_exception(cur, instruction_id, case.ref, refusal.code, self.db.now())
        return {"submission_ref": instruction_id, "status": "refused", "refusal_reason_code": refusal.code, "refusal_detail": refusal.detail}

    # ------------------------------------------------------------------ reads
    def intent(self, presentation_ref: str, fee_quote_id: str | None) -> dict[str, Any]:
        """The payment the hub would instruct, with the two hashes the workflow needs to open the G4 gate. 409 until a fee quote exists."""
        with self.db.tx() as cur:
            case = self._load(cur, presentation_ref)
            quote = repo.fee_quote(cur, fee_quote_id) if fee_quote_id else repo.latest_fee_quote(cur, presentation_ref)
        if quote is None or quote["presentation_ref"] != presentation_ref:
            raise HubError(409, "NO_FEE_QUOTE")
        intent = case.intent(str(quote["fee_quote_id"]))
        return {**intent, "amount_usd": money(case.amount_usd), "g4_required": case.g4_required, "g4_limit_usd": money(case.limit), "value_date": case.value_date,
                "fee_quote_expires_at": iso(quote["expires_at"]), "instruction_sha256": instruction_digest(intent), "g4_evidence_hash": g4_evidence_hash(intent)}

    def instruction(self, instruction_id: str) -> dict[str, Any]:
        with self.db.tx() as cur:
            row = repo.instruction(cur, instruction_id)
            if row is None:
                raise HubError(404, "INSTRUCTION_NOT_FOUND")
            return repo.instruction_view(row)

    def presentation(self, presentation_ref: str) -> dict[str, Any]:
        with self.db.tx() as cur:
            return {"presentation_ref": presentation_ref, "instructions": [repo.instruction_view(i) for i in repo.instructions_of(cur, presentation_ref)]}

    def exceptions(self, status: str | None = None) -> dict[str, Any]:
        with self.db.tx() as cur:
            return {"exceptions": repo.exceptions(cur, status)}

    def console(self, what: str, **kw: Any) -> Any:
        with self.db.tx() as cur:
            if what == "instructions":
                return {"instructions": [repo.instruction_view(i) for i in repo.all_instructions(cur)]}
            if what == "instruction":
                row = repo.instruction(cur, kw["instruction_id"])
                if row is None:
                    raise HubError(404, "NOT_FOUND")
                return repo.instruction_view(row)
            if what == "exceptions":
                return {"exceptions": repo.exceptions(cur, kw.get("status"))}
            if what == "rules":
                s = repo.settings(cur)
                return {"g4_limit_usd": f"{dec(s.get('G4_LIMIT_USD', '100000')):.2f}", "rule": "G4 applies when the amount converted to USD is strictly greater than the limit",
                        "fx_label": "synthetic, not a market rate", "fx_units_per_usd": repo.fx_rates(cur), "place": s.get("DEFAULT_PLACE", "Dubai")}
        raise HubError(404, "NOT_FOUND")
