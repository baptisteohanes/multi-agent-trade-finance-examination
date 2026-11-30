"""Vendors ``tfdemo_common`` into the workflow package (the Flex package is built from ``Demo/src/workflow`` only, so it cannot reach ``Demo/src/common``).

    python build/vendor_common.py            # copy ../common/tfdemo_common to ./tfdemo_common and write the vendoring manifest
    python build/vendor_common.py --check    # exit 1 unless ./tfdemo_common is byte-for-byte the current ../common/tfdemo_common
    python build/vendor_common.py --lock     # also regenerate requirements.txt (hash-locked, sha256 only, public PyPI, Python 3.12, universal) through ../common/tools/locks.py

The copy is reproducible: sorted file order, bytes copied as they are (line ends are not touched), no ``__pycache__``, and a manifest ``tfdemo_common/VENDORED.json`` that
records the SHA-256 of every file and one combined hash, so a reviewer (and ``--check``) can prove the vendored copy was not edited. The vendored folder is git-ignored
(``.gitignore`` next to this folder): it is a build product, never a second source of truth. ``azd deploy workflow`` packages the project folder, so the script must run before it
(the predeploy step, see README). Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent
SOURCE = WORKFLOW.parent / "common" / "tfdemo_common"
TARGET = WORKFLOW / "tfdemo_common"
MANIFEST = "VENDORED.json"


def _files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name != MANIFEST)


def _digest(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in _files(root)}


def combined(files: dict[str, str]) -> str:
    return hashlib.sha256("\n".join(f"{k} {v}" for k, v in sorted(files.items())).encode()).hexdigest()


def vendor() -> dict[str, str]:
    if not SOURCE.is_dir():
        raise SystemExit(f"source package not found: {SOURCE}")
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir()
    for src in _files(SOURCE):
        dst = TARGET / src.relative_to(SOURCE)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
    files = _digest(TARGET)
    (TARGET / MANIFEST).write_text(json.dumps({"source": "Demo/src/common/tfdemo_common", "files": files, "sha256": combined(files)}, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return files


def check() -> list[str]:
    """Differences between the vendored copy and the source (empty when identical and the manifest is true)."""
    problems: list[str] = []
    if not TARGET.is_dir():
        return ["tfdemo_common is not vendored"]
    source, vendored = _digest(SOURCE), _digest(TARGET)
    for name in sorted(set(source) | set(vendored)):
        if source.get(name) != vendored.get(name):
            problems.append(f"{name}: {'missing in the copy' if name not in vendored else 'not in the source' if name not in source else 'differs'}")
    try:
        manifest = json.loads((TARGET / MANIFEST).read_text(encoding="utf-8"))
        if manifest.get("files") != vendored or manifest.get("sha256") != combined(vendored):
            problems.append(f"{MANIFEST} does not describe the copy")
    except (OSError, ValueError):
        problems.append(f"{MANIFEST} is missing or unreadable")
    return problems


def lock() -> None:
    """Regenerates requirements.txt through the shared lock tool: sha256 only, public PyPI index (md5 hashes from a package proxy break pip and Oryx, DEV-019)."""
    tool = WORKFLOW.parent / "common" / "tools" / "locks.py"
    subprocess.run([sys.executable, str(tool), "regenerate", "--only", "workflow"], check=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--lock", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        problems = check()
        for p in problems:
            print(p, file=sys.stderr)
        print("vendored tfdemo_common is current" if not problems else "vendored tfdemo_common is stale: run build/vendor_common.py")
        return 1 if problems else 0
    files = vendor()
    if args.lock:
        lock()
    print(f"vendored {len(files)} files into {TARGET} (sha256 {combined(files)[:16]})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
