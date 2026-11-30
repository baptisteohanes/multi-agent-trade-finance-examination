"""Loads the synthetic reference data (``Demo/data/dataset/reference/*.json``) into the in-memory test database, with the same table mapping the seed payload uses.

The files are read from the repository, never copied: a change to the dataset changes what these tests assert against. Nothing here is a fixture of its own.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

REFERENCE_DIR = Path(__file__).resolve().parents[3] / "data" / "dataset" / "reference"        # Demo/data/dataset/reference
SCENARIO_DIR = REFERENCE_DIR.parent / "scenarios"
RUN_DATE = date(2026, 11, 23)


def ref(name: str) -> Any:
    return json.loads((REFERENCE_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def list_rows(run_date: date = RUN_DATE) -> list[dict[str, Any]]:
    return ref("sanctions_lists")["lists"]


def insert_list(db: Any, lst: dict[str, Any], *, entries: list[dict[str, Any]] | None = None, run_date: date = RUN_DATE) -> None:
    retrieved = datetime.combine(run_date + timedelta(days=lst["retrieved_at_offset_days"]), datetime.min.time().replace(hour=8)).isoformat(sep=" ")
    db.insert("scr.list_version", publisher=lst["publisher"], version_no=lst["version_no"], retrieved_at=retrieved, sha256="a" * 64, is_active=1 if lst["is_active"] else 0, label=lst["label"])
    for e in lst["entries"] if entries is None else entries:
        db.insert("scr.sanctions_list_entry", publisher=lst["publisher"], version_no=lst["version_no"], entry_ref=e["entry_ref"], entry_type=e["entry_type"], name=e["name"],
                  aliases_json=_j(e["aliases"]), script=e["script"], country=e["country"], identifiers_json=_j(e["identifiers"]))


def load_reference(db: Any, run_date: date = RUN_DATE) -> None:
    """The screening reference estate of the baseline seed: lists, configuration, TBML rules, vessels, ports, countries, prices, goods rules, and the app settings the simulators read."""
    for lst in list_rows(run_date):
        insert_list(db, lst, run_date=run_date)
    for r in ref("screening_config")["rows"]:
        db.insert("scr.screening_config", settings_id=r["settings_id"], thresholds_id=r["thresholds_id"], match_threshold=str(r["match_threshold"]), review_threshold=str(r["review_threshold"]),
                  engine_available=1 if r["engine_available"] else 0, config_json=_j(r["config_json"]))
    for r in ref("tbml_rules")["rows"]:
        db.insert("scr.tbml_rule", rule_id=r["rule_id"], version_no=r["version_no"], name=r["name"], predicate_json=_j(r["predicate"]), severity=r["severity"], active=1 if r["active"] else 0)
    for v in ref("vessels")["rows"]:
        db.insert("scr.vessel_registry", imo=v["imo"], name=v["name"], former_names_json=_j(v["former_names"]), flag=v["flag"], owner_name=v["owner_name"], manager_name=v["manager_name"])
    for p in ref("ports")["rows"]:
        db.insert("scr.port_code", locode=p["locode"], name=p["name"], country=p["country"])
    for c in ref("country_risk")["rows"]:
        db.insert("scr.country_risk", iso2=c["iso2"], tier=c["tier"], route_to_edd=1 if c["route_to_edd"] else 0, label=c["label"])
    for c in ref("commodity_prices")["rows"]:
        db.insert("scr.commodity_price", hs_code=c["hs_code"], unit=c["unit"], currency=c["currency"], reference_price=str(c["reference_price"]), band_pct=str(c["band_pct"]))
    for g in ref("goods_rules")["rows"]:
        db.insert("scr.goods_classification_rule", rule_id=g["rule_id"], hs_prefix=g["hs_prefix"], keyword=g["keyword"], classification=g["classification"], control_list_ref=g["control_list_ref"],
                  needs_human=1 if g["needs_human"] else 0, priority_no=g["priority_no"])


# ------------------------------------------------------------------ what a scenario submits (the facts the documents state; the dataset files supply the rest)
def party_names() -> dict[str, dict[str, Any]]:
    return {p["party_id"]: p for p in ref("parties")["parties"]}


def goods_profile(goods_id: str) -> dict[str, Any]:
    return ref("goods_catalogue")["goods"][goods_id]


def goods_line(goods_id: str, quantity: str, unit_price: str, *, ref_no: str = "G1", description: str | None = None) -> dict[str, Any]:
    g = goods_profile(goods_id)
    return {"goods_ref": ref_no, "description": description or g["description_en"], "hs_candidates": [g["hs_code"]], "quantity": quantity, "unit": g["unit"], "unit_price": unit_price, "currency": "USD"}


def scenario_text(scenario_id: str) -> str:
    return (SCENARIO_DIR / f"{scenario_id}.yaml").read_text(encoding="utf-8")
