"""Scenario hooks of the seed: the settings and data changes a scenario needs that no public route offers (they are not routes; the operator starts them through the ops-runner).

  ``set-switch``         one simulator switch of ``plan.SWITCHES`` (SC-7 engine off, RJ-11 refusal faults, RL-3 quote lifetime). Values are validated; ``dir.app_setting`` is written with
                         ``updated_by = 'seed'``. A new fault setting starts the served-calls count again.
  ``restore-switches``   every switch back to its default.
  ``list-update``        applies a dataset list update (SC-8: ``reference/list_update_SC-8.json``) the way ``sim-screening`` list administration does: a NEW version of the list (the file's
                         version number), the old version stays and becomes inactive, the entries of the old version are copied, the new entries are added. It writes data only: it does
                         NOT notify the workflow, so open presentations are not re-screened by it. To see the re-screen (the SC-8 scenario), the Compliance officer uses the existing admin
                         route ``POST /scr/admin/list-entries`` with the same entry (the console action), which does notify; this hook is for the runner when it needs the data change alone
                         and for a test that compares both.
  ``restore-lists``      the baseline lists of the dataset again: later versions and their entries removed, the baseline versions active.
  ``expire-fee-quote``   RL-3: every fee quote of one presentation gets an expiry in the past (the payment hub then refuses with FEE_QUOTE_EXPIRED).

A hold open at payment time (the third RL-3 variant) needs no hook: place the hold through the existing core-banking route after a matched screening run.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Mapping

from . import runtime
from .errors import ArgumentError
from .plan import FAULT_STATE_KEY, SWITCHES
from .store import Store

OPERATIONS = ("set-switch", "restore-switches", "list-update", "restore-lists", "expire-fee-quote")
_UPDATE_NAME = re.compile(r"^[A-Z]{2}-\d{1,2}[a-z]?$")
_PRESENTATION = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M:%S")


def write_setting(store: Store, key: str, value: str, description: str, now: datetime) -> None:
    store.upsert("dir.app_setting", ["setting_key"], {"setting_key": key, "setting_value": value, "description": description, "updated_at": _stamp(now), "updated_by": "seed"})


def set_switch(store: Store, name: str, value: Any, now: datetime) -> None:
    switch = SWITCHES.get(name)
    if switch is None:
        raise ArgumentError(f"'{name}' is not a simulator switch (known: {', '.join(SWITCHES)})")
    try:
        checked = switch.validate(value)
    except ValueError as exc:
        raise ArgumentError(f"{name} {exc}") from None
    write_setting(store, name, checked, switch.description, now)
    if name == FAULT_STATE_KEY or name == FAULT_STATE_KEY + "_FIRST_N":
        if store.table_exists("tfs.sim_fault_state"):
            store.execute("DELETE FROM tfs.sim_fault_state WHERE fault_key = ?", (FAULT_STATE_KEY,))


def restore_switches(store: Store, now: datetime) -> int:
    for name, switch in SWITCHES.items():
        write_setting(store, name, switch.default, switch.description, now)
    if store.table_exists("tfs.sim_fault_state"):
        store.execute("DELETE FROM tfs.sim_fault_state WHERE fault_key = ?", (FAULT_STATE_KEY,))
    return len(SWITCHES)


def baseline_lists(gen: Any) -> list[dict[str, Any]]:
    return gen.common.reference("sanctions_lists")["lists"]


def restore_lists(store: Store, gen: Any) -> dict[str, int]:
    """Baseline versions active, everything else of the baseline publishers removed (entries first: they reference the version)."""
    removed_entries = removed_versions = 0
    for lst in baseline_lists(gen):
        pub, version = lst["publisher"], lst["version_no"]
        removed_entries += store.delete_not_in("scr.sanctions_list_entry", {"publisher": pub}, "version_no", [version])
        removed_entries += store.delete_not_in("scr.sanctions_list_entry", {"publisher": pub, "version_no": version}, "entry_ref", [e["entry_ref"] for e in lst["entries"]])
        removed_versions += store.delete_not_in("scr.list_version", {"publisher": pub}, "version_no", [version])
        store.execute("UPDATE scr.list_version SET is_active = ? WHERE publisher = ? AND version_no = ?", (1 if lst["is_active"] else 0, pub, version))
    return {"list_entries_removed": removed_entries, "list_versions_removed": removed_versions}


def apply_list_update(store: Store, gen: Any, name: str, now: datetime) -> dict[str, int]:
    if not _UPDATE_NAME.match(name or ""):
        raise ArgumentError("'file' must be a scenario id such as SC-8")
    try:
        spec = gen.common.reference(f"list_update_{name}")
    except FileNotFoundError:
        raise ArgumentError(f"the dataset has no list update '{name}'") from None
    lst = spec["list"]
    pub, version = lst["publisher"], lst["version_no"]
    if store.rows("SELECT 1 FROM scr.list_version WHERE publisher = ? AND version_no = ?", (pub, version)):
        return {"list_updates_applied": 0, "list_updates_already_present": 1}
    current = store.rows("SELECT version_no FROM scr.list_version WHERE publisher = ? AND is_active = 1 ORDER BY retrieved_at DESC, version_no DESC", (pub,))
    if not current:
        raise ArgumentError(f"the list '{pub}' has no active version: seed the reference data first")
    old_version = str(current[0][0])
    old = store.rows("SELECT entry_ref, entry_type, name, aliases_json, script, country, identifiers_json FROM scr.sanctions_list_entry WHERE publisher = ? AND version_no = ? ORDER BY entry_ref",
                     (pub, old_version))
    old_refs = {r[0] for r in old}
    new_entries = lst["entries"]
    duplicate = sorted(old_refs & {e["entry_ref"] for e in new_entries})
    if duplicate:
        raise ArgumentError(f"the update repeats entries of the current version: {', '.join(duplicate)}")
    from tfdemo_common.hashing import evidence_hash                       # the same digest sim-screening stores for a version it creates

    digest_rows = [{"entry_ref": r[0], "entry_type": r[1], "name": r[2], "aliases": json.loads(r[3] or "[]"), "script": r[4], "country": r[5], "identifiers": json.loads(r[6] or "[]")} for r in old]
    digest_rows += [{"entry_ref": e["entry_ref"], "entry_type": e["entry_type"], "name": e["name"], "aliases": e["aliases"], "script": e["script"], "country": e["country"] or None,
                     "identifiers": e["identifiers"]} for e in new_entries]
    digest = evidence_hash(sorted(digest_rows, key=lambda e: e["entry_ref"]))
    store.execute("UPDATE scr.list_version SET is_active = 0 WHERE publisher = ? AND version_no = ?", (pub, old_version))
    store.execute("INSERT INTO scr.list_version (publisher, version_no, retrieved_at, sha256, is_active, label) VALUES (?, ?, ?, ?, 1, ?)", (pub, version, _stamp(now), digest, lst["label"]))
    cols = ("entry_ref", "entry_type", "name", "aliases_json", "script", "country", "identifiers_json")
    for r in old:
        store.upsert("scr.sanctions_list_entry", ["publisher", "version_no", "entry_ref"], {"publisher": pub, "version_no": version, **dict(zip(cols, r))})
    for e in new_entries:
        store.upsert("scr.sanctions_list_entry", ["publisher", "version_no", "entry_ref"],
                     {"publisher": pub, "version_no": version, "entry_ref": e["entry_ref"], "entry_type": e["entry_type"], "name": e["name"], "aliases_json": json.dumps(e["aliases"]),
                      "script": e["script"], "country": e["country"] or None, "identifiers_json": json.dumps(e["identifiers"])})
    return {"list_updates_applied": 1, "list_entries_added": len(new_entries), "list_entries_copied": len(old)}


def expire_fee_quote(store: Store, presentation_ref: str, now: datetime) -> dict[str, int]:
    if not _PRESENTATION.match(presentation_ref or ""):
        raise ArgumentError("'presentationRef' must be a presentation reference")
    cur = store.execute("UPDATE tfs.fee_quote SET expires_at = ? WHERE presentation_ref = ?", (_stamp(now - timedelta(minutes=1)), presentation_ref))
    n = max(int(cur.rowcount or 0), 0)
    if n == 0:
        raise ArgumentError("there is no fee quote for that presentation (ask for the fee quote first)")
    return {"fee_quotes_expired": n}


def run_operation(operation: str, args: Mapping[str, Any]) -> dict[str, Any]:
    if operation not in OPERATIONS:
        raise ArgumentError(f"unknown operation '{operation}' (known: {', '.join(OPERATIONS)})")
    rt = runtime.get()
    store = Store(rt.sql_connection(), getattr(rt, "dialect", "tsql"))
    try:
        now = runtime.now()
        if operation == "set-switch":
            set_switch(store, str(args.get("name") or ""), args.get("value"), now)
            counts = {"switches_set": 1}
        elif operation == "restore-switches":
            counts = {"switches_restored": restore_switches(store, now)}
        elif operation == "expire-fee-quote":
            counts = expire_fee_quote(store, str(args.get("presentationRef") or ""), now)
        else:
            gen = runtime.load_generator()
            counts = apply_list_update(store, gen, str(args.get("file") or "SC-8"), now) if operation == "list-update" else restore_lists(store, gen)
        return {"status": "ok", "counts": counts}
    finally:
        store.close()
