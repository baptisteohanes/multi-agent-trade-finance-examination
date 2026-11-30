"""Request bodies of sim-payment-hub. ``SubmitPaymentInstruction`` mirrors the generated tool contract (``submit_payment_instruction``): there is no amount, currency, value date or token in
it, because the hub fills the first three from the approved case and the calendar and reads the approval tokens from the ledger itself."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SubmitPaymentInstruction(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    settlement_ref: str = Field(min_length=1, max_length=64)
    fee_quote_id: str = Field(min_length=1, max_length=64)
    creditor_record_ref: str = Field(min_length=1, max_length=64)
    creditor_agent_bic: str = Field(min_length=1, max_length=11)
    intermediary_agent_bic: str = Field(default="", max_length=11)
    charge_bearer: Literal["SHAR", "CRED", "DEBT"]
    remittance_information: str = Field(max_length=140)
    instruction_source_refs: list[str] = Field(default_factory=list, max_length=20)
