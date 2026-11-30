"""Request bodies of sim-trade-finance."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FeeQuoteRequest(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    settlement_ref: str = Field(min_length=1, max_length=64)


class ApprovedCaseRequest(_Strict):
    """The workflow sends only what it holds; the beneficiary, the USD amount, the G4 requirement and the credit's instruction text are derived by the service from its own data.
    ``instructions_presentation`` is the one free text the workflow adds: the reviewed settlement instruction the presentation carries (the draft's payee), stored as untrusted third-party text."""

    presentation_ref: str = Field(min_length=1, max_length=32)
    credit_ref: str = Field(min_length=1, max_length=64)
    amount: str = Field(min_length=1, max_length=24, pattern=r"^[0-9]{1,15}(\.[0-9]{1,4})?$")     # decimal(19,4); a string so a float can never decide a gate
    currency: str = Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    settlement_ref: str = Field(min_length=1, max_length=64)
    instructions_presentation: str = Field(default="", max_length=4000)


class RefusalIntake(_Strict):
    package: dict[str, Any]                                       # validated against the allow-list schema in ``refusal.py`` (unknown keys are a rejection, not a 422)
    g1_token: str = Field(min_length=20, max_length=16384)        # the compact JWS of the G1 ``notice`` token
    finding_editor_oids: list[str] = Field(default_factory=list, max_length=200)   # who last edited each approved finding (maker-checker second check)


class IssuanceRecord(_Strict):
    issued_at: str | None = Field(default=None, max_length=40)
    bank_ref: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9._/-]+$")
    cannot_issue: bool = False
