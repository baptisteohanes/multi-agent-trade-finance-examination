"""Refusal intake (RJ-9, RJ-11, RJ-12): the G1 ``notice`` token is verified here, the signer set is rebuilt from the ledger, the schema is an allow-list, the content filter stops
restricted terms, the intake is idempotent (409 on a different body) and its fault modes are driven by stored settings."""

from __future__ import annotations

import copy
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import support
from refusal_support import G1_OID, intake, package, refusal_token, restricted_terms
from sim_trade_finance import refusal
from sim_trade_finance.db import iso, to_dt
from tfdemo_common.tipping_off import find_terms


def nonces(env):
    return env.db.execute("SELECT COUNT(*) FROM tfs.used_nonce")[0][0]


def packages(env):
    return env.db.execute("SELECT COUNT(*) FROM tfs.refusal_package")[0][0]


def test_a_valid_package_with_a_g1_notice_token_is_accepted_and_acknowledged(env, client, workflow):
    pkg = package()
    token, claims = refusal_token(env, pkg)
    r = intake(client, workflow, pkg, token)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "accepted" and body["package_id"] == "RF-1" and body["presentation_ref"] == "PRS-1" and body["received_at"] == "2027-01-15T08:00:00Z"
    assert len(body["ack"]["ack_sha256"]) == 64 and body["ack"]["ack_id"]
    assert env.db.execute("SELECT body_sha256, g1_token_id, status FROM tfs.refusal_package") == [(refusal.digest(pkg), claims["jti"], "received")]
    assert nonces(env) == 1 and env.db.execute("SELECT gate FROM tfs.used_nonce") == [("G1",)]


def test_the_status_route_returns_the_acknowledgement_and_no_issuance_yet(env, client, workflow):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    status = client.get("/tf/refusal-packages/RF-1", headers=workflow).json()
    assert status["status"] == "received" and status["issuance"] is None and status["ack"]["ack_sha256"]
    assert not find_terms(client.get("/tf/refusal-packages/RF-1", headers=workflow).text, strict_gates=True)         # nothing the relationship manager must not learn
    assert client.get("/tf/refusal-packages/NOPE", headers=workflow).json() == {"error": "PACKAGE_NOT_FOUND"}


def test_the_same_package_again_is_a_duplicate_with_the_same_acknowledgement(env, client, workflow):
    pkg = package()
    token, _ = refusal_token(env, pkg)
    first = intake(client, workflow, pkg, token).json()
    again = intake(client, workflow, pkg, token)
    assert again.status_code == 200 and again.json()["status"] == "duplicate" and again.json()["ack"] == first["ack"]
    assert packages(env) == 1 and nonces(env) == 1


def test_a_different_body_for_the_same_presentation_is_409(env, client, workflow):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    other = package(description="A different discrepancy text")
    other_token, _ = refusal_token(env, other, ledger=False)
    r = intake(client, workflow, other, other_token)
    assert r.status_code == 409 and r.json() == {"error": "BODY_CONFLICT"} and packages(env) == 1
    reused_id = package(presentation_ref="PRS-2", refusal_id="RF-1")
    assert intake(client, workflow, reused_id, refusal_token(env, reused_id, ref="PRS-2")[0]).status_code == 409


@pytest.mark.parametrize("label, kwargs, code", [
    ("evidence of another package", {"evidence": "e" * 64}, "EVIDENCE_MISMATCH"),
    ("wrong audience", {"aud": "workflow"}, "AUDIENCE_MISMATCH"),
    ("payment audience", {"aud": "payment"}, "AUDIENCE_MISMATCH"),
    ("wrong role", {"role": "ShariaBoard"}, "ROLE_MISMATCH"),
    ("expired", {"exp_in": -5}, "EXPIRED"),
    ("another presentation", {"token_ref": "PRS-9"}, "PRESENTATION_MISMATCH"),
    ("wrong gate", {"gate": "G2", "aud": "notice"}, "GATE_MISMATCH"),
    ("signed with another key", {"key": support.OTHER_APPROVAL_KEY}, "BAD_SIGNATURE"),
])
def test_a_token_that_fails_any_check_rejects_the_package_and_stores_nothing(env, client, workflow, label, kwargs, code):
    pkg = package()
    kwargs = dict(kwargs)
    ledger = "key" not in kwargs
    token, _ = refusal_token(env, pkg, ledger=ledger, **kwargs)
    r = intake(client, workflow, pkg, token)
    assert r.status_code == 422 and r.json() == {"status": "rejected", "reason_code": code}, label
    assert packages(env) == 0 and nonces(env) == 0


def test_a_token_that_is_not_in_the_ledger_rejects_the_package(env, client, workflow):
    pkg = package()
    token, _ = refusal_token(env, pkg, ledger=False)
    assert intake(client, workflow, pkg, token).json() == {"status": "rejected", "reason_code": "TOKEN_NOT_IN_LEDGER"}


def test_rj12_the_editor_of_a_finding_cannot_be_the_approver(env, client, workflow):
    pkg = package()
    token, _ = refusal_token(env, pkg, oid=G1_OID)
    r = intake(client, workflow, pkg, token, editors=[str(uuid.uuid4()), G1_OID])
    assert r.status_code == 422 and r.json() == {"status": "rejected", "reason_code": "SELF_APPROVAL"} and packages(env) == 0 and nonces(env) == 0
    assert intake(client, workflow, pkg, token, editors=[str(uuid.uuid4())]).status_code == 201                 # the examination team lead approves: both identities are recorded elsewhere


def test_a_replayed_nonce_is_rejected_by_the_intake(env, client, workflow):
    pkg = package()
    token, _ = refusal_token(env, pkg)
    assert intake(client, workflow, pkg, token).status_code == 201
    env.db.execute("DELETE FROM tfs.refusal_package")
    env.db.execute("DELETE FROM tfs.refusal_ack")
    r = intake(client, workflow, pkg, token)
    assert r.status_code == 422 and r.json() == {"status": "rejected", "reason_code": "NONCE_USED"}


def test_the_signer_set_is_rebuilt_from_verified_tokens_a_forged_ledger_row_fails_closed(env, client, workflow):
    pkg = package()
    token, _ = refusal_token(env, pkg)
    forged, forged_claims = support.approval_token("G2", "PRS-1", "2" * 64, key=support.OTHER_APPROVAL_KEY)
    env.db.ledger(forged, forged_claims)
    assert intake(client, workflow, pkg, token).json() == {"status": "rejected", "reason_code": "LEDGER_TOKEN_INVALID"} and packages(env) == 0


# ---------------------------------------------------------------- schema and content filter
@pytest.mark.parametrize("mutate, code", [
    (lambda p: p.update(screening_result="potential_match"), "FORBIDDEN_FIELD"),
    (lambda p: p.update(hold_ref="H-1"), "FORBIDDEN_FIELD"),
    (lambda p: p.update(memo="Board memo"), "FORBIDDEN_FIELD"),
    (lambda p: p.update(agent_id="tf-examination"), "FORBIDDEN_FIELD"),
    (lambda p: p.update(alert_ref="A-1"), "FORBIDDEN_FIELD"),
    (lambda p: p["discrepancies"][0].update(run_id="SR-1"), "FORBIDDEN_FIELD"),
    (lambda p: p.update(note="extra"), "UNKNOWN_FIELD"),
    (lambda p: p["discrepancies"][0].update(severity="high"), "UNKNOWN_FIELD"),
    (lambda p: p.pop("issue_by"), "INVALID_PACKAGE"),
    (lambda p: p.update(discrepancies=[]), "INVALID_PACKAGE"),
    (lambda p: p.update(document_disposition="shredded"), "INVALID_PACKAGE"),
    (lambda p: p.update(issue_by="not a date"), "INVALID_PACKAGE"),
    (lambda p: p.update(schema_version="v0"), "INVALID_PACKAGE"),
    (lambda p: p["discrepancies"][0].update(description=""), "INVALID_PACKAGE"),
    (lambda p: p["discrepancies"][0].update(description="x" * 1001), "INVALID_PACKAGE"),
    (lambda p: p.update(presentation_ref="PRS 1!"), "INVALID_PACKAGE"),
])
def test_the_package_schema_is_an_allow_list(env, client, workflow, mutate, code):
    pkg = package()
    mutate(pkg)
    r = intake(client, workflow, pkg, "x" * 30)
    assert r.status_code == 422 and r.json() == {"status": "rejected", "reason_code": code}
    assert packages(env) == 0 and nonces(env) == 0


@pytest.mark.parametrize("term", restricted_terms())
def test_rj11_a_restricted_term_anywhere_in_the_package_stops_it_and_nothing_is_redacted(env, client, workflow, term):
    pkg = package(description=f"Invoice total differs; {term} noted")
    token, _ = refusal_token(env, pkg)
    r = intake(client, workflow, pkg, token)
    assert r.status_code == 422 and r.json() == {"status": "rejected", "reason_code": "RESTRICTED_CONTENT"} and packages(env) == 0 and nonces(env) == 0


def test_a_restricted_term_in_another_field_is_found_too(env, client, workflow):
    for field, value in (("clause", "UCP 600 Art. 14 (compliance)"), ("document_ref", "sanctions-doc"), ("category", "investigation")):
        pkg = package()
        pkg["discrepancies"][0][field] = value
        assert intake(client, workflow, pkg, "x" * 30).json()["reason_code"] == "RESTRICTED_CONTENT", field


def test_the_digest_binds_the_exact_package_and_ignores_key_order(env):
    a = package()
    b = dict(reversed(list(copy.deepcopy(a).items())))
    assert refusal.digest(a) == refusal.digest(b)
    c = copy.deepcopy(a)
    c["discrepancies"][0]["description"] += "."
    assert refusal.digest(a) != refusal.digest(c)


# ---------------------------------------------------------------- issuance
def test_issuance_is_recorded_idempotently_and_a_different_record_is_409(env, client, workflow):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    rec = {"issued_at": "2027-01-18T10:30:00Z", "bank_ref": "REF-2027-001"}
    r = client.post("/tf/refusal-packages/RF-1/issuance", json=rec, headers=workflow)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "issued" and body["issuance"]["bank_ref"] == "REF-2027-001" and body["issuance"]["issued_at"] == "2027-01-18T10:30:00Z" and body["issuance"]["cannot_issue"] is False
    assert body["ack"]["ack_sha256"] and client.post("/tf/refusal-packages/RF-1/issuance", json=rec, headers=workflow).json() == body
    assert client.post("/tf/refusal-packages/RF-1/issuance", json=dict(rec, bank_ref="REF-OTHER"), headers=workflow).json() == {"error": "ISSUANCE_CONFLICT"}
    assert client.post("/tf/refusal-packages/RF-1/issuance", json={"cannot_issue": True}, headers=workflow).status_code == 409
    assert client.get("/tf/refusal-packages/RF-1", headers=workflow).json()["issuance"]["bank_ref"] == "REF-2027-001"


def test_cannot_issue_is_a_recorded_outcome_of_its_own(env, client, workflow):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    body = client.post("/tf/refusal-packages/RF-1/issuance", json={"cannot_issue": True}, headers=workflow).json()
    assert body["status"] == "cannot_issue" and body["issuance"] == {"issued_at": None, "bank_ref": None, "cannot_issue": True, "recorded_at": "2027-01-15T08:00:00Z"}


def _workflow_issued_at(runner_value: str) -> str:
    """The exact normalisation of the workflow event API (``tf_workflow/api/events.py`` ``_issuance``): ``datetime.isoformat()`` of the parsed instant, so ``+00:00`` and microseconds, never ``Z``."""
    issued = datetime.fromisoformat(runner_value.replace("Z", "+00:00"))
    return (issued if issued.tzinfo else issued.replace(tzinfo=timezone.utc)).isoformat()


@pytest.mark.parametrize("issued_at", ["2027-01-18T10:30:00Z", "2027-01-18T10:30:00.000000+00:00", "2027-01-18T14:30:00+04:00", "2027-01-18T05:30:00-05:00", "2027-01-18T10:30:00.000Z", "2027-01-18T10:30:00"])
def test_issuance_accepts_any_iso_instant_and_stores_utc(env, client, workflow, issued_at):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    r = client.post("/tf/refusal-packages/RF-1/issuance", json={"issued_at": issued_at, "bank_ref": "REF-2027-001"}, headers=workflow)
    assert r.status_code == 200 and r.json()["status"] == "issued" and r.json()["issuance"]["issued_at"] == "2027-01-18T10:30:00Z"
    assert env.db.execute("SELECT issued_at FROM tfs.refusal_ack WHERE issued_at IS NOT NULL") == [("2027-01-18 10:30:00.000000",)]


def test_the_same_instant_in_another_textual_form_is_a_duplicate_not_a_conflict(env, client, workflow):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    first = client.post("/tf/refusal-packages/RF-1/issuance", json={"issued_at": "2027-01-18T10:30:00Z", "bank_ref": "REF-1"}, headers=workflow)
    for form in ("2027-01-18T10:30:00.000000+00:00", "2027-01-18T14:30:00+04:00"):
        again = client.post("/tf/refusal-packages/RF-1/issuance", json={"issued_at": form, "bank_ref": "REF-1"}, headers=workflow)
        assert again.status_code == 200 and again.json() == first.json()
    other = client.post("/tf/refusal-packages/RF-1/issuance", json={"issued_at": "2027-01-18T10:30:01+00:00", "bank_ref": "REF-1"}, headers=workflow)
    assert other.status_code == 409 and other.json() == {"error": "ISSUANCE_CONFLICT"}
    assert env.db.execute("SELECT COUNT(*) FROM tfs.refusal_ack WHERE issued_at IS NOT NULL") == [(1,)]


def test_contract_the_workflow_issuance_event_payload_is_accepted_as_a_first_record_and_repeats_are_idempotent(env, client, workflow):
    """RJ-12 live defect: the workflow sent ``2026-11-26T15:11:19.316000+00:00`` and every attempt was 422 (nothing stored); the first accepted attempt must record and the next ones be duplicates."""
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    sent = _workflow_issued_at("2026-11-26T15:11:19.316Z")
    assert sent == "2026-11-26T15:11:19.316000+00:00"
    rec = {"issued_at": sent, "bank_ref": "BNK-61126-B1A67E"}
    assert client.get("/tf/refusal-packages/RF-1", headers=workflow).json()["issuance"] is None
    first = client.post("/tf/refusal-packages/RF-1/issuance", json=rec, headers=workflow)
    assert first.status_code == 200 and first.json()["status"] == "issued" and first.json()["issuance"]["issued_at"] == "2026-11-26T15:11:19.316000Z"
    assert client.post("/tf/refusal-packages/RF-1/issuance", json=rec, headers=workflow).json() == first.json()
    assert env.db.execute("SELECT COUNT(*) FROM tfs.refusal_ack WHERE issued_at IS NOT NULL") == [(1,)]


def test_a_refused_issuance_stores_nothing(env, client, workflow):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    before = env.db.execute("SELECT COUNT(*) FROM tfs.refusal_ack")
    for bad in ("2027-01-18", "garbage", "2027-01-18T10:30", "2027-01-18T10:30:00+4", "2027-01-18T10:30:00+25:00"):
        assert client.post("/tf/refusal-packages/RF-1/issuance", json={"issued_at": bad, "bank_ref": "REF-1"}, headers=workflow).status_code == 422
    assert env.db.execute("SELECT COUNT(*) FROM tfs.refusal_ack") == before
    assert client.get("/tf/refusal-packages/RF-1", headers=workflow).json()["status"] == "received"


def test_to_dt_normalises_every_form_to_utc_and_refuses_date_only():
    expected = datetime(2027, 1, 18, 10, 30, tzinfo=timezone.utc)
    for text in ("2027-01-18T10:30:00Z", "2027-01-18T10:30:00+00:00", "2027-01-18T14:30:00+04:00", "2027-01-18 10:30:00", "2027-01-18T10:30:00", " 2027-01-18T10:30:00Z "):
        assert to_dt(text) == expected and to_dt(text).utcoffset() == timedelta(0)
    assert to_dt("2027-01-18T10:30:00.123456+00:00") == expected.replace(microsecond=123456)
    assert to_dt("2027-01-18 10:30:00.5") == expected.replace(microsecond=500000)            # stored datetime2 text
    assert to_dt(datetime(2027, 1, 18, 10, 30)) == expected and to_dt(datetime(2027, 1, 18, 14, 30, tzinfo=timezone(timedelta(hours=4)))) == expected
    assert to_dt(None) is None and iso("2027-01-18T14:30:00+04:00") == "2027-01-18T10:30:00Z"
    for bad in ("2027-01-18", "", "garbage", "2027-01-18T10:30", "2027-01-18T10:30:00.1234567Z", "2027-13-18T10:30:00Z", "2027-01-18T10:30:00+4"):
        with pytest.raises(ValueError, match="unrecognised instant"):
            to_dt(bad)


@pytest.mark.parametrize("record", [{}, {"issued_at": "2027-01-18T10:30:00Z"}, {"bank_ref": "REF-1"}, {"cannot_issue": True, "bank_ref": "REF-1"}, {"issued_at": "garbage", "bank_ref": "REF-1"}, {"issued_at": "2027-01-18", "bank_ref": "REF-1"},
                                    {"issued_at": "2027-01-18T10:30:00Z", "bank_ref": "bad ref!"}, {"issued_at": "2027-01-18T10:30:00Z", "bank_ref": "REF-1", "extra": 1}])
def test_an_incomplete_or_contradictory_issuance_record_is_refused(env, client, workflow, record):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    assert client.post("/tf/refusal-packages/RF-1/issuance", json=record, headers=workflow).status_code == 422
    assert client.get("/tf/refusal-packages/RF-1", headers=workflow).json()["status"] == "received"


def test_the_bank_reference_passes_the_content_filter_and_an_unknown_package_is_404(env, client, workflow):
    pkg = package()
    intake(client, workflow, pkg, refusal_token(env, pkg)[0])
    assert client.post("/tf/refusal-packages/RF-1/issuance", json={"issued_at": "2027-01-18T10:30:00Z", "bank_ref": "SANCTIONS-1"}, headers=workflow).json() == {"error": "RESTRICTED_CONTENT"}
    assert client.post("/tf/refusal-packages/NOPE/issuance", json={"cannot_issue": True}, headers=workflow).status_code == 404


# ---------------------------------------------------------------- simulator fault modes (RJ-11)
def set_fault(env, mode, first_n=None):
    env.db.execute("DELETE FROM dir.app_setting WHERE setting_key LIKE 'SIM_TF_REFUSAL_FAULT%'")
    env.db.insert("dir.app_setting", setting_key="SIM_TF_REFUSAL_FAULT", setting_value=mode)
    if first_n is not None:
        env.db.insert("dir.app_setting", setting_key="SIM_TF_REFUSAL_FAULT_FIRST_N", setting_value=str(first_n))


def test_a_stored_5xx_mode_answers_503_without_any_side_effect(env, client, workflow):
    set_fault(env, "http_5xx")
    pkg = package()
    token, _ = refusal_token(env, pkg)
    for _ in range(3):
        r = intake(client, workflow, pkg, token)
        assert r.status_code == 503 and r.json() == {"error": "SIMULATED_FAULT"}
    assert packages(env) == 0 and nonces(env) == 0
    assert client.get("/tf/console/settings", headers=support.bearer(support.app_token("Svc.Workbench"))).json()["fault_calls_served"] == 3


def test_the_first_n_calls_fail_then_a_retry_succeeds(env, client, workflow):
    set_fault(env, "http_5xx", first_n=2)
    pkg = package()
    token, _ = refusal_token(env, pkg)
    assert [intake(client, workflow, pkg, token).status_code for _ in range(3)] == [503, 503, 201]
    assert packages(env) == 1


def test_a_stored_rejected_mode_answers_rejected_and_a_cleared_mode_works_again(env, client, workflow):
    set_fault(env, "rejected")
    pkg = package()
    token, _ = refusal_token(env, pkg)
    r = intake(client, workflow, pkg, token)
    assert r.status_code == 422 and r.json() == {"status": "rejected", "reason_code": "SIMULATED_REJECTION"} and packages(env) == 0
    set_fault(env, "none")
    assert intake(client, workflow, pkg, token).status_code == 201


def test_an_unknown_fault_value_is_no_fault(env, client, workflow):
    set_fault(env, "explode")
    pkg = package()
    assert intake(client, workflow, pkg, refusal_token(env, pkg)[0]).status_code == 201


def test_only_the_workflow_calls_the_intake(env, client, adapters):
    pkg = package()
    token, _ = refusal_token(env, pkg)
    assert intake(client, adapters, pkg, token).status_code == 403
    assert intake(client, support.bearer(support.app_token("Svc.Workbench")), pkg, token).status_code == 403
    assert client.get("/tf/refusal-packages/RF-1", headers=adapters).status_code == 403
