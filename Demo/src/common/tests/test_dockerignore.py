"""Image build context hygiene (``Demo/src/.dockerignore``): the context of every Container App image is ``Demo/src`` and ``az acr build`` / azd cut the uploaded archive with the
``.dockerignore`` at the ROOT of that context. The rules must drop build artefacts and tests and must never drop a path a service Dockerfile ``COPY``s from the context.

A small matcher covers the patterns used here: ``**/`` means any depth, ``*`` stays inside one path segment, a pattern also covers everything below a matching folder, ``!`` re-includes.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2]
ROOT_FILE = SRC / ".dockerignore"
DOCKERFILES = sorted(SRC.glob("*/Dockerfile"))


def rules(path: Path) -> list[str]:
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _match(pattern: str, path: str) -> bool:
    parts, pat_parts = path.split("/"), pattern.split("/")

    def walk(i: int, j: int) -> bool:
        if j == len(pat_parts):
            return True                                   # the pattern consumed: it covers the matched folder and everything below
        if i == len(parts):
            return pat_parts[j:] == ["**"]
        if pat_parts[j] == "**":
            return walk(i, j + 1) or walk(i + 1, j)
        return fnmatch.fnmatchcase(parts[i], pat_parts[j]) and walk(i + 1, j + 1)

    return walk(0, 0)


def excluded(path: str, patterns: list[str]) -> bool:
    result = False
    for rule in patterns:
        negate = rule.startswith("!")
        if _match(rule.lstrip("!").lstrip("/"), path):
            result = not negate
    return result


def copy_sources(dockerfile: Path) -> list[str]:
    text = dockerfile.read_text(encoding="utf-8").replace("\\\r\n", " ").replace("\\\n", " ")
    sources: list[str] = []
    for line in text.splitlines():
        m = re.match(r"\s*COPY\s+(.*)", line)
        if not m or "--from=" in m.group(1):
            continue
        args = [a for a in m.group(1).split() if not a.startswith("--")]
        sources.extend(a for a in args[:-1] if not a.startswith("/"))        # last argument is the destination
    return sources


def test_the_root_file_drops_the_build_artefacts_and_the_tests():
    own = set(rules(ROOT_FILE))
    assert {"**/dist", "**/node_modules", "**/.venv", "**/__pycache__", "**/tests", "**/.env", ".git", "**/.build"} <= own


@pytest.mark.parametrize("path", [
    "workbench/web/dist/index.html", "workbench/web/node_modules/react/index.js", "workbench/.venv/Scripts/python.exe", "common/tfdemo_common/__pycache__/a.pyc",
    "common/tests/test_locks.py", "docs-service/tests/test_api.py", "workbench/.env", ".git/HEAD",
])
def test_artefacts_and_tests_are_excluded(path):
    assert excluded(path, rules(ROOT_FILE)), path


@pytest.mark.parametrize("path", [
    "workbench/workbench_api/app.py", "workbench/web/src/main.tsx", "workbench/requirements.lock", "common/tfdemo_common/__init__.py",
    "agents/build/out/tool-catalogue.json", "agents/build/out/openapi/a.json", "agents/skills/tf-trade-document-fields/references/field-catalogue.json",
])
def test_what_an_image_needs_is_kept(path):
    assert not excluded(path, rules(ROOT_FILE)), path


def test_there_is_one_dockerfile_per_container_app():
    assert {d.parent.name for d in DOCKERFILES} >= {"approval-service", "docs-service", "mcp-adapters", "sim-core-banking", "sim-payment-hub", "sim-screening", "sim-trade-finance", "workbench"}


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda d: d.parent.name)
def test_no_dockerfile_copies_a_path_the_root_dockerignore_drops(dockerfile):
    sources = copy_sources(dockerfile)
    assert sources, "the parser found no COPY from the context"
    patterns = rules(dockerfile.parent / "Dockerfile.dockerignore") if (dockerfile.parent / "Dockerfile.dockerignore").is_file() else rules(ROOT_FILE)
    dropped = [s for s in sources if excluded(s.rstrip("/"), patterns) or excluded(s.rstrip("/") + "/probe.py", patterns)]
    assert dropped == [], dropped


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda d: d.parent.name)
def test_no_dockerfile_copies_a_tests_folder(dockerfile):
    assert not [s for s in copy_sources(dockerfile) if "tests" in s.split("/")]
