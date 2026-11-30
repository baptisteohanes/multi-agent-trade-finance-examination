"""The edge of sim-core-banking: deny by default, the relationship-manager sweep, schema file rules and the production wiring."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import support
from conftest import Env
from sim_core_banking.main import create_production_app
from tfdemo_common.config import ConfigError
from tfdemo_common.sqlscript import split_batches
from tfdemo_common.tipping_off import find_terms

WORKBENCH = support.app_token("Svc.Workbench")
EXT = Path(__file__).resolve().parents[3] / "data" / "schema" / "ext" / "p05"
SCHEMAS = {"tfs", "cbs", "aml", "scr", "pay"}


def concrete(path: str) -> str:
    return path.replace("**", "x").replace("{hold_id}", "H-1").replace("{case_id}", "C-1")


def test_every_registered_route_is_deny_by_default(env):
    client = env.client()
    routes = [r for r in env.registry.export() if r["token_type"] != "public"]
    assert len(routes) == 7
    wrong_app_role = support.bearer(support.app_token("Svc.Apim"))
    user = support.bearer(support.user_token("Compliance.Officer", aud=support.PLATFORM_CLIENT))
    for r in routes:
        path = concrete(r["path"])
        assert client.request(r["method"], path).status_code == 401, r
        assert client.request(r["method"], path, headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401, r
        assert client.request(r["method"], path, headers=wrong_app_role).status_code == 403, r
        assert client.request(r["method"], path, headers=user).status_code == 403, r
        assert client.request(r["method"], path, headers=support.bearer(support.user_token("Compliance.Officer"))).status_code == 401, r      # issued for the workbench, not the platform


def test_health_is_the_only_anonymous_route_and_touches_neither_sql_nor_key_vault(env):
    client = env.client()
    env.db.raw.close()
    assert client.get("/healthz").json() == {"status": "ok"}
    assert [r["path"] for r in env.registry.export() if r["token_type"] == "public"] == ["/healthz"]


def test_unregistered_routes_and_methods_are_403_even_with_a_valid_role(client, adapters, workflow):
    assert client.get("/cbs/secret", headers=adapters).status_code == 403
    assert client.delete("/cbs/holds", headers=adapters).status_code == 403
    assert client.put("/cbs/holds/x", headers=workflow).status_code == 403
    assert client.get("/aml/alerts", headers=adapters).status_code == 403                  # alerts are write-only: no read route exists for any caller
    assert client.get("/aml/alerts/abc", headers=adapters).status_code == 403
    assert client.post("/pay/instructions", headers=adapters).status_code == 403


@pytest.mark.parametrize("persona", ["RelationshipManager"])
def test_rm_sweep_no_route_answers_the_relationship_manager_and_no_error_body_carries_a_restricted_term(env, persona):
    rm_user = support.bearer(support.user_token(persona))
    rm_behind_workbench = support.with_user(WORKBENCH, support.user_token(persona))
    client = env.client()
    for r in env.registry.export():
        if r["token_type"] == "public":
            continue
        resp = client.request(r["method"], concrete(r["path"]), headers=rm_user)
        assert resp.status_code in (401, 403) and not find_terms(resp.text, strict_gates=True), (r, resp.text)
    scoped_env = Env(console_user_scope=True)
    scoped = scoped_env.client()
    for r in scoped_env.registry.export():
        if r["token_type"] == "public":
            continue
        resp = scoped.request(r["method"], concrete(r["path"]), headers=rm_behind_workbench)
        assert resp.status_code in (401, 403) and not find_terms(resp.text, strict_gates=True), (r, resp.text)


def test_an_rm_never_reads_hold_or_aml_data_even_if_a_misrouted_response_were_scrubbed(env):
    """Last line of defence for S9: the serialised console data itself contains terms the RM filter must catch, so the service can never be proxied to an RM."""
    env.db.add_run()
    env.client().post("/cbs/holds", json={"presentation_ref": "PRS-1", "run_id": "SR-1", "entity_refs": ["P1"], "reason_code": "SANCTIONS_POTENTIAL_MATCH"},
                      headers=support.bearer(support.app_token("Svc.Adapters")))
    body = env.client().get("/cbs/console/holds", headers=support.bearer(WORKBENCH)).text
    assert find_terms(body, strict_gates=True)


def test_ext_p05_is_guarded_go_split_and_stays_in_the_owned_schemas():
    for f in sorted(EXT.glob("*.sql")):
        text = f.read_text(encoding="utf-8")
        assert text.rstrip().endswith("GO")
        for batch in split_batches(text):
            code = "\n".join(line.split("--")[0] for line in batch.splitlines())
            if re.search(r"\b(CREATE\s+TABLE|ALTER\s+TABLE)\b", code, re.I):
                assert re.search(r"IF\s+(OBJECT_ID|COL_LENGTH)\(", code, re.I), f"unguarded DDL in {f.name}"
            for obj in re.findall(r"(?:TABLE)\s+([A-Za-z_]+)\.", code, re.I):
                assert obj.lower() in SCHEMAS
            assert not re.search(r"\b(DROP|TRUNCATE|DELETE)\b", code, re.I)


def test_the_aml_columns_the_repository_writes_exist_in_the_ext_file():
    text = (EXT / "001_bank_systems_support.sql").read_text(encoding="utf-8")
    for token in ("aml.aml_case", "case_id", "rule_ids_json", "summary"):
        assert token in text


ENV = {
    "AZURE_CLIENT_ID": str(uuid.uuid4()), "TF_TENANT_ID": str(uuid.uuid4()), "TF_PLATFORM_AUDIENCES": "cid,api://tf-platform-demo", "TF_WORKBENCH_AUDIENCES": "wid,api://tf-workbench-demo",
    "TF_SQL_SERVER": "sql.invalid", "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_KV_URI": "https://kv.invalid",
}


def test_production_app_builds_from_the_environment_and_serves_healthz_without_any_downstream_call(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    client = TestClient(create_production_app())
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.post("/cbs/holds", json={}).status_code == 401


@pytest.mark.parametrize("missing", ["TF_KV_URI", "TF_SQL_SERVER", "TF_TENANT_ID", "TF_PLATFORM_AUDIENCES"])
def test_a_missing_setting_stops_the_service_at_start_instead_of_running_unauthenticated(monkeypatch, missing):
    for k, v in ENV.items():
        if k != missing:
            monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing, raising=False)
    with pytest.raises((ConfigError, ValueError)):
        create_production_app()
