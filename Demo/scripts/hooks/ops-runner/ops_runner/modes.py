"""The eight modes of the ops-runner and the dispatcher (interfaces.md section 20.3 and 20.4).

Modes: schema, sql-users, sql-ping, seed, reset, sync-user-directory, blob-put, net-check. Several modes run in order in ONE execution and stop at the first failure.
Arguments are one non-secret JSON object (at most 16 KB): flat keys are shared by all modes, and a key named like a mode (for example ``"schema"``) holds the arguments of that mode only.
If the seed payload (P11) is absent from the image, ``seed``, ``reset`` and ``sync-user-directory`` return ``not-built`` with exit 0 (P15 skeleton tolerance).
"""

from __future__ import annotations

import base64
import importlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from . import context as ctxmod
from . import netcheck, schema, users
from .context import (
    ArgumentError,
    BlobError,
    Context,
    DependencyError,
    OpsError,
    PayloadError,
    SqlError,
)

MAX_ARGUMENT_BYTES = 16384
_RUN_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PAYLOAD_MODES = ("seed", "reset", "sync-user-directory")
BLOB_SOURCES = {"scenario-packs": "scenario-packs", "layout-cache": "layout"}  # source -> container (allow-list; no caller-supplied path or URL)


def parse_arguments(b64: str) -> dict[str, Any]:
    if not b64:
        return {}
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:  # noqa: BLE001
        raise ArgumentError("--args-b64 is not valid base64") from None
    if len(raw) > MAX_ARGUMENT_BYTES:
        raise ArgumentError("arguments exceed 16 KB")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        raise ArgumentError("arguments are not valid JSON") from None
    if not isinstance(obj, dict):
        raise ArgumentError("arguments must be a JSON object")
    return obj


def mode_arguments(args: Mapping[str, Any], mode: str) -> dict[str, Any]:
    """Flat keys shared by all modes, overridden by the sub-object named like the mode."""
    flat = {k: v for k, v in args.items() if k not in MODES}
    specific = args.get(mode)
    if isinstance(specific, dict):
        flat.update(specific)
    return flat


def _payload_info(payload_dir: Path) -> dict[str, Any]:
    p = payload_dir / "PAYLOAD.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
    return {}


# ---- modes -------------------------------------------------------------------------------------------------------------------------
def mode_schema(ctx: Context, args: Mapping[str, Any]) -> dict[str, Any]:
    phases = args.get("phases")
    if phases is not None and (not isinstance(phases, list) or not all(isinstance(p, str) for p in phases)):
        raise ArgumentError("'phases' must be a list of strings such as [\"p04\", \"p05\"]")
    conn = ctx.sql_connection()
    try:
        counts = schema.apply_schema(conn, Path(ctx.settings.payload_dir) / "schema", phases, check_time=ctx.check_time, log=lambda m: ctx.log("schema", m))
    finally:
        _close(conn)
    return {"status": "ok", "counts": counts}


def mode_sql_users(ctx: Context, args: Mapping[str, Any]) -> dict[str, Any]:
    identities = args.get("identities")
    if not isinstance(identities, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in identities.items()):
        raise ArgumentError("'identities' must be an object of name -> client ID")
    env = args.get("env")
    if env is not None and not isinstance(env, str):
        raise ArgumentError("'env' must be a string")
    template = users.load_grants_template(Path(ctx.settings.payload_dir))
    conn = ctx.sql_connection()
    try:
        counts = users.apply_sql_users(conn, identities, env, template, log=lambda m: ctx.log("sql-users", m))
    finally:
        _close(conn)
    return {"status": "ok", "counts": counts}


def mode_sql_ping(ctx: Context, args: Mapping[str, Any]) -> dict[str, Any]:
    """One non-polling `SELECT 1`, retried for up to 120 s while the serverless database resumes. Used only as the warm-up before scenario runs, never on a timer."""
    t0 = time.monotonic()
    conn = ctx.sql_connection(max_wait_seconds=120.0)
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1")
        cur.fetchone()
    except Exception as exc:  # noqa: BLE001
        raise SqlError(f"ping query failed: {type(exc).__name__}") from None
    finally:
        _close(conn)
    return {"status": "ok", "counts": {"resumeMs": int((time.monotonic() - t0) * 1000)}}


def _payload_mode(mode: str) -> Callable[[Context, Mapping[str, Any]], dict[str, Any]]:
    def run(ctx: Context, args: Mapping[str, Any]) -> dict[str, Any]:
        payload = Path(ctx.settings.payload_dir)
        seed_dir = payload / "seed"
        if not seed_dir.is_dir() or _payload_info(payload).get("seed") is False:
            return {"status": "not-built", "counts": {}}
        if str(seed_dir) not in sys.path:
            sys.path.insert(0, str(seed_dir))
        try:
            mod = importlib.import_module("tfdemo_seed")
        except ModuleNotFoundError as exc:
            if exc.name == "tfdemo_seed":
                return {"status": "not-built", "counts": {}}
            raise PayloadError(f"the seed payload cannot import {exc.name}") from None
        run_date = args.get("runDate")
        if run_date is not None and not (isinstance(run_date, str) and _RUN_DATE.match(run_date)):
            raise ArgumentError("'runDate' must be YYYY-MM-DD")
        try:
            result = mod.main(mode, dict(args))
        except OpsError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise PayloadError(f"payload {mode} raised {type(exc).__name__}") from None
        if not isinstance(result, dict) or result.get("status") not in ("ok", "failed"):
            raise PayloadError("payload returned an unexpected result (expected {'status': 'ok'|'failed', 'counts': {...}})")
        if result["status"] == "failed":
            raise PayloadError(f"payload {mode} reported failure")
        counts = result.get("counts", {})
        return {"status": "ok", "counts": {str(k): int(v) for k, v in dict(counts).items()}}

    return run


def mode_blob_put(ctx: Context, args: Mapping[str, Any]) -> dict[str, Any]:
    """Uploads files generated in this execution (or baked under /payload/dataset) to the container of an allow-listed source. No caller-supplied path or URL."""
    source = args.get("source")
    if source not in BLOB_SOURCES:
        raise ArgumentError(f"'source' must be one of: {', '.join(BLOB_SOURCES)}")
    run_date = args.get("runDate")
    if run_date is not None and not (isinstance(run_date, str) and _RUN_DATE.match(run_date)):
        raise ArgumentError("'runDate' must be YYYY-MM-DD")
    roots = [Path(ctx.settings.work_dir) / source, Path(ctx.settings.payload_dir) / "dataset" / source]
    root = next((r for r in roots if r.is_dir() and any(p.is_file() for p in r.rglob("*"))), None)
    if root is None:
        return {"status": "not-built", "counts": {}}
    container = ctx.blob_container(BLOB_SOURCES[source])
    files = size = 0
    for p in sorted(x for x in root.rglob("*") if x.is_file() and not x.name.startswith(".")):
        rel = p.relative_to(root).as_posix()
        data = p.read_bytes()
        container.put(rel, data, "application/pdf" if p.suffix.lower() == ".pdf" else "application/octet-stream")
        files += 1
        size += len(data)
        ctx.check_time()
    return {"status": "ok", "counts": {"files": files, "bytes": size}}


def mode_net_check(ctx: Context, args: Mapping[str, Any]) -> dict[str, Any]:
    kv = args.get("keyVaultHost")
    if kv is not None and not isinstance(kv, str):
        raise ArgumentError("'keyVaultHost' must be a host name")
    targets = args.get("targets")
    if targets is not None and not isinstance(targets, list):
        raise ArgumentError("'targets' must be a list")
    spec = netcheck.validate_targets(targets) if targets else netcheck.validate_targets(netcheck.default_targets(ctx.settings, kv))
    egress = args.get("egress")
    rows = netcheck.check_targets(spec)
    egress_rows = netcheck.check_egress(egress) if isinstance(egress, list) else []
    s = netcheck.summarize(rows, egress_rows)
    for r in rows:
        ctx.emit({"ops": "log", "runId": ctx.run_id, "mode": "net-check", "target": r["name"], "private": r.get("private"), "tcpConnect": r.get("tcpConnect")})
    if not s["allPrivateAndConnected"]:
        raise DependencyError("at least one private target does not resolve to a private address or does not accept a TCP connection")
    return {"status": "ok", "counts": {"targets": len(rows), "private": sum(1 for r in rows if r.get("private")), "egress": len(egress_rows)}}


MODES: dict[str, Callable[[Context, Mapping[str, Any]], dict[str, Any]]] = {
    "schema": mode_schema,
    "sql-users": mode_sql_users,
    "sql-ping": mode_sql_ping,
    "seed": _payload_mode("seed"),
    "reset": _payload_mode("reset"),
    "sync-user-directory": _payload_mode("sync-user-directory"),
    "blob-put": mode_blob_put,
    "net-check": mode_net_check,
}
_UNEXPECTED_EXIT = {"schema": 4, "sql-users": 4, "sql-ping": 4, "blob-put": 5, "net-check": 3, "seed": 6, "reset": 6, "sync-user-directory": 6}


def _close(conn: Any) -> None:
    try:
        conn.close()
    except Exception:  # noqa: BLE001
        pass


def run(ctx: Context, modes: list[str], args: Mapping[str, Any]) -> int:
    """Runs the modes in order, stops at the first failure, prints the step lines and the final result line. Returns the exit code (0 ok or not-built, 2 to 7 per interfaces section 20.4)."""
    for m in modes:
        if m not in MODES:
            ctx.emit({"ops": "result", "runId": ctx.run_id, "modes": modes, "status": "failed", "exitCode": 2, "error": f"unknown mode '{m}'", "counts": {}, "durationMs": 0})
            return 2
    ctxmod.set_current(ctx)
    t_all = time.monotonic()
    totals: dict[str, int] = {}
    statuses: list[str] = []
    exit_code = 0
    error: str | None = None
    for m in modes:
        t0 = time.monotonic()
        try:
            ctx.check_time()
            result = MODES[m](ctx, mode_arguments(args, m))
            status, counts = result["status"], result.get("counts", {})
            ctx.emit({"ops": "step", "runId": ctx.run_id, "mode": m, "status": status, "counts": counts, "durationMs": int((time.monotonic() - t0) * 1000)})
            statuses.append(status)
            for k, v in counts.items():
                totals[f"{m}.{k}"] = int(v)
        except OpsError as exc:
            exit_code, error = exc.exit_code, str(exc)
            ctx.emit({"ops": "step", "runId": ctx.run_id, "mode": m, "status": "failed", "error": error, "durationMs": int((time.monotonic() - t0) * 1000)})
            statuses.append("failed")
            break
        except Exception as exc:  # noqa: BLE001 - never print the exception text (it could carry data); the type name is enough
            exit_code, error = _UNEXPECTED_EXIT.get(m, 1), f"{type(exc).__name__} in mode {m}"
            ctx.emit({"ops": "step", "runId": ctx.run_id, "mode": m, "status": "failed", "error": error, "durationMs": int((time.monotonic() - t0) * 1000)})
            statuses.append("failed")
            break
    overall = "failed" if "failed" in statuses else ("not-built" if statuses and all(s == "not-built" for s in statuses) else "ok")
    final: dict[str, Any] = {"ops": "result", "runId": ctx.run_id, "modes": modes, "status": overall, "exitCode": exit_code, "counts": totals, "durationMs": int((time.monotonic() - t_all) * 1000)}
    if error:
        final["error"] = error
    ctx.emit(final)
    ctxmod.set_current(None)
    return exit_code
