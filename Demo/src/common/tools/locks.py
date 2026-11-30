"""Hash-locked requirements of the CS22 demo: regenerate, check and verify them (standard library + ``uv`` for regeneration and the install check).

    python Demo/src/common/tools/locks.py check                 # offline: sha256 only, public index only, every pin hashed (this is what the test suite runs)
    python Demo/src/common/tools/locks.py regenerate            # uv pip compile --universal, Python 3.12, sha256 only, index https://pypi.org/simple
    python Demo/src/common/tools/locks.py regenerate --mirror <simple-index-url>   # only when files.pythonhosted.org is not reachable (see below)
    python Demo/src/common/tools/locks.py verify-public         # every pin and every sha256 is looked up on https://pypi.org/pypi/<name>/<version>/json
    python Demo/src/common/tools/locks.py install-check         # installs each lock for Linux x86_64 / CPython 3.12, wheels only, hashes required (uv)

Why this exists (an earlier walking skeleton run, DEV-019): the first locks were compiled through an internal package proxy that serves ``md5`` next to ``sha256``.
``pip`` rejects ``--hash=md5:`` ("Allowed hash algorithms for --hash are sha256, sha384, sha512"), so the ACR image builds and the Flex (Oryx) build failed.

* The index recorded in every lock header is the public PyPI simple index. ``--mirror`` exists for a machine that reaches ``pypi.org`` but not ``files.pythonhosted.org``
  (the wheel files host): the tool then resolves and downloads through the mirror, and ``verify-public`` proves afterwards that every locked version and every sha256 is the
  one PyPI publishes. A hash that PyPI does not list fails the verification. md5 (and any other algorithm) is stripped on every regeneration.
* The files stay universal (``--universal``), so one lock serves the Linux x86_64 images, the Flex package and the Windows / macOS development machines.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PYPI_INDEX = "https://pypi.org/simple"
PYTHON_VERSION = "3.12"
INSTALL_PLATFORM = "x86_64-manylinux_2_28"  # uv --python-platform for the Linux x86_64 images and the Flex package
DEMO = Path(__file__).resolve().parents[3]
SRC = DEMO / "src"

# (service folder under Demo/src, [input files], output file name)
SPECS: list[tuple[str, list[str], str]] = [
    ("common", ["requirements.in"], "requirements.lock"),
    ("common", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("docs-service", ["requirements.in"], "requirements.lock"),
    ("docs-service", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("mcp-adapters", ["requirements.in"], "requirements.lock"),
    ("mcp-adapters", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("workflow", ["requirements.in"], "requirements.txt"),
    ("workflow", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("approval-service", ["requirements.in"], "requirements.lock"),
    ("approval-service", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("sim-core-banking", ["requirements.in"], "requirements.lock"),
    ("sim-core-banking", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("sim-payment-hub", ["requirements.in"], "requirements.lock"),
    ("sim-payment-hub", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("sim-screening", ["requirements.in"], "requirements.lock"),
    ("sim-screening", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("sim-trade-finance", ["requirements.in"], "requirements.lock"),
    ("sim-trade-finance", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("workbench", ["requirements.in"], "requirements.lock"),
    ("workbench", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    ("../scripts/agents", ["requirements.txt"], "requirements.lock"),   # the managed Python venv of the hooks and the Foundry helper (Initialize-HookPython)
    ("../scripts/audit", ["requirements.txt"], "requirements.lock"),    # pip-audit for Invoke-DependencyAudit.ps1 (tool venv Demo/.build/audit-venv); 
    ("agents/build", ["requirements.in"], "requirements.txt"),          # PyYAML of the agent pack build (build.py); (was an unhashed pin)
    # the dataset generator: its runtime lock is also installed by the ops-runner image (seed modes) and by the seed venv
    ("../data/generator", ["requirements.in"], "requirements.lock"),
    ("../data/generator", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
    # the operator-side browser driver of the e2e scenario runner (Playwright, recorded-interactive sign-in); optional, never installed in the estate
    ("../tests/e2e", ["requirements-browser.in"], "requirements-browser.lock"),
]

HASH_RE = re.compile(r"--hash=([A-Za-z0-9_]+):(\S+)")
PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*)==([^\s;\\]+)")
URL_RE = re.compile(r"https?://[^\s\\)\"']+")
INDEX_OPTION_RE = re.compile(r"^\s*(-i\b|--index-url|--extra-index-url|--find-links|-f\b|--trusted-host|--no-index)")
SKIP_PARTS = {".venv", "venv", ".build", "out", "node_modules", "__pycache__", ".git", ".azure"}


def svc_dir(svc: str) -> Path:
    return (SRC / svc).resolve()


def lock_paths() -> list[Path]:
    return [svc_dir(svc) / out for svc, _inputs, out in SPECS]


def discover_hashed_files() -> list[Path]:
    """Every file under Demo that carries ``--hash=`` pins (so a lock added later is covered too), plus the registered locks."""
    found = set(lock_paths())
    for pattern in ("*.lock", "requirements*.txt"):
        for p in DEMO.rglob(pattern):
            if SKIP_PARTS.intersection(p.relative_to(DEMO).parts):
                continue
            try:
                if "--hash=" in p.read_text(encoding="utf-8"):
                    found.add(p)
            except (OSError, UnicodeDecodeError):
                continue
    return sorted(found)


def header_for(inputs: list[str], output: str) -> str:
    cmd = f"uv pip compile {' '.join(inputs)} --universal --python-version {PYTHON_VERSION} --generate-hashes --default-index {PYPI_INDEX} -o {output}"
    return (
        f"# Generated by Demo/src/common/tools/locks.py: {cmd}\n"
        f"# Index: {PYPI_INDEX} (public PyPI). Hash algorithm: sha256 only (pip rejects md5). Do not edit by hand:\n"
        "#   python Demo/src/common/tools/locks.py regenerate   then   verify-public   (the test suite runs `check`).\n"
    )


def normalise(text: str) -> str:
    """Drops every non-sha256 hash and repairs the line continuations. Exits when a pin keeps no sha256 hash."""
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    current_pin = ""
    while i < len(lines):
        line = lines[i]
        if not line.startswith((" ", "#")) and PIN_RE.match(line):
            current_pin = PIN_RE.match(line).group(0)
        if "--hash=" not in line:
            out.append(line)
            i += 1
            continue
        group: list[str] = []
        while i < len(lines) and "--hash=" in lines[i]:
            group.extend(f"--hash={a}:{h}" for a, h in HASH_RE.findall(lines[i]) if a == "sha256")
            i += 1
        if not group:
            raise SystemExit(f"{current_pin}: no sha256 hash is left after dropping the other algorithms; the index does not publish sha256 for it")
        group = sorted(set(group))
        for n, h in enumerate(group):
            out.append(f"    {h}" + (" \\" if n < len(group) - 1 else ""))
    return "\n".join(out) + "\n"


def strip_leading_comments(text: str) -> str:
    lines = text.splitlines()
    while lines and lines[0].startswith("#"):
        lines.pop(0)
    return "\n".join(lines) + "\n"


def regenerate(only: list[str] | None, mirror: str | None) -> int:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is not on PATH (https://docs.astral.sh/uv/).")
    index = mirror or PYPI_INDEX
    for svc, inputs, output in SPECS:
        if only and Path(svc).name not in only:
            continue
        target = svc_dir(svc) / output
        # an existing lock is the preference set of uv: pinned versions stay unless the inputs changed
        cmd = [uv, "pip", "compile", *inputs, "--universal", "--python-version", PYTHON_VERSION, "--generate-hashes", "--default-index", index,
               "--no-config", "--no-header", "-o", output]
        print(f"[{svc}] {' '.join(cmd[1:])}")
        proc = subprocess.run(cmd, cwd=svc_dir(svc))
        if proc.returncode != 0:
            hint = "" if mirror else (
                "\nIf this machine reaches pypi.org but not files.pythonhosted.org (TLS handshake failure), retry with --mirror <simple-index-url> and run verify-public afterwards."
            )
            raise SystemExit(f"uv pip compile failed for {svc}/{output} (exit {proc.returncode}).{hint}")
        body = normalise(strip_leading_comments(target.read_text(encoding="utf-8")))
        target.write_text(header_for(inputs, output) + body, encoding="utf-8", newline="\n")
        problems = check_file(target)
        if problems:
            raise SystemExit("\n".join(problems))
        print(f"[{svc}] wrote {target.relative_to(DEMO).as_posix()} ({len(HASH_RE.findall(body))} sha256 hashes)")
    return 0


def check_text(name: str, text: str, require_header: bool = True) -> list[str]:
    """Offline rules for one lock: sha256 only, 64 hex digits, no private index, every pin hashed, public index in the header."""
    problems: list[str] = []
    for algo in sorted({a for a, _h in HASH_RE.findall(text)} - {"sha256"}):
        problems.append(f"{name}: {len(re.findall(rf'--hash={algo}:', text))} --hash={algo}: entries (only sha256 is accepted; pip rejects the rest)")
    if any(not re.fullmatch(r"[0-9a-f]{64}", h) for a, h in HASH_RE.findall(text) if a == "sha256"):
        problems.append(f"{name}: malformed sha256 value")
    for n, line in enumerate(text.splitlines(), 1):
        if INDEX_OPTION_RE.match(line):
            problems.append(f"{name}:{n}: index option in a lock ({line.strip()[:60]}); the index belongs in the tool, not in the file")
        for url in URL_RE.findall(line):
            if not url.startswith("https://pypi.org/"):
                problems.append(f"{name}:{n}: URL other than public PyPI: {url[:80]}")
    if require_header and f"--default-index {PYPI_INDEX}" not in "\n".join(text.splitlines()[:4]):
        problems.append(f"{name}: the header does not record `--default-index {PYPI_INDEX}` (regenerate with locks.py)")
    lines = text.splitlines()
    pins = [i for i, line in enumerate(lines) if not line.startswith((" ", "#")) and PIN_RE.match(line)]
    if not pins:
        problems.append(f"{name}: no pinned requirement found")
    for i in pins:
        has_hash = "--hash=" in lines[i]
        j = i + 1
        while not has_hash and j < len(lines) and lines[j].startswith(" ") and not lines[j].strip().startswith("#"):
            has_hash = "--hash=" in lines[j]
            j += 1
        if not has_hash:
            problems.append(f"{name}:{i + 1}: {lines[i].split()[0]} has no hash")
    return problems


def check_file(path: Path, require_header: bool = True) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return [f"{path}: unreadable ({e})"]
    return check_text(path.relative_to(DEMO).as_posix() if DEMO in path.parents else path.name, text, require_header)


def check() -> int:
    problems: list[str] = []
    for p in lock_paths():
        if not p.is_file():
            problems.append(f"{p.relative_to(DEMO).as_posix()}: registered lock is missing")
    for p in discover_hashed_files():
        if p.is_file():
            problems.extend(check_file(p))
    for p in problems:
        print(p, file=sys.stderr)
    print("locks: ok (sha256 only, public index only)" if not problems else f"locks: {len(problems)} problem(s)")
    return 1 if problems else 0


def pins_and_hashes(path: Path) -> dict[tuple[str, str], set[str]]:
    result: dict[tuple[str, str], set[str]] = {}
    current: tuple[str, str] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = PIN_RE.match(line)
        if m and not line.startswith((" ", "#")):
            current = (m.group(1).lower().replace("_", "-"), m.group(2))
            result.setdefault(current, set())
        if current:
            result[current].update(h for a, h in HASH_RE.findall(line) if a == "sha256")
    return result


def _fetch_release(key: tuple[str, str]) -> set[str] | None:
    name, version = key
    url = f"{PYPI_INDEX.removesuffix('/simple')}/pypi/{name}/{version}/json"
    for _attempt in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "cs22-demo-locks"}), timeout=30) as r:
                data = json.load(r)
            return {f["digests"]["sha256"] for f in data.get("urls", [])}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
        except (urllib.error.URLError, TimeoutError, ValueError):
            pass
    raise SystemExit(f"could not reach {url}")


def verify_public(report: Path | None) -> int:
    per_file = {p: pins_and_hashes(p) for p in discover_hashed_files() if p.is_file()}
    releases = sorted({key for pins in per_file.values() for key in pins})
    print(f"looking up {len(releases)} distinct name==version pins on {PYPI_INDEX.removesuffix('/simple')} ...")
    with ThreadPoolExecutor(max_workers=8) as pool:
        published = dict(zip(releases, pool.map(_fetch_release, releases)))
    problems: list[str] = []
    totals = {"pins": 0, "hashes": 0}
    for path, pins in per_file.items():
        name = path.relative_to(DEMO).as_posix()
        for (n, v), hashes in sorted(pins.items()):
            totals["pins"] += 1
            totals["hashes"] += len(hashes)
            pub = published[(n, v)]
            if pub is None:
                problems.append(f"{name}: {n}=={v} does not exist on PyPI")
            elif not hashes:
                problems.append(f"{name}: {n}=={v} has no sha256")
            elif hashes - pub:
                problems.append(f"{name}: {n}=={v}: {len(hashes - pub)} sha256 value(s) PyPI does not publish for this release")
    for p in problems:
        print(p, file=sys.stderr)
    summary = {"checkedFiles": len(per_file), "distinctPins": len(releases), "pins": totals["pins"], "sha256Hashes": totals["hashes"], "problems": problems}
    print(json.dumps(summary))
    if report:
        report.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return 1 if problems else 0


def install_check(only: list[str] | None) -> int:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is not on PATH.")
    failed = 0
    for svc, _inputs, out in SPECS:
        if out.endswith("-dev.lock") or (only and Path(svc).name not in only):
            continue
        lock = svc_dir(svc) / out
        with tempfile.TemporaryDirectory(prefix="cs22-lock-") as tmp:
            cmd = [uv, "pip", "install", "--no-config", "--require-hashes", "--only-binary", ":all:", "--python-platform", INSTALL_PLATFORM,
                   "--python-version", PYTHON_VERSION, "--target", tmp, "-r", str(lock)]
            print(f"[{svc}/{out}] {' '.join(cmd[1:])}")
            rc = subprocess.run(cmd).returncode
            print(f"[{svc}/{out}] {'installed (hashes verified)' if rc == 0 else f'FAILED (exit {rc})'}")
            failed += rc != 0
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    r = sub.add_parser("regenerate")
    r.add_argument("--only", nargs="*", help="service folder names (common, docs-service, mcp-adapters, workflow, approval-service, sim-*, workbench, agents, generator)")
    r.add_argument("--mirror", help="simple-index URL to download through when files.pythonhosted.org is unreachable")
    v = sub.add_parser("verify-public")
    v.add_argument("--report", type=Path)
    i = sub.add_parser("install-check")
    i.add_argument("--only", nargs="*")
    args = parser.parse_args(argv)
    if args.cmd == "check":
        return check()
    if args.cmd == "regenerate":
        return regenerate(args.only, args.mirror)
    if args.cmd == "verify-public":
        return verify_public(args.report)
    return install_check(args.only)


if __name__ == "__main__":
    raise SystemExit(main())
