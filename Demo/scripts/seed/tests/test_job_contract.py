"""The payload through the REAL ops-runner dispatcher (``Demo/scripts/hooks/ops-runner``, read only): argument parsing, payload discovery under ``/payload/seed``, result handling, exit codes
and the redacted output lines. Only the data planes are doubles (SQLite, a Blob opener)."""

from __future__ import annotations

import base64
import io
import json
import shutil
import uuid
from pathlib import Path

import pytest

from ops_runner import context, modes
from tfdemo_seed import runtime

PAYLOAD_SRC = Path(__file__).resolve().parents[1] / "payload"


class Resp:
    def __init__(self, status=201):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Cred:
    def get_token(self, scope):
        return type("T", (), {"token": "tok"})()


class Shared:
    """One connection per call in the job; here every call shares the in-memory database and `close` keeps it open."""

    autocommit = False

    def __init__(self, raw):
        self._raw = raw

    def cursor(self):
        return self._raw.cursor()

    def close(self):
        pass


class Factory:
    def __init__(self, raw):
        self.raw = raw

    def connect(self, max_wait_seconds=120.0):
        return Shared(self.raw)


@pytest.fixture
def job(tmp_path, tables, monkeypatch):
    import schema_catalog

    raw = schema_catalog.create_database(tables)
    (tmp_path / "payload").mkdir()
    shutil.copytree(PAYLOAD_SRC, tmp_path / "payload" / "seed")
    (tmp_path / "payload" / "PAYLOAD.json").write_text(json.dumps({"schema": True, "seed": True}), encoding="utf-8")
    puts: list[tuple[str, int]] = []

    def opener(req, timeout=0):
        puts.append((req.full_url, len(req.data or b"")))
        return Resp()

    settings = context.Settings(sql_server="s.invalid", sql_database="d", storage_account="stacct", client_id="", payload_dir=str(tmp_path / "payload"), work_dir=str(tmp_path / "out"), timeout_seconds=1500)
    out = io.StringIO()
    ctx = context.Context(settings, str(uuid.uuid4()), out=out, credential=Cred(), connection_factory=Factory(raw), blob_opener=opener)
    runtime.use(None)
    monkeypatch.setattr(runtime.JobRuntime, "dialect", "sqlite", raising=False)       # the double database speaks SQLite
    yield type("Job", (), {"ctx": ctx, "raw": raw, "out": out, "puts": puts, "tmp": tmp_path})
    context.set_current(None)


def lines(job):
    return [json.loads(l) for l in job.out.getvalue().splitlines() if l.strip().startswith("{")]


def result(job):
    return next(l for l in reversed(lines(job)) if l.get("ops") == "result")


def test_the_dispatcher_runs_seed_and_reports_counts_only(job):
    code = modes.run(job.ctx, ["seed"], {"runDate": "2026-11-23", "scenarios": ["HP-1"], "parts": ["reference", "scenarios", "switches", "packs"]})
    assert code == 0
    final = result(job)
    assert final["status"] == "ok" and final["exitCode"] == 0 and final["counts"]["seed.packs"] == 1 and final["counts"]["seed.reference_rows"] > 100
    step = next(l for l in lines(job) if l.get("ops") == "step")
    assert step["mode"] == "seed" and step["status"] == "ok"
    assert job.raw.execute("SELECT COUNT(*) FROM tfs.lc_master").fetchone()[0] == 1
    assert all(url.startswith("https://stacct.blob.core.windows.net/scenario-packs/") for url, _ in job.puts) and len(job.puts) > 8


def test_the_data_plane_calls_use_only_the_runner_context(job):
    modes.run(job.ctx, ["seed"], {"runDate": "2026-11-23", "scenarios": ["HP-1"], "parts": ["packs"]})
    assert {url.split("/")[3] for url, _ in job.puts} == {"scenario-packs"}                     # never `layout`, never another container


def test_a_run_date_outside_the_coverage_is_exit_code_2_with_a_safe_message(job):
    code = modes.run(job.ctx, ["seed"], {"runDate": "2025-01-01"})
    final = result(job)
    assert code == 2 and final["status"] == "failed" and "outside the banking calendar coverage" in final["error"]
    assert job.puts == [] and job.raw.execute("SELECT COUNT(*) FROM dir.app_setting").fetchone()[0] == 0


def test_reset_and_sync_run_in_one_execution_in_order_and_stop_at_the_first_failure(job):
    users = [{"persona": s, "upn": f"tf.{s}@x.onmicrosoft.com", "oid": str(uuid.uuid4()), "displayName": s, "roles": list(r)} for s, r in __import__("tfdemo_seed.directory", fromlist=["x"]).PERSONAS.items()]
    code = modes.run(job.ctx, ["sync-user-directory", "reset"], {"runDate": "2026-11-23", "scenarios": ["HP-1"], "packs": False, "sync-user-directory": {"users": users}})
    assert code == 0 and [l["mode"] for l in lines(job) if l.get("ops") == "step"] == ["sync-user-directory", "reset"]
    assert job.raw.execute("SELECT COUNT(*) FROM dir.user_directory").fetchone()[0] == 11
    job.out.truncate(0)
    job.out.seek(0)
    code = modes.run(job.ctx, ["reset", "sync-user-directory"], {"runDate": "2025-01-01", "sync-user-directory": {"users": users}})
    assert code == 2 and [l["mode"] for l in lines(job) if l.get("ops") == "step"] == ["reset"]


def test_an_unexpected_error_in_the_payload_is_a_payload_error_with_exit_code_6(job, monkeypatch):
    from tfdemo_seed import seeding

    def boom(args):
        raise KeyError("secret-value-in-a-key")

    monkeypatch.setattr(seeding, "run_seed", boom)
    code = modes.run(job.ctx, ["seed"], {"runDate": "2026-11-23"})
    assert code == 6 and "secret-value-in-a-key" not in job.out.getvalue() and "raised KeyError" in result(job)["error"]


def test_the_payload_arguments_survive_the_base64_json_contract(job):
    raw = base64.b64encode(json.dumps({"seed": {"runDate": "2026-11-23", "scenarios": ["HP-1"], "parts": ["switches"]}}).encode()).decode()
    args = modes.parse_arguments(raw)
    assert modes.mode_arguments(args, "seed") == {"runDate": "2026-11-23", "scenarios": ["HP-1"], "parts": ["switches"]}
    assert modes.run(job.ctx, ["seed"], args) == 0 and job.raw.execute("SELECT setting_value FROM dir.app_setting WHERE setting_key = 'DEMO_RUN_DATE'").fetchone() == ("2026-11-23",)


def test_a_missing_seed_payload_is_not_built_not_a_failure(job):
    shutil.rmtree(job.tmp / "payload" / "seed")
    assert modes.run(job.ctx, ["seed"], {}) == 0 and result(job)["status"] == "not-built"
