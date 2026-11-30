"""Gate status of a presentation, rebuilt from the stored signed tokens (informational: the acting systems enforce the gates themselves).

Every stored token is verified (signature with the Key Vault public key, gate, role, presentation) before it counts; a token that does not verify is ignored here and reported in
``invalid_tokens`` (the payment hub and the hold-release API fail closed on the same input). ``apr.signer_history`` is never read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from tfdemo_common.approval import ApprovalClaims, ApprovalError, ApprovalTokenVerifier, Signer, check_sod

from .db import guid, iso


@dataclass
class GateStatus:
    gate: str
    applicable: bool
    approved: bool = False
    token_id: str = ""
    approver_role: str = ""
    signed_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"gate": self.gate, "applicable": self.applicable, "approved": self.approved, "token_id": self.token_id, "approver_role": self.approver_role, "signed_at": self.signed_at}


@dataclass
class GateReport:
    gates: list[GateStatus]
    invalid_tokens: int = 0
    hsa_rejected: bool = False
    verified: list[tuple[Mapping[str, Any], ApprovalClaims]] = field(default_factory=list)

    @property
    def cleared(self) -> bool:
        return all(g.approved for g in self.gates if g.applicable)


def verify_ledger(rows: Sequence[Mapping[str, Any]], verifier: ApprovalTokenVerifier, presentation_ref: str) -> tuple[list[tuple[Mapping[str, Any], ApprovalClaims]], int]:
    verified, invalid = [], 0
    for row in rows:
        try:
            verified.append((row, verifier.verify_evidence_token(str(row["token_jws"]), presentation_ref=presentation_ref)))
        except ApprovalError:
            invalid += 1
    return verified, invalid


def _status(gate: str, applicable: bool, pick: tuple[Mapping[str, Any], ApprovalClaims] | None) -> GateStatus:
    if pick is None:
        return GateStatus(gate, applicable)
    row, claims = pick
    return GateStatus(gate, applicable, True, claims.jti, claims.role, iso(row["signed_at"]) or "")


def evaluate(rows: Sequence[Mapping[str, Any]], verifier: ApprovalTokenVerifier, presentation_ref: str, *, murabaha: bool, holds: Sequence[Mapping[str, Any]], g4_required: bool) -> GateReport:
    verified, invalid = verify_ledger(rows, verifier, presentation_ref)

    def latest(gate: str, **match: Any) -> tuple[Mapping[str, Any], ApprovalClaims] | None:
        found = [(r, c) for r, c in verified if c.gate == gate and all(getattr(c, k) == v for k, v in match.items())]
        return found[-1] if found else None

    g1 = latest("G1", aud="workflow")
    g2_raw = latest("G2")
    hsa = latest("HSA")
    referred = g2_raw is not None and g2_raw[1].decision == "refer_to_HSA"
    g2 = g2_raw if g2_raw is not None and (g2_raw[1].decision == "approve" or (referred and hsa is not None and hsa[1].decision == "endorsed")) else None
    g3 = None
    release_ids = {guid(h["release_token_id"]) for h in holds if h["status"] == "released" and h["release_token_id"] is not None}
    if holds and all(h["status"] == "released" for h in holds):
        g3_tokens = {c.jti: (r, c) for r, c in verified if c.gate == "G3" and c.aud == "hold-release" and c.decision == "release"}
        if release_ids and release_ids <= set(g3_tokens):
            g3 = g3_tokens[sorted(release_ids)[-1]]
    g4 = latest("G4", aud="payment", decision="approve")

    gates = [_status("G1", True, g1), _status("G2", murabaha, g2), _status("G3", bool(holds), g3), _status("G4", g4_required, g4)]
    if referred:
        gates.insert(2, _status("HSA", True, hsa if hsa is not None and hsa[1].decision == "endorsed" else None))
    return GateReport(gates, invalid, bool(hsa is not None and hsa[1].decision == "rejected"), verified)


# ------------------------------------------------------------------ the approved-case record: what must be in the ledger before the case may be written
class NotApprovable(Exception):
    """The gate tokens of the ledger do not support an approved case. ``code`` is stable; ``missing`` names the gates whose valid token was not found."""

    def __init__(self, code: str, missing: Sequence[str] = ()) -> None:
        super().__init__(code)
        self.code, self.missing = code, list(missing)


def require_cleared_for_record(rows: Sequence[Mapping[str, Any]], verifier: ApprovalTokenVerifier, presentation_ref: str, *, murabaha: bool, holds: Sequence[Mapping[str, Any]]) -> GateReport:
    """The independent second check behind ``POST /tf/approved-cases`` (the workflow decided already; this system does not take its word).

    Required, each as a **verified token of the ledger** (signature by ``kid``, gate, role, presentation; ``exp`` is not a condition because the record is written after the signing moment):
    G1 ``approve`` (audience ``workflow``); for a Murabaha credit G2 ``approve`` or, after ``refer_to_HSA``, an HSA ``endorsed`` ruling; for every held case a G3 ``release`` token on
    each released hold. G4 is not required: it is signed after the record exists (the payment hub and ``get_approved_case`` enforce it).

    Segregation of duties is checked against the signer set **rebuilt from every verified token** (never ``apr.signer_history``): the signer of G2 is not a signer of G3, in either order.
    One stored token that does not verify fails the whole check (fail closed), as in the signer-set rebuild of the library."""
    report = evaluate(rows, verifier, presentation_ref, murabaha=murabaha, holds=holds, g4_required=False)
    if report.invalid_tokens:
        raise NotApprovable("LEDGER_TOKEN_INVALID")
    if report.hsa_rejected:
        raise NotApprovable("HSA_REJECTED", ["HSA"])
    by_id = {c.jti: c for _, c in report.verified}
    missing = [g.gate for g in report.gates if g.applicable and not g.approved]
    g1 = next((g for g in report.gates if g.gate == "G1"), None)
    if g1 is not None and g1.approved and by_id[g1.token_id].decision != "approve":
        missing.insert(0, "G1")
    if missing:
        raise NotApprovable("GATES_NOT_CLEARED", missing)
    signers = [Signer(c.jti, c.gate, c.approver_oid, c.role, c.decision) for _, c in report.verified]
    to_check = [by_id[g.token_id] for g in report.gates if g.gate == "G2" and g.approved]
    release_ids = {guid(h["release_token_id"]) for h in holds if h["release_token_id"] is not None}
    to_check += [c for c in by_id.values() if c.gate == "G3" and c.jti in release_ids]
    for claims in to_check:
        try:
            check_sod(gate=claims.gate, approver_oid=claims.approver_oid, signers=signers, exclude_token_id=claims.jti)
        except ApprovalError as exc:
            raise NotApprovable(exc.code) from None
    return report
