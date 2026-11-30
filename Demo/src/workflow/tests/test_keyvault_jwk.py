"""The workflow verifies approval tokens with the Key Vault public key read through the SDK's real types (HP-1 diagnosis: every live G1 event was refused ``403 UNKNOWN_KID``
because ``str(KeyType.ec)`` is ``'KeyType.ec'``). Every refused event and every refused evidence-token check is logged with its code (never the token)."""

from __future__ import annotations

import json
import logging

from azure.keyvault.keys import KeyCurveName

from flow_world import APPROVAL_KEY, REF, FlowWorld, Plan, run_case
from kv_double import sdk_key_provider
from support import headers
from tf_workflow.api.service import WorkflowApi


def _world_with_rj1_script(**kw) -> FlowWorld:
    from flow_world import examination_output, extraction_output, finding, screening_output, supervisor_output

    w = FlowWorld(keys=sdk_key_provider(APPROVAL_KEY, **kw))
    w.seed_case(on_board="2026-10-22")
    w.runner.script = {"tf-extraction": [extraction_output(w)], "tf-examination": [examination_output(w, [finding(w)])], "tf-screening": [screening_output(w)],
                       "tf-supervisor": [supervisor_output(w) for _ in range(8)]}
    return w


def test_a_g1_decision_event_is_accepted_with_an_sdk_jsonwebkey_with_enum_kty_and_crv():
    w = _world_with_rj1_script()
    sim, result, driver = run_case(w, Plan(findings={"F-01": ("accept", "examiner")}, g1=("refuse", "examiner"), issuance={"issued_at": "2026-11-23T09:00:00Z", "bank_ref": "REF-778"}))
    assert driver.errors == [] and result["outcome"] == "REFUSED"
    assert w.sql.q("SELECT count(*) FROM used_nonce") == [(1,)]


def _awaiting_g1(**kw):
    w = _world_with_rj1_script(**kw)
    run_case(w, Plan(findings={"F-01": ("edit", "examiner")}, g1=None))
    assert w.state() == "AWAITING_DECISIONS"
    return w, w.sign(REF, "G1", "refuse", "examlead")


def _event_api(w: FlowWorld) -> WorkflowApi:
    return WorkflowApi(w.authenticator, w.repo, w.ks, events=w.event_service)


def test_a_refused_event_is_logged_with_its_code_and_never_the_token(caplog):
    w, token = _awaiting_g1(crv=KeyCurveName.p_384)                      # the Key Vault key is not P-256: the verifier answers UNKNOWN_KID
    jws = w.sql.q("SELECT token_jws FROM approval_token WHERE token_id = ?", (token,))[0][0]
    with caplog.at_level(logging.INFO):
        r = _event_api(w).handle("POST", f"/api/presentations/{REF}/events/g1_decision", headers("Svc.Workbench"), json.dumps({"token_id": token}).encode())
    assert r.status == 403 and r.body == {"error": "UNKNOWN_KID"}
    refused = [rec for rec in caplog.records if rec.getMessage() == "event_refused"]
    assert len(refused) == 1 and refused[0].levelno == logging.WARNING
    assert refused[0].fields == {"route": "/api/presentations/{ref}/events/{event}", "presentation_ref": REF, "event_name": "g1_decision", "status": 403, "code": "UNKNOWN_KID"}
    assert jws not in caplog.text and "eyJ" not in caplog.text


def test_every_event_refusal_is_logged_not_only_the_key_failures(caplog):
    w = _world_with_rj1_script()
    run_case(w, Plan(findings={"F-01": ("edit", "examiner")}, g1=None))
    with caplog.at_level(logging.INFO):
        r = _event_api(w).handle("POST", f"/api/presentations/{REF}/events/g1_decision", headers("Svc.Workbench"), json.dumps({"token_id": "5a0e7c5e-0c1c-4a5e-9a8f-3f5a7a1e0001"}).encode())
    assert r.status == 404 and r.body == {"error": "TOKEN_UNKNOWN"}
    assert [rec.fields["code"] for rec in caplog.records if rec.getMessage() == "event_refused"] == ["TOKEN_UNKNOWN"]


def test_a_refused_evidence_token_check_is_logged_with_its_code(caplog):
    w, token = _awaiting_g1(crv=KeyCurveName.p_384)
    with caplog.at_level(logging.INFO):
        assert w.facts.token_valid(token, REF) is False
    checks = [rec for rec in caplog.records if rec.getMessage() == "token_check_refused"]
    assert len(checks) == 1 and checks[0].fields == {"presentation_ref": REF, "check": "evidence_token", "code": "UNKNOWN_KID"}


def test_an_evidence_token_verifies_with_an_sdk_jsonwebkey():
    w, token = _awaiting_g1()
    assert w.facts.token_valid(token, REF) is True
