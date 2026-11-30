"""The production wiring builds from the documented environment keys without touching the network, and /healthz of the built app touches nothing."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from docs_service.main import create_production_app
from tfdemo_common.config import ConfigError

TENANT = str(uuid.uuid4())
ENV = {
    "AZURE_CLIENT_ID": str(uuid.uuid4()), "TF_TENANT_ID": TENANT, "TF_PLATFORM_AUDIENCES": "cid,api://tf-platform-demo", "TF_WORKBENCH_AUDIENCES": "wid,api://tf-workbench-demo",
    "TF_SQL_SERVER": "sql.invalid", "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_STORAGE_ACCOUNT": "stacct", "TF_FOUNDRY_ENDPOINT": "https://foundry.invalid",
}


def test_production_app_builds_from_the_environment_and_serves_healthz_without_any_downstream_call(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    client = TestClient(create_production_app())
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.post("/docs/presentations/PRS-1/analyse").status_code == 401         # everything else is authenticated by the real middleware


@pytest.mark.parametrize("missing", ["TF_FOUNDRY_ENDPOINT", "TF_STORAGE_ACCOUNT", "TF_SQL_SERVER", "TF_TENANT_ID", "TF_PLATFORM_AUDIENCES"])
def test_a_missing_setting_stops_the_service_at_start_instead_of_running_unauthenticated(monkeypatch, missing):
    for k, v in ENV.items():
        if k != missing:
            monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing, raising=False)
    with pytest.raises(ConfigError):
        create_production_app()
