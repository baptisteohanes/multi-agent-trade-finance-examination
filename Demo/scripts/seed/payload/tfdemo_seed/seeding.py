"""``seed``: reference data and scenario data for a run date, the simulator switches at their defaults, and the scenario packs in the ``scenario-packs`` container.

Idempotent: every write is an upsert by natural key (or insert-if-absent), the scenario-owned child rows of the packs generated in the run are replaced, and the packs are deterministic for a
run date (same bytes, same SHA-256, so the layout cache keeps hitting). The seed PREPARES packs; it registers nothing (registration stays a workbench action of the trade operations officer).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Mapping, Sequence

from . import operations, runtime
from .errors import ArgumentError
from .plan import REFERENCE_INSERT_IF_ABSENT, SCENARIO
from .store import Store

PARTS = ("reference", "scenarios", "switches", "packs")
_RUN_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SCENARIO_ID = re.compile(r"^[A-Z]{2,3}-\d{1,2}[a-z]?$")
INDEX_BLOB = "_index/scenario-index.json"


@dataclass(frozen=True)
class SeedOptions:
    run_date: date
    scenarios: tuple[str, ...] | None = None
    parts: tuple[str, ...] = PARTS
    eicar: bool = False


def parse_options(args: Mapping[str, Any]) -> SeedOptions:
    raw = args.get("runDate")
    if raw is None:
        run_date = runtime.now().date()
    elif isinstance(raw, str) and _RUN_DATE.match(raw):
        try:
            run_date = date.fromisoformat(raw)
        except ValueError:
            raise ArgumentError("'runDate' is not a calendar date") from None
    else:
        raise ArgumentError("'runDate' must be YYYY-MM-DD")
    scenarios = args.get("scenarios")
    if scenarios is not None:
        if not isinstance(scenarios, list) or not scenarios or not all(isinstance(s, str) and _SCENARIO_ID.match(s) for s in scenarios):
            raise ArgumentError("'scenarios' must be a non-empty list of scenario ids such as HP-1")
        scenarios = tuple(dict.fromkeys(scenarios))
    parts = args.get("parts")
    if parts is None:
        parts = PARTS
    elif not isinstance(parts, list) or not parts or not all(p in PARTS for p in parts):
        raise ArgumentError(f"'parts' must be a non-empty list of: {', '.join(PARTS)}")
    eicar = args.get("eicar", False)
    if not isinstance(eicar, bool):
        raise ArgumentError("'eicar' must be true or false")
    return SeedOptions(run_date, scenarios, tuple(p for p in PARTS if p in parts), eicar)


def _log(message: str) -> None:
    runtime.get().log(message)


def _row(table: str, row: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    out = dict(row)
    if table == "dir.app_setting":
        out.setdefault("updated_at", now.strftime("%Y-%m-%d %H:%M:%S"))
        out.setdefault("updated_by", "seed")
    return out


def field_catalogue_rows(catalogue: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The rows docs-service loads from the same file (``FieldCatalogue.rows``): label is the field id with spaces, definition_json the row itself."""
    version = str(catalogue["catalogue_version"])
    rows = []
    for doc_type, fields in catalogue["document_types"].items():
        for f in fields:
            definition = {"field_id": f["field_id"], "document_type": doc_type, "label": f["field_id"].replace("_", " "), "value_type": f["value_type"]}
            rows.append({"catalogue_version": version, "field_id": f["field_id"], "document_type": doc_type, "label": definition["label"], "data_type": f["value_type"],
                         "required": int(f.get("required", 0)), "definition_json": json.dumps(definition, ensure_ascii=False)})
    return rows


def _check_scenarios(gen: Any, scenarios: Sequence[str] | None) -> None:
    if scenarios:
        known = set(gen.deal.load_scenarios())
        unknown = sorted(set(scenarios) - known)
        if unknown:
            raise ArgumentError(f"unknown scenario(s): {', '.join(unknown)}")


def build_tables(gen: Any, opts: SeedOptions) -> dict[str, Any]:
    """The seed tables for the run date; raises ``ArgumentError`` before any write when the run date is outside the calendar coverage (fail fast)."""
    _check_scenarios(gen, opts.scenarios)
    try:
        return gen.seedtables.build_seed_tables(opts.run_date, list(opts.scenarios) if opts.scenarios else None)
    except gen.bankcal.CalendarCoverageError as exc:
        raise ArgumentError(f"run date {opts.run_date.isoformat()} is outside the banking calendar coverage; the seed refuses it ({type(exc).__name__})") from None


def seed_reference(store: Store, gen: Any, tables: Mapping[str, Any], now: datetime) -> dict[str, int]:
    rows_written = 0
    for name in gen.seedtables.LOAD_ORDER:
        if name in SCENARIO:
            continue
        keys = gen.seedtables.TABLE_KEYS[name]
        for row in tables[name]:
            store.upsert(name, keys, _row(name, row, now))
            rows_written += 1
        _log(f"reference {name}: {len(tables[name])} rows")
    counts = operations.restore_lists(store, gen)               # the dataset's list versions are the baseline: a version a scenario added is not part of it
    for name in REFERENCE_INSERT_IF_ABSENT:
        for row in field_catalogue_rows(gen.common.field_catalogue()):
            store.insert_if_absent(name, ["catalogue_version", "field_id", "document_type"], row)
            rows_written += 1
    return {"reference_rows": rows_written, **counts}


def _prune_children(store: Store, table: str, key_col: str, parents: list[str], desired: Mapping[str, set[str]]) -> int:
    """Deletes the child rows of ``parents`` that the run no longer defines; rows that stay keep their surrogate keys (a re-seed does not renumber them)."""
    removed = 0
    for i in range(0, len(parents), 200):
        chunk = parents[i:i + 200]
        for contract_id, key in store.rows(f"SELECT contract_id, {key_col} FROM {table} WHERE contract_id IN ({', '.join('?' for _ in chunk)})", chunk):
            if str(key) not in desired.get(str(contract_id), set()):
                removed += max(int(store.execute(f"DELETE FROM {table} WHERE contract_id = ? AND {key_col} = ?", (contract_id, key)).rowcount or 0), 0)
    return removed


def seed_scenarios(store: Store, gen: Any, tables: Mapping[str, Any]) -> dict[str, int]:
    """Replace the scenario-owned rows of the credit references of this run: what the run no longer defines is deleted (children first), the rest is upserted. Rows of other credit
    references are never touched."""
    refs = [r["credit_ref"] for r in tables["tfs.lc_master"]]
    wanted = {c["contract_id"] for c in tables["tfs.contract"]}
    existing: list[str] = []
    for i in range(0, len(refs), 200):
        chunk = refs[i:i + 200]
        existing += [str(r[0]) for r in store.rows(f"SELECT contract_id FROM tfs.contract WHERE credit_ref IN ({', '.join('?' for _ in chunk)})", chunk)]
    stale = [c for c in existing if c not in wanted]
    removed = store.delete_in("tfs.murabaha_event", "contract_id", stale) + store.delete_in("tfs.contract_term", "contract_id", stale) + store.delete_in("tfs.contract", "contract_id", stale)
    kept = sorted(wanted & set(existing))
    events: dict[str, set[str]] = {}
    for e in tables["tfs.murabaha_event"]:
        events.setdefault(e["contract_id"], set()).add(e["event_type"])
    terms: dict[str, set[str]] = {}
    for t in tables["tfs.contract_term"]:
        terms.setdefault(t["contract_id"], set()).add(t["term_key"])
    removed += _prune_children(store, "tfs.murabaha_event", "event_type", kept, events) + _prune_children(store, "tfs.contract_term", "term_key", kept, terms)
    written = 0
    for name in ("tfs.beneficiary_record", "tfs.lc_master", "tfs.contract", "tfs.contract_term", "tfs.murabaha_event"):
        for row in tables[name]:
            store.upsert(name, gen.seedtables.TABLE_KEYS[name], row)
            written += 1
        _log(f"scenario {name}: {len(tables[name])} rows")
    return {"scenario_rows": written, "scenario_rows_replaced": removed, "credit_references": len(refs)}


def upload_packs(gen: Any, opts: SeedOptions, tables: Mapping[str, Any]) -> dict[str, int]:
    container = runtime.get().blob_container("scenario-packs")
    packs = files = size = withheld = 0
    withheld_by_pack: dict[str, list[str]] = {}
    for res in gen.packs.scenario_packs(opts.run_date, list(opts.scenarios) if opts.scenarios else None):
        runtime.get().check_time()
        pack = gen.packs.build_pack(res)
        for f in pack.files:
            if not f.write_to_disk and not opts.eicar:          # the EICAR test file of INT-1 is uploaded only on explicit opt-in
                withheld += 1
                withheld_by_pack.setdefault(pack.pack_id, []).append(f.name)
                continue
            container.put(f"{pack.pack_id}/{f.name}", f.data, f.content_type)
            files += 1
            size += len(f.data)
        data = (json.dumps(pack.intake, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        container.put(f"{pack.pack_id}/pack.json", data, "application/json")
        files += 1
        size += len(data)
        packs += 1
        if packs % 10 == 0:
            _log(f"packs uploaded: {packs}")
    index = {"schema": "tfdemo-pack-index-v1", "run_date": opts.run_date.isoformat(), "generator": f"tfdemo_dataset {gen.version}", "eicar": opts.eicar,
             "withheld": withheld_by_pack, "scenarios": tables["_scenario_index"]}
    body = (json.dumps(index, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    container.put(INDEX_BLOB, body, "application/json")
    return {"packs": packs, "pack_files": files, "pack_bytes": size + len(body), "pack_files_withheld": withheld}


def execute_seed(opts: SeedOptions, store: Store, gen: Any, tables: Mapping[str, Any]) -> dict[str, int]:
    now = runtime.now()
    counts: dict[str, int] = {}
    if "reference" in opts.parts:
        counts.update(seed_reference(store, gen, tables, now))
    if "scenarios" in opts.parts:
        counts.update(seed_scenarios(store, gen, tables))
    if "switches" in opts.parts:
        counts["switches_restored"] = operations.restore_switches(store, now)
        operations.write_setting(store, "DEMO_RUN_DATE", opts.run_date.isoformat(), "Run date of the last seed; every relative date derives from it.", now)
        operations.write_setting(store, "DEMO_SEEDED_AT", now.strftime("%Y-%m-%dT%H:%M:%SZ"), "UTC time of the last seed.", now)
    if "packs" in opts.parts:
        counts.update(upload_packs(gen, opts, tables))
    return counts


def run_seed(args: Mapping[str, Any]) -> dict[str, Any]:
    if args.get("operation"):
        return operations.run_operation(str(args["operation"]), args)
    opts = parse_options(args)
    gen = runtime.load_generator()
    tables = build_tables(gen, opts)                                # fails fast, before any write or upload
    rt = runtime.get()
    store = Store(rt.sql_connection(), getattr(rt, "dialect", "tsql"))
    try:
        counts = execute_seed(opts, store, gen, tables)
    finally:
        store.close()
    return {"status": "ok", "counts": counts}
