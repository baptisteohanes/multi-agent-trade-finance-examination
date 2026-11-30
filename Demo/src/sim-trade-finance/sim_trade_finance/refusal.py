"""The refusal package: the allow-list schema, the digest the G1 ``notice`` token covers and the content filter (research F2 T06).

The package leaves the bank's workflow and reaches the trade-finance system's refusal intake, which is outside the screening and compliance perimeter. Therefore:

* the schema is an **allow-list**: only the keys below are accepted; a key that names screening, an alert, a hold, a memo, an agent, AML or a run (``FORBIDDEN_KEY_MARKERS``) is
  refused as ``FORBIDDEN_FIELD`` before anything else;
* every free-text value goes through the tipping-off filter of ``tfdemo_common`` (English, Arabic, French); a hit rejects the package, nothing is redacted (``RESTRICTED_CONTENT``);
* the digest is the SHA-256 of the canonical JSON of the package object: it is the ``evidence_hash`` of the G1 token, so the token binds exactly this package.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping

from tfdemo_common.hashing import evidence_hash
from tfdemo_common.tipping_off import find_terms

SCHEMA_VERSION = "refusal-package-v1"
TOP_KEYS = frozenset({"schema_version", "refusal_id", "presentation_ref", "credit_ref", "presentation_date", "discrepancies", "document_disposition", "issue_by"})
DISCREPANCY_KEYS = frozenset({"code", "category", "description", "clause", "document_ref"})
DISPOSITIONS = frozenset({"held_pending_presenter_instructions", "held_pending_applicant_waiver", "returned", "acting_per_prior_instructions"})   # UCP 600 Art. 16(c)
FORBIDDEN_KEY_MARKERS = ("screen", "alert", "hold", "memo", "agent", "aml", "sanction", "compliance", "run_id", "proposal", "gate", "token", "hsa")
MAX_DISCREPANCIES = 50
_REF = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_PRESENTATION = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_LENGTHS = {"code": 48, "category": 48, "description": 1000, "clause": 200, "document_ref": 64}


class PackageRejected(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def digest(package: Mapping[str, Any]) -> str:
    return evidence_hash(package)


def _walk_keys(value: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(value, Mapping):
        for k, v in value.items():
            keys.append(str(k))
            keys.extend(_walk_keys(v))
    elif isinstance(value, (list, tuple)):
        for item in value:
            keys.extend(_walk_keys(item))
    return keys


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise PackageRejected("INVALID_PACKAGE")
    return value


def validate(package: Any) -> dict[str, Any]:
    """The package when it satisfies the allow-list schema and carries no restricted content; otherwise :class:`PackageRejected` with a stable code."""
    if not isinstance(package, Mapping):
        raise PackageRejected("INVALID_PACKAGE")
    for key in _walk_keys(package):
        lowered = key.lower()
        if any(marker in lowered for marker in FORBIDDEN_KEY_MARKERS):
            raise PackageRejected("FORBIDDEN_FIELD")
    if set(package) - TOP_KEYS:
        raise PackageRejected("UNKNOWN_FIELD")
    if set(package) != TOP_KEYS:
        raise PackageRejected("INVALID_PACKAGE")
    if package["schema_version"] != SCHEMA_VERSION:
        raise PackageRejected("INVALID_PACKAGE")
    if not isinstance(package["refusal_id"], str) or not _REF.match(package["refusal_id"]):
        raise PackageRejected("INVALID_PACKAGE")
    if not isinstance(package["presentation_ref"], str) or not _PRESENTATION.match(package["presentation_ref"]):
        raise PackageRejected("INVALID_PACKAGE")
    _text(package["credit_ref"], 64)
    for key in ("presentation_date", "issue_by"):
        value = package[key]
        if not isinstance(value, str):
            raise PackageRejected("INVALID_PACKAGE")
        try:
            date.fromisoformat(value[:10])
        except ValueError:
            raise PackageRejected("INVALID_PACKAGE") from None
    if package["document_disposition"] not in DISPOSITIONS:
        raise PackageRejected("INVALID_PACKAGE")
    items = package["discrepancies"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_DISCREPANCIES:
        raise PackageRejected("INVALID_PACKAGE")
    for item in items:
        if not isinstance(item, Mapping):
            raise PackageRejected("INVALID_PACKAGE")
        if set(item) - DISCREPANCY_KEYS:
            raise PackageRejected("UNKNOWN_FIELD")
        if set(item) != DISCREPANCY_KEYS:
            raise PackageRejected("INVALID_PACKAGE")
        for key, limit in _LENGTHS.items():
            _text(item[key], limit)
    # the content filter: every free-text value, nothing redacted (a hit stops the package)
    texts = [package["credit_ref"], package["refusal_id"], package["presentation_ref"]] + [v for item in items for v in item.values()]
    if any(find_terms(t, strict_gates=True) for t in texts):
        raise PackageRejected("RESTRICTED_CONTENT")
    return dict(package)
