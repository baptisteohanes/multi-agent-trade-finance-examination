"""Manual release of an exception item (RL-3), the exception list, the console and the edge of sim-payment-hub: deny by default, the relationship-manager sweep, the screening client,
schema file rules and the production wiring."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import support
from conftest import G1_OID, G3_OID, Env, request
from sim_payment_hub.config import PaymentHubConfig
from sim_payment_hub.main import create_production_app
from sim_payment_hub.screening import HttpFinalScreening, ScreeningUnavailable
from sim_payment_hub.service import Refusal
from tfdemo_common.config import ConfigError
from tfdemo_common.sqlscript import split_batches
from tfdemo_common.tipping_off import find_terms

WORKBENCH = support.app_token("Svc.Workbench")
EXT = Path(__file__).resolve().parents[3] / "data" / "schema" / "ext" / "p05"
SCHEMAS = {"tfs", "cbs", "aml", "scr", "pay"}


def payments_ops(oid: str | None = None) -> dict[str, str]:
    return support.with_user(WORKBENCH, support.user_token("PaymentsOps", oid=oid))


def hold(env, status="open", release_token_id=None):
    env.db.insert("cbs.hold", hold_id=str(uuid.uuid4()), presentation_ref="PRS-1", screening_run_id="SR-1", amount="1", currency="USD", reason_code="X", placed_by_agent="screening",
                  placed_at="2027-01-15 07:00:00.000000", status=status, release_token_id=release_token_id)


@pytest.fixture
def blocked(cleared, client, adapters):
    """A refused instruction (open hold) with its exception item."""
    hold(cleared)
    ref = client.post("/pay/instructions", json=request(), headers=adapters).json()["submission_ref"]
    return ref


def test_the_exception_list_shows_the_refusal_to_the_workbench_only(cleared, client, adapters, workflow, blocked):
    items = client.get("/pay/exceptions", headers=support.bearer(WORKBENCH)).json()["exceptions"]
    assert len(items) == 1 and items[0]["instruction_id"] == blocked and items[0]["reason_code"] == "OPEN_HOLD" and items[0]["status"] == "open" and items[0]["amount"] == "50000.0000"
    assert items[0]["presentation_ref"] == "PRS-1" and items[0]["detail"] == "A hold is open on this presentation."
    assert client.get("/pay/exceptions", params={"status": "released"}, headers=support.bearer(WORKBENCH)).json() == {"exceptions": []}
    assert client.get("/pay/exceptions", params={"status": "bogus"}, headers=support.bearer(WORKBENCH)).status_code == 422
    for headers in (adapters, workflow):
        assert client.get("/pay/exceptions", headers=headers).status_code == 403


def test_a_manual_release_re_runs_the_same_checks_and_cannot_override_a_blocker(cleared, client, blocked):
    r = client.post(f"/pay/instructions/{blocked}/manual-release", headers=payments_ops())
    assert r.status_code == 409 and r.json() == {"error": "STILL_BLOCKED", "reason_code": "OPEN_HOLD"}
    assert cleared.db.execute("SELECT status FROM pay.payment_instruction") == [("held",)] and cleared.db.execute("SELECT status FROM pay.exception_item") == [("open",)]


def test_a_manual_release_succeeds_once_the_blocker_is_gone_and_resolves_the_exception(cleared, client, blocked):
    g3 = cleared.sign("G3", oid=G3_OID)
    cleared.db.execute("UPDATE cbs.hold SET status = 'released', release_token_id = ?", (g3["jti"],))
    officer = str(uuid.uuid4())
    r = client.post(f"/pay/instructions/{blocked}/manual-release", headers=payments_ops(officer))
    assert r.status_code == 200 and r.json() == {"submission_ref": blocked, "status": "accepted", "refusal_reason_code": "", "refusal_detail": "", "presentation_ref": "PRS-1"}
    assert cleared.db.execute("SELECT status, reason_code, final_rescreen_run_id IS NOT NULL FROM pay.payment_instruction") == [("released", None, 1)]
    assert cleared.db.execute("SELECT status, resolved_by_oid, resolved_at IS NOT NULL FROM pay.exception_item") == [("released", officer, 1)]
    assert client.post(f"/pay/instructions/{blocked}/manual-release", headers=payments_ops()).json() == {"error": "ALREADY_RELEASED"}
    assert len(cleared.screening.calls) == 1                                           # the manual release ran the final re-screen too


def _race_winner_releases(env, monkeypatch, then_refuse: bool):
    """Simulates the concurrent request: between this request's checks and its write (the final re-screen), the other one releases the same instruction and resolves its exception."""
    original = env.service._final_screen

    def screen(case, run_id):
        env.db.execute("UPDATE pay.payment_instruction SET status = 'released', reason_code = NULL")
        env.db.execute("UPDATE pay.exception_item SET status = 'released'")
        if then_refuse:
            raise Refusal("RESCREEN_HIT")
        original(case, run_id)

    monkeypatch.setattr(env.service, "_final_screen", screen)


@pytest.mark.parametrize("then_refuse", [False, True])
def test_a_manual_release_that_loses_the_race_never_overwrites_the_released_instruction(cleared, client, blocked, monkeypatch, then_refuse):
    cleared.db.execute("UPDATE cbs.hold SET status = 'released', release_token_id = ?", (cleared.sign("G3", oid=G3_OID)["jti"],))
    _race_winner_releases(cleared, monkeypatch, then_refuse)
    r = client.post(f"/pay/instructions/{blocked}/manual-release", headers=payments_ops())
    assert r.status_code == 409 and r.json() == {"error": "ALREADY_RELEASED"}
    assert cleared.db.execute("SELECT status, reason_code FROM pay.payment_instruction") == [("released", None)]           # never rejected / held over a released row
    assert cleared.db.execute("SELECT status FROM pay.exception_item") == [("released",)]


def test_a_g4_manual_release_that_loses_the_nonce_race_does_not_overwrite_the_released_instruction(env, client, adapters, workflow, monkeypatch):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    ref = client.post("/pay/instructions", json=request(), headers=adapters).json()["submission_ref"]
    env.sign_g4(client, workflow)
    original = env.service._release

    def release(*args, **kwargs):
        env.db.execute("UPDATE pay.payment_instruction SET status = 'released', reason_code = NULL")          # the other release committed first
        return original(*args, **kwargs)

    monkeypatch.setattr(env.service, "_release", release)
    assert client.post(f"/pay/instructions/{ref}/manual-release", headers=payments_ops()).json() == {"error": "ALREADY_RELEASED"}
    assert env.db.execute("SELECT status FROM pay.payment_instruction") == [("released",)]


def test_the_manual_release_follows_the_changed_reason_and_the_exception_keeps_it(cleared, client, blocked):
    cleared.db.execute("UPDATE cbs.hold SET status = 'released', release_token_id = ?", (str(uuid.uuid4()),))       # released without a G3 token
    r = client.post(f"/pay/instructions/{blocked}/manual-release", headers=payments_ops())
    assert r.json() == {"error": "STILL_BLOCKED", "reason_code": "G3_REQUIRED"}
    assert cleared.db.execute("SELECT reason_code FROM pay.exception_item") == [("G3_REQUIRED",)]


def test_a_manual_release_needs_the_payments_ops_persona_behind_the_workbench(cleared, client, blocked):
    path = f"/pay/instructions/{blocked}/manual-release"
    assert client.post(path, headers=support.bearer(WORKBENCH)).json() == {"error": "MISSING_USER_ASSERTION"}
    for role in ("RelationshipManager", "Auditor.ReadOnly", "Compliance.Officer", "SecondApprover", "TradeOps.Officer", "HeadTradeOps"):
        assert client.post(path, headers=support.with_user(WORKBENCH, support.user_token(role))).status_code == 403
    for headers in (support.bearer(support.app_token("Svc.Adapters")), support.bearer(support.app_token("Svc.Workflow"))):
        assert client.post(path, headers=headers).status_code == 403
    assert client.post("/pay/instructions/none/manual-release", headers=payments_ops()).status_code == 404


def test_a_released_instruction_or_one_without_an_open_exception_cannot_be_released_manually(cleared, client, adapters):
    ref = client.post("/pay/instructions", json=request(), headers=adapters).json()["submission_ref"]
    assert client.post(f"/pay/instructions/{ref}/manual-release", headers=payments_ops()).json() == {"error": "ALREADY_RELEASED"}
    cleared.db.execute("UPDATE pay.payment_instruction SET status = 'rejected'")
    assert client.post(f"/pay/instructions/{ref}/manual-release", headers=payments_ops()).json() == {"error": "NO_OPEN_EXCEPTION"}


def test_the_manual_release_of_a_g4_payment_still_needs_the_g4_token(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    ref = client.post("/pay/instructions", json=request(), headers=adapters).json()["submission_ref"]
    assert client.post(f"/pay/instructions/{ref}/manual-release", headers=payments_ops()).json() == {"error": "STILL_BLOCKED", "reason_code": "G4_REQUIRED"}
    env.sign_g4(client, workflow)
    assert client.post(f"/pay/instructions/{ref}/manual-release", headers=payments_ops()).status_code == 200


# ---------------------------------------------------------------- console
def test_the_console_serves_instructions_exceptions_and_the_rules_read_only(cleared, client, adapters, blocked):
    wb = support.bearer(WORKBENCH)
    assert client.get("/pay/console/instructions", headers=wb).json()["instructions"][0]["reason_code"] == "OPEN_HOLD"
    assert client.get(f"/pay/console/instructions/{blocked}", headers=wb).json()["status"] == "held"
    assert client.get("/pay/console/exceptions", headers=wb).json()["exceptions"][0]["status"] == "open"
    rules = client.get("/pay/console/rules", headers=wb).json()
    assert rules["g4_limit_usd"] == "100000.00" and rules["fx_label"] == "synthetic, not a market rate" and {r["currency"] for r in rules["fx_units_per_usd"]} == {"USD", "AED", "EUR"}
    assert client.get("/pay/console/instructions/none", headers=wb).status_code == 404
    for method in ("post", "put", "delete", "patch"):
        assert getattr(client, method)("/pay/console/instructions", headers=wb).status_code == 403


def test_console_scope_mode_admits_payments_ops_and_the_auditor_only(cleared):
    env = Env(console_user_scope=True)
    client = env.client()
    paths = ("/pay/console/instructions", "/pay/console/rules", "/pay/exceptions")
    for path in paths:
        assert client.get(path, headers=support.bearer(WORKBENCH)).json() == {"error": "MISSING_USER_ASSERTION"}
        for ok in ("PaymentsOps", "Auditor.ReadOnly"):
            assert client.get(path, headers=support.with_user(WORKBENCH, support.user_token(ok))).status_code == 200
        for no in ("RelationshipManager", "Compliance.Officer", "TradeOps.Officer", "Examiner", "SecondApprover", "HeadTradeOps"):
            assert client.get(path, headers=support.with_user(WORKBENCH, support.user_token(no))).status_code == 403


# ---------------------------------------------------------------- the edge
def concrete(path: str) -> str:
    return path.replace("**", "x").replace("{instruction_id}", "I-1").replace("{ref}", "PRS-1")


def test_every_registered_route_is_deny_by_default(env):
    client = env.client()
    routes = [r for r in env.registry.export() if r["token_type"] != "public"]
    assert len(routes) == 7
    wrong_app_role = support.bearer(support.app_token("Svc.Apim"))
    user = support.bearer(support.user_token("PaymentsOps", aud=support.PLATFORM_CLIENT))
    for r in routes:
        path = concrete(r["path"])
        assert client.request(r["method"], path).status_code == 401, r
        assert client.request(r["method"], path, headers={"Authorization": "Bearer not.a.jwt"}).status_code == 401, r
        assert client.request(r["method"], path, headers=wrong_app_role).status_code == 403, r
        assert client.request(r["method"], path, headers=user).status_code == 403, r
        assert client.request(r["method"], path, headers=support.bearer(support.user_token("PaymentsOps"))).status_code == 401, r


def test_health_is_the_only_anonymous_route_and_touches_nothing(env):
    client = env.client()
    env.db.raw.close()
    assert client.get("/healthz").json() == {"status": "ok"}
    assert [r["path"] for r in env.registry.export() if r["token_type"] == "public"] == ["/healthz"]
    assert env.screening.calls == []


def test_unregistered_routes_and_methods_are_403_even_with_a_valid_role(client, adapters, workflow):
    assert client.get("/pay/secret", headers=adapters).status_code == 403
    assert client.get("/pay/instructions", headers=adapters).status_code == 403             # no list of every instruction for any app caller
    assert client.delete("/pay/instructions/x", headers=adapters).status_code == 403
    assert client.post("/pay/instructions", json=request(), headers=workflow).status_code == 403          # only the adapter layer (the release agent's tool) submits
    assert client.post("/cbs/holds", headers=adapters).status_code == 403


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
        if r["forwarded_user_roles"]:
            resp = client.request(r["method"], concrete(r["path"]), headers=rm_behind_workbench)
            assert resp.status_code == 403 and not find_terms(resp.text, strict_gates=True), r
    scoped_env = Env(console_user_scope=True)
    scoped = scoped_env.client()
    for r in scoped_env.registry.export():
        if r["token_type"] == "public":
            continue
        resp = scoped.request(r["method"], concrete(r["path"]), headers=rm_behind_workbench)
        assert resp.status_code in (401, 403) and not find_terms(resp.text, strict_gates=True), (r, resp.text)


# ---------------------------------------------------------------- the screening client
class _Response:
    def __init__(self, status: int, payload=None, bad_json: bool = False) -> None:
        self.status_code, self._payload, self._bad = status, payload, bad_json

    def json(self):
        if self._bad:
            raise ValueError("not json")
        return self._payload


class _Session:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response, self.error, self.calls = response, error, []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        if self.error:
            raise self.error
        return self.response


def test_the_screening_client_posts_the_final_moment_with_the_platform_token():
    session = _Session(_Response(200, {"status": "complete", "overall_outcome": "clear"}))
    client = HttpFinalScreening("https://scr.invalid/", lambda: {"Authorization": "Bearer t"}, session=session, timeout_seconds=7)
    assert client.rescreen(presentation_ref="PRS-1", run_id="FIN-1", parties=[{"party_ref": "B"}])["overall_outcome"] == "clear"
    call = session.calls[0]
    assert call["url"] == "https://scr.invalid/scr/rescreen" and call["headers"] == {"Authorization": "Bearer t"} and call["timeout"] == 7
    assert call["json"] == {"presentation_ref": "PRS-1", "moment": "final", "run_id": "FIN-1", "subjects": {"parties": [{"party_ref": "B"}]}}


@pytest.mark.parametrize("session", [_Session(_Response(500)), _Session(_Response(403)), _Session(_Response(200, bad_json=True)), _Session(error=TimeoutError("slow"))])
def test_anything_but_a_json_200_is_screening_unavailable(session):
    with pytest.raises(ScreeningUnavailable):
        HttpFinalScreening("https://scr.invalid", lambda: {}, session=session).rescreen(presentation_ref="PRS-1", run_id="FIN-1", parties=[])


# ---------------------------------------------------------------- schema and wiring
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


def test_the_pay_columns_the_repository_writes_exist_in_the_ext_file():
    text = (EXT / "001_bank_systems_support.sql").read_text(encoding="utf-8")
    for column in ("value_date", "request_json", "refusal_detail", "attempt_no", "bank_bic"):
        assert column in text


ENV = {
    "AZURE_CLIENT_ID": str(uuid.uuid4()), "TF_TENANT_ID": str(uuid.uuid4()), "TF_PLATFORM_AUDIENCES": "cid,api://tf-platform-demo", "TF_WORKBENCH_AUDIENCES": "wid,api://tf-workbench-demo",
    "TF_SQL_SERVER": "sql.invalid", "TF_SQL_DATABASE": "sqldb-tfdemo", "TF_KV_URI": "https://kv.invalid", "TF_URL_SCR": "https://scr.invalid", "TF_PLATFORM_SCOPE": "api://tf-platform-demo/.default",
}


def test_production_app_builds_from_the_environment_and_serves_healthz_without_any_downstream_call(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    client = TestClient(create_production_app())
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.post("/pay/instructions", json={}).status_code == 401
    assert PaymentHubConfig.from_env().screening_url == "https://scr.invalid"


@pytest.mark.parametrize("missing", ["TF_KV_URI", "TF_URL_SCR", "TF_PLATFORM_SCOPE", "TF_SQL_SERVER", "TF_TENANT_ID", "TF_PLATFORM_AUDIENCES"])
def test_a_missing_setting_stops_the_service_at_start_instead_of_running_unauthenticated(monkeypatch, missing):
    for k, v in ENV.items():
        if k != missing:
            monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing, raising=False)
    with pytest.raises((ConfigError, ValueError)):
        create_production_app()
