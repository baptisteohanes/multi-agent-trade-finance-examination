"""Build and supply-chain checks: the locks, the Dockerfile, the built SPA, the shared journal fixture, the honesty labels against the deviation register, and the capability list against the routes."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from workbench_api import roles as R
from workbench_api.routes import ROUTES

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
DEMO = ROOT.parents[1]


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------- capabilities (what the SPA offers) against the routes (what the API allows)
def allowed_on(path: str) -> set[str]:
    return {r for s in ROUTES if s.path == path for r in s.roles}


CAPABILITY_ROUTES = {
    "queue": "/api/queue", "escalations": "/api/escalations", "kpi": "/api/kpi", "agents": "/api/agents", "replay": "/api/replay/{ref}", "intake": "/api/presentations",
    "review": "/api/presentations/{ref}/fields", "examination": "/api/presentations/{ref}/findings/{finding_id}", "payments": "/api/payments/exceptions", "lists": "/api/admin/screening-lists/{list_name}/entries",
    "sharia": "/api/presentations/{ref}/gates/G2/sign", "compliance": "/api/presentations/{ref}/gates/G3/sign", "approver": "/api/presentations/{ref}/gates/G4/sign",
    "notices": "/api/notices", "cases": "/api/presentations",
}


def test_every_capability_a_role_is_offered_is_a_page_the_api_lets_that_role_use():
    for role, caps in R.CAPABILITIES.items():
        for cap in caps:
            if cap.startswith("console:"):
                assert role in R.CONSOLE_ROLES[cap.split(":")[1]], (role, cap)
            else:
                path = CAPABILITY_ROUTES[cap]
                method_roles = allowed_on(path)
                assert role in method_roles, (role, cap, path)


def test_every_persona_has_capabilities_and_only_the_rm_has_just_the_neutral_list():
    assert set(R.CAPABILITIES) == set(R.ALL_PERSONAS) and len(R.ALL_PERSONAS) == 11
    assert R.CAPABILITIES[R.RM] == ("cases",)
    for role in R.ALL_PERSONAS:
        assert "cases" in R.CAPABILITIES[role]


def test_role_values_equal_the_app_roles_created_by_the_entra_scripts():
    """The 11 persona role values are the app role values of tf-workbench-demo (scripts/entra)."""
    text = "\n".join(p.read_text(encoding="utf-8") for p in (DEMO / "scripts" / "entra").rglob("*.ps1") if "tests" not in p.parts)
    for role in R.ALL_PERSONAS:
        assert f"'{role}'" in text or f'"{role}"' in text, role


# ---------------------------------------------------------------------- honesty labels against the register
def test_labels_equal_the_deviation_register():
    register = (DEMO / "docs" / "architecture" / "deviations.md").read_text(encoding="utf-8")
    rows = {int(m.group(1)): m.group(2) for m in re.finditer(r"^\| (\d+)(?: \*\*\(new[^)]*\)\*\*)? \|.*\| ([^|]*) \|$", register, re.M)}
    assert sorted(rows) == list(range(1, 16))
    labels = json.loads((WEB / "src" / "labels.json").read_text(encoding="utf-8"))
    assert [d["n"] for d in labels["deviations"]] == list(range(1, 16))
    for d in labels["deviations"]:
        wanted = re.sub(r"\s*\(no rate-limit label[^)]*\)$", "", rows[d["n"]].strip()).strip().strip('"')
        if d["n"] == 11:
            assert wanted.startswith("Malware signatures as of")
        elif d["n"] == 12:
            # M1: the register (architect-owned) still says "none" (closed); the UI and the README now state the dormant opt-in ROPC path accurately. Either wording is accepted until the register is revised.
            assert (wanted.startswith("none") and d.get("closed") is True) or (d.get("closed") is not True and "opt-in" in d["label"] and "-IncludeSmokeClient" in d["label"] and "Conditional Access" in d["label"])
        else:
            assert d["label"] == wanted, d["n"]
    for phrase in ("not market rates", "does not prove MFA", "Prompt Shields checks document text", "no SLA, not for production"):
        assert any(phrase in d for d in labels["disclosures"]), phrase


# ---------------------------------------------------------------------- journal fixture shared with the browser test
def test_the_browser_journal_fixture_is_what_the_python_writer_produces():
    tool = load(ROOT / "tools" / "make_journal_fixture.py", "make_journal_fixture")
    on_disk = json.loads((WEB / "src" / "__fixtures__" / "journal-chain.json").read_text(encoding="utf-8"))
    assert on_disk == json.loads(json.dumps(tool.build(), ensure_ascii=False)), "regenerate with: python tools/make_journal_fixture.py"


# ---------------------------------------------------------------------- locks
def test_python_locks_are_sha256_only_and_cover_every_direct_dependency():
    locks = load(DEMO / "src" / "common" / "tools" / "locks.py", "tfdemo_locks")
    for name in ("requirements.lock", "requirements-dev.lock"):
        path = ROOT / name
        assert locks.check_file(path) == [], name
        text = path.read_text(encoding="utf-8")
        assert "--hash=md5" not in text and "--hash=sha256" in text
        pins = {m.group(1).lower().replace("_", "-") for m in re.finditer(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*)==", text, re.M)}
        for line in (ROOT / "requirements.in").read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*)", line.split("#")[0].strip())
            if m and not line.strip().startswith("-r"):
                assert m.group(1).lower().replace("_", "-").split("[")[0] in pins, m.group(1)


def test_npm_lock_is_exact_sha512_and_public_registry():
    tool = load(ROOT / "tools" / "npm_lock.py", "npm_lock_tool")
    assert tool.problems() == []
    manifest = json.loads((WEB / "package.json").read_text(encoding="utf-8"))
    assert {"react", "react-dom", "@azure/msal-browser"} <= set(manifest["dependencies"])
    assert "dangerously" not in json.dumps(manifest)


# ---------------------------------------------------------------------- Dockerfile
def test_the_dockerfile_ignore_keeps_local_output_and_secrets_out_and_covers_every_rule_of_the_context_root_file():
    """`az acr build ... Demo/src`: BuildKit uses `workbench/Dockerfile.dockerignore` INSTEAD of `Demo/src/.dockerignore`, so the first must keep every rule of the second and add the venv, node_modules and dist."""
    own = {line.strip() for line in (ROOT / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")}
    root = {line.strip() for line in (ROOT.parent / ".dockerignore").read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")}
    assert root - own == set(), f"rules of Demo/src/.dockerignore missing from Dockerfile.dockerignore: {sorted(root - own)}"
    assert {"workbench/.venv", "workbench/web/node_modules", "workbench/web/dist", "**/.venv", "**/node_modules", "**/dist", "**/.env", ".git"} <= own


def _ignored(path: str, patterns: set[str]) -> bool:
    """A small dockerignore matcher for the patterns used here: `**/` prefix means any depth, `*` stays inside one path segment, a pattern also covers everything below a matching folder."""
    for pattern in patterns:
        rx = re.escape(pattern).replace(r"\*\*/", r"(?:.*/)?").replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\[cod\]", "[cod]")
        if re.fullmatch(rx + r"(?:/.*)?", path):
            return True
    return False


def test_nothing_the_dockerfile_copies_is_excluded_by_the_ignore_file():
    patterns = {line.strip() for line in (ROOT / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")}
    sources = [s for line in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines() if line.startswith("COPY ") and "--from" not in line for s in line.split()[1:-1]]
    assert sources and "workbench/workbench_api" in sources
    for source in sources:
        assert not _ignored(source.rstrip("/"), patterns), source
        assert (ROOT.parent / source).exists(), source
    # and what must stay out of the context is excluded
    for path in ("workbench/.venv/Scripts/python.exe", "workbench/web/node_modules/react/index.js", "workbench/web/dist/index.html", "workbench/workbench_api/__pycache__/a.pyc", "workbench/tests/support.py", ".git/HEAD", "common/.env"):
        assert _ignored(path, patterns), path


def test_dockerfile_pins_both_bases_by_digest_and_installs_from_locks():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    froms = re.findall(r"^FROM (\S+)", text, re.M)
    assert len(froms) == 2 and all(re.search(r"@sha256:[0-9a-f]{64}$", f) for f in froms) and not any(":latest" in f for f in froms)
    assert "--require-hashes -r /tmp/requirements.lock" in text and "npm ci" in text and "npm install" not in text
    assert "--registry https://registry.npmjs.org/" in text
    assert "EXPOSE 8000" in text and "--port\", \"8000\"" in text and "USER 10001" in text
    assert "COPY --from=web /build/dist /app/web" in text and "COPY common/tfdemo_common /app/tfdemo_common" in text
    docs = (DEMO / "src" / "docs-service" / "Dockerfile").read_text(encoding="utf-8")
    assert froms[1] == re.findall(r"^FROM (\S+)", docs, re.M)[0], "the Python base is the same digest as docs-service"
    assert "libraries/" not in text and "pip install" in text and "--no-cache-dir" in text


# ---------------------------------------------------------------------- the built SPA (skipped when it has not been built)
DIST = WEB / "dist"


@pytest.mark.skipif(not (DIST / "index.html").exists(), reason="the SPA is not built (npm run build)")
def test_the_built_spa_has_no_inline_script_or_style_and_no_source_map():
    index = (DIST / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", index, re.S)
    assert scripts and all('src="/assets/' in attrs and body.strip() == "" for attrs, body in scripts)
    assert "<style" not in index and " style=" not in index and not re.search(r"\son[a-z]+=", index)
    assert not list((DIST / "assets").glob("*.map"))
    assert "sourceMappingURL" not in "".join(p.read_text(encoding="utf-8", errors="ignore") for p in (DIST / "assets").glob("*.js"))
    css = "".join(p.read_text(encoding="utf-8") for p in (DIST / "assets").glob("*.css"))
    assert "@import" not in css and "http://" not in css and "https://" not in css


@pytest.mark.skipif(not (DIST / "index.html").exists(), reason="the SPA is not built (npm run build)")
def test_the_api_serves_the_built_spa_with_the_csp(env):
    from starlette.testclient import TestClient
    from workbench_api.app import create_app
    from workbench_api.config import WorkbenchConfig

    cfg = env.deps.config
    real = WorkbenchConfig(settings=cfg.settings, client_id=cfg.client_id, app_id_uri=cfg.app_id_uri, scope=cfg.scope, static_dir=DIST)
    client = TestClient(create_app(type(env.deps)(real, env.deps.authenticator, env.deps.repo, env.deps.backends, env.deps.evidence, env.deps.clock)), raise_server_exceptions=False)
    index = client.get("/")
    assert index.status_code == 200 and '<div id="root">' in index.text and "default-src 'self'" in index.headers["content-security-policy"]
    asset = re.search(r'src="(/assets/[^"]+\.js)"', index.text)
    assert asset and client.get(asset.group(1)).status_code == 200
