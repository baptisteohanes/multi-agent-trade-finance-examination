"""The rules of approval-service (interfaces sections 7, 11 and 18; Details section 6). Every refusal is a stable reason code; nothing here echoes a token or a body.

What decides a signature, in this order (the first failing step refuses):

1. the approver is the forwarded **user** token validated by the middleware (``AuthContext.approver``): ``oid``, ``upn``, ``roles`` and ``auth_time`` come from nowhere else, and an
   app-only token (the workbench identity, an agent or a project identity) never reaches this code (403 at the middleware); the body cannot carry identity (``extra="forbid"``);
2. the gate exists, belongs to the presentation and is open (a gate closes with its first signature);
3. the user holds the gate's role (G1 ``Examiner``, G2 and HSA ``ShariaBoard``, G3 ``Compliance.Officer``, G4 ``SecondApprover``);
4. fresh authentication: ``auth_time`` at most 300 s old (checked again here although the middleware checked it with its own skew);
5. the decision is one the gate accepts (a closed gate with a wrong decision would strand the case); an HSA ruling carries a non-empty reference;
6. segregation of duties by ``oid``: G1 the editor of a finding is not the approver, G2 and G3 never the same person, G4 the approver is none of the earlier signers;
7. G4 only above the USD limit (synthetic FX table), ``exp`` never beyond the fee-quote expiry.

Only then Key Vault signs, and the token, the signer-history row and the gate closure are written in ONE transaction: a signing failure leaves the gate open and nothing recorded.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

from tfdemo_common.approval import GATE_ROLE, ApprovalError, check_sod
from tfdemo_common.auth import UserIdentity
from tfdemo_common.fx import UnknownCurrency
from tfdemo_common.hashing import evidence_hash

from . import repository as repo
from .config import STEP_UP_SECONDS
from .db import Db, guid, iso, new_id, to_dt
from .signing import Signer, SigningUnavailable, sign_jws

# gate -> decision -> token audience (interfaces section 7.1)
DECISIONS: Mapping[str, Mapping[str, str]] = {
    "G1": {"approve": "workflow", "refuse": "notice"},
    "G2": {"approve": "workflow", "refer_to_HSA": "workflow"},
    "HSA": {"endorsed": "workflow", "rejected": "workflow"},
    "G3": {"release": "hold-release"},
    "G4": {"approve": "payment"},
}
HSA_REFERENCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{2,63}$")
SKEW_SECONDS = 60


class Refused(Exception):
    """The request is refused: ``status`` is the HTTP status, ``code`` the reason code the workbench shows."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


def hsa_ruling_digest(gate_evidence_hash: str, ruling: str, hsa_reference: str) -> str:
    """Evidence hash of an HSA ruling token (interfaces 7.1: "ruling record digest including ``hsa_reference``"). The workflow recomputes it with the same one-line formula."""
    return evidence_hash({"gate_evidence_hash": gate_evidence_hash.lower(), "hsa_reference": hsa_reference.strip(), "ruling": ruling})


def _parse_deadline(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Refused(422, "INVALID_DEADLINE") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class ApprovalService:
    def __init__(self, db: Db, signer: Signer, *, ttl_seconds: int = 1800, clock: Callable[[], datetime] | None = None) -> None:
        self._db, self._signer, self._ttl = db, signer, ttl_seconds
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ open a gate (workflow)
    def open_gate(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        ref, gate, evidence = body["presentation_ref"], body["gate"], str(body["evidence_hash"]).lower()
        offered = list(body.get("allowed_decisions") or DECISIONS[gate])
        if not offered or any(d not in DECISIONS[gate] for d in offered) or len(set(offered)) != len(offered):
            raise Refused(422, "DECISION_NOT_ALLOWED")
        deadline = _parse_deadline(body.get("deadline"))
        allowed = ",".join(offered)
        now = self._clock()
        with self._db.tx() as cur:
            pres = repo.presentation(cur, ref)
            if pres is None:
                raise Refused(404, "PRESENTATION_UNKNOWN")
            if gate == "G4":
                if deadline is None:
                    raise Refused(422, "DEADLINE_REQUIRED")                       # the token ``exp`` never exceeds the fee-quote expiry
                try:
                    limit = Decimal(repo.settings(cur).get("G4_LIMIT_USD", "100000"))
                    if not repo.fx_table(cur).requires_g4(pres["amount"], str(pres["currency"]).strip(), limit):
                        raise Refused(422, "G4_NOT_REQUIRED")                      # both the approval service and the payment hub enforce the limit
                except (UnknownCurrency, InvalidOperation):
                    raise Refused(422, "CURRENCY_UNKNOWN") from None
            existing = repo.open_gate_of(cur, ref, gate)
            if existing is not None and to_dt(existing["deadline"]) is not None and to_dt(existing["deadline"]) <= now:
                repo.expire_gate(cur, guid(existing["gate_id"]), now)               # the quote behind an open G4 gate ran out: a new gate may replace it
                existing = None
            if existing is not None:
                return self._existing(existing, evidence, allowed)
            gate_id = new_id()
            try:
                repo.insert_gate(cur, gate_id=gate_id, ref=ref, gate=gate, now=now, evidence_hash=evidence, role=GATE_ROLE[gate], deadline=deadline, allowed=allowed)
            except Exception as exc:
                from tfdemo_common.sql import is_integrity_error

                if not is_integrity_error(exc):
                    raise
                raise Refused(409, "GATE_OPEN_DIFFERENT") from None               # a concurrent open of the same gate won the unique index
        return 201, self._gate_view(gate_id, ref, gate, "open", GATE_ROLE[gate], evidence, deadline, allowed)

    def _existing(self, row: Mapping[str, Any], evidence: str, allowed: str) -> tuple[int, dict[str, Any]]:
        if str(row["evidence_hash"]).strip().lower() != evidence or (row["allowed_decisions"] or "") != allowed:
            raise Refused(409, "GATE_OPEN_DIFFERENT")                              # the open gate stays as it was opened; the workflow must cancel it first (not offered in the demo)
        return 200, self._gate_view(guid(row["gate_id"]), row["presentation_ref"], row["gate"], row["status"], row["required_role"], evidence, to_dt(row["deadline"]), allowed)

    @staticmethod
    def _gate_view(gate_id: str, ref: str, gate: str, status: str, role: str, evidence: str, deadline: datetime | None, allowed: str) -> dict[str, Any]:
        return {"gate_id": gate_id, "presentation_ref": ref, "gate": gate, "status": status, "required_role": role, "evidence_hash": evidence, "deadline": iso(deadline), "allowed_decisions": allowed.split(",")}

    # ------------------------------------------------------------------ sign (workbench app token + the user's own token)
    def sign(self, body: Mapping[str, Any], user: UserIdentity | None) -> dict[str, Any]:
        if user is None:
            raise Refused(401, "MISSING_USER_ASSERTION")
        gate, ref, decision = body["gate"], body["presentation_ref"], body["decision"]
        now = self._clock()
        needed_role = GATE_ROLE[gate]
        if needed_role not in user.roles:
            raise Refused(403, "ROLE_MISMATCH")
        if user.auth_time is None or now.timestamp() - user.auth_time > STEP_UP_SECONDS or user.auth_time - now.timestamp() > SKEW_SECONDS:
            raise Refused(403, "STALE_AUTH")
        if not user.upn:
            raise Refused(403, "IDENTITY_INCOMPLETE")
        try:
            oid = str(uuid.UUID(user.oid)).lower()
        except (ValueError, AttributeError):
            raise Refused(403, "IDENTITY_INCOMPLETE") from None
        if gate == "HSA":
            reference = (body.get("hsa_reference") or "").strip()
            if reference and not HSA_REFERENCE.match(reference):                      # optional here (the workbench carries the reference in the hsa_ruling event); when given, the signature binds it
                raise Refused(422, "HSA_REFERENCE_INVALID")
        elif body.get("hsa_reference") is not None:
            raise Refused(422, "HSA_REFERENCE_NOT_ALLOWED")
        else:
            reference = ""

        with self._db.tx() as cur:
            row = repo.gate_by_id(cur, str(body["gate_id"]).lower())
            if row is None:
                raise Refused(404, "GATE_UNKNOWN")
            if row["presentation_ref"] != ref or row["gate"] != gate:
                raise Refused(409, "GATE_MISMATCH")
            if row["status"] != "open":
                raise Refused(409, "GATE_NOT_OPEN")
            allowed = [d for d in (row["allowed_decisions"] or ",".join(DECISIONS[gate])).split(",") if d in DECISIONS[gate]]
            if decision not in allowed:
                raise Refused(422, "DECISION_NOT_ALLOWED")
            try:
                check_sod(gate=gate, approver_oid=oid, signers=repo.signers_of(cur, ref), finding_editor_oids=repo.finding_editors(cur, ref) if gate == "G1" else ())
            except ApprovalError as exc:
                raise Refused(403, exc.code) from None
            evidence = str(row["evidence_hash"]).strip().lower()
            if gate == "HSA" and reference:
                evidence = hsa_ruling_digest(evidence, decision, reference)
            iat = now.replace(microsecond=0)
            exp = iat + timedelta(seconds=self._ttl)
            if gate == "G4":
                deadline = to_dt(row["deadline"])
                if deadline is None or deadline <= now:
                    raise Refused(409, "GATE_EXPIRED")                              # no G4 token outlives its fee quote
                exp = min(exp, deadline.replace(microsecond=0))
            if not repo.close_gate(cur, str(body["gate_id"]).lower(), now):
                raise Refused(409, "GATE_NOT_OPEN")                                # a concurrent signature closed it first
            try:
                kid = self._signer.key_id()
                claims = {
                    "v": 1, "jti": new_id(), "gate": gate, "aud": DECISIONS[gate][decision], "presentation_ref": ref, "decision": decision, "evidence_hash": evidence,
                    "approver_upn": user.upn, "approver_oid": oid, "role": needed_role, "nonce": new_id(), "kid": kid, "iat": int(iat.timestamp()), "exp": int(exp.timestamp()),
                    "auth_time": int(user.auth_time),
                }
                jws = sign_jws(self._signer, claims, kid=kid)
            except SigningUnavailable:
                raise Refused(503, "SIGNING_UNAVAILABLE") from None                # the transaction rolls back: the gate stays open
            repo.insert_token(cur, claims, gate_id=str(body["gate_id"]).lower(), now=now, jws=jws, iat=iat, exp=exp, auth_time=datetime.fromtimestamp(user.auth_time, timezone.utc))
        return {"token_id": claims["jti"], "gate": gate, "decision": decision, "aud": claims["aud"], "exp": claims["exp"]}

    # ------------------------------------------------------------------ status (workflow and workbench)
    def gates(self, ref: str) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            found = repo.gates_of(cur, ref)
        return [{"gate_id": guid(g["gate_id"]), "gate": g["gate"], "status": g["status"], "required_role": g["required_role"], "opened_at": iso(g["opened_at"]), "deadline": iso(g["deadline"]),
                 "closed_at": iso(g["closed_at"]), "allowed_decisions": (g["allowed_decisions"] or "").split(",") if g["allowed_decisions"] else list(DECISIONS[g["gate"]]),
                 "token_id": guid(g["token_id"]) if g["token_id"] else None, "decision": g["decision"]} for g in found]
