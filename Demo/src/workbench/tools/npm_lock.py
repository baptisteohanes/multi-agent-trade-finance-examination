"""npm lock hygiene for the workbench SPA (``web/package-lock.json``).

    python tools/npm_lock.py rewrite   # point every `resolved` at the public registry (https://registry.npmjs.org/), keep the integrity hashes
    python tools/npm_lock.py upgrade [feed-url]   # sha1 integrity -> sha512: download each such tarball (from the feed when the public registry is unreachable), check it against the recorded sha1
    python tools/npm_lock.py check     # offline: every package has a sha512 integrity, every `resolved` is the public registry, every direct dependency is pinned exactly

Why: on the machine that locked the dependencies the public registry is not reachable (TLS handshake failure, the same as files.pythonhosted.org for pip), so `npm install` ran through the
company package feed, which writes its own host into `resolved`. The tarballs are the same bytes (the `integrity` value is the SHA-512 of the tarball, which `npm ci` verifies on every install);
only the download location differs. The image build runs `npm ci` against the public registry and fails closed if a downloaded tarball does not match its integrity.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LOCK = Path(__file__).resolve().parents[1] / "web" / "package-lock.json"
PACKAGE = LOCK.with_name("package.json")
PUBLIC = "https://registry.npmjs.org/"
FEED = re.compile(r"^https://[^/]+/.*?/npm/registry/(?P<rest>.+\.tgz)$")


def rewrite() -> int:
    data = json.loads(LOCK.read_text(encoding="utf-8"))
    changed = 0
    for key, pkg in data["packages"].items():
        resolved = pkg.get("resolved")
        if not key or not resolved or resolved.startswith(PUBLIC):
            continue
        m = FEED.match(resolved)
        if not m:
            raise SystemExit(f"{key}: unexpected resolved URL {resolved}")
        pkg["resolved"] = PUBLIC + m.group("rest")
        changed += 1
    LOCK.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"{changed} resolved URLs now point at {PUBLIC}")
    return 0


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:      # nosec: fixed https feed URL built from the lock
        return response.read()


def upgrade(feed: str) -> int:
    """Replace every non-sha512 integrity (the feed wrote sha1 for some packages) by the sha512 of the tarball, after checking that the tarball matches the sha1 the lock recorded."""
    data = json.loads(LOCK.read_text(encoding="utf-8"))
    todo = {k: p for k, p in data["packages"].items() if k and not str(p.get("integrity", "")).startswith("sha512-")}

    def work(item: tuple[str, dict]) -> tuple[str, str]:
        key, pkg = item
        rest = pkg["resolved"][len(PUBLIC):]
        blob = _download(feed.rstrip("/") + "/" + rest)
        algo, _, digest = pkg["integrity"].partition("-")
        if algo != "sha1" or base64.b64encode(hashlib.sha1(blob).digest()).decode() != digest:        # noqa: S324 (verifying the recorded legacy digest, not creating trust)
            raise SystemExit(f"{key}: the downloaded tarball does not match the recorded {algo} integrity")
        return key, "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode()

    with ThreadPoolExecutor(max_workers=8) as pool:
        for key, integrity in pool.map(work, todo.items()):
            data["packages"][key]["integrity"] = integrity
    LOCK.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(todo)} integrity values upgraded to sha512")
    return 0


def problems() -> list[str]:
    data = json.loads(LOCK.read_text(encoding="utf-8"))
    out: list[str] = []
    if data.get("lockfileVersion") != 3:
        out.append("lockfileVersion must be 3")
    for key, pkg in data["packages"].items():
        if not key:
            continue
        if not str(pkg.get("integrity", "")).startswith("sha512-"):
            out.append(f"{key}: no sha512 integrity")
        resolved = pkg.get("resolved")
        if resolved is None:
            if not pkg.get("link"):
                out.append(f"{key}: no resolved URL")
        elif not resolved.startswith(PUBLIC):
            out.append(f"{key}: resolved is not the public registry ({resolved})")
    manifest = json.loads(PACKAGE.read_text(encoding="utf-8"))
    for section in ("dependencies", "devDependencies"):
        for name, version in manifest.get(section, {}).items():
            if not re.fullmatch(r"\d+\.\d+\.\d+", version):
                out.append(f"{section}.{name}: {version!r} is not an exact version")
    return out


def check() -> int:
    found = problems()
    for p in found:
        print(p)
    print("npm lock: ok" if not found else f"npm lock: {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "check"
    if command == "upgrade":
        raise SystemExit(upgrade(sys.argv[2] if len(sys.argv) > 2 else "https://registry.npmjs.org/"))
    raise SystemExit({"rewrite": rewrite, "check": check}[command]())
