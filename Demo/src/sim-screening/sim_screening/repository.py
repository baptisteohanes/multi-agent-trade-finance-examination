"""SQL of sim-screening (schema ``scr``; the service's own contained user holds SELECT, INSERT, UPDATE, DELETE on it, plus SELECT on ``dir``).

Portable SQL only (``?`` parameters; GUIDs and instants generated in Python) so the same statements run against SQL Server and, in the unit tests, SQLite with the same
schema-qualified names. Every function takes the cursor of a transaction opened by the caller.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Mapping

from tfdemo_common.appsettings import load_settings
from tfdemo_common.hashing import evidence_hash

from . import names
from .db import dec, guid, iso, jloads, money, new_id, one, rows, stamp
from .engine import EngineConfig, ListEntry, ListVersion, ScreeningData, TbmlRule
from .goods import GoodsRule

ENGINE_SETTING = "SIM_SCR_ENGINE_AVAILABLE"      # dir.app_setting: 'false' switches the engine off without a write to scr (the workbench owns dir)
MOMENT_DB = {"presentation": "initial", "initial": "initial", "list_change": "list_change", "pre_release": "final", "final": "final"}
MOMENT_TOOL = {"initial": "presentation", "list_change": "list_change", "final": "pre_release"}


class NotFound(LookupError):
    pass


# ------------------------------------------------------------------ engine data
def load_config(cur: Any) -> EngineConfig:
    settings = load_settings(cur)
    chosen = settings.get("SCR_SETTINGS_ID")
    found = rows(cur, "SELECT settings_id, thresholds_id, match_threshold, review_threshold, engine_available FROM scr.screening_config ORDER BY settings_id")
    if not found:
        raise NotFound("no screening configuration is seeded")
    row = next((r for r in found if chosen and r["settings_id"] == chosen), found[0])
    available = bool(row["engine_available"]) and str(settings.get(ENGINE_SETTING, "true")).strip().lower() != "false"
    return EngineConfig(str(row["settings_id"]), str(row["thresholds_id"]), float(row["match_threshold"]), float(row["review_threshold"]), available)


def active_versions(cur: Any) -> list[ListVersion]:
    """The latest active version of each publisher (several active rows of one publisher: the most recent retrieval wins)."""
    versions = rows(cur, "SELECT publisher, version_no, retrieved_at, sha256 FROM scr.list_version WHERE is_active = 1 ORDER BY publisher, retrieved_at, version_no")
    latest: dict[str, dict[str, Any]] = {}
    for v in versions:
        latest[str(v["publisher"])] = v
    return [ListVersion(str(v["publisher"]), str(v["version_no"]), iso(v["retrieved_at"]) or "", str(v["sha256"]).strip()) for v in latest.values()]


def load_entries(cur: Any, versions: list[ListVersion]) -> list[ListEntry]:
    entries: list[ListEntry] = []
    for v in versions:
        for r in rows(cur, "SELECT publisher, version_no, entry_ref, entry_type, name, aliases_json, country, identifiers_json FROM scr.sanctions_list_entry "
                           "WHERE publisher = ? AND version_no = ? ORDER BY entry_ref", (v.publisher, v.version_no)):
            ids = jloads(r["identifiers_json"], [])
            id_values = list(ids.values()) if isinstance(ids, dict) else list(ids or [])
            entries.append(ListEntry(str(r["publisher"]), str(r["version_no"]), str(r["entry_ref"]), str(r["entry_type"]), str(r["name"]),
                                     tuple(str(a) for a in jloads(r["aliases_json"], []) or []), r["country"], frozenset(names.identifier_keys(id_values))))
    return entries


def load_data(cur: Any) -> ScreeningData:
    config = load_config(cur)
    versions = active_versions(cur)
    vessels = {}
    for r in rows(cur, "SELECT imo, name, former_names_json, flag, owner_name, manager_name FROM scr.vessel_registry"):
        vessels[str(r["imo"]).strip()] = {"imo": str(r["imo"]).strip(), "name": r["name"], "former_names": jloads(r["former_names_json"], []) or [], "flag": r["flag"],
                                          "owner_name": r["owner_name"], "manager_name": r["manager_name"]}
    ports = {str(r["locode"]).strip().upper(): {"locode": str(r["locode"]).strip().upper(), "name": r["name"], "country": str(r["country"]).strip()}
             for r in rows(cur, "SELECT locode, name, country FROM scr.port_code")}
    countries = {str(r["iso2"]).strip().upper(): {"iso2": str(r["iso2"]).strip().upper(), "tier": int(r["tier"]), "route_to_edd": bool(r["route_to_edd"]), "label": r["label"]}
                 for r in rows(cur, "SELECT iso2, tier, route_to_edd, label FROM scr.country_risk")}
    prices = [{"hs_code": r["hs_code"], "unit": r["unit"], "currency": str(r["currency"]).strip(), "reference_price": dec(r["reference_price"]), "band_pct": dec(r["band_pct"])}
              for r in rows(cur, "SELECT hs_code, unit, currency, reference_price, band_pct FROM scr.commodity_price")]
    rules = [TbmlRule(str(r["rule_id"]), int(r["version_no"]), str(r["name"]), jloads(r["predicate_json"], {}) or {}, str(r["severity"]))
             for r in rows(cur, "SELECT rule_id, version_no, name, predicate_json, severity FROM scr.tbml_rule WHERE active = 1")]
    return ScreeningData(config, versions, load_entries(cur, versions), rules, vessels, ports, countries, prices, load_goods_rules(cur))


def load_goods_rules(cur: Any) -> list[GoodsRule]:
    return [GoodsRule.from_row(r) for r in rows(cur, "SELECT rule_id, hs_prefix, keyword, classification, control_list_ref, needs_human, priority_no FROM scr.goods_classification_rule")]


# ------------------------------------------------------------------ runs
def get_run(cur: Any, run_id: str) -> dict[str, Any] | None:
    return one(cur, "SELECT run_id, presentation_ref, moment, requested_by, settings_id, list_versions_json, status, overall_outcome, started_at, completed_at, value_amount, value_currency "
                    "FROM scr.screening_run WHERE run_id = ?", (run_id,))


def get_input(cur: Any, run_id: str) -> dict[str, Any] | None:
    row = one(cur, "SELECT input_json FROM scr.run_input WHERE run_id = ?", (run_id,))
    return jloads(row["input_json"]) if row else None


def latest_input(cur: Any, presentation_ref: str) -> tuple[str, dict[str, Any]] | None:
    found = rows(cur, "SELECT run_id, input_json, stored_at FROM scr.run_input WHERE presentation_ref = ? ORDER BY stored_at", (presentation_ref,))
    if not found:
        return None
    last = found[-1]
    return str(last["run_id"]), jloads(last["input_json"], {}) or {}


def upsert_run(cur: Any, *, run_id: str, presentation_ref: str, moment: str, requested_by: str, config: EngineConfig, versions: list[ListVersion], status: str,
               overall: str | None, now: datetime, inputs: Mapping[str, Any], value: Any = None, currency: str | None = None, exists: bool = False) -> None:
    lists_json = json.dumps([{"publisher": v.publisher, "version": v.version_no, "retrieved_at": v.retrieved_at, "sha256": v.sha256} for v in versions])
    completed = stamp(now) if status == "completed" else None
    if exists:
        cur.execute("UPDATE scr.screening_run SET settings_id = ?, list_versions_json = ?, status = ?, overall_outcome = ?, completed_at = ?, value_amount = ?, value_currency = ? WHERE run_id = ?",
                    (config.settings_id, lists_json, status, overall, completed, None if value is None else dec(value), currency, run_id))
        cur.execute("UPDATE scr.run_input SET input_json = ? WHERE run_id = ?", (json.dumps(inputs, sort_keys=True), run_id))
        return
    cur.execute("INSERT INTO scr.screening_run (run_id, presentation_ref, moment, requested_by, settings_id, list_versions_json, status, overall_outcome, started_at, completed_at, value_amount, value_currency) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, presentation_ref, moment, requested_by, config.settings_id, lists_json, status, overall, stamp(now), completed, None if value is None else dec(value), currency))
    cur.execute("INSERT INTO scr.run_input (run_id, presentation_ref, input_json, stored_at) VALUES (?, ?, ?, ?)", (run_id, presentation_ref, json.dumps(inputs, sort_keys=True), stamp(now)))


def clear_results(cur: Any, run_id: str) -> None:
    cur.execute("DELETE FROM scr.screening_result WHERE run_id = ?", (run_id,))


def insert_result(cur: Any, *, run_id: str, entity_ref: str | None, entity_type: str | None, role: str, name: str | None, publisher: str | None, list_version: str | None,
                  entry_ref: str | None, score: float | None, outcome: str, flags_json: str | None, explain: Mapping[str, Any]) -> None:
    cur.execute("INSERT INTO scr.screening_result (result_id, run_id, subject_role, subject_name, publisher, list_version, matched_entry_ref, score, outcome, tbml_flags_json, entity_ref, entity_type, explain_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (new_id(), run_id, role[:24], name, publisher, list_version, entry_ref, None if score is None else dec(f"{score:.4f}"), outcome, flags_json, entity_ref, entity_type,
                 json.dumps(explain, sort_keys=True)))


def result_rows(cur: Any, run_id: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT result_id, subject_role, subject_name, publisher, list_version, matched_entry_ref, score, outcome, tbml_flags_json, entity_ref, entity_type, explain_json "
                     "FROM scr.screening_result WHERE run_id = ? ORDER BY result_id", (run_id,))


def run_response(cur: Any, run_id: str) -> dict[str, Any]:
    """The tool answer of ``submit_screening``, rebuilt from stored rows (so a read of an earlier run returns exactly what was computed)."""
    run = get_run(cur, run_id)
    if run is None:
        raise NotFound(run_id)
    cfg = load_config(cur)
    results, flags, country_risk, rule_set_version = [], [], {"route_to_edd": False, "reasons": []}, ""
    for r in result_rows(cur, run_id):
        explain = jloads(r["explain_json"], {}) or {}
        if r["entity_ref"] is None:
            flags = jloads(r["tbml_flags_json"], []) or []
            country_risk = explain.get("country_risk", country_risk)
            rule_set_version = explain.get("rule_set_version", "")
            continue
        outcome = str(r["outcome"])
        tool = "no_match" if outcome == "clear" else ("confirmed_match" if explain.get("confirmed") else "potential_match")
        results.append({"entity_ref": str(r["entity_ref"]), "entity_type": str(r["entity_type"] or ""), "result": tool, "score": float(r["score"] or 0),
                        "list_entry_ref": str(r["matched_entry_ref"] or "") if outcome != "clear" else ""})
    results.sort(key=lambda x: (x["entity_ref"], x["entity_type"]))
    return {
        "run_id": run_id,
        "status": "complete" if run["status"] == "completed" else "pending",
        "lists": jloads(run["list_versions_json"], []) or [],
        "matching_settings_id": str(run["settings_id"]),
        "thresholds_id": cfg.thresholds_id,
        "results": results,
        "tbml": {"rule_set_version": rule_set_version, "flags": [{"rule_id": f["rule_id"], "title": f["title"], "result": f["result"], "facts": f["facts"]} for f in flags]},
        "country_risk": {"route_to_edd": bool(country_risk.get("route_to_edd")), "reasons": list(country_risk.get("reasons") or [])},
    }


# ------------------------------------------------------------------ goods
def find_goods_result(cur: Any, presentation_ref: str, goods_sha: str) -> dict[str, Any] | None:
    return one(cur, "SELECT result_id FROM scr.goods_classification_result WHERE presentation_ref = ? AND goods_sha256 = ?", (presentation_ref, goods_sha))


def save_goods_result(cur: Any, *, presentation_ref: str, goods_sha: str, goods_ref: str, excerpt: str, hs_code: str | None, classification: str | None, rule_id: str | None,
                      needs_human: bool, classes: list[str], control_refs: list[str], version: str, now: datetime) -> None:
    existing = find_goods_result(cur, presentation_ref, goods_sha)
    values = (goods_ref, excerpt[:200], hs_code, classification, rule_id, 1 if needs_human else 0, json.dumps(classes), json.dumps(control_refs), version, stamp(now))
    if existing:
        cur.execute("UPDATE scr.goods_classification_result SET goods_ref = ?, description_excerpt = ?, hs_code = ?, classification = ?, rule_id = ?, needs_human = ?, classes_json = ?, "
                    "control_list_refs_json = ?, classification_version = ?, classified_at = ? WHERE result_id = ?", (*values, guid(existing["result_id"])))
    else:
        cur.execute("INSERT INTO scr.goods_classification_result (result_id, presentation_ref, goods_sha256, goods_ref, description_excerpt, hs_code, classification, rule_id, needs_human, "
                    "classes_json, control_list_refs_json, classification_version, classified_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (new_id(), presentation_ref, goods_sha, *values))


def goods_results(cur: Any, presentation_ref: str) -> list[dict[str, Any]]:
    """Latest classification of each goods line of a presentation."""
    found = rows(cur, "SELECT goods_ref, description_excerpt, classes_json, needs_human, classification_version, classified_at, hs_code, classification, rule_id, control_list_refs_json "
                      "FROM scr.goods_classification_result WHERE presentation_ref = ? ORDER BY classified_at", (presentation_ref,))
    latest: dict[str, dict[str, Any]] = {}
    for r in found:
        latest[str(r["goods_ref"])] = r
    return list(latest.values())


# ------------------------------------------------------------------ reference data
def reference_snapshot(cur: Any, dataset: str) -> tuple[str, list[dict[str, Any]]]:
    """All records of a dataset as ``(record_id, attributes)`` plus its content digest (the dataset version)."""
    spec = {
        "vessel_registry": ("SELECT imo, name, former_names_json, flag, owner_name, manager_name FROM scr.vessel_registry ORDER BY imo", "imo"),
        "port_codes": ("SELECT locode, name, country FROM scr.port_code ORDER BY locode", "locode"),
        "country_risk": ("SELECT iso2, tier, route_to_edd, label FROM scr.country_risk ORDER BY iso2", "iso2"),
        "commodity_prices": ("SELECT hs_code, unit, currency, reference_price, band_pct FROM scr.commodity_price ORDER BY hs_code, unit", "hs_code"),
    }
    sql, key = spec[dataset]
    out = []
    for r in rows(cur, sql):
        attrs = {k: ("" if v is None else (str(v).strip() if not isinstance(v, bool) else str(v).lower())) for k, v in r.items()}
        if "route_to_edd" in attrs:
            attrs["route_to_edd"] = "true" if str(r["route_to_edd"]).lower() in ("1", "true") else "false"
        for k in ("reference_price", "band_pct"):
            if k in attrs and attrs[k]:
                attrs[k] = money(attrs[k]) if k == "reference_price" else f"{dec(attrs[k]):.2f}"
        record_id = attrs[key] if dataset != "commodity_prices" else f"{attrs['hs_code']}/{attrs['unit']}"
        out.append({"record_id": record_id, "attributes": attrs})
    return "ref-" + evidence_hash([o["attributes"] for o in out])[:12], out


# ------------------------------------------------------------------ list administration
def next_version_no(current: str) -> str:
    import re

    m = re.search(r"(\d+)$", current)
    return f"{current[:m.start()]}{int(m.group(1)) + 1}" if m else f"{current}.1"


def list_sha(entries: list[Mapping[str, Any]]) -> str:
    return evidence_hash(sorted(entries, key=lambda e: e["entry_ref"]))


def entries_of(cur: Any, publisher: str, version_no: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT publisher, version_no, entry_ref, entry_type, name, aliases_json, script, country, identifiers_json FROM scr.sanctions_list_entry "
                     "WHERE publisher = ? AND version_no = ? ORDER BY entry_ref", (publisher, version_no))


def add_list_entry(cur: Any, *, publisher: str, entry: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """New version of ``publisher`` = the active version's entries plus ``entry``; the old version stays (inactive) so earlier runs remain explainable."""
    current = [v for v in active_versions(cur) if v.publisher == publisher]
    if not current:
        raise NotFound(publisher)
    old = current[0]
    old_entries = entries_of(cur, old.publisher, old.version_no)
    if any(e["entry_ref"] == entry["entry_ref"] for e in old_entries):
        raise ValueError("DUPLICATE_ENTRY")
    version_no = next_version_no(old.version_no)
    new_row = {"entry_ref": entry["entry_ref"], "entry_type": entry["entry_type"], "name": entry["name"], "aliases": entry["aliases"], "script": entry["script"],
               "country": entry["country"], "identifiers": entry["identifiers"]}
    digest = list_sha([{"entry_ref": e["entry_ref"], "entry_type": e["entry_type"], "name": e["name"], "aliases": jloads(e["aliases_json"], []), "script": e["script"],
                        "country": e["country"], "identifiers": jloads(e["identifiers_json"], [])} for e in old_entries] + [new_row])
    cur.execute("UPDATE scr.list_version SET is_active = 0 WHERE publisher = ? AND version_no = ?", (old.publisher, old.version_no))
    cur.execute("INSERT INTO scr.list_version (publisher, version_no, retrieved_at, sha256, is_active, label) VALUES (?, ?, ?, ?, 1, ?)",
                (publisher, version_no, stamp(now), digest, "entry added by list administration"))
    for e in old_entries:
        cur.execute("INSERT INTO scr.sanctions_list_entry (publisher, version_no, entry_ref, entry_type, name, aliases_json, script, country, identifiers_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (publisher, version_no, e["entry_ref"], e["entry_type"], e["name"], e["aliases_json"], e["script"], e["country"], e["identifiers_json"]))
    cur.execute("INSERT INTO scr.sanctions_list_entry (publisher, version_no, entry_ref, entry_type, name, aliases_json, script, country, identifiers_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (publisher, version_no, entry["entry_ref"], entry["entry_type"], entry["name"], json.dumps(entry["aliases"]), entry["script"], entry["country"], json.dumps(entry["identifiers"])))
    return {"publisher": publisher, "version_no": version_no, "previous_version_no": old.version_no, "entry_ref": entry["entry_ref"], "sha256": digest,
            "retrieved_at": iso(now), "entries_total": len(old_entries) + 1}


# ------------------------------------------------------------------ console reads
def console_lists(cur: Any) -> list[dict[str, Any]]:
    out = []
    for v in rows(cur, "SELECT publisher, version_no, retrieved_at, sha256, is_active, label FROM scr.list_version ORDER BY publisher, retrieved_at, version_no"):
        count = one(cur, "SELECT COUNT(*) AS n FROM scr.sanctions_list_entry WHERE publisher = ? AND version_no = ?", (v["publisher"], v["version_no"]))
        out.append({"publisher": v["publisher"], "version_no": v["version_no"], "retrieved_at": iso(v["retrieved_at"]), "sha256": str(v["sha256"]).strip(), "is_active": bool(v["is_active"]),
                    "label": v["label"], "entries": int(count["n"]) if count else 0})
    return out


def console_entries(cur: Any, publisher: str, version_no: str) -> list[dict[str, Any]]:
    return [{"entry_ref": e["entry_ref"], "entry_type": e["entry_type"], "name": e["name"], "aliases": jloads(e["aliases_json"], []), "script": e["script"], "country": e["country"],
             "identifiers": jloads(e["identifiers_json"], [])} for e in entries_of(cur, publisher, version_no)]


def console_runs(cur: Any, presentation_ref: str | None) -> list[dict[str, Any]]:
    sql = "SELECT run_id, presentation_ref, moment, requested_by, settings_id, status, overall_outcome, started_at, completed_at, value_amount, value_currency FROM scr.screening_run"
    params: tuple = ()
    if presentation_ref:
        sql += " WHERE presentation_ref = ?"
        params = (presentation_ref,)
    return [{"run_id": r["run_id"], "presentation_ref": r["presentation_ref"], "moment": MOMENT_TOOL.get(r["moment"], r["moment"]), "requested_by": r["requested_by"],
             "settings_id": r["settings_id"], "status": r["status"], "overall_outcome": r["overall_outcome"], "started_at": iso(r["started_at"]), "completed_at": iso(r["completed_at"]),
             "value_amount": None if r["value_amount"] is None else money(r["value_amount"]), "value_currency": r["value_currency"]}
            for r in rows(cur, sql + " ORDER BY started_at", params)]


def console_run_detail(cur: Any, run_id: str) -> dict[str, Any]:
    run = get_run(cur, run_id)
    if run is None:
        raise NotFound(run_id)
    detail = []
    for r in result_rows(cur, run_id):
        detail.append({"entity_ref": r["entity_ref"], "entity_type": r["entity_type"], "subject_role": r["subject_role"], "subject_name": r["subject_name"], "outcome": r["outcome"],
                       "score": None if r["score"] is None else float(r["score"]), "matched_entry_ref": r["matched_entry_ref"], "publisher": r["publisher"], "list_version": r["list_version"],
                       "explain": jloads(r["explain_json"], {})})
    return {"run": {"run_id": run_id, "presentation_ref": run["presentation_ref"], "moment": MOMENT_TOOL.get(run["moment"], run["moment"]), "status": run["status"],
                    "overall_outcome": run["overall_outcome"], "started_at": iso(run["started_at"])}, "input": get_input(cur, run_id), "results": detail}


def console_config(cur: Any) -> dict[str, Any]:
    cfg = load_config(cur)
    return {"settings_id": cfg.settings_id, "thresholds_id": cfg.thresholds_id, "match_threshold": cfg.match_threshold, "review_threshold": cfg.review_threshold,
            "engine_available": cfg.engine_available, "label": "simulator setting: the engine switch is data (scr.screening_config, dir.app_setting " + ENGINE_SETTING + ")",
            "tbml_rules": [{"rule_id": r["rule_id"], "version_no": r["version_no"], "name": r["name"], "severity": r["severity"], "active": bool(r["active"]),
                            "predicate": jloads(r["predicate_json"], {})} for r in rows(cur, "SELECT rule_id, version_no, name, predicate_json, severity, active FROM scr.tbml_rule ORDER BY rule_id, version_no")]}
