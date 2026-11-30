"""Request models of the workbench API. Every model forbids unknown fields; none carries an approver identity (the identity of a signer, reviewer or controller comes only from the verified token)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

REF = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
GUID = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
CODE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
SEGMENT = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class PresentationIn(Strict):
    credit_ref: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._/-]{1,64}$")
    presentation_date: date
    amount: Decimal = Field(gt=0, max_digits=19, decimal_places=4)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    place: str | None = Field(default=None, min_length=1, max_length=64)
    # Registering from a prepared pack: the `scenario_id` of the row of `scenario-packs/_index/scenario-index.json` the pack belongs to. The workflow stores it in wf.presentation.scenario_id.
    scenario_id: str | None = Field(default=None, pattern=r"^[A-Z]{2,3}-\d{1,2}[a-z]?$", max_length=32)


class PackIntakeIn(Strict):
    blob_name: str = Field(min_length=1, max_length=200)
    declared_type: str = Field(pattern=r"^[a-z][a-z_]{1,31}$")
    language_hint: str | None = Field(default=None, max_length=16)
    # A pack is registered one document per call, so the caller says which call is the last: the workbench then raises ``intake_complete`` itself (the same event as "Submit for examination").
    complete_intake: bool = False


class RefusalIssuanceIn(Strict):
    issued_at: str | None = Field(default=None, max_length=40)
    bank_ref: str | None = Field(default=None, min_length=1, max_length=64)
    cannot_issue: bool = False

    @model_validator(mode="after")
    def _either(self) -> "RefusalIssuanceIn":
        if self.cannot_issue:
            if self.issued_at or self.bank_ref:
                raise ValueError("cannot_issue excludes issued_at and bank_ref")
        elif not (self.issued_at and self.bank_ref):
            raise ValueError("issued_at and bank_ref are required unless cannot_issue")
        return self


class HandoffIn(Strict):
    note: str | None = Field(default=None, max_length=400)


class FieldReviewIn(Strict):
    """One review action on ONE field (the shape of docs-service ``FieldReviewIn``). No list, no 'all', no identity: the reviewer is the forwarded user token."""

    action: Literal["confirm", "edit", "reject"]
    value: str | None = Field(default=None, max_length=4000)           # edit only: the corrected value
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    unit: str | None = Field(default=None, max_length=32)
    calendar: Literal["gregorian", "hijri", "none"] | None = None
    note: str | None = Field(default=None, max_length=400)

    @model_validator(mode="after")
    def _shape(self) -> "FieldReviewIn":
        carries = any(v is not None for v in (self.value, self.currency, self.unit, self.calendar))
        if self.action == "edit" and not (self.value or "").strip():
            raise ValueError("edit needs the corrected value")
        if self.action != "edit" and carries:
            raise ValueError("only an edit carries a value")
        return self


class FindingIn(Strict):
    action: Literal["accept", "edit", "reject"]
    reason_code: str | None = Field(default=None, pattern=CODE.pattern)
    edited_text: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def _shape(self) -> "FindingIn":
        if self.action in ("edit", "reject") and not self.reason_code:
            raise ValueError("a reason code is required for edit and reject")
        if self.action == "edit" and not (self.edited_text or "").strip():
            raise ValueError("edit needs the edited text")
        if self.action != "edit" and self.edited_text is not None:
            raise ValueError("only an edit carries text")
        return self


class SignIn(Strict):
    gate_id: str = Field(pattern=GUID.pattern)
    decision: str = Field(min_length=3, max_length=16)
    hsa_reference: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._/-]{1,64}$")
    token_id: str | None = Field(default=None, pattern=GUID.pattern)       # set only to raise the workflow event again for a token this user already signed


class ControlIn(Strict):
    reason: str | None = Field(default=None, max_length=200)


class ResumeIn(Strict):
    """A request to run what failed in the manual queue again (``POST /api/presentations/{ref}/manual-resume``). ``area`` names one failure (as the queue shows it); without it every failure
    that can be retried is. The person comes from the forwarded user token, never from the body."""

    area: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,32}$")
    note: str | None = Field(default=None, min_length=1, max_length=200)


class ListEntry(Strict):
    entry_type: Literal["individual", "entity", "vessel"]
    name: str = Field(min_length=1, max_length=256)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    script: Literal["latin", "arabic", "other"] = "latin"
    country: str = Field(default="", max_length=2)
    identifiers: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("aliases", "identifiers")
    @classmethod
    def _items(cls, value: list[str]) -> list[str]:
        if any(len(v) > 128 for v in value):
            raise ValueError("an item is too long")
        return value


class ListEntryIn(Strict):
    entry: ListEntry
