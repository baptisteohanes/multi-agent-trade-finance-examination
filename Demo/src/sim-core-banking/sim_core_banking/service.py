"""Orchestration of sim-core-banking: one transaction per request; every answer is computed from the rows read inside it."""

from __future__ import annotations

import logging
from typing import Any, Mapping

from tfdemo_common.approval import ApprovalError, ApprovalTokenVerifier, PublicKeyProvider, SqlNonceStore
from tfdemo_common.calendar import CalendarCoverageError, eocn_deadline, freeze_deadline
from tfdemo_common.redact import log_event

from . import repository as repo
from .db import Db, iso

_LOG = logging.getLogger("tfdemo.corebanking")
ALERT_SEVERITY_BASE = {"SANCTIONS": "high", "DUAL_USE": "medium", "OTHER": "low"}
RELEASE_DECISION = "release"                    # the only outcome of G3 (research F2 T09; "keep hold" is not a defined decision)
STATUS_FOR = {"NONCE_USED": 409}


class BankingError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


class CoreBankingService:
    def __init__(self, db: Db, keys: PublicKeyProvider) -> None:
        self.db = db
        self._keys = keys

    def _verifier(self) -> ApprovalTokenVerifier:
        return ApprovalTokenVerifier(self._keys, audience="hold-release", clock=lambda: self.db.now().timestamp())

    # ------------------------------------------------------------------ place_hold
    def place_hold(self, body: Mapping[str, Any], *, agent: str) -> dict[str, Any]:
        """A hold is placed only for a screening run of the same presentation that matched, naming entities of that run. Idempotent per run and per presentation (one open hold)."""
        ref, run_id = body["presentation_ref"], body["run_id"]
        with self.db.tx() as cur:
            run = repo.get_run(cur, run_id)
            if run is None:
                raise BankingError(422, "RUN_NOT_FOUND")
            if run["presentation_ref"] != ref:
                raise BankingError(422, "RUN_PRESENTATION_MISMATCH")
            if run["status"] != "completed":
                raise BankingError(422, "RUN_NOT_COMPLETE")
            if run["overall_outcome"] not in ("review", "potential_match"):
                raise BankingError(422, "RUN_HAS_NO_MATCH")
            wanted = set(body["entity_refs"])
            if not wanted or not wanted <= repo.matched_entities(cur, run_id):
                raise BankingError(422, "ENTITY_NOT_MATCHED")
            same_run = repo.hold_by_run(cur, ref, run_id)
            if same_run is not None:
                return self._hold_answer(same_run, started=False)
            existing = repo.open_hold(cur, ref)
            if existing is not None:                                   # one hold per presentation: a later run does not freeze the funds twice
                log_event(_LOG, logging.INFO, "hold_already_open", presentation_ref=ref)
                return self._hold_answer(existing, started=False)
            now = self.db.now()
            try:
                params, cal = repo.clock_context(cur)
                freeze_due, eocn_due = freeze_deadline(now, params), eocn_deadline(cal, now, params)
            except (LookupError, CalendarCoverageError):
                raise BankingError(503, "CALENDAR_NOT_COVERED") from None   # fail closed: the clocks come from data (Details section 5)
            hold = repo.insert_hold(cur, presentation_ref=ref, run_id=run_id, amount=run["value_amount"] if run["value_amount"] is not None else 0,
                                    currency=str(run["value_currency"] or "USD").strip(), reason_code=body["reason_code"], agent=agent, now=now, freeze_due=freeze_due, eocn_due=eocn_due)
            log_event(_LOG, logging.INFO, "hold_placed", presentation_ref=ref, run_id=run_id, hold_id=str(hold["hold_id"]).lower(), agent=agent)
            return self._hold_answer(hold, started=True)

    @staticmethod
    def _hold_answer(hold: Mapping[str, Any], *, started: bool) -> dict[str, Any]:
        return {"hold_ref": str(hold["hold_id"]).lower(), "placed_at": iso(hold["placed_at"]), "clocks_started": started}

    # ------------------------------------------------------------------ reads
    def holds(self, presentation_ref: str | None = None, status: str | None = None) -> dict[str, Any]:
        with self.db.tx() as cur:
            now = self.db.now()
            return {"holds": [repo.hold_view(h, repo.clocks_of(cur, h["hold_id"]), now) for h in repo.holds_of(cur, presentation_ref, status)]}

    def hold(self, hold_id: str) -> dict[str, Any]:
        with self.db.tx() as cur:
            h = repo.get_hold(cur, hold_id)
            if h is None:
                raise BankingError(404, "HOLD_NOT_FOUND")
            return repo.hold_view(h, repo.clocks_of(cur, hold_id), self.db.now())

    # ------------------------------------------------------------------ release (G3)
    def release(self, hold_id: str, token: str) -> dict[str, Any]:
        """Release a hold with a valid G3 ``hold-release`` token. Signature, audience, expiry, presentation, role, evidence hash, the signer set rebuilt from the ledger and the nonce
        are all checked here, in one transaction with the release: a refusal changes nothing (the hold stays, the nonce is not consumed)."""
        with self.db.tx() as cur:
            hold = repo.get_hold(cur, hold_id)
            if hold is None:
                raise BankingError(404, "HOLD_NOT_FOUND")
            if hold["status"] != "open":
                raise BankingError(409, "HOLD_NOT_OPEN")
            try:
                claims = self._verifier().authorise(
                    token, presentation_ref=hold["presentation_ref"], gate="G3", expected_evidence_hash=repo.hold_digest(hold),
                    stored_tokens=repo.ledger_tokens(cur, hold["presentation_ref"]), nonce_store=SqlNonceStore(cur, "cbs.used_nonce"),
                )
            except ApprovalError as exc:
                log_event(_LOG, logging.WARNING, "hold_release_refused", hold_id=hold_id, reason=exc.code)
                raise BankingError(STATUS_FOR.get(exc.code, 403), exc.code) from None
            if claims.decision != RELEASE_DECISION:
                raise BankingError(403, "DECISION_NOT_RELEASE")             # raising rolls the nonce insert back with everything else
            if not repo.release_hold(cur, hold_id, claims.jti, self.db.now()):
                raise BankingError(409, "HOLD_NOT_OPEN")
            log_event(_LOG, logging.INFO, "hold_released", hold_id=hold_id, token_id=claims.jti)
            released = repo.get_hold(cur, hold_id) or hold
            return {"hold_id": hold_id.lower(), "status": "released", "released_at": iso(released["released_at"]), "release_token_id": claims.jti}

    # ------------------------------------------------------------------ AML alerts
    def raise_alert(self, body: Mapping[str, Any], *, agent: str) -> dict[str, Any]:
        """Write-only for agents: the answer carries the alert reference and time, never the case. The alert must be supported by the data of its run."""
        ref, run_id, kind = body["presentation_ref"], body["run_id"], body["alert_type"]
        with self.db.tx() as cur:
            run = repo.get_run(cur, run_id)
            if run is None:
                raise BankingError(422, "RUN_NOT_FOUND")
            if run["presentation_ref"] != ref:
                raise BankingError(422, "RUN_PRESENTATION_MISMATCH")
            if run["status"] != "completed":
                raise BankingError(422, "RUN_NOT_COMPLETE")
            existing = repo.alert_by_key(cur, ref, run_id, kind)
            if existing is not None:
                return {"alert_ref": str(existing["alert_id"]).lower(), "raised_at": iso(existing["raised_at"])}
            flags = repo.run_tbml_flags(cur, run_id)
            severity = ALERT_SEVERITY_BASE.get(kind, "low")
            if kind == "SANCTIONS":
                if not repo.matched_entities(cur, run_id):
                    raise BankingError(422, "ALERT_NOT_SUPPORTED_BY_RUN")
            elif kind == "TBML":
                if not flags:
                    raise BankingError(422, "ALERT_NOT_SUPPORTED_BY_RUN")
                if not set(body["rule_ids"]) <= {f["rule_id"] for f in flags}:
                    raise BankingError(422, "UNKNOWN_RULE_ID")
                severity = "high" if any(f["result"] == "alert_recommended" for f in flags if not body["rule_ids"] or f["rule_id"] in body["rule_ids"]) else "medium"
            elif kind == "DUAL_USE":
                if not repo.goods_classes(cur, ref) & {"dual_use", "controlled"}:
                    raise BankingError(422, "ALERT_NOT_SUPPORTED_BY_RUN")
            now = self.db.now()
            case_id = repo.case_for(cur, ref, severity, now)
            alert_id = repo.insert_alert(cur, presentation_ref=ref, run_id=run_id, alert_type=kind, severity=severity, agent=agent, case_id=case_id, rule_ids=list(body["rule_ids"]),
                                         summary=body["summary"], now=now)
            log_event(_LOG, logging.INFO, "aml_alert_raised", presentation_ref=ref, run_id=run_id, alert_type=kind, severity=severity)
            return {"alert_ref": alert_id, "raised_at": iso(now)}

    # ------------------------------------------------------------------ console (read only)
    def console(self, what: str, **kw: Any) -> Any:
        with self.db.tx() as cur:
            now = self.db.now()
            if what == "holds":
                return {"holds": [repo.hold_view(h, repo.clocks_of(cur, h["hold_id"]), now) for h in repo.holds_of(cur, kw.get("presentation_ref"), kw.get("status"))]}
            if what == "hold":
                h = repo.get_hold(cur, kw["hold_id"])
                if h is None:
                    raise BankingError(404, "NOT_FOUND")
                return repo.hold_view(h, repo.clocks_of(cur, kw["hold_id"]), now)
            if what == "alerts":
                return {"alerts": repo.alerts_of(cur, presentation_ref=kw.get("presentation_ref"))}
            if what == "cases":
                return {"cases": repo.cases(cur)}
            if what == "case":
                detail = repo.case_detail(cur, kw["case_id"])
                if detail is None:
                    raise BankingError(404, "NOT_FOUND")
                return detail
        raise BankingError(404, "NOT_FOUND")
