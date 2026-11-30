"""Builds the deployable zip of the workflow Function app: ``Demo/.build/workflow/workflow.zip`` (git-ignored).

    python build/build_package.py                 # vendor, check the generated assets, stage, install dependencies for Linux x86_64 / Python 3.12, zip
    python build/build_package.py --no-deps       # stage and zip without installing dependencies (for tests and for ``azd deploy``, whose remote build installs them)

Used by the config-zip FALLBACK (``Demo/scripts/hooks/Publish-WorkflowPackage.ps1 -PackagePath``, never ``az functionapp deploy``): Flex Consumption has no remote build through
config-zip, so the package must contain its dependencies under ``.python_packages/lib/site-packages`` (the layout the Python worker expects). ``azd deploy workflow`` does not need the
zip: it packages this folder and builds with Oryx (``remoteBuild: true``), but it needs ``build/vendor_common.py`` to have run first.

Dependencies come from ``requirements.txt`` (hash-locked, ``--require-hashes``) with ``uv pip install --python-platform x86_64-manylinux_2_28 --python-version 3.12 --target``, so the Linux
wheels are chosen even when this runs on a Windows arm64 operator machine. Nothing is built from source on the operator machine.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import sync_agent_assets
import vendor_common

WORKFLOW = Path(__file__).resolve().parent.parent
OUT_DIR = WORKFLOW.parents[2] / ".build" / "workflow"             # Demo/.build/workflow
INCLUDE_FILES = ("function_app.py", "host.json", "requirements.txt")
INCLUDE_DIRS = ("tf_workflow", "runtime", "tfdemo_common")
SKIP_PARTS = {"__pycache__", "tests", ".venv", ".pytest_cache"}


def staged_files() -> list[Path]:
    """Source files that go into the package (relative to the workflow folder), in a stable order."""
    found: list[Path] = []
    for name in INCLUDE_FILES:
        found.append(WORKFLOW / name)
    for folder in INCLUDE_DIRS:
        found.extend(p for p in sorted((WORKFLOW / folder).rglob("*")) if p.is_file() and not (SKIP_PARTS & set(p.relative_to(WORKFLOW).parts)) and p.suffix != ".pyc")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-deps", action="store_true")
    parser.add_argument("--out", type=Path, default=OUT_DIR / "workflow.zip")
    args = parser.parse_args(argv)

    vendor_common.vendor()
    if sync_agent_assets.main(["--check"]) != 0:
        print("runtime/schemas is stale: run build/sync_agent_assets.py", file=sys.stderr)
        return 1
    stage = args.out.parent / "stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    files = staged_files()
    for f in files:
        dst = stage / f.relative_to(WORKFLOW)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(f.read_bytes())
    if not args.no_deps:
        subprocess.run(
            ["uv", "pip", "install", "--python-platform", "x86_64-manylinux_2_28", "--python-version", "3.12", "--only-binary", ":all:", "--require-hashes",
             "--target", str(stage / ".python_packages" / "lib" / "site-packages"), "-r", str(WORKFLOW / "requirements.txt")],
            check=True,
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                info = zipfile.ZipInfo(p.relative_to(stage).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))        # fixed timestamp: the same input gives the same zip
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                z.writestr(info, p.read_bytes())
    print(f"wrote {args.out} ({len(files)} source files{'' if args.no_deps else ' + dependencies'})")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
