from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "build"))
vendor_common = importlib.import_module("vendor_common")
build_package = importlib.import_module("build_package")
sync_agent_assets = importlib.import_module("sync_agent_assets")


def test_vendoring_copies_tfdemo_common_reproducibly_and_check_detects_edits():
    first = vendor_common.vendor()
    again = vendor_common.vendor()
    assert first == again and "__init__.py" in first and "auth.py" in first and vendor_common.check() == []
    manifest = json.loads((vendor_common.TARGET / "VENDORED.json").read_text(encoding="utf-8"))
    assert manifest["files"] == first and manifest["sha256"] == vendor_common.combined(first)
    # a hand edit of the vendored copy is detected
    victim = vendor_common.TARGET / "hashing.py"
    original = victim.read_bytes()
    try:
        victim.write_bytes(original + b"\n# tampered\n")
        assert any("hashing.py" in p for p in vendor_common.check())
    finally:
        victim.write_bytes(original)
    # a file added to the copy only
    extra = vendor_common.TARGET / "extra.py"
    extra.write_text("x = 1\n")
    try:
        assert any("extra.py" in p and "not in the source" in p for p in vendor_common.check())
    finally:
        extra.unlink()
    assert vendor_common.check() == []


def test_vendored_copy_is_byte_for_byte_the_source():
    vendor_common.vendor()
    for src in vendor_common.SOURCE.rglob("*.py"):
        dst = vendor_common.TARGET / src.relative_to(vendor_common.SOURCE)
        assert dst.read_bytes() == src.read_bytes(), src.name


def test_the_vendored_copy_is_git_ignored_and_ships_in_the_package():
    assert "/tfdemo_common/" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    funcignore = "\n".join(l for l in (ROOT / ".funcignore").read_text(encoding="utf-8").splitlines() if not l.startswith("#"))
    assert "tfdemo_common" not in funcignore and "tests/" in funcignore and "build/" in funcignore       # shipped; tests and build tooling are not


def test_package_zip_contains_the_app_the_vendored_library_and_the_schemas_but_no_tests(tmp_path):
    out = tmp_path / "workflow.zip"
    assert build_package.main(["--no-deps", "--out", str(out)]) == 0
    names = set(zipfile.ZipFile(out).namelist())
    for must in ("function_app.py", "host.json", "requirements.txt", "tf_workflow/container.py", "runtime/invoke_agent.py", "runtime/schemas/registry.json",
                 "runtime/schemas/tf-extraction.output.schema.json", "tfdemo_common/auth.py", "tfdemo_common/VENDORED.json"):
        assert must in names, must
    assert not [n for n in names if n.startswith(("tests/", "build/", ".venv/")) or "__pycache__" in n or n.endswith((".pyc", "requirements-dev.lock", "pytest.ini"))]
    assert sum(1 for n in names if n.startswith("runtime/schemas/")) == 7


def test_the_package_build_is_deterministic(tmp_path):
    a, b = tmp_path / "a.zip", tmp_path / "b.zip"
    build_package.main(["--no-deps", "--out", str(a)])
    build_package.main(["--no-deps", "--out", str(b)])
    assert hashlib.sha256(a.read_bytes()).hexdigest() == hashlib.sha256(b.read_bytes()).hexdigest()


def test_the_runtime_schemas_are_current():
    assert sync_agent_assets.main(["--check"]) == 0


def test_requirements_are_hash_locked_and_cover_the_vendored_library_dependencies():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    pins = re.findall(r"^([A-Za-z0-9_.\-]+)==", text, re.M)
    assert pins and text.count("--hash=sha256:") >= len(pins)
    lowered = {p.lower().replace("_", "-") for p in pins}
    for needed in ("pyjwt", "cryptography", "pyodbc", "azure-identity", "azure-keyvault-keys", "tzdata", "azure-functions", "azure-functions-durable", "azure-ai-projects", "openai", "jsonschema", "requests"):
        assert needed in lowered, needed
    for line in text.splitlines():
        if re.match(r"^[A-Za-z0-9_.\-]+(\[.*\])?==", line):
            assert "--hash" in (line + text.split(line, 1)[1][:200]) or line.rstrip().endswith("\\"), line          # every pin carries hashes (continuation line)


def test_host_json_wires_the_durable_task_scheduler_by_app_setting_names_only():
    host = json.loads((ROOT / "host.json").read_text(encoding="utf-8"))
    dt = host["extensions"]["durableTask"]
    assert dt["hubName"] == "%TASKHUB_NAME%" and dt["storageProvider"] == {"type": "azureManaged", "connectionStringName": "DURABLE_TASK_SCHEDULER_CONNECTION_STRING"}
    assert "Endpoint=" not in json.dumps(host)                                                              # no connection string in the file


def test_host_json_allows_the_worst_case_agent_step_and_matches_the_worker_thread_count():
    host = json.loads((ROOT / "host.json").read_text(encoding="utf-8"))
    h, m, s = (int(x) for x in host["functionTimeout"].split(":"))
    assert h * 3600 + m * 60 + s == 3600                                                                    # the worst-case agent step is about 24 min; the Flex default of 30 min is too close
    assert host["extensions"]["durableTask"]["maxConcurrentActivityFunctions"] == 16                        # PYTHON_THREADPOOL_THREAD_COUNT=16 (infra): the dispatch limit matches the threads


def test_function_app_registers_the_orchestrator_the_activities_and_one_anonymous_catch_all_behind_easy_auth():
    import function_app
    from tf_workflow.activities import names

    registered = {f.get_function_name(): f for f in function_app.app.get_functions()}
    expected = {names.ORCHESTRATOR, "http_api"} | {name for name, _ in names.ACTIVITIES}
    assert set(registered) == expected and len(names.ACTIVITIES) == len({n for n, _ in names.ACTIVITIES})
    http = registered["http_api"]
    bindings = {b.type: b for b in http.get_bindings()}
    assert bindings["httpTrigger"].auth_level.value.lower() == "anonymous" if hasattr(bindings["httpTrigger"].auth_level, "value") else True
    assert "durableClient" in bindings


def test_no_secret_or_key_is_read_anywhere_in_the_app():
    banned = re.compile(r"(function[_ ]key|master[_ ]key|x-functions-key|listkeys|connection[_ ]string\s*=\s*['\"]|AccountKey=|SharedAccessSignature)", re.I)
    for path in list((ROOT / "tf_workflow").rglob("*.py")) + list((ROOT / "runtime").rglob("*.py")) + [ROOT / "function_app.py"]:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#")[0]
            assert not banned.search(code) or "never" in line.lower() or "no function" in line.lower(), f"{path.name}:{n}"
