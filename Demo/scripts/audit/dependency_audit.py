"""Dependency audit of the CS22 demo: ``pip-audit`` over every hash-locked Python requirements file and ``npm audit`` over the workbench SPA.

    python Demo/scripts/audit/dependency_audit.py [--out DIR] [--skip-python] [--skip-npm] [--pip-index URL] [--npm-registry URL] [--fail-on moderate|high|critical]

What it does
* Python: every lock named by ``Demo/src/common/tools/locks.py`` SPECS (all services, the managed hooks venv, the dataset generator, the e2e browser driver) plus ``src/agents/build/requirements.txt``.
  Each file is audited with ``pip-audit -r <file> --require-hashes --no-deps --disable-pip`` (the pins are audited exactly as installed; nothing is resolved or installed). A file without hashes is
  audited with ``--no-deps`` only and reported as ``hashed: no``.
* Severity: pip-audit gives none, so every finding is looked up in OSV (https://api.osv.dev; the GHSA ``database_specific.severity`` first, then a CVSS v3 base score computed from the vector; the id and
  every alias are tried). A finding whose severity cannot be established is ``UNKNOWN`` and blocks until a person classifies it: nothing is assumed low.
* npm: ``npm audit --json`` (all dependencies) and ``npm audit --omit=dev --json`` in ``Demo/src/workbench/web`` (reads package-lock.json only; nothing is installed).
* Writes ``audit-results.json`` and ``audit-results.md`` to ``--out`` (default ``Demo/.build/audit``, git-ignored) and exits 1 when a finding at or above ``--fail-on`` (default ``high``) exists in a
  RUNTIME set (a non-dev Python lock, or ``npm audit --omit=dev``). Findings only in dev tooling (``requirements-dev`` locks, the full npm audit) are reported but do not fail the run.
* Network: public PyPI, OSV and the npm registry. When ``files.pythonhosted.org`` or the registry is blocked, pass the documented internal mirror with ``--pip-index`` / ``--npm-registry``; the report
  records the index used. The lock files themselves always stay on the public index (``locks.py check``).

Standard library only; ``pip-audit`` must be on PATH or given by ``--pip-audit`` (``Invoke-DependencyAudit.ps1`` creates ``Demo/.build/audit-venv`` for it).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEMO = Path(__file__).resolve().parents[2]
SEVERITY_ORDER = {"UNKNOWN": 5, "CRITICAL": 4, "HIGH": 3, "MODERATE": 2, "LOW": 1, "NONE": 0}
OSV = "https://api.osv.dev/v1/vulns/"
_CACHE: dict[str, dict | None] = {}


# ---------------------------------------------------------------------------------------------------------------- which files
def python_files() -> list[tuple[Path, bool]]:
    """(file, is_runtime): the lock files of locks.py SPECS and the agents build pin. ``requirements-dev`` locks are dev tooling, everything else is a runtime set."""
    spec = importlib.util.spec_from_file_location("tfdemo_locks", DEMO / "src" / "common" / "tools" / "locks.py")
    mod = importlib.util.module_from_spec(spec)                       # type: ignore[arg-type]
    sys.modules["tfdemo_locks"] = mod
    spec.loader.exec_module(mod)                                      # type: ignore[union-attr]
    found: list[tuple[Path, bool]] = []
    for folder, _, out in mod.SPECS:
        path = (mod.SRC / folder / out).resolve()
        if path.exists():
            found.append((path, "dev" not in out))
    extra = DEMO / "src" / "agents" / "build" / "requirements.txt"
    if extra.exists():
        found.append((extra, True))
    return found


# ---------------------------------------------------------------------------------------------------------------- severity (OSV)
def osv(vuln_id: str) -> dict | None:
    if vuln_id in _CACHE:
        return _CACHE[vuln_id]
    try:
        with urllib.request.urlopen(OSV + vuln_id, timeout=30) as r:               # noqa: S310 (fixed https host)
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError):
        data = None
    _CACHE[vuln_id] = data
    return data


_V3 = {"AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}, "AC": {"L": 0.77, "H": 0.44}, "UI": {"N": 0.85, "R": 0.62}, "CIA": {"H": 0.56, "L": 0.22, "N": 0.0}}


def _roundup(x: float) -> float:
    i = round(x * 100000)
    return i / 100000.0 if i % 10000 == 0 else (math.floor(i / 10000) + 1) / 10.0


def cvss3_score(vector: str) -> float | None:
    """CVSS v3.0 and v3.1 base score from a vector string, or None when it is not a complete v3 vector."""
    if not vector.startswith("CVSS:3"):
        return None
    m = dict(p.split(":", 1) for p in vector.split("/")[1:] if ":" in p)
    if not {"AV", "AC", "PR", "UI", "S", "C", "I", "A"} <= set(m):
        return None
    try:
        changed = m["S"] == "C"
        pr = {"N": 0.85, "L": 0.68 if changed else 0.62, "H": 0.5 if changed else 0.27}[m["PR"]]
        iss = 1 - (1 - _V3["CIA"][m["C"]]) * (1 - _V3["CIA"][m["I"]]) * (1 - _V3["CIA"][m["A"]])
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if changed else 6.42 * iss
        exploit = 8.22 * _V3["AV"][m["AV"]] * _V3["AC"][m["AC"]] * pr * _V3["UI"][m["UI"]]
    except KeyError:
        return None
    if impact <= 0:
        return 0.0
    return _roundup(min(1.08 * (impact + exploit), 10)) if changed else _roundup(min(impact + exploit, 10))


def band(score: float) -> str:
    return "CRITICAL" if score >= 9.0 else "HIGH" if score >= 7.0 else "MODERATE" if score >= 4.0 else "LOW" if score > 0 else "NONE"


def severity_of(vuln_id: str, aliases: list[str]) -> tuple[str, str]:
    """(severity band, evidence). GHSA text severity first, then a v3 vector; the id and every alias are tried and the highest wins. UNKNOWN when nothing is found."""
    best: tuple[str, str] | None = None
    for ident in [vuln_id, *aliases]:
        rec = osv(ident)
        if not rec:
            continue
        text = str((rec.get("database_specific") or {}).get("severity") or "").upper()
        cand: tuple[str, str] | None = (text, f"{ident} database_specific.severity") if text in SEVERITY_ORDER and text not in ("UNKNOWN", "NONE") else None
        if cand is None:
            for s in rec.get("severity") or []:
                score = cvss3_score(str(s.get("score", "")))
                if score is not None:
                    cand = (band(score), f"{ident} CVSS v3 {score}")
                    break
        if cand and (best is None or SEVERITY_ORDER[cand[0]] > SEVERITY_ORDER[best[0]]):
            best = cand
    return best or ("UNKNOWN", "no severity found in OSV for the id or its aliases")


# ---------------------------------------------------------------------------------------------------------------- pip-audit
def audit_python_file(pip_audit: str, path: Path, index: str | None) -> dict[str, Any]:
    hashed = "--hash=sha256:" in path.read_text(encoding="utf-8")
    cmd = [pip_audit, "-r", str(path), "--no-deps", "--disable-pip", "-f", "json", "--progress-spinner", "off"]
    if hashed:
        cmd.append("--require-hashes")
    if index:
        cmd += ["--index-url", index]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    entry: dict[str, Any] = {"file": str(path.relative_to(DEMO)).replace("\\", "/"), "hashed": hashed, "index": index or "https://pypi.org/simple", "exit": done.returncode, "findings": [], "error": None}
    try:
        data = json.loads(done.stdout)
    except ValueError:
        entry["error"] = (done.stderr or done.stdout)[-400:].strip() or "no output"
        return entry
    entry["packages"] = len(data.get("dependencies", []))
    for dep in data.get("dependencies", []):
        if dep.get("skip_reason"):
            entry.setdefault("skipped", []).append({"name": dep.get("name"), "reason": dep["skip_reason"]})
        for v in dep.get("vulns", []):
            item = {"package": dep["name"], "version": dep["version"], "id": v["id"], "aliases": v.get("aliases", []), "fix_versions": v.get("fix_versions", [])}
            if item not in entry["findings"]:
                entry["findings"].append(item)
    return entry


def classify(entries: list[dict[str, Any]]) -> None:
    keys = sorted({(f["id"], tuple(f["aliases"])) for e in entries for f in e["findings"]})
    with ThreadPoolExecutor(max_workers=8) as ex:
        resolved = dict(zip(keys, ex.map(lambda k: severity_of(k[0], list(k[1])), keys)))
    for e in entries:
        for f in e["findings"]:
            f["severity"], f["evidence"] = resolved[(f["id"], tuple(f["aliases"]))]


# ---------------------------------------------------------------------------------------------------------------- npm audit
def npm_command() -> str | None:
    return shutil.which("npm") or shutil.which("npm.cmd")


def osv_batch_npm(items: list[tuple[str, str]]) -> list[list[str]]:
    """OSV ``querybatch`` for npm packages: the advisory ids per (name, version), in order. Raises on a transport error."""
    out: list[list[str]] = []
    for i in range(0, len(items), 500):
        chunk = items[i:i + 500]
        body = json.dumps({"queries": [{"package": {"ecosystem": "npm", "name": n}, "version": v} for n, v in chunk]}).encode("utf-8")
        req = urllib.request.Request("https://api.osv.dev/v1/querybatch", data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:                          # noqa: S310 (fixed https host)
            data = json.loads(r.read().decode("utf-8"))
        out += [[v["id"] for v in res.get("vulns", [])] for res in data.get("results", [])]
    return out


def audit_npm_via_osv(web: Path) -> dict[str, Any]:
    """Fallback when ``npm audit`` cannot reach an advisory endpoint (the configured internal mirror rate-limits it, the public registry is blocked on this network): the same package-lock.json
    is checked against OSV's npm ecosystem (GitHub advisories included). Labelled ``source: osv`` in the report; it is not a silent replacement."""
    lock = json.loads((web / "package-lock.json").read_text(encoding="utf-8"))
    pkgs: dict[tuple[str, str], bool] = {}                                           # (name, version) -> dev only
    for path, meta in (lock.get("packages") or {}).items():
        if not path.startswith("node_modules/") or meta.get("link") or not meta.get("version"):
            continue
        name = path.split("node_modules/")[-1]
        key = (name, meta["version"])
        pkgs[key] = pkgs.get(key, True) and bool(meta.get("dev"))
    keys = sorted(pkgs)
    ids = osv_batch_npm(keys)
    runs: dict[str, Any] = {"all": {"findings": []}, "omit-dev": {"findings": []}}
    for (name, version), found in zip(keys, ids):
        for vid in found:
            rec = osv(vid) or {}
            sev, evidence = severity_of(vid, list(rec.get("aliases", [])))
            fixed = sorted({e["fixed"] for a in rec.get("affected", []) if a.get("package", {}).get("name") == name for r in a.get("ranges", []) for e in r.get("events", []) if "fixed" in e})
            f = {"package": name, "version": version, "severity": sev, "id": vid, "fix": ", ".join(fixed) or False, "via": [rec.get("summary", "")[:100]], "direct": None, "range": version, "evidence": evidence}
            runs["all"]["findings"].append(f)
            if not pkgs[(name, version)]:
                runs["omit-dev"]["findings"].append(f)
    for label, run in runs.items():
        counts = {k: 0 for k in ("info", "low", "moderate", "high", "critical")}
        for f in run["findings"]:
            counts[{"UNKNOWN": "info", "NONE": "info"}.get(f["severity"], f["severity"].lower())] += 1
        run.update(exit=0, counts=counts, source="osv")
    return {"dir": "src/workbench/web", "index": "https://api.osv.dev (npm ecosystem), package-lock.json", "packages": len(keys), "runs": runs, "source": "osv"}


def audit_npm(registry: str | None) -> dict[str, Any]:
    web = DEMO / "src" / "workbench" / "web"
    npm = npm_command()
    out: dict[str, Any] = {"dir": "src/workbench/web", "index": registry or "npm default registry (`npm config get registry`)", "runs": {}}
    if not npm:
        out["error"] = "npm not found on PATH"
        return out
    for label, extra in (("all", []), ("omit-dev", ["--omit=dev"])):
        cmd = [npm, "audit", "--json", *extra] + (["--registry", registry] if registry else [])
        done = subprocess.run(cmd, cwd=web, capture_output=True, text=True, timeout=300)
        try:
            data = json.loads(done.stdout)
        except ValueError:
            out["runs"][label] = {"exit": done.returncode, "error": (done.stderr or done.stdout)[-400:].strip() or "no output"}
            continue
        if "vulnerabilities" not in data:
            err = data.get("error") or {}
            out["runs"][label] = {"exit": done.returncode, "error": str(err.get("summary") or err or "unexpected npm audit answer")[:300]}
            continue
        findings = []
        for name, v in sorted(data["vulnerabilities"].items()):
            fix = v.get("fixAvailable")
            findings.append({"package": name, "severity": str(v.get("severity", "")).upper(), "range": v.get("range"), "direct": v.get("isDirect"),
                             "fix": fix if isinstance(fix, bool) else (fix or {}).get("name", True),
                             "via": [x if isinstance(x, str) else (x.get("title") or x.get("name")) for x in v.get("via", [])][:3]})
        out["runs"][label] = {"exit": done.returncode, "counts": (data.get("metadata") or {}).get("vulnerabilities", {}), "findings": findings}
    return out


# ---------------------------------------------------------------------------------------------------------------- report
def worst(items: list[dict[str, Any]]) -> str:
    return max((i["severity"] for i in items), key=lambda s: SEVERITY_ORDER.get(s, 5), default="NONE")


def render(report: dict[str, Any]) -> str:
    lines = ["# Dependency audit", "", f"Run {report['generated_utc']} ({report['pip_audit']}; npm {report['npm_version']}). Failing threshold: **{report['fail_on']}** (runtime sets only).", "",
             "## Python (pip-audit, hash-locked requirements)", "", "| File | Runtime | Hashed | Packages | Findings | Worst | Index |", "|---|---|---|---|---|---|---|"]
    for e in report["python"]:
        shown = f"ERROR: {e['error'][:60]}" if e["error"] else str(len(e["findings"]))
        lines.append(f"| `{e['file']}` | {'yes' if e['runtime'] else 'dev only'} | {'yes' if e['hashed'] else 'no'} | {e.get('packages', '?')} | {shown} | {worst(e['findings'])} | {e['index']} |")
    flat = [(e, f) for e in report["python"] for f in e["findings"]]
    if flat:
        lines += ["", "### Python findings", "", "| Severity | Package | Version | Id | Fix | File | Evidence |", "|---|---|---|---|---|---|---|"]
        for e, f in sorted(flat, key=lambda x: (-SEVERITY_ORDER.get(x[1]["severity"], 5), x[1]["package"], x[0]["file"])):
            lines.append(f"| {f['severity']} | {f['package']} | {f['version']} | {f['id']} | {', '.join(f['fix_versions']) or '-'} | `{e['file']}` | {f['evidence']} |")
    lines += ["", "## npm (workbench SPA, `src/workbench/web`)", ""]
    n = report["npm"]
    if n.get("npm_audit_error"):
        lines.append(f"`npm audit` could not reach an advisory endpoint ({n['npm_audit_error']}), so the lock file was checked against OSV's npm ecosystem instead (`source: osv`, {n.get('packages')} packages).")
        lines.append("")
    for label, run in (n.get("runs") or {}).items():
        lines.append(f"* `{'osv' if run.get('source') == 'osv' else 'npm audit'}{' (runtime set: --omit=dev)' if label == 'omit-dev' else ' (all dependencies)'}`: " + (f"ERROR {run['error']}" if run.get("error") else f"counts {json.dumps(run.get('counts'))}, exit {run['exit']}"))
        for f in run.get("findings", []):
            lines.append(f"  * {f['severity']}: {f['package']} {f.get('version') or f.get('range') or ''} {f.get('id', '')} (direct: {f.get('direct')}, fix: {f.get('fix')}) via {', '.join(map(str, f['via']))}")
    if n.get("error"):
        lines.append(f"* ERROR {n['error']}")
    lines += ["", f"## Verdict: **{report['verdict']}**", ""] + [f"* {r}" for r in report["blocking"]]
    return "\n".join(lines) + "\n"


def evaluate(report: dict[str, Any], threshold: int) -> None:
    """Fill ``blocking`` and ``verdict`` from the collected results (runtime sets only)."""
    blocking: list[str] = []
    for e in report["python"]:
        if e["error"]:
            blocking.append(f"{e['file']}: pip-audit could not audit it ({e['error'][:120]})")
        for f in e["findings"]:
            if e["runtime"] and SEVERITY_ORDER.get(f["severity"], 5) >= threshold:
                blocking.append(f"{e['file']}: {f['package']} {f['version']} {f['id']} {f['severity']} (fix {', '.join(f['fix_versions']) or 'none'})")
    npm = report["npm"]
    if npm:
        run = (npm.get("runs") or {}).get("omit-dev") or {}
        if npm.get("error") or run.get("error") or not run:
            blocking.append(f"npm audit --omit=dev could not run: {npm.get('error') or run.get('error') or 'no result'}")
        for f in run.get("findings", []):
            if SEVERITY_ORDER.get(f["severity"], 5) >= threshold:
                blocking.append(f"npm (runtime): {f['package']} {f['severity']} (fix {f['fix']})")
    report["blocking"] = blocking
    report["verdict"] = "FAIL" if blocking else "PASS"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(DEMO / ".build" / "audit"))
    ap.add_argument("--skip-python", action="store_true")
    ap.add_argument("--skip-npm", action="store_true")
    ap.add_argument("--pip-audit", default=shutil.which("pip-audit") or "pip-audit")
    ap.add_argument("--pip-index", default=None, help="internal mirror simple index, only when pypi.org / files.pythonhosted.org is blocked")
    ap.add_argument("--npm-registry", default=None, help="internal mirror registry, only when registry.npmjs.org is blocked")
    ap.add_argument("--fail-on", choices=("moderate", "high", "critical"), default="high")
    ap.add_argument("--no-osv-fallback", action="store_true", help="do not fall back to OSV when `npm audit` cannot reach an advisory endpoint")
    args = ap.parse_args(argv)
    report: dict[str, Any] = {"generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "fail_on": args.fail_on, "python": [], "npm": {}, "blocking": [], "verdict": "PASS"}
    try:
        report["pip_audit"] = subprocess.run([args.pip_audit, "--version"], capture_output=True, text=True).stdout.strip() or "pip-audit (version unknown)"
    except OSError:
        report["pip_audit"] = "pip-audit not found"
    npm = npm_command()
    report["npm_version"] = subprocess.run([npm, "--version"], capture_output=True, text=True).stdout.strip() if npm else "not found"
    if not args.skip_python:
        if report["pip_audit"] == "pip-audit not found":
            print("pip-audit is not installed (run Invoke-DependencyAudit.ps1, which creates the tool venv)", file=sys.stderr)
            return 2
        entries = []
        for path, runtime in python_files():
            e = audit_python_file(args.pip_audit, path, args.pip_index)
            e["runtime"] = runtime
            entries.append(e)
        classify(entries)
        report["python"] = entries
    if not args.skip_npm:
        report["npm"] = audit_npm(args.npm_registry)
        failed = report["npm"].get("error") or any(r.get("error") for r in (report["npm"].get("runs") or {}).values()) or len(report["npm"].get("runs") or {}) < 2
        if failed and not args.no_osv_fallback:
            reason = str(report["npm"].get("error") or next((r["error"] for r in report["npm"]["runs"].values() if r.get("error")), "npm audit gave no result"))[:300]
            try:
                report["npm"] = audit_npm_via_osv(DEMO / "src" / "workbench" / "web") | {"npm_audit_error": reason}
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
                report["npm"]["osv_error"] = str(exc)[:200]
    evaluate(report, SEVERITY_ORDER[args.fail_on.upper()])
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "audit-results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    text = render(report)
    (out / "audit-results.md").write_text(text, encoding="utf-8")
    print(text)
    return 1 if report["blocking"] else 0


if __name__ == "__main__":
    sys.exit(main())
