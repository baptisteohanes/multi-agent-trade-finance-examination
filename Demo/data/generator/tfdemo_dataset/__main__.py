"""Command line: generate packs, write seed tables, verify the oracle.

    python -m tfdemo_dataset generate --run-date 2026-11-23 [--out DIR] [--scenarios HP-1,RJ-1] [--write-eicar]
    python -m tfdemo_dataset seed-tables --run-date 2026-11-23 --out tables.json
    python -m tfdemo_dataset list
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import packs, seedtables
from .common import DEFAULT_OUT_DIR
from .deal import load_scenarios


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tfdemo_dataset")
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--run-date", required=True)
    g.add_argument("--out", default=str(DEFAULT_OUT_DIR))
    g.add_argument("--scenarios", default="")
    g.add_argument("--write-eicar", action="store_true", help="write the INT-1 file that carries the EICAR test string (antivirus software on a workstation will remove it)")
    s = sub.add_parser("seed-tables")
    s.add_argument("--run-date", required=True)
    s.add_argument("--out", required=True)
    sub.add_parser("list")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        for sid, sc in load_scenarios().items():
            print(f"{sid:8} {sc['tier']:12} {sc['title']}")
        return 0
    run_date = date.fromisoformat(a.run_date)
    if a.cmd == "generate":
        only = [x for x in a.scenarios.split(",") if x] or None
        idx = packs.write_packs(run_date, Path(a.out), only, write_eicar=a.write_eicar or None)
        print(json.dumps({"run_date": idx["run_date"], "packs": len(idx["packs"]), "derived": len(idx["derived"]),
                          "files": sum(p["documents"] for p in idx["packs"].values())}))
        return 0
    tables = seedtables.build_seed_tables(run_date)
    Path(a.out).write_text(json.dumps(tables, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print(json.dumps({k: len(v) for k, v in tables.items()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
