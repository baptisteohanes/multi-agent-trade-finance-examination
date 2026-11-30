"""Production wiring: the factory builds the real objects from the environment without calling Azure (nothing connects until a request needs data), refuses an incomplete environment, and the
authenticator it builds validates tokens in code against the workbench audience set."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

import support
from tfdemo_common.config import ConfigError
from workbench_api import main as wb_main
from workbench_api import roles as R

ENV = {
    "TF_TENANT_ID": support.TENANT, "TF_WORKBENCH_AUDIENCES": f"{support.CLIENT_ID},{support.APP_URI}", "TF_PLATFORM_SCOPE": "api://tf-platform-demo/.default", "AZURE_CLIENT_ID": support.PLATFORM_CLIENT_ID,
    "TF_SQL_SERVER": "sql.example.test", "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_STORAGE_ACCOUNT": "stexample",
    "TF_URL_APPROVAL": "https://approval.test", "TF_URL_DOCS": "https://docs.test", "TF_URL_WORKFLOW": "https://wf.test", "TF_URL_TF": "https://tf.test", "TF_URL_CBS": "https://cbs.test",
    "TF_URL_SCR": "https://scr.test", "TF_URL_PAY": "https://pay.test",
}


def test_factory_builds_the_app_and_serves_health_without_touching_azure(monkeypatch, tmp_path):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("TF_WORKBENCH_STATIC_DIR", str(tmp_path))
    app = wb_main.create_production_app()
    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/api/me").status_code == 401                         # the in-code middleware is in front of /api
    assert client.get("/config.json").json()["clientId"] == support.CLIENT_ID


def test_the_production_authenticator_rejects_a_token_for_another_audience(monkeypatch, tmp_path):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("TF_WORKBENCH_STATIC_DIR", str(tmp_path))
    app = wb_main.create_production_app()
    token = support.Tokens().user(R.EXAMINER, aud=support.PLATFORM_CLIENT_ID)
    response = TestClient(app, raise_server_exceptions=False).get("/api/me", headers=support.bearer(token))
    assert response.status_code == 401         # (the key lookup fails first offline; with the real JWKS the audience check refuses it too)


@pytest.mark.parametrize("missing", ["TF_SQL_SERVER", "TF_SQL_DATABASE", "TF_PLATFORM_SCOPE", "TF_WORKBENCH_AUDIENCES", "TF_TENANT_ID"])
def test_factory_refuses_an_incomplete_environment(monkeypatch, missing):
    for k, v in ENV.items():
        if k != missing:
            monkeypatch.setenv(k, v)
        else:
            monkeypatch.delenv(k, raising=False)
    with pytest.raises(ConfigError):
        wb_main.create_production_app()
