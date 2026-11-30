"""Orchestration of sim-trade-finance: one transaction per request; every answer is computed from the rows read inside it."""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping

from tfdemo_common.approval import ApprovalError, ApprovalTokenVerifier, PublicKeyProvider, SqlNonceStore
from tfdemo_common.calendar import CalendarCoverageError
from tfdemo_common.fx import UnknownCurrency
from tfdemo_common.hashing import evidence_hash
from tfdemo_common.redact import log_event
from tfdemo_common.sql import is_integrity_error
from tfdemo_common.tipping_off import find_terms

from . import gates, refusal, repository as repo
from .db import Db, dec, iso, iso_date, jloads, money, new_id, stamp, to_dt

_LOG = logging.getLogger("tfdemo.tradefinance")
FAULT_SETTING = "SIM_TF_REFUSAL_FAULT"                       # dir.app_setting (workbench-owned): none | http_5xx | rejected
FAULT_FIRST_N_SETTING = "SIM_TF_REFUSAL_FAULT_FIRST_N"       # dir.app_setting: 0 or absent = every call, n = the first n calls only (a retry then succeeds)
FEE_TTL_SETTING = "SIM_TF_FEE_QUOTE_TTL_MINUTES"             # default 60
VALUE_WINDOW_SETTING = "SIM_VALUE_DATE_WINDOW_BANKING_DAYS"  # default 2
RULES_LABEL_SETTING = "LC_RULES_LABEL"                       # default "UCP 600"
_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-+*])\s*")
STATUS_FOR = {"NONCE_USED": 409}


class TradeFinanceError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


class TradeFinanceService:
    def __init__(self, db: Db, keys: PublicKeyProvider) -> None:
        self.db = db
        self._keys = keys

    def _verifier(self, audience: str = "workflow") -> ApprovalTokenVerifier:
        return ApprovalTokenVerifier(self._keys, audience=audience, clock=lambda: self.db.now().timestamp())

    # ------------------------------------------------------------------ letters of credit
    def credit_terms(self, credit_ref: str) -> dict[str, Any]:
        """``get_credit_terms``: the LC master and its amendments. Free-text fields are returned as ``untrusted_*`` data."""
        with self.db.tx() as cur:
            lc = repo.lc(cur, credit_ref)
            if lc is None:
                raise TradeFinanceError(404, "CREDIT_NOT_FOUND")
            rules = repo.settings(cur).get(RULES_LABEL_SETTING, "UCP 600")
            amendments = repo.amendments(cur, credit_ref)
        fields = [{"tag": tag, "item": n, "untrusted_text": text} for tag, raw in (("46A", lc["field_46a_text"]), ("47A", lc["field_47a_text"]))
                  for n, text in enumerate((_ITEM.sub("", line).strip() for line in str(raw or "").splitlines() if line.strip()), 1)]
        return {
            "credit_ref": lc["credit_ref"], "rules": rules, "applicant_name": lc["applicant_name"], "beneficiary_id": lc["beneficiary_id"], "amount": money(lc["amount"]),
            "currency": str(lc["currency"]).strip(), "tolerance_plus_percent": float(lc["tolerance_plus_pct"]), "tolerance_minus_percent": float(lc["tolerance_minus_pct"]),
            "expiry_date": iso_date(lc["expiry_date"]), "expiry_place": lc["expiry_place"], "latest_shipment_date": iso_date(lc["latest_shipment_date"]),
            "presentation_days": int(lc["presentation_days"]), "product": lc["product"], "sharia_clause_flag": bool(lc["sharia_clause_flag"]), "version_no": int(lc["version_no"]),
            "status": lc["status"], "untrusted_fields": fields,
            "amendments": [{"number": int(a["amendment_no"]), "date": iso_date(a["effective_date"]), "status": a["status"], "untrusted_changes": str(a["changes_json"])} for a in amendments],
        }

    def contracts(self, credit_ref: str) -> dict[str, Any]:
        """``get_contract_terms``: the Murabaha contracts of the credit with their terms (untrusted text) and the sale figures."""
        with self.db.tx() as cur:
            lc = repo.lc(cur, credit_ref)
            if lc is None:
                raise TradeFinanceError(404, "CREDIT_NOT_FOUND")
            found = repo.contracts(cur, credit_ref)
        out = []
        for c in found:
            terms = {str(t["term_key"]).lower(): str(t["term_value"]) for t in c["terms"]}
            out.append({"contract_id": c["contract_id"], "murabaha_ref": c["contract_id"], "contract_type": c["contract_type"], "customer_name": c["customer_name"],
                        "currency": str(c["currency"]).strip(), "cost_price": money(c["cost_price"]), "status": c["status"],
                        "sale_figures": {"cost": money(c["cost_price"]), "profit": terms.get("profit_amount", terms.get("profit", "")), "sale_price": terms.get("selling_price", terms.get("sale_price", ""))},
                        "terms": [{"clause": t["term_key"], "untrusted_text": str(t["term_value"])} for t in c["terms"]]})
        return {"credit_ref": credit_ref, "qualifying_clause_present": bool(lc["sharia_clause_flag"]), "contracts": out}

    def contract_events(self, contract_id: str) -> dict[str, Any]:
        """``get_transaction_events``: the events in the order they were recorded."""
        with self.db.tx() as cur:
            if repo.contract(cur, contract_id) is None:
                raise TradeFinanceError(404, "CONTRACT_NOT_FOUND")
            found = repo.events(cur, contract_id)
        out = []
        for e in found:
            detail = jloads(e["detail_json"], {}) or {}
            out.append({"event_id": str(e["event_id"]), "type": e["event_type"], "date": iso(e["occurred_at"]), "recorded_by_role": e["actor_label"] or "",
                        "evidence": [{"document_id": str(x.get("document_id", "")), "page": int(x.get("page", 0)), "untrusted_description": str(x.get("description", ""))}
                                     for x in detail.get("evidence", []) if isinstance(x, Mapping)]})
        return {"murabaha_ref": contract_id, "events": out}

    # ------------------------------------------------------------------ approved case
    def _value_dates(self, cur: Any) -> tuple[str, str]:
        settings = repo.settings(cur)
        window = int(settings.get(VALUE_WINDOW_SETTING, "2") or 2)
        try:
            cal = repo.calendar(cur, settings.get("DEFAULT_PLACE", "Dubai"))
            start = cal.on_or_after_banking_day(cal.local_date(self.db.now()))
            return start.isoformat(), cal.add_banking_days(start, window).isoformat()
        except (LookupError, CalendarCoverageError):
            raise TradeFinanceError(503, "CALENDAR_NOT_COVERED") from None

    def approved_case(self, presentation_ref: str) -> dict[str, Any]:
        """``get_approved_case``: what the release agent may see. Gate status comes from the verified ledger tokens, hold status from core banking's table, the limit from the
        settings and the synthetic FX table: none of it is read from a stored verdict."""
        with self.db.tx() as cur:
            case = repo.approved_case(cur, presentation_ref)
            if case is None:
                raise TradeFinanceError(404, "NO_APPROVED_CASE")
            lc = repo.lc(cur, case["credit_ref"])
            bene = repo.beneficiary(cur, case["beneficiary_id"])
            settings = repo.settings(cur)
            g4_required = repo.fx_table(cur).requires_g4(dec(case["amount"]), str(case["currency"]).strip(), dec(settings.get("G4_LIMIT_USD", "100000")))
            holds = repo.holds(cur, presentation_ref)
            report = gates.evaluate(repo.ledger(cur, presentation_ref), self._verifier(), presentation_ref, murabaha=bool(lc and lc["product"] == "murabaha"), holds=holds, g4_required=g4_required)
            date_from, date_to = self._value_dates(cur)
        hold_status = "none" if not holds else ("open" if any(h["status"] == "open" for h in holds) else "released")
        return {
            "state": "cleared" if report.cleared and hold_status != "open" else "not_cleared", "settlement_ref": case["settlement_ref"] or f"STL-{presentation_ref}",
            "approved_amount": money(case["amount"]), "currency": str(case["currency"]).strip(), "value_date_from": date_from, "value_date_to": date_to,
            "gates": [g.as_dict() for g in report.gates], "hold_status": hold_status, "beneficiary_record_ref": case["beneficiary_id"], "beneficiary_bank_bic": (bene or {}).get("bank_bic") or "",
            "credit_ref": str(case["credit_ref"]),            # the payment hub's remittance rule needs it (credit number + presentation reference); the agent has no other source of it
            "untrusted_credit_charges": str((lc or {}).get("field_71d_text") or "").strip(),   # field 71D of the credit: who bears the charges; "" = the credit is silent (the agent then uses the stated default SHAR)
            "untrusted_instructions_credit": case["untrusted_instructions_credit"] or "", "untrusted_instructions_presentation": case["untrusted_instructions_presentation"] or "",
            "above_second_approval_limit": g4_required,
        }

    # ------------------------------------------------------------------ approved case: the writer (workflow)
    def create_approved_case(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """``POST /tf/approved-cases``: the only writer of ``tfs.approved_case``. Returns ``(http_status, body)``: ``201`` created, ``200`` identical duplicate, ``409`` a different record
        exists, ``422`` the body or the gate tokens of the ledger do not support the record, ``404`` unknown credit. The workflow decided that the case is cleared; this system does not take its
        word: the beneficiary, the USD amount, the G4 requirement and the credit's instruction text are derived from its own data (the presentation's instruction text is the workflow's reviewed
        draft payee, stored as untrusted text), and the gate tokens are verified from ``apr.approval_token``."""
        ref = body["presentation_ref"]
        amount = dec(body["amount"])
        if amount <= 0 or body["settlement_ref"] != f"STL-{ref}":
            return 422, {"error": "INVALID_ARGUMENTS" if amount <= 0 else "SETTLEMENT_REF_MISMATCH"}
        for attempt in (1, 2):
            try:
                return self._record_once(body, ref, amount)
            except Exception as exc:
                if attempt == 1 and is_integrity_error(exc):
                    continue                                          # a concurrent request wrote the record first: answer from what it stored
                raise
        raise AssertionError("unreachable")

    def _record_once(self, body: Mapping[str, Any], ref: str, amount: Any) -> tuple[int, dict[str, Any]]:
        currency, credit_ref, settlement_ref = body["currency"], body["credit_ref"], body["settlement_ref"]
        with self.db.tx() as cur:
            lc = repo.lc(cur, credit_ref)
            if lc is None:
                raise TradeFinanceError(404, "CREDIT_NOT_FOUND")
            existing = repo.approved_case(cur, ref)
            if existing is not None:
                same = (str(existing["credit_ref"]) == credit_ref and str(existing["currency"]).strip() == currency and dec(existing["amount"]) == amount
                        and (existing["settlement_ref"] or f"STL-{ref}") == settlement_ref)
                if not same:
                    raise TradeFinanceError(409, "CASE_CONFLICT")
                return 200, self._case_receipt(existing, created=False)
            if not lc["beneficiary_id"] or repo.beneficiary(cur, lc["beneficiary_id"]) is None:
                return 422, {"error": "NO_BENEFICIARY"}
            fx = repo.fx_table(cur)
            limit = dec(repo.settings(cur).get("G4_LIMIT_USD", "100000"))
            try:
                amount_usd, g4_required = fx.to_usd(amount, currency), fx.requires_g4(amount, currency, limit)
            except UnknownCurrency:
                return 422, {"error": "CURRENCY_UNKNOWN"}
            try:
                gates.require_cleared_for_record(repo.ledger(cur, ref), self._verifier(), ref, murabaha=lc["product"] == "murabaha", holds=repo.holds(cur, ref))
            except gates.NotApprovable as exc:
                log_event(_LOG, logging.WARNING, "approved_case_refused", presentation_ref=ref, reason=exc.code, missing=",".join(exc.missing))
                return 422, {"error": exc.code, **({"missing": exc.missing} if exc.missing else {})}
            now = self.db.now()
            # the credit's own text comes from the LC master; the presentation's payment instruction is the workflow's reviewed draft payee, stored as received (third-party text, never
            # interpreted here; empty when the workflow sent none, never invented)
            instructions_credit = "\n".join(line for line in (_ITEM.sub("", raw).strip() for raw in str(lc["field_47a_text"] or "").splitlines()) if line)[:4000]
            instructions_presentation = str(body.get("instructions_presentation") or "").strip()[:4000]
            repo.insert_approved_case(cur, presentation_ref=ref, credit_ref=credit_ref, beneficiary_id=str(lc["beneficiary_id"]), amount=amount, currency=currency, amount_usd=amount_usd,
                                      g4_required=g4_required, now=now, settlement_ref=settlement_ref, instructions_credit=instructions_credit, instructions_presentation=instructions_presentation)
            log_event(_LOG, logging.INFO, "approved_case_recorded", presentation_ref=ref, g4_required=g4_required)
            return 201, self._case_receipt(repo.approved_case(cur, ref) or {}, created=True)

    @staticmethod
    def _case_receipt(case: Mapping[str, Any], *, created: bool) -> dict[str, Any]:
        return {"status": "created" if created else "duplicate", "presentation_ref": case["presentation_ref"], "settlement_ref": case["settlement_ref"] or f"STL-{case['presentation_ref']}",
                "amount_usd": money(case["amount_usd"]), "g4_required": bool(case["g4_required"]), "approved_at": iso(case["approved_at"])}

    # ------------------------------------------------------------------ Sharia fee quote
    def fee_quote(self, presentation_ref: str, settlement_ref: str) -> dict[str, Any]:
        """``get_sharia_fees``: fee lines from the active fee rules for the case currency (actual-cost basis in ``sharia_basis``), bound to the presentation, with an expiry."""
        with self.db.tx() as cur:
            case = repo.approved_case(cur, presentation_ref)
            if case is None:
                raise TradeFinanceError(404, "NO_APPROVED_CASE")
            if settlement_ref != (case["settlement_ref"] or f"STL-{presentation_ref}"):
                raise TradeFinanceError(422, "SETTLEMENT_REF_MISMATCH")
            now = self.db.now()
            existing = repo.latest_quote(cur, presentation_ref)
            if existing is not None and existing["expires_at"] is not None and self._after(existing["expires_at"], now):
                return self._quote_view(existing)
            currency = str(case["currency"]).strip()
            rules = repo.fee_rules(cur, currency)
            items, total = [], Decimal("0")
            base = dec(case["amount"])
            for r in rules:
                amount = (base * dec(r["rate_pct"]) / 100) if r["rate_pct"] is not None else Decimal("0")
                if r["flat_amount"] is not None:
                    amount += dec(r["flat_amount"])
                if r["min_amount"] is not None:
                    amount = max(amount, dec(r["min_amount"]))
                if r["max_amount"] is not None:
                    amount = min(amount, dec(r["max_amount"]))
                amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                if amount > 0:
                    items.append({"code": r["fee_type"], "description": r["sharia_basis"] or r["fee_type"], "amount": f"{amount:.2f}", "currency": currency})
                    total += amount
            ttl = int(repo.settings(cur).get(FEE_TTL_SETTING, "60") or 60)
            version = "fees-" + evidence_hash(sorted((r["fee_rule_id"], str(r["rate_pct"]), str(r["flat_amount"]), str(r["min_amount"]), str(r["max_amount"])) for r in rules))[:8]
            quote_id = "FQ-" + new_id()[:10].upper()
            sha = evidence_hash({"presentation_ref": presentation_ref, "settlement_ref": settlement_ref, "items": items, "total": f"{total:.2f}", "currency": currency})
            repo.insert_quote(cur, quote_id=quote_id, presentation_ref=presentation_ref, rule_id=rules[0]["fee_rule_id"] if rules else None, amount=total, currency=currency, now=now,
                              expires_at=now + timedelta(minutes=ttl), sha=sha, items=items, version=version)
            return self._quote_view(repo.latest_quote(cur, presentation_ref) or {})

    @staticmethod
    def _after(expires_at: Any, now: Any) -> bool:
        expires = to_dt(expires_at)
        return expires is not None and expires > now

    @staticmethod
    def _quote_view(q: Mapping[str, Any]) -> dict[str, Any]:
        return {"fee_quote_id": q["fee_quote_id"], "fee_service_version": q["fee_service_version"] or "", "items": jloads(q["items_json"], []) or [], "total": f"{dec(q['amount']):.2f}",
                "currency": str(q["currency"]).strip(), "expires_at": iso(q["expires_at"])}

    # ------------------------------------------------------------------ refusal intake (workflow)
    def _fault(self) -> tuple[str, int] | None:
        """The simulator fault to apply to this call, if any (RJ-11): the mode is a ``dir.app_setting`` value, the count of served faults is simulator state."""
        with self.db.tx() as cur:
            settings = repo.settings(cur)
            mode = (settings.get(FAULT_SETTING) or "none").strip().lower()
            if mode not in ("http_5xx", "rejected"):
                return None
            first_n = int(settings.get(FAULT_FIRST_N_SETTING, "0") or 0)
            served = repo.fault_calls(cur, FAULT_SETTING)
            if first_n > 0 and served >= first_n:
                return None
            repo.bump_fault(cur, FAULT_SETTING, self.db.now())
            return mode, served + 1

    def refusal_intake(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """``POST /tf/refusal-packages``: returns ``(http_status, body)`` with status ``accepted`` (201), ``duplicate`` (200) or ``rejected`` (422); a different body for the same
        presentation is 409. A simulated 5xx raises ``TradeFinanceError(503)``."""
        fault = self._fault()
        if fault is not None:
            log_event(_LOG, logging.WARNING, "refusal_intake_fault", mode=fault[0], call=fault[1])
            if fault[0] == "http_5xx":
                raise TradeFinanceError(503, "SIMULATED_FAULT")
            return 422, {"status": "rejected", "reason_code": "SIMULATED_REJECTION"}
        try:
            package = refusal.validate(body["package"])
        except refusal.PackageRejected as exc:
            return 422, {"status": "rejected", "reason_code": exc.code}
        body_sha, ref = refusal.digest(package), package["presentation_ref"]
        for attempt in (1, 2):
            try:
                return self._intake_once(package, body_sha, ref, body["g1_token"], list(body.get("finding_editor_oids") or []))
            except Exception as exc:
                if attempt == 1 and is_integrity_error(exc):
                    continue                                          # a concurrent request stored the package first: answer from what it stored
                raise
        raise AssertionError("unreachable")

    def _intake_once(self, package: Mapping[str, Any], body_sha: str, ref: str, token: str, editors: list[str]) -> tuple[int, dict[str, Any]]:
        with self.db.tx() as cur:
            existing = repo.package_by_presentation(cur, ref)
            if existing is not None:
                if str(existing["body_sha256"]).strip() != body_sha:
                    raise TradeFinanceError(409, "BODY_CONFLICT")
                return 200, {"status": "duplicate", **self._receipt(cur, existing)}
            if repo.package(cur, package["refusal_id"]) is not None:
                raise TradeFinanceError(409, "BODY_CONFLICT")        # the refusal id belongs to another presentation
            try:
                claims = self._verifier("notice").authorise(token, presentation_ref=ref, gate="G1", expected_evidence_hash=body_sha,
                                                            stored_tokens=[r["token_jws"] for r in repo.ledger(cur, ref)], nonce_store=SqlNonceStore(cur, "tfs.used_nonce"),
                                                            finding_editor_oids=editors)
            except ApprovalError as exc:
                log_event(_LOG, logging.WARNING, "refusal_rejected", presentation_ref=ref, reason=exc.code)
                if exc.code == "NONCE_USED":
                    return 422, {"status": "rejected", "reason_code": "NONCE_USED"}
                return 422, {"status": "rejected", "reason_code": exc.code}
            now = self.db.now()
            repo.insert_package(cur, package_id=package["refusal_id"], presentation_ref=ref, body_sha=body_sha, token_id=claims.jti, now=now)
            ack_sha = evidence_hash({"package_id": package["refusal_id"], "presentation_ref": ref, "body_sha256": body_sha, "g1_token_id": claims.jti, "received_at": iso(now), "status": "accepted"})
            repo.insert_ack(cur, package_id=package["refusal_id"], ack_sha=ack_sha, issued_at=None, bank_ref=None, cannot_issue=False, now=now)
            log_event(_LOG, logging.INFO, "refusal_accepted", presentation_ref=ref, package_id=package["refusal_id"])
            return 201, {"status": "accepted", **self._receipt(cur, repo.package(cur, package["refusal_id"]) or {})}

    @staticmethod
    def _receipt(cur: Any, pkg: Mapping[str, Any]) -> dict[str, Any]:
        view = repo.package_view(cur, pkg)
        return {"package_id": view["package_id"], "presentation_ref": view["presentation_ref"], "received_at": view["received_at"], "ack": view["ack"]}

    def refusal_status(self, package_id: str) -> dict[str, Any]:
        """``GET /tf/refusal-packages/{id}``: acknowledgement and issuance status."""
        with self.db.tx() as cur:
            pkg = repo.package(cur, package_id)
            if pkg is None:
                raise TradeFinanceError(404, "PACKAGE_NOT_FOUND")
            return repo.package_view(cur, pkg)

    def record_issuance(self, package_id: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """The trade operations officer's record of issuance (or ``cannot_issue``), delivered by the workflow. Idempotent; a different record for an issued package is 409."""
        cannot = bool(body.get("cannot_issue"))
        issued_at, bank_ref = body.get("issued_at"), body.get("bank_ref")
        if cannot == bool(issued_at or bank_ref) or (not cannot and not (issued_at and bank_ref)):
            raise TradeFinanceError(422, "INVALID_ARGUMENTS")
        issued = None
        if issued_at:
            try:
                issued = to_dt(issued_at)      # any ISO 8601 instant, normalised to UTC: 'Z', '+00:00' (workflow) and '+04:00' of one instant are the same record
            except ValueError:
                raise TradeFinanceError(422, "INVALID_ARGUMENTS") from None
        if bank_ref and find_terms(bank_ref, strict_gates=True):
            raise TradeFinanceError(422, "RESTRICTED_CONTENT")
        with self.db.tx() as cur:
            pkg = repo.package(cur, package_id)
            if pkg is None:
                raise TradeFinanceError(404, "PACKAGE_NOT_FOUND")
            view = repo.package_view(cur, pkg)
            if view["issuance"] is not None:
                same = view["issuance"]["cannot_issue"] == cannot and (cannot or (view["issuance"]["bank_ref"] == bank_ref and view["issuance"]["issued_at"] == iso(issued)))
                if not same:
                    raise TradeFinanceError(409, "ISSUANCE_CONFLICT")
                return view
            now = self.db.now()
            ack_sha = evidence_hash({"package_id": package_id, "cannot_issue": cannot, "issued_at": iso(issued), "bank_ref": bank_ref, "recorded_at": iso(now)})
            repo.insert_ack(cur, package_id=package_id, ack_sha=ack_sha, issued_at=None if issued is None else stamp(issued), bank_ref=bank_ref, cannot_issue=cannot, now=now)
            repo.set_package_status(cur, package_id, "cannot_issue" if cannot else "issued")
            return repo.package_view(cur, repo.package(cur, package_id) or pkg)

    # ------------------------------------------------------------------ console (read only)
    def console(self, what: str, **kw: Any) -> Any:
        with self.db.tx() as cur:
            if what == "credits":
                return {"credits": [{"credit_ref": c["credit_ref"], "applicant_name": c["applicant_name"], "currency": str(c["currency"]).strip(), "amount": money(c["amount"]),
                                     "product": c["product"], "status": c["status"], "expiry_date": iso_date(c["expiry_date"]), "version_no": int(c["version_no"])} for c in repo.all_credits(cur)]}
            if what == "contracts":
                return {"contracts": [{**{k: c[k] for k in ("contract_id", "contract_type", "customer_name", "status")}, "currency": str(c["currency"]).strip(), "cost_price": money(c["cost_price"]),
                                       "terms": len(c["terms"])} for c in repo.contracts(cur, kw["credit_ref"])]}
            if what == "approved":
                return {"approved_cases": [{"presentation_ref": a["presentation_ref"], "credit_ref": a["credit_ref"], "amount": money(a["amount"]), "currency": str(a["currency"]).strip(),
                                            "approved_at": iso(a["approved_at"])} for a in repo.all_approved_cases(cur)]}
            if what == "refusals":
                return {"refusals": [repo.package_view(cur, p) for p in repo.all_packages(cur)]}
            if what == "fee_quotes":
                return {"fee_quotes": [{"fee_quote_id": q["fee_quote_id"], "presentation_ref": q["presentation_ref"], "total": f"{dec(q['amount']):.2f}", "currency": str(q["currency"]).strip(),
                                        "quoted_at": iso(q["quoted_at"]), "expires_at": iso(q["expires_at"])} for q in repo.all_quotes(cur)]}
            if what == "settings":
                s = repo.settings(cur)
                return {"label": "simulator settings: they change how this simulated bank system behaves and are not bank data",
                        "refusal_intake_fault": s.get(FAULT_SETTING, "none"), "refusal_intake_fault_first_n": int(s.get(FAULT_FIRST_N_SETTING, "0") or 0),
                        "fault_calls_served": repo.fault_calls(cur, FAULT_SETTING), "fee_quote_ttl_minutes": int(s.get(FEE_TTL_SETTING, "60") or 60),
                        "value_date_window_banking_days": int(s.get(VALUE_WINDOW_SETTING, "2") or 2)}
        raise TradeFinanceError(404, "NOT_FOUND")
