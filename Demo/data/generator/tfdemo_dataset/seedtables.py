"""Reference and scenario data as neutral rows keyed by ``schema.table`` for the seed step (P11-T04).

``build_seed_tables(run_date)`` returns a dict ``{"dir.holiday_calendar": [row, ...], ...}`` in plain Python types (str, int, bool, None, JSON text for
``*_json`` columns). It performs the calendar coverage check first and raises ``CalendarCoverageError`` when the run date is outside it. The seed
loads each table with an upsert on ``TABLE_KEYS`` in ``LOAD_ORDER``; nothing here talks to a database. See ``Demo/data/dataset/README.md`` for the
table mapping.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

from .bankcal import BankingCalendar
from .common import RULEBOOK_DIR, canonical_json, load_json, reference, sha256_hex
from .deal import Resolved, load_scenarios
from .fx import FxTable
from .packs import scenario_packs

LOAD_ORDER = [
    "dir.calendar_place", "dir.holiday_calendar", "dir.fx_rate", "dir.app_setting",
    "tfs.beneficiary_record", "tfs.lc_master", "tfs.contract", "tfs.contract_term", "tfs.murabaha_event", "tfs.murabaha_rule", "tfs.fee_rule", "tfs.rulebook_passage",
    "scr.list_version", "scr.sanctions_list_entry", "scr.screening_config", "scr.tbml_rule", "scr.vessel_registry", "scr.port_code", "scr.country_risk",
    "scr.commodity_price", "scr.goods_classification_rule",
]

TABLE_KEYS: dict[str, list[str]] = {
    "dir.calendar_place": ["place"], "dir.holiday_calendar": ["place", "calendar_date"], "dir.fx_rate": ["currency"], "dir.app_setting": ["setting_key"],
    "tfs.beneficiary_record": ["beneficiary_id"], "tfs.lc_master": ["credit_ref"], "tfs.contract": ["contract_id"], "tfs.contract_term": ["contract_id", "term_key"],
    "tfs.murabaha_event": ["contract_id", "event_type"], "tfs.murabaha_rule": ["rule_id", "version_no"], "tfs.fee_rule": ["fee_rule_id"],
    "tfs.rulebook_passage": ["snapshot_id", "passage_id"],
    "scr.list_version": ["publisher", "version_no"], "scr.sanctions_list_entry": ["publisher", "version_no", "entry_ref"], "scr.screening_config": ["settings_id"],
    "scr.tbml_rule": ["rule_id", "version_no"], "scr.vessel_registry": ["imo"], "scr.port_code": ["locode"], "scr.country_risk": ["iso2"],
    "scr.commodity_price": ["hs_code", "unit"], "scr.goods_classification_rule": ["rule_id"],
}

# tables that scenarios own: a re-seed replaces their rows for the credit references of the packs generated in this run (never other rows)
SCENARIO_OWNED = ["tfs.lc_master", "tfs.beneficiary_record", "tfs.contract", "tfs.contract_term", "tfs.murabaha_event"]


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def reference_tables(run_date: date) -> dict[str, list[dict[str, Any]]]:
    cal = BankingCalendar()
    cal.assert_run_date_covered(run_date)
    hol = reference("holiday_calendar")
    place = hol["place"]
    fx = reference("fx_rates")
    t: dict[str, list[dict[str, Any]]] = {}
    t["dir.calendar_place"] = [{k: place[k] for k in ("place", "time_zone", "weekend_days", "coverage_from", "coverage_to", "label")}]
    t["dir.holiday_calendar"] = [{"place": place["place"], "calendar_date": h["date"], "name": h["name"], "is_banking_day": 0} for h in hol["holidays"]]
    t["dir.fx_rate"] = [{"currency": r["currency"], "units_per_usd": r["units_per_usd"], "source_label": r["source_label"]} for r in fx["rows"]]
    t["dir.app_setting"] = [{"setting_key": "G4_LIMIT_USD", "setting_value": fx["g4_limit_usd"], "description": "G4 applies when the payment amount in USD is strictly greater than this value."}]
    t["tfs.murabaha_rule"] = [{"rule_id": r["rule_id"], "version_no": r["version_no"], "description": r["description"], "rule_json": _j(r["rule_json"]), "active": 1 if r["active"] else 0}
                              for r in reference("murabaha_rules")["rows"]]
    t["tfs.fee_rule"] = [{**{k: r[k] for k in ("fee_rule_id", "fee_type", "currency", "rate_pct", "flat_amount", "min_amount", "max_amount", "sharia_basis")}, "active": 1 if r["active"] else 0}
                         for r in reference("fee_rules")["rows"]]
    rb = load_json(RULEBOOK_DIR / "passages.json")
    t["tfs.rulebook_passage"] = [{"snapshot_id": rb["snapshot_id"], "passage_id": p["passage_id"], "corpus": p["corpus"], "source": p["source"], "clause": p["clause"], "title": p["title"],
                                  "passage_text": p["passage_text"], "version_no": rb["version_no"], "licence_ref": rb["licence_ref"]} for p in rb["passages"]]
    lists = reference("sanctions_lists")["lists"]
    t["scr.list_version"], t["scr.sanctions_list_entry"] = [], []
    for lst in lists:
        t["scr.list_version"].append({"publisher": lst["publisher"], "version_no": lst["version_no"],
                                      "retrieved_at": datetime.combine(run_date + timedelta(days=lst["retrieved_at_offset_days"]), datetime.min.time().replace(hour=8)).isoformat(sep=" "),
                                      "sha256": sha256_hex(canonical_json(lst["entries"])), "is_active": 1 if lst["is_active"] else 0, "label": lst["label"]})
        for e in lst["entries"]:
            t["scr.sanctions_list_entry"].append({"publisher": lst["publisher"], "version_no": lst["version_no"], "entry_ref": e["entry_ref"], "entry_type": e["entry_type"], "name": e["name"],
                                                  "aliases_json": _j(e["aliases"]), "script": e["script"], "country": e["country"], "identifiers_json": _j(e["identifiers"])})
    t["scr.screening_config"] = [{**{k: r[k] for k in ("settings_id", "thresholds_id", "match_threshold", "review_threshold")}, "engine_available": 1 if r["engine_available"] else 0,
                                  "config_json": _j(r["config_json"])} for r in reference("screening_config")["rows"]]
    t["scr.tbml_rule"] = [{"rule_id": r["rule_id"], "version_no": r["version_no"], "name": r["name"], "predicate_json": _j(r["predicate"]), "severity": r["severity"], "active": 1 if r["active"] else 0}
                          for r in reference("tbml_rules")["rows"]]
    t["scr.vessel_registry"] = [{"imo": v["imo"], "name": v["name"], "former_names_json": _j(v["former_names"]), "flag": v["flag"], "owner_name": v["owner_name"], "manager_name": v["manager_name"]}
                                for v in reference("vessels")["rows"]]
    t["scr.port_code"] = [dict(r) for r in reference("ports")["rows"]]
    t["scr.country_risk"] = [{"iso2": r["iso2"], "tier": r["tier"], "route_to_edd": 1 if r["route_to_edd"] else 0, "label": r["label"]} for r in reference("country_risk")["rows"]]
    t["scr.commodity_price"] = [dict(r) for r in reference("commodity_prices")["rows"]]
    t["scr.goods_classification_rule"] = [{**{k: r[k] for k in ("rule_id", "hs_prefix", "keyword", "classification", "control_list_ref", "priority_no")}, "needs_human": 1 if r["needs_human"] else 0}
                                          for r in reference("goods_rules")["rows"]]
    return t


def scenario_tables(run_date: date, resolved: list[Resolved]) -> dict[str, list[dict[str, Any]]]:
    t: dict[str, list[dict[str, Any]]] = {k: [] for k in SCENARIO_OWNED}
    seen_ben: set[str] = set()
    for res in resolved:
        if res.beneficiary["beneficiary_id"] not in seen_ben:
            seen_ben.add(res.beneficiary["beneficiary_id"])
            t["tfs.beneficiary_record"].append(res.beneficiary)
        lc = {k: v for k, v in res.lc_master.items() if k != "issued_at_offset_days"}
        lc["issued_at"] = datetime.combine(run_date + timedelta(days=res.lc_master["issued_at_offset_days"]), datetime.min.time().replace(hour=7)).isoformat(sep=" ")
        t["tfs.lc_master"].append(lc)
        if res.contract:
            c = res.contract
            t["tfs.contract"].append({k: c[k] for k in ("contract_id", "credit_ref", "contract_type", "customer_name", "currency", "cost_price", "status")})
            for k, v in c["terms"].items():
                t["tfs.contract_term"].append({"contract_id": c["contract_id"], "term_key": k, "term_value": v})
            for e in res.events:
                t["tfs.murabaha_event"].append({"contract_id": c["contract_id"], "event_type": e["event_type"], "occurred_at": e["occurred_at"], "actor_label": e["actor_label"],
                                                "detail_json": _j(e["detail"]) if e["detail"] else None})
    return t


def scenario_index(run_date: date, resolved: list[Resolved]) -> list[dict[str, Any]]:
    scs = load_scenarios()
    by_pack = {r.scenario_id: r for r in resolved if "~" not in r.pack_id}
    rows = []
    for sid, sc in scs.items():
        src = sc["pack"]["from"] if isinstance(sc.get("pack"), dict) else sid
        res = by_pack.get(src)
        rows.append({"scenario_id": sid, "tier": sc["tier"], "family": sc["family"], "title": sc["title"], "pack_id": src, "own_pack": src == sid,
                     "credit_ref": res.credit["credit_ref"] if res else None,
                     "presentation_date": res.presentation_date.isoformat() if res and res.presentation_date else None,
                     "variants": [r.pack_id for r in resolved if r.pack_id.startswith(sid + "~")]})
    return rows


def build_seed_tables(run_date: date, scenarios: list[str] | None = None) -> dict[str, Any]:
    """All reference tables plus the scenario-derived tables for ``run_date``. Raises ``CalendarCoverageError`` outside the calendar coverage."""
    cal, fx = BankingCalendar(), FxTable()
    tables = reference_tables(run_date)
    resolved = scenario_packs(run_date, scenarios, cal, fx)
    tables.update(scenario_tables(run_date, resolved))
    ordered = {name: tables[name] for name in LOAD_ORDER}
    ordered["_scenario_index"] = scenario_index(run_date, resolved)
    return ordered
