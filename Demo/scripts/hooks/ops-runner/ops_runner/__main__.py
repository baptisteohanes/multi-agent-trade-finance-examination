"""Entry point: ``python -m ops_runner --mode <m1,m2,...> --args-b64 <base64 JSON> --run-id <guid>`` (interfaces.md section 20.2)."""

from __future__ import annotations

import argparse
import sys
import uuid

from .context import ArgumentError, Context, Settings
from .modes import MODES, parse_arguments, run


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ops_runner", add_help=True)
    ap.add_argument("--mode", required=True, help="comma-separated modes, run in order in one execution: " + ", ".join(MODES))
    ap.add_argument("--args-b64", default="", help="base64 of one non-secret JSON object (at most 16 KB)")
    ap.add_argument("--run-id", default="", help="GUID that tags every output line")
    ns = ap.parse_args(argv)
    run_id = ns.run_id or str(uuid.uuid4())
    modes = [m.strip() for m in ns.mode.split(",") if m.strip()]
    try:
        ctx = Context(Settings.from_env(), run_id)
        args = parse_arguments(ns.args_b64)
    except ArgumentError as exc:
        # no Context yet: print the final line by hand (names and a fixed message only)
        print('{"ops":"result","runId":"%s","modes":[],"status":"failed","exitCode":2,"error":"%s","counts":{},"durationMs":0}' % (run_id.replace('"', "")[:36], str(exc).replace('"', "'")), flush=True)
        return 2
    return run(ctx, modes, args)


if __name__ == "__main__":
    sys.exit(main())
