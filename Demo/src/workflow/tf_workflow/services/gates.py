"""The workflow's own records of gates, hold clocks and the refusal submission (``wf.gate_context``, ``wf.hold_clock``, ``wf.refusal_submission``) and its read of the token ledger.

``wf.gate_context`` is what the workflow computed when it opened a gate: the evidence hash, the audience and the decisions it expects. A signed token is accepted as an event only when it
matches THIS row (independent second check); ``apr.approval_gate`` is the approval service's own record and is never read here. The ledger ``apr.approval_token`` is read
only to resolve a ``token_id`` to the compact JWS and to rebuild the signer set (demo shortcut, interfaces 10.3).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from tfdemo_common.sql import is_integrity_error, rows_as_dicts

from .casedata import jloads, parse_dt
from .db import Db
from .events import EventRecorder

_LOG = logging.getLogger("tf_workflow.clocks")


def stamp(at: datetime | None) -> str | None:
    return None if at is None else at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


class GateStore:
    def __init__(self, db: Db, events: EventRecorder, *, clock: Callable[[], datetime] | None = None) -> None:
        self._db, self._events = db, events
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ gates
    def record_gate(self, ref: str, *, gate_id: str, gate: str, evidence_hash: str, expected_aud: str, allowed: list[str], outcome: str | None, subject_ref: str | None,
                    deadline: datetime | None, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Remember an opened gate with its event and journal entry. Idempotent per ``gate_id`` (a retried activity records nothing twice). ``extra`` goes into the event detail
        (a re-opened gate says which gate it replaces and why)."""
        with self._db.tx() as cur:
            cur.execute("SELECT gate_id FROM wf.gate_context WHERE gate_id = ?", (gate_id,))
            if cur.fetchone():
                return {"recorded": False}
            cur.execute("INSERT INTO wf.gate_context (gate_id, presentation_ref, gate, evidence_hash, expected_aud, allowed_decisions, outcome, subject_ref, opened_at, deadline_at, status) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open')",
                        (gate_id, ref, gate, evidence_hash.lower(), expected_aud, ",".join(allowed), outcome, subject_ref, stamp(self._clock()), stamp(deadline)))
            self._events.record(cur, ref, "gate_opened", detail={"gate": gate, "gate_id": gate_id, "outcome": outcome, "deadline_at": None if deadline is None else deadline.isoformat(), **dict(extra or {})})
        return {"recorded": True}

    def cancel_gate(self, gate_id: str) -> bool:
        """Close an open gate that was replaced (a G4 gate whose fee quote ran out): nothing signed on it is accepted any more (``_context_for`` finds open gates only). Idempotent."""
        with self._db.tx() as cur:
            cur.execute("UPDATE wf.gate_context SET status = 'cancelled' WHERE gate_id = ? AND status = 'open'", (gate_id,))
            return bool(cur.rowcount)

    def open_gate(self, ref: str, gate: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT gate_id, presentation_ref, gate, evidence_hash, expected_aud, allowed_decisions, outcome, subject_ref, opened_at, deadline_at, status, decided_token_id "
                        "FROM wf.gate_context WHERE presentation_ref = ? AND gate = ? AND status = 'open' ORDER BY opened_at DESC", (ref, gate))
            found = rows_as_dicts(cur)
        return self._view(found[0]) if found else None

    def gate(self, gate_id: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT gate_id, presentation_ref, gate, evidence_hash, expected_aud, allowed_decisions, outcome, subject_ref, opened_at, deadline_at, status, decided_token_id "
                        "FROM wf.gate_context WHERE gate_id = ?", (gate_id,))
            found = rows_as_dicts(cur)
        return self._view(found[0]) if found else None

    def gates(self, ref: str) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            cur.execute("SELECT gate_id, presentation_ref, gate, evidence_hash, expected_aud, allowed_decisions, outcome, subject_ref, opened_at, deadline_at, status, decided_token_id "
                        "FROM wf.gate_context WHERE presentation_ref = ? ORDER BY opened_at", (ref,))
            return [self._view(r) for r in rows_as_dicts(cur)]

    @staticmethod
    def _view(r: Mapping[str, Any]) -> dict[str, Any]:
        return {**r, "gate_id": str(r["gate_id"]).lower(), "evidence_hash": str(r["evidence_hash"]).strip().lower(), "allowed": str(r["allowed_decisions"]).split(","),
                "opened_at": parse_dt(r["opened_at"]), "deadline_at": parse_dt(r["deadline_at"]), "decided_token_id": None if r["decided_token_id"] is None else str(r["decided_token_id"]).lower()}

    def mark_decided(self, cur: Any, gate_id: str, token_id: str, decision: str) -> None:
        """Close the gate with its token. The decision is kept in ``outcome`` for every gate but G1 (whose ``outcome`` already says compliant or refusal)."""
        cur.execute("UPDATE wf.gate_context SET status = 'decided', decided_token_id = ?, decided_at = ?, outcome = CASE WHEN gate = 'G1' THEN outcome ELSE ? END WHERE gate_id = ? AND status = 'open'",
                    (token_id, stamp(self._clock()), decision, gate_id))

    # ------------------------------------------------------------------ the token ledger (read-only)
    def token(self, token_id: str | None, ref: str) -> dict[str, Any] | None:
        if not isinstance(token_id, str) or not token_id.strip():        # no token (an event that lost its payload): nothing is in the ledger for it, never an AttributeError
            return None
        with self._db.tx() as cur:
            cur.execute("SELECT token_id, presentation_ref, gate, aud, decision, evidence_hash, approver_oid, role, token_jws, signed_at FROM apr.approval_token WHERE token_id = ? AND presentation_ref = ?",
                        (token_id.lower(), ref))
            found = rows_as_dicts(cur)
        return found[0] if found else None

    def ledger(self, ref: str) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            cur.execute("SELECT token_id, gate, aud, decision, evidence_hash, approver_oid, approver_upn, role, nonce, kid, iat_utc, exp_utc, auth_time_utc, token_jws, signed_at FROM apr.approval_token "
                        "WHERE presentation_ref = ? ORDER BY signed_at, token_id", (ref,))
            return rows_as_dicts(cur)

    # ------------------------------------------------------------------ hold clocks
    def add_hold_clocks(self, ref: str, hold: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Register the hold's clocks (freeze 24 h, EOCN 5 working days; started and due as core banking reports them). Idempotent per hold and clock."""
        added = []
        with self._db.tx() as cur:
            for c in hold.get("clocks", []):
                cur.execute("SELECT 1 FROM wf.hold_clock WHERE hold_id = ? AND clock_type = ?", (hold["hold_id"], c["clock_type"]))
                if cur.fetchone():
                    continue
                cur.execute("INSERT INTO wf.hold_clock (presentation_ref, hold_id, clock_type, started_at, due_at) VALUES (?, ?, ?, ?, ?)",
                            (ref, hold["hold_id"], c["clock_type"], stamp(parse_dt(c["started_at"])), stamp(parse_dt(c["due_at"]))))
                added.append({"hold_id": hold["hold_id"], "clock_type": c["clock_type"], "due_at": parse_dt(c["due_at"])})
        return added

    def hold_clocks(self, ref: str) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            cur.execute("SELECT hold_id, clock_type, started_at, due_at, fired_at FROM wf.hold_clock WHERE presentation_ref = ? ORDER BY due_at", (ref,))
            return [{**r, "due_at": parse_dt(r["due_at"]), "fired_at": parse_dt(r["fired_at"])} for r in rows_as_dicts(cur)]

    def fire_hold_clock(self, ref: str, hold_id: str, clock_type: str, *, caught_up: bool, due_at: datetime) -> dict[str, Any]:
        """A hold clock came due. Never paused, never reset; idempotent. The EOCN deadline is a breach (supervisor risk ``high``); the 24 h freeze clock is an escalation."""
        eocn = clock_type == "eocn"
        with self._db.tx() as cur:
            cur.execute("SELECT fired_at FROM wf.hold_clock WHERE hold_id = ? AND clock_type = ?", (hold_id, clock_type))
            row = cur.fetchone()
            if row is None:
                cur.execute("SELECT 1 FROM wf.presentation WHERE presentation_ref = ?", (ref,))
                if cur.fetchone() is None:                                   # the case itself was deleted (Reset-Demo, a partial purge): an orphaned orchestration, not a data defect
                    _LOG.warning("clock_case_gone ref=%s clock=%s:%s", ref, clock_type, hold_id, extra={"event": "clock_case_gone", "presentation_ref": ref, "clock": f"{clock_type}:{hold_id}"})
                    return {"recorded": False, "orphaned": True}
                raise KeyError(f"{hold_id}/{clock_type}")                    # the case exists but the hold clock row does not: a real data defect
            if row[0] is not None:
                return {"recorded": False}
            now = stamp(self._clock())
            cur.execute("UPDATE wf.hold_clock SET fired_at = ?, caught_up = ? WHERE hold_id = ? AND clock_type = ?", (now, int(caught_up), hold_id, clock_type))
            if eocn:
                cur.execute("UPDATE wf.workflow_state SET supervisor_risk = 'high', updated_at = ? WHERE presentation_ref = ?", (now, ref))
            self._events.record(cur, ref, "breach_fired" if eocn else "escalation_fired", caught_up=caught_up,
                                detail={"clock": clock_type, "scope": "hold", "hold_id": hold_id, "due_at": due_at.astimezone(timezone.utc).isoformat(), "caught_up": caught_up,
                                        **({"supervisor_risk": "high"} if eocn else {})})
        return {"recorded": True, "supervisor_risk": "high" if eocn else None}

    # ------------------------------------------------------------------ refusal submission
    def refusal(self, ref: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT presentation_ref, refusal_id, package_sha256, package_json, g1_token_id, status, attempts, last_http_status, last_reason, accepted_at, issued_at, bank_ref, cannot_issue, export_blob "
                        "FROM wf.refusal_submission WHERE presentation_ref = ?", (ref,))
            found = rows_as_dicts(cur)
        if not found:
            return None
        r = found[0]
        return {**r, "package": jloads(r["package_json"], {}), "g1_token_id": str(r["g1_token_id"]).lower()}

    def save_refusal(self, ref: str, *, refusal_id: str, package: Mapping[str, Any], sha256: str, g1_token_id: str) -> None:
        with self._db.tx() as cur:
            cur.execute("SELECT 1 FROM wf.refusal_submission WHERE presentation_ref = ?", (ref,))
            if cur.fetchone():
                return
            cur.execute("INSERT INTO wf.refusal_submission (presentation_ref, refusal_id, package_sha256, package_json, g1_token_id, status, attempts, updated_at) VALUES (?, ?, ?, ?, ?, 'built', 0, ?)",
                        (ref, refusal_id, sha256, json.dumps(package, ensure_ascii=False, sort_keys=True), g1_token_id, stamp(self._clock())))

    def update_refusal(self, ref: str, **changes: Any) -> None:
        allowed = {"status", "attempts", "last_http_status", "last_reason", "accepted_at", "issued_at", "bank_ref", "cannot_issue", "export_blob"}
        if not changes or set(changes) - allowed:
            raise ValueError("unexpected refusal columns")
        values = []
        for k, v in changes.items():
            values.append(stamp(v) if isinstance(v, datetime) else (int(v) if isinstance(v, bool) else v))
        with self._db.tx() as cur:
            cur.execute("UPDATE wf.refusal_submission SET " + ", ".join(f"{k} = ?" for k in changes) + ", updated_at = ? WHERE presentation_ref = ?", (*values, stamp(self._clock()), ref))

    # ------------------------------------------------------------------ decision record pointer
    def decision_record(self, ref: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT record_id, presentation_ref, record_type, blob_container, blob_name, sha256, created_at FROM wf.decision_record WHERE presentation_ref = ? AND record_type = 'decision_record'", (ref,))
            found = rows_as_dicts(cur)
        return found[0] if found else None

    def save_decision_record(self, ref: str, *, record_id: str, blob_name: str, sha256: str) -> None:
        with self._db.tx() as cur:
            try:
                cur.execute("INSERT INTO wf.decision_record (record_id, presentation_ref, record_type, blob_container, blob_name, sha256, created_at) VALUES (?, ?, 'decision_record', 'evidence', ?, ?, ?)",
                            (record_id, ref, blob_name, sha256, stamp(self._clock())))
            except Exception as exc:
                if not is_integrity_error(exc):
                    raise
