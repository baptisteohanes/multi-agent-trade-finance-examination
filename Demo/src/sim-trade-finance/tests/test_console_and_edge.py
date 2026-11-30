"""The console (role-scoped, read only) and the edge of sim-trade-finance: deny by default, the relationship-manager sweep, schema file rules and the production wiring."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import support
from conftest import Env
from refusal_support import intake, package, refusal_token
from sim_trade_finance.main import create_production_app
from tfdemo_common.config import ConfigError
from tfdemo_common.sqlscript import split_batches
from tfdemo_common.tipping_off import find_terms

WORKBENCH = support.app_token("Svc.Workbench")
EXT = Path(__file__).resolve().parents[3] / "data" / "schema" / "ext" / "p05"
SCHEMAS = {"tfs", "cbs", "aml", "scr", "pay"}


def concrete(path: str) -> str:
    return path.replace("**", "x").replace("{credit_ref}", "LC-1").replace("{contract_id}", "MUR-1").replace("{ref}", "PRS-1").replace("{package_id}", "RF-1")


def test_console_serves_credits_cases_refusals_quotes_and_the_labelled_simulator_settings(env, client, workflow):
    env.db.seed_case(product="murabaha")
    env.db.insert("tfs.contract", contract_id="MUR-1", credit_ref="LC-1", contract_type="murabaha", customer_name="Atlas Imports LLC", currency="USD", cost_price="1.0000")
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    client.post("/tf/fee-quotes", json={"presentation_ref": "PRS-1", "settlement_ref": "STL-PRS-1"}, headers=support.bearer(support.app_token("Svc.Adapters")))
    wb = support.bearer(WORKBENCH)
    assert client.get("/tf/console/credits", headers=wb).json()["credits"][0]["credit_ref"] == "LC-1"
    assert client.get("/tf/console/credits/LC-1", headers=wb).json()["product"] == "murabaha"
    assert client.get("/tf/console/credits/LC-1/contracts", headers=wb).json()["contracts"][0]["contract_id"] == "MUR-1"
    assert client.get("/tf/console/approved-cases", headers=wb).json()["approved_cases"][0]["presentation_ref"] == "PRS-1"
    assert client.get("/tf/console/refusals", headers=wb).json()["refusals"][0]["package_id"] == "RF-1"
    assert client.get("/tf/console/fee-quotes", headers=wb).json()["fee_quotes"][0]["presentation_ref"] == "PRS-1"
    settings = client.get("/tf/console/settings", headers=wb).json()
    assert settings["label"].startswith("simulator settings") and settings["refusal_intake_fault"] == "none" and settings["fee_quote_ttl_minutes"] == 60
    for path in ("/tf/console/credits", "/tf/console/refusals"):
        for method in ("post", "put", "delete", "patch"):
            assert getattr(client, method)(path, headers=wb).status_code == 403          # no write method is registered for the console


def test_the_console_is_closed_to_the_adapters_and_the_workflow(client, adapters, workflow):
    for headers in (adapters, workflow, support.bearer(support.app_token("Svc.BankSystems"))):
        assert client.get("/tf/console/credits", headers=headers).status_code == 403


def test_console_scope_mode_admits_tradeops_examiner_and_the_auditor_only():
    env = Env(console_user_scope=True)
    env.db.seed_case()
    client = env.client()
    assert client.get("/tf/console/credits", headers=support.bearer(WORKBENCH)).json() == {"error": "MISSING_USER_ASSERTION"}
    for ok in ("TradeOps.Officer", "Examiner", "ExamTeamLead", "Auditor.ReadOnly"):
        assert client.get("/tf/console/credits", headers=support.with_user(WORKBENCH, support.user_token(ok))).status_code == 200
    for no in ("RelationshipManager", "Compliance.Officer", "PaymentsOps", "SecondApprover", "ShariaBoard", "HeadTradeOps", "ModelOwner"):
        assert client.get("/tf/console/credits", headers=support.with_user(WORKBENCH, support.user_token(no))).status_code == 403


def test_every_registered_route_is_deny_by_default(env):
    client = env.client()
    routes = [r for r in env.registry.export() if r["token_type"] != "public"]
    assert len(routes) == 10
    wrong_app_role = support.bearer(support.app_token("Svc.Apim"))
    user = support.bearer(support.user_token("Examiner", aud=support.PLATFORM_CLIENT))
    for r in routes:
        path = concrete(r["path"])
        assert client.request(r["method"], path).status_code == 401, r
        assert client.request(r["method"], path, headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401, r
        assert client.request(r["method"], path, headers=wrong_app_role).status_code == 403, r
        assert client.request(r["method"], path, headers=user).status_code == 403, r
        assert client.request(r["method"], path, headers=support.bearer(support.user_token("Examiner"))).status_code == 401, r


def test_health_is_the_only_anonymous_route_and_touches_neither_sql_nor_key_vault(env):
    client = env.client()
    env.db.raw.close()
    assert client.get("/healthz").json() == {"status": "ok"}
    assert [r["path"] for r in env.registry.export() if r["token_type"] == "public"] == ["/healthz"]


def test_unregistered_routes_and_methods_are_403_even_with_a_valid_role(client, adapters, workflow):
    assert client.get("/tf/secret", headers=adapters).status_code == 403
    assert client.delete("/tf/refusal-packages/RF-1", headers=workflow).status_code == 403
    assert client.put("/tf/refusal-packages", headers=workflow).status_code == 403
    assert client.get("/tf/refusal-packages", headers=workflow).status_code == 403            # there is no list route for the workflow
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


def test_the_responses_the_neutral_status_could_derive_from_carry_no_restricted_term(env, client, workflow):
    """The ack and the issuance status feed the neutral 'Discrepancies notified' status: scan them (and the intake answers) with the multilingual list."""
    pkg = package()
    for resp in (intake(client, workflow, pkg, refusal_token(env, pkg)[0]), intake(client, workflow, pkg, refusal_token(env, pkg, ledger=False)[0]),
                 client.post("/tf/refusal-packages/RF-1/issuance", json={"issued_at": "2027-01-18T10:30:00Z", "bank_ref": "REF-1"}, headers=workflow),
                 client.get("/tf/refusal-packages/RF-1", headers=workflow), intake(client, workflow, package(refusal_id="RF-2", presentation_ref="PRS-2"), "x" * 30)):
        assert not find_terms(resp.text, strict_gates=True), resp.text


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


def test_tfs_used_nonce_has_the_columns_of_the_other_nonce_stores():
    """``tfdemo_common.approval.SqlNonceStore`` writes ``(nonce, token_id, presentation_ref, gate)``: ``tfs.used_nonce`` must have the same columns as ``cbs.used_nonce`` (schema README)."""
    ext = (EXT / "001_bank_systems_support.sql").read_text(encoding="utf-8")
    cbs = (EXT.parents[1] / "008_cbs_aml.sql").read_text(encoding="utf-8")
    for column in ("nonce", "token_id", "presentation_ref", "gate", "used_at"):
        assert re.search(rf"tfs\.used_nonce[\s\S]*?\b{column}\b", ext) and re.search(rf"cbs\.used_nonce[\s\S]*?\b{column}\b", cbs)
    assert re.search(r"nonce\s+uniqueidentifier NOT NULL CONSTRAINT pk_tfs_used_nonce PRIMARY KEY", ext)


ENV = {
    "AZURE_CLIENT_ID": str(uuid.uuid4()), "TF_TENANT_ID": str(uuid.uuid4()), "TF_PLATFORM_AUDIENCES": "cid,api://tf-platform-demo", "TF_WORKBENCH_AUDIENCES": "wid,api://tf-workbench-demo",
    "TF_SQL_SERVER": "sql.invalid", "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_KV_URI": "https://kv.invalid",
}


def test_production_app_builds_from_the_environment_and_serves_healthz_without_any_downstream_call(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    client = TestClient(create_production_app())
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.post("/tf/refusal-packages", json={}).status_code == 401


@pytest.mark.parametrize("missing", ["TF_KV_URI", "TF_SQL_SERVER", "TF_TENANT_ID", "TF_PLATFORM_AUDIENCES"])
def test_a_missing_setting_stops_the_service_at_start_instead_of_running_unauthenticated(monkeypatch, missing):
    for k, v in ENV.items():
        if k != missing:
            monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing, raising=False)
    with pytest.raises((ConfigError, ValueError)):
        create_production_app()
