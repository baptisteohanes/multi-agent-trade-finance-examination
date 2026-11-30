"""Request bodies of sim-core-banking. They mirror the generated tool contracts (``place_hold``, ``raise_aml_alert``)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlaceHold(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    run_id: str = Field(min_length=1, max_length=64)
    entity_refs: list[str] = Field(min_length=1, max_length=50)
    reason_code: Literal["SANCTIONS_POTENTIAL_MATCH", "SANCTIONS_CONFIRMED_MATCH"]


class RaiseAmlAlert(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    run_id: str = Field(min_length=1, max_length=64)
    alert_type: Literal["SANCTIONS", "TBML", "DUAL_USE", "OTHER"]
    rule_ids: list[str] = Field(default_factory=list, max_length=20)
    summary: str = Field(max_length=1000)


class ReleaseHold(_Strict):
    token: str = Field(min_length=20, max_length=16384)         # the compact JWS of the G3 token (audience ``hold-release``)
