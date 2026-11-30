"""Request bodies of approval-service. ``extra="forbid"``: a body that carries approver fields (``approver_oid``, ``role``, ``auth_time`` ...) is refused with 422 instead of ignored,
so identity can never be smuggled in next to the forwarded user token."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Gate = Literal["G1", "G2", "G3", "G4", "HSA"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OpenGate(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    gate: Gate
    evidence_hash: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    deadline: str | None = Field(default=None, max_length=40)                  # ISO 8601 instant; G4: the fee-quote expiry (the token ``exp`` never exceeds it)
    allowed_decisions: list[str] | None = Field(default=None, max_length=4)


class Sign(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    gate: Gate
    decision: str = Field(min_length=1, max_length=48)
    gate_id: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    hsa_reference: str | None = Field(default=None, max_length=64)             # mandatory for the HSA ruling, refused on any other gate
