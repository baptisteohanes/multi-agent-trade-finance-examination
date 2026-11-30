"""Canonical JSON and SHA-256 helpers shared by the journal, the approval tokens and the evidence hashes."""

from __future__ import annotations

import hashlib
import json
from typing import Any

HASH_HEX_LEN = 64


def canonical_json(value: Any) -> bytes:
    """Deterministic UTF-8 JSON: sorted keys, no whitespace, non-ASCII kept as is, NaN refused."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def evidence_hash(value: Any) -> str:
    """SHA-256 (lower-case hex) of the canonical JSON of ``value``: the ``evidence_hash`` an acting system recomputes."""
    return sha256_hex(canonical_json(value))


def is_sha256_hex(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == HASH_HEX_LEN
        and all(c in "0123456789abcdef" for c in value)
    )
