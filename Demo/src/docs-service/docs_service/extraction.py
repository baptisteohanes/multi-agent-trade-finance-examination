"""Field catalogue ``fields-v1`` and validation of ``save_extraction_result`` payloads (part of the extraction store).

The catalogue is the pack file ``field-catalogue.json`` (copied into ``Demo/src/agents`` and baked into this image under ``/app/contract``). It is loaded as
is into ``doc.field_catalogue`` (insert-if-absent; the seed loads the same rows) and validation reads it from the table, so there is one source.

Validation never edits a value. A payload with any error is rejected as a whole (nothing is stored for that document) and the errors go back to the agent in
the tool output (``validation_errors``). Format rules follow the extraction skill: amounts are decimals with a dot plus an ISO 4217 code, dates are
``YYYY-MM-DD`` (Gregorian, with the calendar of the original), quantities are decimals with a unit.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

VALUE_TYPES = ("text", "amount", "date", "quantity", "code", "boolean", "party", "place")
CALENDARS = ("gregorian", "hijri", "none")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_DECIMAL = re.compile(r"^-?\d+(\.\d+)?$")


class CatalogueError(RuntimeError):
    pass


@dataclass(frozen=True)
class FieldCatalogue:
    version: str
    fields: Mapping[str, Mapping[str, str]]        # document_type -> field_id -> value_type

    @classmethod
    def from_pack_json(cls, raw: Mapping[str, Any]) -> "FieldCatalogue":
        return cls(str(raw["catalogue_version"]), {t: {f["field_id"]: f["value_type"] for f in fs} for t, fs in raw["document_types"].items()})

    @classmethod
    def from_rows(cls, version: str, rows: list[Mapping[str, Any]]) -> "FieldCatalogue":
        by_type: dict[str, dict[str, str]] = {}
        for r in rows:
            by_type.setdefault(r["document_type"], {})[r["field_id"]] = r["data_type"]
        return cls(version, by_type)

    def rows(self) -> list[dict[str, Any]]:
        return [{"field_id": fid, "document_type": t, "label": fid.replace("_", " "), "value_type": vt} for t, fs in self.fields.items() for fid, vt in fs.items()]


class CatalogueProvider:
    """Reads ``doc.field_catalogue`` for a version; if the table has no rows for the packaged version it loads the packaged file once (insert-if-absent)."""

    def __init__(self, repository: Any, packaged: Mapping[str, Any] | None) -> None:
        self._repo = repository
        self._packaged = FieldCatalogue.from_pack_json(packaged) if packaged else None
        self._cache: dict[str, FieldCatalogue] = {}

    @classmethod
    def from_file(cls, repository: Any, path: str) -> "CatalogueProvider":
        try:
            with open(path, encoding="utf-8") as handle:
                return cls(repository, json.load(handle))
        except FileNotFoundError:
            return cls(repository, None)

    def get(self, version: str) -> FieldCatalogue:
        if version in self._cache:
            return self._cache[version]
        rows = self._repo.catalogue_rows(version)
        if not rows and self._packaged is not None and self._packaged.version == version:
            self._repo.load_catalogue(version, self._packaged.rows())
            rows = self._repo.catalogue_rows(version)
        if not rows:
            raise CatalogueError(f"unknown field catalogue version {version!r}")
        catalogue = FieldCatalogue.from_rows(version, rows)
        self._cache[version] = catalogue
        return catalogue


def _err(field_id: str, code: str, detail: str) -> dict[str, str]:
    return {"field_id": field_id, "code": code, "detail": detail}


def _decimal(value: str) -> bool:
    if not _DECIMAL.match(value):
        return False
    try:
        Decimal(value)
    except InvalidOperation:
        return False
    return True


def check_value(field_id: str, value_type: str, f: Mapping[str, Any]) -> list[dict[str, str]]:
    """Format rules of one present field."""
    errors: list[dict[str, str]] = []
    value = f["value"]
    if value_type == "amount":
        if not _decimal(value):
            errors.append(_err(field_id, "BAD_AMOUNT", "an amount is a decimal with a dot and no thousands separator"))
        if not _CURRENCY.match(f.get("currency") or ""):
            errors.append(_err(field_id, "CURRENCY_REQUIRED", "an amount needs an ISO 4217 currency code"))
    elif value_type == "date":
        if not _ISO_DATE.match(value):
            errors.append(_err(field_id, "BAD_DATE", "a date is YYYY-MM-DD"))
        else:
            try:
                date.fromisoformat(value)
            except ValueError:
                errors.append(_err(field_id, "BAD_DATE", "not a real Gregorian date"))
        if f.get("calendar") not in ("gregorian", "hijri"):
            errors.append(_err(field_id, "CALENDAR_REQUIRED", "a date needs calendar gregorian or hijri"))
    elif value_type == "quantity":
        if not _decimal(value):
            errors.append(_err(field_id, "BAD_QUANTITY", "a quantity is a decimal with a dot"))
        if not (f.get("unit") or "").strip():
            errors.append(_err(field_id, "UNIT_REQUIRED", "a quantity needs a unit"))
    elif value_type == "boolean":
        if value not in ("true", "false"):
            errors.append(_err(field_id, "BAD_BOOLEAN", "a boolean is true or false"))
    return errors


def validate_extraction(catalogue: FieldCatalogue, payload: Mapping[str, Any], *, page_count: int | None) -> list[dict[str, str]]:
    """All errors of one ``save_extraction_result`` payload against the catalogue. An empty list means the payload is accepted as submitted."""
    errors: list[dict[str, str]] = []
    if payload["catalogue_version"] != catalogue.version:
        errors.append(_err("", "CATALOGUE_VERSION", f"expected {catalogue.version}"))
    allowed = catalogue.fields.get(payload["document_type"])
    if allowed is None:
        errors.append(_err("", "UNKNOWN_DOCUMENT_TYPE", f"{payload['document_type']!r} is not a type of {catalogue.version}"))
        return errors
    seen: set[str] = set()
    for f in payload["fields"]:
        fid = f["field_id"]
        if fid in seen:
            errors.append(_err(fid, "DUPLICATE_FIELD", "a field is saved once per document"))
            continue
        seen.add(fid)
        expected_type = allowed.get(fid)
        if expected_type is None:
            errors.append(_err(fid, "UNKNOWN_FIELD", f"not a field of {payload['document_type']}"))
            continue
        if f["value_type"] != expected_type:
            errors.append(_err(fid, "VALUE_TYPE_MISMATCH", f"the catalogue type is {expected_type}"))
        conf = f["confidence"]
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
            errors.append(_err(fid, "CONFIDENCE_RANGE", "confidence is between 0 and 1"))
        bbox = f.get("bbox") or []
        if bbox and (len(bbox) != 4 or bbox[0] > bbox[2] or bbox[1] > bbox[3]):
            errors.append(_err(fid, "BAD_BBOX", "bbox is x1, y1, x2, y2 with x1 <= x2 and y1 <= y2"))
        if f["calendar"] not in CALENDARS:
            errors.append(_err(fid, "BAD_CALENDAR", "calendar is gregorian, hijri or none"))
        if f["present"]:
            if not f["value"].strip():
                errors.append(_err(fid, "PRESENT_WITHOUT_VALUE", "a present field has a value"))
                continue
            if not f["original_text"].strip():
                errors.append(_err(fid, "ORIGINAL_TEXT_REQUIRED", "the text as printed is kept"))
            page = f.get("page")
            if page_count is not None and page_count > 0 and (not isinstance(page, int) or not 1 <= page <= page_count):
                errors.append(_err(fid, "PAGE_OUT_OF_RANGE", f"the document has {page_count} page(s)"))
            errors.extend(check_value(fid, expected_type, f))
        elif f["value"].strip() or f["original_text"].strip():
            errors.append(_err(fid, "ABSENT_WITH_VALUE", "an absent field has no value and no original text"))
    return errors


def field_rules(rows: list[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Cross-field and cross-document deterministic rules over the stored fields of a presentation (the ``run_field_rules`` post-check).

    Rules built in the skeleton: the credit number must agree across every document that carries one (``CREDIT_NUMBER_MISMATCH``), and a Hijri date is
    reported as not re-verified (``HIJRI_CONVERSION_NOT_VERIFIED``: the Umm al-Qura re-check is a later task). Returns findings, never edits a value.
    """
    findings: list[dict[str, str]] = []
    credit_values = {str(r["value_text"]).strip() for r in rows if r["field_id"] == "credit_number" and r["present"] and r["value_text"]}
    if len(credit_values) > 1:
        findings.append({"code": "CREDIT_NUMBER_MISMATCH", "detail": f"{len(credit_values)} different credit numbers across the documents"})
    for r in rows:
        if r.get("value_type") == "date" and r.get("calendar") == "hijri":
            findings.append({"code": "HIJRI_CONVERSION_NOT_VERIFIED", "detail": f"{r['field_id']} in document {str(r['document_id'])[:8]}"})
    return findings
