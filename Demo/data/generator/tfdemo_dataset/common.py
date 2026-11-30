"""Paths, JSON / YAML loading and small helpers shared by the generator modules."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any

import yaml

GENERATOR_DIR = Path(__file__).resolve().parents[1]          # Demo/data/generator
DATA_DIR = GENERATOR_DIR.parent                              # Demo/data
DATASET_DIR = DATA_DIR / "dataset"
REFERENCE_DIR = DATASET_DIR / "reference"
RULEBOOK_DIR = DATASET_DIR / "rulebook"
SCENARIO_DIR = DATASET_DIR / "scenarios"
FONT_DIR = GENERATOR_DIR / "fonts"
DEFAULT_OUT_DIR = DATA_DIR.parent / ".build" / "dataset-out"      # Demo/.build is gitignored and never copied into an image context
FIELD_CATALOGUE_PATH = DATASET_DIR / "field-catalogue.json"  # copy of the pack catalogue (fields-v1); see README

SYNTHETIC_FOOTER_EN = "SYNTHETIC DEMONSTRATION DOCUMENT - fictional parties and data - not a real transaction"
SYNTHETIC_FOOTER_AR = "مستند توضيحي اصطناعي - أطراف وبيانات وهمية - ليس معاملة حقيقية"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def reference(name: str) -> Any:
    return load_json(REFERENCE_DIR / f"{name}.json")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def parse_date(text: str) -> date:
    return date.fromisoformat(text)


def field_catalogue() -> dict[str, Any]:
    return load_json(FIELD_CATALOGUE_PATH)
