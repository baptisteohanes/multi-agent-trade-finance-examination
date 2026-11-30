"""Request models. ``extra="forbid"`` everywhere: an unknown property is refused, the same rule as the tools' ``additionalProperties: false``."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class PackIntake(Strict):
    source: str = Field(pattern="^scenario-pack$")
    blob_name: str = Field(min_length=1, max_length=200)
    declared_type: str = Field(min_length=2, max_length=32)
    language_hint: str | None = Field(default=None, max_length=16)
    registered_by_oid: str | None = Field(default=None, pattern=r"^[0-9a-fA-F-]{36}$")


class FieldIn(Strict):
    field_id: str = Field(max_length=64)
    present: bool
    value: str
    value_type: str
    currency: str
    unit: str
    calendar: str
    original_text: str
    translation: str
    transliteration: str
    page: int
    bbox: list[float] = Field(max_length=4)
    confidence: float
    reason_codes: str


class ExtractionIn(Strict):
    step_id: str = Field(min_length=1, max_length=32)
    agent_version: str = Field(min_length=1, max_length=16)
    run_id: str | None = Field(default=None, max_length=96)
    document_id: str = Field(pattern=r"^[0-9a-fA-F-]{36}$")
    document_type: str = Field(max_length=32)
    detected_type: str = Field(max_length=32)
    catalogue_version: str = Field(max_length=16)
    fields: list[FieldIn] = Field(max_length=200)
    notes: str = Field(max_length=4000)


class FieldReviewIn(Strict):
    """One review action on ONE field. The reviewer is the forwarded user token, never a property of this body. There is no list of fields and no 'all' action:
    the API has no bulk confirm and no confidence threshold that confirms anything (plan Details section 13, S4)."""

    action: Literal["confirm", "edit", "reject"]
    value: str | None = Field(default=None, max_length=4000)          # edit only: the corrected value
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")  # edit only, optional: the corrected context of an amount
    unit: str | None = Field(default=None, max_length=32)
    calendar: Literal["gregorian", "hijri", "none"] | None = None
    note: str | None = Field(default=None, max_length=400)
