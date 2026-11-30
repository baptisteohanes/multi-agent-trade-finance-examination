"""The container wires from the documented environment keys without touching the network; the health route never builds it."""

from __future__ import annotations

import uuid

import pytest

import support
from tf_workflow.container import build_container
from tfdemo_common.config import ConfigError

ENV = {
    "AZURE_CLIENT_ID": str(uuid.uuid4()), "TF_TENANT_ID": support.TENANT, "TF_PLATFORM_AUDIENCES": f"{support.PLATFORM_CLIENT},api://tf-platform-demo",
    "TF_WORKBENCH_AUDIENCES": f"{support.WORKBENCH_CLIENT},api://tf-workbench-demo", "TF_PLATFORM_SCOPE": "api://tf-platform-demo/.default", "TF_SQL_SERVER": "sql.invalid",
    "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_URL_DOCS": "https://docs.invalid", "TF_PROJECT_ENDPOINT_EXTRACTION": "https://aif.invalid/api/projects/proj-tf-extraction",
    "TF_SUBSCRIPTION_ID": "sub", "TF_APIM_NAME": "apim", "TF_APIM_RG": "rg", "TF_AGENT_VERSION_EXTRACTION": "7",
}


def test_container_builds_from_the_environment_and_the_api_answers_healthz_and_denies_unauthenticated_calls():
    c = build_container(ENV)
    assert c.api.handle("GET", "/api/healthz", {}, b"").status == 200
    assert c.api.handle("POST", "/api/presentations", {}, b"{}").status == 401
    assert c.config.project_endpoints == {"extraction": "https://aif.invalid/api/projects/proj-tf-extraction"}
    assert c.api._versions == {"tf-extraction": "7"}


def test_the_container_builds_without_the_apim_settings_because_only_stop_and_rearm_need_them():
    env = {k: v for k, v in ENV.items() if k != "TF_APIM_NAME"}
    c = build_container(env)
    r = c.api.handle("GET", "/api/agents", {"Authorization": "Bearer x"}, b"")
    assert r.status == 401                                                          # authentication comes first; the container itself built fine


@pytest.mark.parametrize("missing", ["TF_SQL_SERVER", "TF_TENANT_ID", "TF_PLATFORM_AUDIENCES"])
def test_missing_settings_stop_the_wiring(missing):
    with pytest.raises(ConfigError):
        build_container({k: v for k, v in ENV.items() if k != missing})
