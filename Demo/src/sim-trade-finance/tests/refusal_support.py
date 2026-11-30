"""Helpers of the refusal intake tests (kept out of ``support.py`` so that file stays a pure fixture module)."""

from __future__ import annotations

import uuid
from typing import Any

import support
from sim_trade_finance import refusal

G1_OID = str(uuid.uuid4())


def package(*, refusal_id: str = "RF-1", presentation_ref: str = "PRS-1", description: str = "Invoice total exceeds the credit amount plus tolerance") -> dict[str, Any]:
    return {
        "schema_version": refusal.SCHEMA_VERSION, "refusal_id": refusal_id, "presentation_ref": presentation_ref, "credit_ref": "LC-1", "presentation_date": "2027-01-12",
        "discrepancies": [{"code": "AMT-TOL", "category": "amounts_and_tolerances", "description": description, "clause": "UCP 600 Art. 30(b)", "document_ref": "DOC-INV-1"}],
        "document_disposition": "held_pending_presenter_instructions", "issue_by": "2027-01-19",
    }


def refusal_token(env, pkg: dict[str, Any], *, ref: str | None = None, token_ref: str | None = None, evidence: str | None = None, ledger: bool = True, aud: str = "notice",
                  oid: str | None = None, gate: str = "G1", **kw: Any) -> tuple[str, dict[str, Any]]:
    """A G1 refusal token over the package digest (audience ``notice``), recorded in the ledger as the approval service would."""
    token, claims = support.approval_token(gate, token_ref or ref or pkg["presentation_ref"], evidence or refusal.digest(pkg), oid=oid or G1_OID, aud=aud, decision=kw.pop("decision", "refuse"), **kw)
    if ledger:
        env.db.ledger(token, claims)
    return token, claims


def intake(client, headers, pkg: dict[str, Any], token: str, editors: list[str] | None = None):
    body: dict[str, Any] = {"package": pkg, "g1_token": token}
    if editors is not None:
        body["finding_editor_oids"] = editors
    return client.post("/tf/refusal-packages", json=body, headers=headers)


def restricted_terms() -> list[str]:
    """Terms of the multilingual tipping-off list, one per category and language, as they would appear inside a discrepancy text."""
    return ["investigation", "sanctions", "AML review", "on hold", "screening", "compliance", "money laundering", "تجميد", "غسل الأموال", "blanchiment", "gel des avoirs", "S a n c t i o n s", "ѕаnсtions"]
