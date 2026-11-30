"""Static cross-checks of the build outputs and source: the tool list equals the catalogue, the output-schema copies equal the agent schemas, and no code path contains a mock, stub or demo-clock marker.

These run anywhere (no estate needed) and are part of the acceptance evidence next to the scenario run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .config import DEMO_ROOT
from .security import TestResult, failed, load_registries, passed, skipped

SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build", "tests", "test", ".mypy_cache"}

# What counts as a mock, stub or demo-clock marker in a CODE path (not in prose that says there are none).
MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("mock-import", re.compile(r"^\s*(?:from\s+unittest(?:\.mock)?\s+import|import\s+unittest\.mock|from\s+mock\s+import|import\s+mock\b|import\s+freezegun|from\s+freezegun)")),
    ("mock-object", re.compile(r"\b(?:MagicMock|AsyncMock|mock\.patch|monkeypatch\.setattr|freeze_time)\b")),
    ("fake-class", re.compile(r"^\s*class\s+(?:Fake|Mock|Stub|Dummy)[A-Z]\w*")),
    ("demo-clock", re.compile(r"(?i)\b(?:demo[_-]?clock|DEMO_CLOCK|fake[_-]?clock|simulated[_-]?clock|time[_-]?travel|TFDEMO_NOW|FROZEN_NOW)\b")),
    ("mode-switch", re.compile(r"(?i)\b(?:MOCK_MODE|STUB_MODE|USE_MOCK|USE_STUB|TFDEMO_MOCK|TFDEMO_STUB|OFFLINE_MODE)\b")),
)
# the honest, labelled exceptions: dependency-injection seams named ``clock`` are fine; a marker inside a comment that says "no mock" is prose
PROSE = re.compile(r"(?i)\b(?:no|not|never|without|forbid\w*|must not|does not|doesn't|there is no)\b[^\n]{0,60}\b(?:mock|stub|demo[_ -]?clock)")


def tool_list_equals_catalogue() -> TestResult:
    """The 21 tools: catalogue = OpenAPI operations = ``mcp-adapters`` routes, per server."""
    out_dir = DEMO_ROOT / "src" / "agents" / "build" / "out"
    cat_path = out_dir / "tool-catalogue.json"
    if not cat_path.exists():
        return skipped("X-tools", "Tool list equals the catalogue", "NEEDS_BUILD: src/agents/build/out/tool-catalogue.json is missing (run the build)")
    cat = json.loads(cat_path.read_text(encoding="utf-8"))
    from_cat = {f"{s['adapters_route_prefix']}/{t['name']}" for s in cat["servers"] for t in s["tools"]}
    from_openapi: set[str] = set()
    for s in cat["servers"]:
        f = out_dir / "openapi" / f"{s['server']}.openapi.json"
        if f.exists():
            doc = json.loads(f.read_text(encoding="utf-8"))
            from_openapi |= {f"{s['adapters_route_prefix']}{p}" for p in doc.get("paths", {})}
    regs, errs = load_registries(only=["mcp-adapters"])
    from_routes = {r.path for r in regs["mcp-adapters"].routes() if r.token_type != "public"} if "mcp-adapters" in regs else set()
    ev = {"catalogue": len(from_cat), "openapi": len(from_openapi), "adapter_routes": len(from_routes), "servers": len(cat["servers"])}
    problems = []
    if from_cat != from_openapi:
        problems.append(f"catalogue vs openapi differ: {sorted(from_cat ^ from_openapi)[:6]}")
    if "mcp-adapters" not in regs:
        problems.append(f"adapters registry not importable: {errs.get('mcp-adapters')}")
    elif from_cat != from_routes:
        problems.append(f"catalogue vs adapter routes differ: {sorted(from_cat ^ from_routes)[:6]}")
    if len(from_cat) != 21 or len(cat["servers"]) != 8:
        problems.append(f"expected 21 tools on 8 servers, found {len(from_cat)} on {len(cat['servers'])}")
    return failed("X-tools", "Tool list equals the catalogue", "; ".join(problems), **ev) if problems else passed("X-tools", "Tool list equals the catalogue", **ev)


def schema_copies_equal_agent_schemas() -> TestResult:
    """The workflow's output-schema copies (``runtime/schemas``) equal the agents' schemas (``agents/build/out/agents/<agent>/output.schema.json``)."""
    agents = DEMO_ROOT / "src" / "agents" / "build" / "out" / "agents"
    copies = DEMO_ROOT / "src" / "workflow" / "runtime" / "schemas"
    if not agents.exists() or not copies.exists():
        return skipped("X-schemas", "Output schema copies equal the agent schemas", "NEEDS_BUILD: agents build output or workflow schema copies are missing")
    diffs, checked = [], 0
    for a in sorted(agents.glob("tf-*")):
        src, cp = a / "output.schema.json", copies / f"{a.name}.output.schema.json"
        if not src.exists():
            continue
        checked += 1
        if not cp.exists():
            diffs.append(f"{a.name}: no copy")
            continue
        s, c = json.loads(src.read_text(encoding="utf-8")), json.loads(cp.read_text(encoding="utf-8"))
        s = s.get("schema", s)
        c = c.get("schema", c)
        if s != c:
            diffs.append(f"{a.name}: differs")
    return failed("X-schemas", "Output schema copies equal the agent schemas", "; ".join(diffs), checked=checked) if diffs or not checked else passed("X-schemas", "Output schema copies equal the agent schemas", checked=checked)


def _rel(p: Path, root: Path) -> str:
    try:
        return str(p.relative_to(DEMO_ROOT))
    except ValueError:
        return str(p.relative_to(root))


def no_mock_markers(roots: list[Path] | None = None) -> TestResult:
    """No code path of the services contains a mock, stub or demo-clock marker (tests and build staging are not code paths of the estate)."""
    roots = roots or [DEMO_ROOT / "src", DEMO_ROOT / "scripts" / "hooks" / "ops-runner"]
    hits: list[dict[str, str]] = []
    scanned = 0
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*.py"):
            if any(part in SKIP_DIRS for part in p.parts) or p.name.startswith("test_") or p.name == "conftest.py":
                continue
            scanned += 1
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#") or PROSE.search(line):
                    continue
                for kind, pat in MARKERS:
                    if pat.search(line):
                        hits.append({"where": f"{_rel(p, root)}:{n}", "kind": kind})
                        break
    ev = {"python_files": scanned, "hits": hits[:25], "hit_count": len(hits)}
    return failed("X-no-mocks", "No mock, stub or demo-clock marker in any code path", f"{len(hits)} marker(s)", **ev) if hits else passed("X-no-mocks", "No mock, stub or demo-clock marker in any code path", **ev)


def run_all() -> list[TestResult]:
    return [tool_list_equals_catalogue(), schema_copies_equal_agent_schemas(), no_mock_markers()]
