from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from conftest import OUT
from mcp_adapters.main import create_production_app
from tfdemo_common.config import ConfigError

ENV = {
    "AZURE_CLIENT_ID": str(uuid.uuid4()), "TF_TENANT_ID": str(uuid.uuid4()), "TF_PLATFORM_AUDIENCES": "cid,api://tf-platform-demo", "TF_PLATFORM_SCOPE": "api://tf-platform-demo/.default",
    "TF_SQL_SERVER": "sql.invalid", "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_URL_DOCS": "https://docs.invalid", "TF_URL_TF": "https://tf.invalid", "TF_URL_SCR": "https://scr.invalid",
    "TF_URL_CBS": "https://cbs.invalid", "TF_URL_PAY": "https://pay.invalid",
}


def test_production_app_builds_and_serves_healthz_without_touching_sql_or_docs(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("TF_CONTRACT_DIR", str(OUT))
    client = TestClient(create_production_app())
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.post("/mcp-tf-extraction/get_layout_result", json={}).status_code == 401


@pytest.mark.parametrize("missing", ["TF_SQL_SERVER", "TF_PLATFORM_SCOPE", "TF_URL_DOCS", "TF_URL_TF", "TF_URL_SCR", "TF_URL_CBS", "TF_URL_PAY", "TF_PLATFORM_AUDIENCES"])
def test_missing_settings_stop_the_service_at_start(monkeypatch, missing):
    for k, v in ENV.items():
        if k != missing:
            monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing, raising=False)
    monkeypatch.setenv("TF_CONTRACT_DIR", str(OUT))
    with pytest.raises(ConfigError):
        create_production_app()
