"""Statements of approval-service on ``apr`` (owner) and its read-only views of ``wf`` and ``dir`` (interfaces sections 10.3 and 11).

``apr.approval_token`` is an append-only ledger table: INSERT with an explicit column list, never UPDATE or DELETE. The first SoD check here reads the signer set from that ledger, like the acting
systems do (``apr.signer_history`` is a convenience index of who signed what that is still written but no longer trusted by any check).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping

from tfdemo_common.fx import FxTable
from tfdemo_common.approval import Signer

from .db import guid, one, rows, stamp


def presentation(cur: Any, ref: str) -> dict[str, Any] | None:
    return one(cur, "SELECT presentation_ref, amount, currency FROM wf.presentation WHERE presentation_ref = ?", (ref,))


def settings(cur: Any) -> dict[str, str]:
    cur.execute("SELECT setting_key, setting_value FROM dir.app_setting")
    return {str(k): str(v) for k, v in cur.fetchall()}


def fx_table(cur: Any) -> FxTable:
    cur.execute("SELECT currency, units_per_usd FROM dir.fx_rate")
    found = [(str(c), Decimal(str(r))) for c, r in cur.fetchall()]
    return FxTable.from_rows(found) if found else FxTable.default()


def gate_by_id(cur: Any, gate_id: str) -> dict[str, Any] | None:
    return one(cur, "SELECT gate_id, presentation_ref, gate, opened_at, evidence_hash, required_role, deadline, status, allowed_decisions FROM apr.approval_gate WHERE gate_id = ?", (gate_id,))


def open_gate_of(cur: Any, ref: str, gate: str) -> dict[str, Any] | None:
    return one(cur, "SELECT gate_id, presentation_ref, gate, opened_at, evidence_hash, required_role, deadline, status, allowed_decisions FROM apr.approval_gate "
                    "WHERE presentation_ref = ? AND gate = ? AND status = 'open'", (ref, gate))


def insert_gate(cur: Any, *, gate_id: str, ref: str, gate: str, now: datetime, evidence_hash: str, role: str, deadline: datetime | None, allowed: str) -> None:
    cur.execute("INSERT INTO apr.approval_gate (gate_id, presentation_ref, gate, opened_at, evidence_hash, required_role, deadline, status, allowed_decisions) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)",
                (gate_id, ref, gate, stamp(now), evidence_hash.lower(), role, None if deadline is None else stamp(deadline), allowed))


def close_gate(cur: Any, gate_id: str, now: datetime) -> bool:
    """Conditional update: only one signer closes an open gate (a concurrent second signature finds it closed)."""
    cur.execute("UPDATE apr.approval_gate SET status = 'signed', closed_at = ? WHERE gate_id = ? AND status = 'open'", (stamp(now), gate_id))
    return cur.rowcount == 1


def expire_gate(cur: Any, gate_id: str, now: datetime) -> None:
    """A gate whose deadline passed (a G4 gate outlives its fee quote at most until the workflow opens it again) is closed as ``expired``; nothing can sign it."""
    cur.execute("UPDATE apr.approval_gate SET status = 'expired', closed_at = ? WHERE gate_id = ? AND status = 'open'", (stamp(now), gate_id))


def gates_of(cur: Any, ref: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT g.gate_id, g.gate, g.status, g.required_role, g.opened_at, g.deadline, g.closed_at, g.allowed_decisions, t.token_id, t.decision "
                     "FROM apr.approval_gate g LEFT JOIN apr.approval_token t ON t.gate_id = g.gate_id WHERE g.presentation_ref = ? ORDER BY g.opened_at, g.gate", (ref,))


def signers_of(cur: Any, ref: str) -> list[Signer]:
    """The signers of the presentation from the LEDGER (``apr.approval_token``: append-only, UPDATE and DELETE denied), as the acting systems rebuild them; ``apr.signer_history`` is only an index
    and is not read here. The approval-service does not hold the verification key, so the stored claims columns are read; the acting systems still verify every stored JWS."""
    cur.execute("SELECT token_id, gate, approver_oid, role, decision FROM apr.approval_token WHERE presentation_ref = ?", (ref,))
    return [Signer(guid(t), str(g), guid(o), str(r), str(d)) for t, g, o, r, d in cur.fetchall()]


def finding_editors(cur: Any, ref: str) -> list[str]:
    cur.execute("SELECT editor_oid FROM wf.finding_decision WHERE presentation_ref = ? AND action = 'edit'", (ref,))
    return sorted({guid(r[0]) for r in cur.fetchall()})


def insert_token(cur: Any, claims: Mapping[str, Any], *, gate_id: str, now: datetime, jws: str, iat: datetime, exp: datetime, auth_time: datetime) -> None:
    cur.execute(
        "INSERT INTO apr.approval_token (token_id, gate_id, presentation_ref, gate, aud, decision, evidence_hash, approver_oid, approver_upn, role, nonce, kid, iat_utc, exp_utc, auth_time_utc, token_jws, signed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (claims["jti"], gate_id, claims["presentation_ref"], claims["gate"], claims["aud"], claims["decision"], claims["evidence_hash"], claims["approver_oid"], claims["approver_upn"][:256],
         claims["role"], claims["nonce"], claims["kid"][:256], stamp(iat), stamp(exp), stamp(auth_time), jws, stamp(now)))
    cur.execute("INSERT INTO apr.signer_history (token_id, presentation_ref, gate, approver_oid, role, signed_at) VALUES (?, ?, ?, ?, ?, ?)",
                (claims["jti"], claims["presentation_ref"], claims["gate"], claims["approver_oid"], claims["role"], stamp(now)))
