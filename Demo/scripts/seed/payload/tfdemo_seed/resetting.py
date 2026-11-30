"""``reset``: delete the demo runtime data, restore the simulator switches and the baseline lists, and re-seed the relative dates.

What it never does: delete or update a ledger table (``apr.approval_token``, ``wf.journal``: the database refuses it and ``Store`` refuses it first), touch the replay-protection
nonce stores, the kill switches (``tf.agent_switch``, written only by the workflow), ``dir.user_directory``, the Blob container ``layout`` (the SHA-256-named layout cache) or any
infrastructure. Because the ledger keeps its history, every presentation registered after a reset gets a NEW reference (the workbench generates it); nothing here reuses one.

Not transactional: the job connection is autocommit and a failure part-way leaves some tables cleared. Run it again: every step is idempotent.
"""

from __future__ import annotations

from typing import Any, Mapping

from . import operations, runtime, seeding
from .errors import ArgumentError
from .plan import RUNTIME
from .store import Store


def _flag(args: Mapping[str, Any], name: str, default: bool) -> bool:
    value = args.get(name, default)
    if not isinstance(value, bool):
        raise ArgumentError(f"'{name}' must be true or false")
    return value


def run_reset(args: Mapping[str, Any]) -> dict[str, Any]:
    reseed = _flag(args, "reseed", True)
    with_packs = _flag(args, "packs", True)
    parts = ["reference", "scenarios", "switches"] + (["packs"] if with_packs else [])
    opts = seeding.parse_options({**args, "parts": parts})
    gen = runtime.load_generator()
    tables = seeding.build_tables(gen, opts) if reseed else None     # fails fast (calendar coverage) BEFORE anything is deleted
    rt = runtime.get()
    store = Store(rt.sql_connection(), getattr(rt, "dialect", "tsql"))
    counts: dict[str, int] = {}
    try:
        cleared = missing = rows = 0
        for table in RUNTIME:
            n = store.delete_all(table)
            if n is None:
                missing += 1
            else:
                cleared += 1
                rows += n
                if n:
                    seeding._log(f"reset {table}: {n} rows deleted")
        counts.update({"reset_tables_cleared": cleared, "reset_tables_missing": missing, "reset_rows_deleted": rows})
        now = runtime.now()
        counts["switches_restored"] = operations.restore_switches(store, now)
        counts.update(operations.restore_lists(store, gen))
        operations.write_setting(store, "DEMO_RESET_AT", now.strftime("%Y-%m-%dT%H:%M:%SZ"), "UTC time of the last reset; presentations registered after it carry new references.", now)
        if reseed and tables is not None:
            counts.update(seeding.execute_seed(opts, store, gen, tables))
    finally:
        store.close()
    return {"status": "ok", "counts": counts}
