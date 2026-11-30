"""Request bodies of sim-screening. They mirror the generated tool contracts (``submit_screening``, ``classify_goods``, ``read_reference_data``) so the adapter layer passes them through."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

REF = r"^[A-Za-z0-9._:-]{1,64}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Party(_Strict):
    party_ref: str = Field(min_length=1, max_length=64)
    role: str = Field(max_length=48)
    original_name: str = Field(max_length=256)
    script: str = Field(default="", max_length=16)
    normalised_name: str = Field(default="", max_length=256)
    legal_form: str = Field(default="", max_length=64)
    variants: list[str] = Field(default_factory=list, max_length=20)
    country: str = Field(default="", max_length=2)
    identifiers: list[str] = Field(default_factory=list, max_length=20)


class Vessel(_Strict):
    vessel_ref: str = Field(min_length=1, max_length=64)
    name: str = Field(max_length=128)
    imo: str = Field(default="", max_length=7)
    mmsi: str = Field(default="", max_length=9)
    flag: str = Field(default="", max_length=2)


class Port(_Strict):
    port_ref: str = Field(min_length=1, max_length=64)
    original: str = Field(default="", max_length=128)
    unlocode: str = Field(default="", max_length=5)
    role: Literal["receipt", "loading", "transhipment", "transshipment", "discharge", "delivery"]


class Goods(_Strict):
    goods_ref: str = Field(min_length=1, max_length=64)
    description: str = Field(max_length=1000)
    hs_candidates: list[str] = Field(default_factory=list, max_length=20)
    quantity: str = Field(default="", max_length=32)
    unit: str = Field(default="", max_length=16)
    unit_price: str = Field(default="", max_length=32)
    currency: str = Field(default="", max_length=3)


class SubmitScreening(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    run_id: str = Field(default="", max_length=64)
    screening_moment: Literal["presentation", "list_change", "pre_release"]
    parties: list[Party] = Field(default_factory=list, max_length=50)
    vessels: list[Vessel] = Field(default_factory=list, max_length=20)
    ports: list[Port] = Field(default_factory=list, max_length=20)
    goods: list[Goods] = Field(default_factory=list, max_length=50)


class Subjects(_Strict):
    parties: list[Party] = Field(default_factory=list, max_length=50)
    vessels: list[Vessel] = Field(default_factory=list, max_length=20)
    ports: list[Port] = Field(default_factory=list, max_length=20)
    goods: list[Goods] = Field(default_factory=list, max_length=50)


class Rescreen(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    moment: Literal["list_change", "final"]
    run_id: str = Field(default="", max_length=64)
    subjects: Subjects | None = None


class GoodsLine(_Strict):
    goods_ref: str = Field(min_length=1, max_length=64)
    description: str = Field(max_length=1000)
    declared_hs: str = Field(default="", max_length=16)
    candidate_hs: list[str] = Field(default_factory=list, max_length=20)
    origin_country: str = Field(default="", max_length=2)
    quantity: str = Field(default="", max_length=32)
    unit: str = Field(default="", max_length=16)


class ClassifyGoods(_Strict):
    presentation_ref: str = Field(min_length=1, max_length=32)
    goods: list[GoodsLine] = Field(min_length=1, max_length=50)


class ListEntryIn(_Strict):
    entry_ref: str = Field(default="", max_length=64)
    entry_type: Literal["individual", "entity", "vessel"]
    name: str = Field(min_length=1, max_length=256)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    script: Literal["latin", "arabic", "other"] = "latin"
    country: str = Field(default="", max_length=2)
    identifiers: list[str] | dict[str, str] = Field(default_factory=list, max_length=20)      # the dataset stores {"registration": "..."}; a plain list is accepted too


class AddListEntry(_Strict):
    publisher: str = Field(min_length=1, max_length=64)
    entry: ListEntryIn
