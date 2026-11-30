"""Regenerate, check and verify the hash locks of the dataset generator with the shared ``Demo/src/common/tools/locks.py`` (sha256 only).

``locks.py`` keeps a fixed list of lock targets (``SPECS``) that this unit does not own, so this helper registers the two generator locks in memory and
calls the shared functions. Nothing in ``locks.py`` is changed. Usage, from anywhere:

    python Demo/data/generator/tools/lock.py regenerate        # uv pip compile --universal, Python 3.12, sha256 only, public PyPI
    python Demo/data/generator/tools/lock.py regenerate --mirror <simple-index-url>   # when files.pythonhosted.org is unreachable; then verify-public
    python Demo/data/generator/tools/lock.py check             # offline: sha256 only, every pin hashed (also covered by locks.py check, which discovers any file with --hash=)
    python Demo/data/generator/tools/lock.py verify-public     # every pin and sha256 of the two locks is looked up on pypi.org

Suggested one-time follow-up for the owner of ``locks.py`` (outside this unit's write-set): add
``("../data/generator", ["requirements.in"], "requirements.lock")`` and
``("../data/generator", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock")`` to ``SPECS``; this helper then becomes unnecessary.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GENERATOR = HERE.parent
LOCKS_PY = GENERATOR.parents[1] / "src" / "common" / "tools" / "locks.py"
SPECS = [
    ("../data/generator", ["requirements.in"], "requirements.lock"),
    ("../data/generator", ["requirements.in", "requirements-dev.in"], "requirements-dev.lock"),
]


def _load():
    spec = importlib.util.spec_from_file_location("tfdemo_locks", LOCKS_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["tfdemo_locks"] = mod
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str]) -> int:
    locks = _load()
    cmd = argv[0] if argv else "check"
    paths = [(GENERATOR / out) for _svc, _inp, out in SPECS]
    if cmd == "regenerate":
        original = list(locks.SPECS)
        locks.SPECS[:] = SPECS
        try:
            mirror = argv[argv.index("--mirror") + 1] if "--mirror" in argv else None
            return locks.regenerate(None, mirror)
        finally:
            locks.SPECS[:] = original
    if cmd == "check":
        problems: list[str] = []
        for p in paths:
            problems += locks.check_file(p)
        for line in problems:
            print(line)
        print("generator locks: OK" if not problems else f"generator locks: {len(problems)} problem(s)")
        return 1 if problems else 0
    if cmd == "verify-public":
        locks.lock_paths = lambda: paths  # verify_public reads the registered lock list
        locks.discover_hashed_files = lambda: paths
        return locks.verify_public(None)
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
