"""The ext/p05 schema file follows the folder rules (data/schema/README.md) and the production wiring builds from the documented environment keys without a network call."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sim_screening.main import create_production_app
from tfdemo_common.config import ConfigError
from tfdemo_common.sqlscript import split_batches

EXT = Path(__file__).resolve().parents[3] / "data" / "schema" / "ext" / "p05"
SCHEMAS = {"tfs", "cbs", "aml", "scr", "pay"}                       # the schemas the implementation owns


def test_ext_p05_files_are_guarded_go_split_append_only_and_stay_in_the_owned_schemas():
    files = sorted(EXT.glob("*.sql"))
    assert files and re.match(r"^\d{3}_[a-z0-9_]+\.sql$", files[0].name)
    for f in files:
        text = f.read_text(encoding="utf-8")
        assert text.rstrip().endswith("GO")
        for batch in split_batches(text):
            code = "\n".join(line.split("--")[0] for line in batch.splitlines())
            if re.search(r"\b(CREATE\s+TABLE|ALTER\s+TABLE)\b", code, re.I):
                assert re.search(r"IF\s+(NOT\s+EXISTS|OBJECT_ID|COL_LENGTH)\b", code, re.I) or re.search(r"IF\s+OBJECT_ID\(", code, re.I), f"unguarded DDL in {f.name}"
            for obj in re.findall(r"(?:TABLE)\s+([A-Za-z_]+)\.", code, re.I):
                assert obj.lower() in SCHEMAS, f"{f.name} touches schema {obj}"
            assert not re.search(r"\b(DROP|TRUNCATE|DELETE)\b", code, re.I)


def test_ext_p05_adds_the_screening_columns_the_repository_writes():
    text = (EXT / "001_bank_systems_support.sql").read_text(encoding="utf-8")
    for col in ("run_input", "value_amount", "value_currency", "entity_ref", "entity_type", "explain_json", "goods_ref", "description_excerpt", "classes_json",
                "control_list_refs_json", "classification_version"):
        assert col in text


ENV = {
    "AZURE_CLIENT_ID": str(uuid.uuid4()), "TF_TENANT_ID": str(uuid.uuid4()), "TF_PLATFORM_AUDIENCES": "cid,api://tf-platform-demo", "TF_WORKBENCH_AUDIENCES": "wid,api://tf-workbench-demo",
    "TF_SQL_SERVER": "sql.invalid", "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_PLATFORM_SCOPE": "api://tf-platform-demo/.default", "TF_URL_WORKFLOW": "https://workflow.invalid",
}


def test_production_app_builds_from_the_environment_and_serves_healthz_without_any_downstream_call(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    client = TestClient(create_production_app())
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.post("/scr/runs", json={}).status_code == 401           # everything else is authenticated by the real middleware


@pytest.mark.parametrize("missing", ["TF_SQL_SERVER", "TF_TENANT_ID", "TF_PLATFORM_AUDIENCES"])
def test_a_missing_setting_stops_the_service_at_start_instead_of_running_unauthenticated(monkeypatch, missing):
    for k, v in ENV.items():
        if k != missing:
            monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing, raising=False)
    with pytest.raises((ConfigError, ValueError)):
        create_production_app()
