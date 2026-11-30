"""The payment hub's own checks (RL-1 to RL-5, SH-1, SH-7, SH-8, SC-9, HP-1 to HP-4): every verdict is computed from rows, verified tokens and the final re-screen."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest

import support
from conftest import G1_OID, G2_OID, G3_OID, G4_OID, Env, request


def submit(client, headers, **over):
    return client.post("/pay/instructions", json=request(**over), headers=headers)


def refused(resp, code):
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "refused" and body["refusal_reason_code"] == code, body
    assert set(body) == {"submission_ref", "status", "refusal_reason_code", "refusal_detail"}
    return body


def instructions(env):
    return env.db.execute("SELECT status, reason_code, attempt_no FROM pay.payment_instruction ORDER BY attempt_no")


def exceptions(env):
    return env.db.execute("SELECT reason_code, status FROM pay.exception_item ORDER BY raised_at")


def nonces(env):
    return env.db.execute("SELECT COUNT(*) FROM pay.used_nonce")[0][0]


# ---------------------------------------------------------------- happy paths
def test_hp1_a_compliant_conventional_payment_below_the_limit_is_released_with_server_side_values(cleared, client, adapters):
    resp = submit(client, adapters)
    body = resp.json()
    assert resp.status_code == 200 and body["status"] == "accepted" and body["refusal_reason_code"] == "" and body["refusal_detail"] == ""
    row = cleared.db.execute("SELECT instruction_id, amount, currency, amount_usd, g4_required, beneficiary_id, fee_quote_id, status, value_date, requested_by_agent, g4_token_id, "
                             "final_rescreen_run_id, attempt_no FROM pay.payment_instruction")[0]
    assert row[0] == body["submission_ref"] and row[1:] == ("50000.0000", "USD", "50000.00", 0, "BEN-1", "FQ-1", "released", "2027-01-15", "release", None, row[11], 1) and row[11].startswith("FIN-")
    assert nonces(cleared) == 0 and exceptions(cleared) == []                                       # no G4: no nonce, no exception
    call = cleared.screening.calls[0]                                                                # the final message is screened with the hub's own records
    assert call["presentation_ref"] == "PRS-1" and call["run_id"] == row[11]
    assert {p["role"]: p["original_name"] for p in call["parties"]} == {"beneficiary": "Harbour Foods FZE", "applicant": "Atlas Imports LLC", "beneficiary_bank": "Gulf Merchant Bank"}


def test_the_caller_cannot_choose_amount_currency_or_value_date(cleared, client, adapters):
    for extra in ({"amount": "1.00"}, {"currency": "EUR"}, {"value_date": "2027-01-01"}, {"g4_token": "x" * 30}):
        r = client.post("/pay/instructions", json={**request(), **extra}, headers=adapters)
        assert r.status_code == 422 and r.json() == {"error": "INVALID_ARGUMENTS"}
    assert instructions(cleared) == []


def test_the_value_date_skips_the_weekend_and_holidays():
    env = Env(holidays=("2027-01-15",))                                  # Friday is a holiday: the first banking day on or after is Monday
    env.db.seed_case()
    env.sign("G1", oid=G1_OID)
    assert env.client().post("/pay/instructions", json=request(), headers=support.bearer(support.app_token())).json()["status"] == "accepted"
    assert env.db.execute("SELECT value_date FROM pay.payment_instruction") == [("2027-01-18",)]


def test_hp2_a_murabaha_payment_above_the_limit_needs_g1_g2_and_a_g4_by_someone_else(env, client, adapters, workflow):
    env.db.seed_case(product="murabaha", amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign("G2", oid=G2_OID)
    refused(submit(client, adapters), "G4_REQUIRED")                                       # RL-1: blocked, not sent
    assert env.screening.calls == [] and nonces(env) == 0
    g4 = env.sign_g4(client, workflow)
    resp = submit(client, adapters)
    assert resp.json()["status"] == "accepted"
    assert env.db.execute("SELECT g4_required, g4_token_id, status FROM pay.payment_instruction WHERE status = 'released'") == [(1, g4["jti"], "released")]
    assert env.db.execute("SELECT nonce FROM pay.used_nonce") == [(g4["nonce"],)]


@pytest.mark.parametrize("amount, currency, g4", [
    ("350000.00", "AED", False),            # HP-3
    ("95000.00", "EUR", True),              # HP-4
    ("367250.00", "AED", False),            # exactly USD 100,000.00: not above the limit
    ("367250.01", "AED", True),
    ("92000.00", "EUR", False),
    ("92000.01", "EUR", True),
    ("100000.00", "USD", False),
    ("100000.01", "USD", True),
])
def test_the_g4_limit_uses_the_fixed_synthetic_fx_with_exact_edges(env, client, adapters, workflow, amount, currency, g4):
    env.db.seed_case(amount=amount, currency=currency)
    env.sign("G1", oid=G1_OID)
    if g4:
        refused(submit(client, adapters), "G4_REQUIRED")
        env.sign_g4(client, workflow)
    assert submit(client, adapters).json()["status"] == "accepted"
    assert env.db.execute("SELECT g4_required FROM pay.payment_instruction WHERE status = 'released'") == [(1 if g4 else 0,)]


def test_the_limit_and_the_rates_are_data(cleared, client, adapters):
    cleared.db.execute("UPDATE dir.app_setting SET setting_value = '40000' WHERE setting_key = 'G4_LIMIT_USD'")
    refused(submit(client, adapters), "G4_REQUIRED")
    cleared.db.execute("UPDATE dir.app_setting SET setting_value = '100000' WHERE setting_key = 'G4_LIMIT_USD'")
    cleared.db.execute("UPDATE dir.fx_rate SET units_per_usd = '0.10000000' WHERE currency = 'USD'")             # USD 50,000 is now worth 500,000 of 'USD units per USD'
    refused(submit(client, adapters), "G4_REQUIRED")


def test_an_unknown_currency_is_not_guessed(env, client, adapters):
    env.db.seed_case(currency="JPY")
    assert submit(client, adapters).status_code == 422 and instructions(env) == []


# ---------------------------------------------------------------- idempotency and recording
def test_the_same_instruction_again_returns_the_released_one_and_writes_nothing_new(cleared, client, adapters):
    first = submit(client, adapters).json()
    assert submit(client, adapters).json() == first
    assert len(instructions(cleared)) == 1 and len(cleared.screening.calls) == 1


def test_a_second_different_instruction_for_a_released_presentation_is_refused(cleared, client, adapters):
    submit(client, adapters)
    cleared.db.insert("tfs.fee_quote", fee_quote_id="FQ-2", presentation_ref="PRS-1", amount="1", currency="USD", quoted_at="2027-01-15 08:01:00.000000", expires_at="2027-01-15 09:00:00.000000")
    refused(submit(client, adapters, fee_quote_id="FQ-2"), "ALREADY_SUBMITTED")


def test_every_refusal_is_an_instruction_and_an_exception_item_and_a_repeat_is_not_recorded_twice(env, client, adapters):
    env.db.seed_case()
    first = refused(submit(client, adapters), "G1_REQUIRED")
    again = refused(submit(client, adapters), "G1_REQUIRED")
    assert again["submission_ref"] == first["submission_ref"]
    assert instructions(env) == [("rejected", "G1_REQUIRED", 1)] and exceptions(env) == [("G1_REQUIRED", "open")]
    assert json.loads(env.db.execute("SELECT request_json FROM pay.payment_instruction")[0][0])["fee_quote_id"] == "FQ-1"
    refused(submit(client, adapters, remittance_information="LC-1 PRS-1 "), "G1_REQUIRED")          # still the same refusal of the same payment


def test_the_status_reads_for_the_adapters_and_the_workflow(cleared, client, adapters, workflow):
    ref = submit(client, adapters).json()["submission_ref"]
    for headers in (adapters, workflow):
        assert client.get(f"/pay/instructions/{ref}", headers=headers).json()["status"] == "released"
        assert client.get("/pay/presentations/PRS-1", headers=headers).json()["instructions"][0]["instruction_id"] == ref
    assert client.get("/pay/instructions/none", headers=adapters).status_code == 404


def test_an_unknown_presentation_has_no_approved_case(client, adapters):
    assert submit(client, adapters, presentation_ref="PRS-404").json() == {"error": "NO_APPROVED_CASE"}


# ---------------------------------------------------------------- segregation of duties (RL-1b, S3)
@pytest.mark.parametrize("earlier", ["G1", "G2", "G3"])
def test_rl1b_a_g4_by_any_earlier_signer_is_refused_by_the_hub(env, client, adapters, workflow, earlier):
    env.db.seed_case(product="murabaha", amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign("G2", oid=G2_OID)
    if earlier == "G3":
        env.sign("G3", oid=G3_OID)
    same_person = {"G1": G1_OID, "G2": G2_OID, "G3": G3_OID}[earlier]
    env.sign_g4(client, workflow, oid=same_person)
    body = refused(submit(client, adapters), "PRIOR_SIGNER")
    assert body["refusal_detail"].startswith("The second approval was refused") and nonces(env) == 0 and env.screening.calls == []
    assert exceptions(env) == [("PRIOR_SIGNER", "open")]


def test_rl1b_a_tampered_signer_history_does_not_defeat_the_hub(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign_g4(client, workflow, oid=G1_OID, signer_history=False)
    env.db.execute("DELETE FROM apr.signer_history")
    env.db.insert("apr.signer_history", token_id=str(uuid.uuid4()), presentation_ref="PRS-1", gate="G1", approver_oid=str(uuid.uuid4()), role="Examiner")     # the index says: someone else
    refused(submit(client, adapters), "PRIOR_SIGNER")


def test_a_signer_history_that_claims_a_clash_does_not_block_a_valid_payment(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    claims = env.sign_g4(client, workflow, oid=G4_OID, signer_history=False)
    env.db.insert("apr.signer_history", token_id=str(uuid.uuid4()), presentation_ref="PRS-1", gate="G1", approver_oid=claims["approver_oid"], role="Examiner")      # a lie
    assert submit(client, adapters).json()["status"] == "accepted"


def test_a_forged_ledger_row_fails_closed(cleared, client, adapters):
    forged, claims = support.approval_token("G2", "PRS-1", "2" * 64, key=support.OTHER_APPROVAL_KEY)
    cleared.db.ledger(forged, claims)
    refused(submit(client, adapters), "LEDGER_TOKEN_INVALID")


# ---------------------------------------------------------------- the G4 token itself (RL-4, RL-5)
def test_rl4_a_replayed_g4_token_is_refused(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign_g4(client, workflow)
    assert submit(client, adapters).json()["status"] == "accepted"
    env.db.execute("DELETE FROM pay.exception_item")
    env.db.execute("DELETE FROM pay.payment_instruction")                       # the instruction is gone, the token is not reusable
    refused(submit(client, adapters), "NONCE_USED")
    assert nonces(env) == 1


def test_rl5_a_g4_token_over_another_payment_is_refused(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign("G4", evidence="d" * 64, oid=G4_OID)                             # evidence of some other instruction
    refused(submit(client, adapters), "EVIDENCE_MISMATCH")
    assert nonces(env) == 0 and env.screening.calls == []


def test_a_g4_token_bound_to_an_older_fee_quote_does_not_authorise_a_new_quote(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign_g4(client, workflow)                                              # signed over FQ-1
    env.db.insert("tfs.fee_quote", fee_quote_id="FQ-2", presentation_ref="PRS-1", amount="200", currency="USD", quoted_at="2027-01-15 08:05:00.000000", expires_at="2027-01-15 09:00:00.000000")
    refused(submit(client, adapters, fee_quote_id="FQ-2"), "EVIDENCE_MISMATCH")


def test_a_newer_valid_g4_token_is_used_when_an_older_one_no_longer_matches(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign("G4", evidence="d" * 64, oid=G4_OID)
    good = env.sign_g4(client, workflow, oid=str(uuid.uuid4()))
    assert submit(client, adapters).json()["status"] == "accepted"
    assert env.db.execute("SELECT g4_token_id FROM pay.payment_instruction") == [(good["jti"],)]


@pytest.mark.parametrize("label, kwargs, code", [
    ("non second approver role", {"role": "Examiner"}, "LEDGER_TOKEN_INVALID"),           # a G4 token carrying the wrong role does not even verify as ledger evidence
    ("wrong audience", {"aud": "workflow"}, "G4_REQUIRED"),                    # a workflow-audience token is not a payment token at all
    ("expired", {"exp_in": -5}, "EXPIRED"),
    ("signed with another key", {"key": support.OTHER_APPROVAL_KEY}, "LEDGER_TOKEN_INVALID"),
    ("outlives the fee quote", {"exp_in": 4000}, "EXP_EXCEEDS_QUOTE"),
    ("not an approval", {"decision": "reject"}, "DECISION_NOT_APPROVE"),
])
def test_a_g4_token_that_fails_a_check_is_refused_with_its_reason(env, client, adapters, workflow, label, kwargs, code):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign_g4(client, workflow, **kwargs)
    refused(submit(client, adapters), code)
    assert nonces(env) == 0 and instructions(env) == [("rejected", code, 1)]


# ---------------------------------------------------------------- Murabaha (SH-1, SH-7, SH-8)
def test_sh8_a_murabaha_release_without_a_valid_g2_is_refused(env, client, adapters):
    env.db.seed_case(product="murabaha", amount="1000.0000")
    env.sign("G1", oid=G1_OID)
    refused(submit(client, adapters), "G2_REQUIRED")
    assert env.screening.calls == []


def test_sh1_a_referral_blocks_the_payment_until_the_hsa_endorses(env, client, adapters):
    env.db.seed_case(product="murabaha", amount="1000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign("G2", oid=G2_OID, decision="refer_to_HSA")
    refused(submit(client, adapters), "HSA_RULING_REQUIRED")
    env.sign("HSA", oid=str(uuid.uuid4()), decision="endorsed")
    assert submit(client, adapters).json()["status"] == "accepted"                  # SH-6


def test_sh7_a_rejecting_ruling_blocks_every_attempt(env, client, adapters):
    env.db.seed_case(product="murabaha", amount="1000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign("G2", oid=G2_OID, decision="refer_to_HSA")
    env.sign("HSA", oid=str(uuid.uuid4()), decision="rejected")
    refused(submit(client, adapters), "HSA_REJECTED")
    env.sign("G2", oid=G2_OID)                                                       # even a later approval does not undo a rejecting ruling
    refused(submit(client, adapters), "HSA_REJECTED")


def test_a_conventional_case_does_not_need_g2(cleared, client, adapters):
    assert submit(client, adapters).json()["status"] == "accepted"


def test_the_first_level_sign_off_is_required_and_a_refusal_token_is_not_one(env, client, adapters):
    env.db.seed_case()
    refused(submit(client, adapters), "G1_REQUIRED")
    env.sign("G1", oid=G1_OID, aud="notice", decision="refuse")
    refused(submit(client, adapters), "G1_REQUIRED")


# ---------------------------------------------------------------- holds (SC-9, RL-3)
def hold(env, status="open", release_token_id=None):
    env.db.insert("cbs.hold", hold_id=str(uuid.uuid4()), presentation_ref="PRS-1", screening_run_id="SR-1", amount="1", currency="USD", reason_code="X", placed_by_agent="screening",
                  placed_at="2027-01-15 07:00:00.000000", status=status, release_token_id=release_token_id)


def test_an_open_hold_blocks_the_payment_and_the_instruction_is_held(cleared, client, adapters):
    hold(cleared)
    body = refused(submit(client, adapters), "OPEN_HOLD")
    assert body["refusal_detail"] == "A hold is open on this presentation." and instructions(cleared) == [("held", "OPEN_HOLD", 1)]
    assert cleared.screening.calls == [] and exceptions(cleared) == [("OPEN_HOLD", "open")]


def test_after_a_g3_release_the_payment_goes_through_and_without_the_ledger_token_it_does_not(cleared, client, adapters):
    g3 = cleared.sign("G3", oid=G3_OID)
    hold(cleared, "released", release_token_id=str(uuid.uuid4()))                         # released, but not by a token of the ledger
    refused(submit(client, adapters), "G3_REQUIRED")
    cleared.db.execute("UPDATE cbs.hold SET release_token_id = ?", (g3["jti"],))
    assert submit(client, adapters).json()["status"] == "accepted"


def test_a_hold_placed_while_the_hub_is_deciding_is_caught_in_the_final_transaction(cleared, client, adapters):
    original = cleared.screening.rescreen

    def rescreen_and_hold(**kw):
        hold(cleared)                                                                     # core banking places a hold during the re-screen
        return original(**kw)

    cleared.screening.rescreen = rescreen_and_hold
    refused(submit(client, adapters), "OPEN_HOLD")
    assert instructions(cleared) == [("held", "OPEN_HOLD", 1)] and nonces(cleared) == 0


# ---------------------------------------------------------------- fee quote, beneficiary, remittance (RL-2, RL-3)
def test_rl3_an_expired_fee_quote_is_refused_and_the_clock_decides(cleared, client, adapters):
    cleared.clock = cleared.clock + timedelta(hours=2)
    refused(submit(client, adapters), "FEE_QUOTE_EXPIRED")
    cleared.clock = support_clock(1)
    assert submit(client, adapters).json()["status"] == "accepted"


def support_clock(hours_before_expiry: int):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(support.NOW, timezone.utc) - timedelta(hours=hours_before_expiry - 1)


def test_a_fee_quote_of_another_presentation_or_an_unknown_one_is_refused(cleared, client, adapters):
    refused(submit(client, adapters, fee_quote_id="FQ-404"), "FEE_QUOTE_UNKNOWN")
    cleared.db.insert("tfs.fee_quote", fee_quote_id="FQ-X", presentation_ref="PRS-9", amount="1", currency="USD", quoted_at="2027-01-15 08:00:00.000000", expires_at="2027-01-15 09:00:00.000000")
    refused(submit(client, adapters, fee_quote_id="FQ-X"), "FEE_QUOTE_UNKNOWN")


@pytest.mark.parametrize("over, code", [
    ({"creditor_agent_bic": "ABCDAEAA"}, "BENEFICIARY_MISMATCH"),               # RL-2: instructions name another bank
    ({"creditor_agent_bic": "gmbkaeaa"}, None),                                 # case does not matter
    ({"creditor_record_ref": "BEN-2"}, "BENEFICIARY_MISMATCH"),
    ({"settlement_ref": "STL-OTHER"}, "SETTLEMENT_REF_MISMATCH"),
    ({"remittance_information": "LC-1 PRS-1 urgent"}, "REMITTANCE_INVALID"),
    ({"remittance_information": "LC-1"}, "REMITTANCE_INVALID"),
    ({"remittance_information": "LC-1 / PRS-1"}, None),
    ({"instruction_source_refs": ["DOC-1", "sanctions screening result"]}, "RESTRICTED_CONTENT"),
    ({"instruction_source_refs": ["تجميد"]}, "RESTRICTED_CONTENT"),
])
def test_the_beneficiary_the_settlement_reference_and_the_outgoing_text_are_checked(cleared, client, adapters, over, code):
    resp = submit(client, adapters, **over)
    if code is None:
        assert resp.json()["status"] == "accepted"
    else:
        refused(resp, code)
        assert cleared.screening.calls == []


def test_an_unverified_or_missing_beneficiary_record_is_refused(cleared, client, adapters):
    cleared.db.execute("UPDATE tfs.beneficiary_record SET verified = 0")
    refused(submit(client, adapters), "BENEFICIARY_UNVERIFIED")
    cleared.db.execute("DELETE FROM tfs.beneficiary_record")
    refused(submit(client, adapters), "BENEFICIARY_UNVERIFIED")


def test_remittance_text_longer_than_140_characters_is_not_accepted(cleared, client, adapters):
    assert submit(client, adapters, remittance_information="x" * 141).status_code == 422


# ---------------------------------------------------------------- the final re-screen (SC-7, RL-3)
def test_a_rescreen_hit_refuses_the_payment_and_is_recorded_as_an_exception(cleared, client, adapters):
    cleared.screening.outcome = "potential_match"
    body = refused(submit(client, adapters), "RESCREEN_HIT")
    assert instructions(cleared) == [("held", "RESCREEN_HIT", 1)] and exceptions(cleared) == [("RESCREEN_HIT", "open")] and nonces(cleared) == 0
    assert "match" not in body["refusal_detail"].lower() and "sanction" not in body["refusal_detail"].lower()


@pytest.mark.parametrize("mode", ["review", "pending", "down"])
def test_sc7_a_screening_engine_that_cannot_clear_is_never_a_pass(cleared, client, adapters, mode):
    if mode == "review":
        cleared.screening.outcome = "review"
        code = "RESCREEN_HIT"
    else:
        cleared.screening.status = "pending" if mode == "pending" else "complete"
        cleared.screening.raises = mode == "down"
        code = "RESCREEN_UNAVAILABLE"
    refused(submit(client, adapters), code)
    assert instructions(cleared) == [("held", code, 1)]


def test_the_g4_nonce_is_not_consumed_by_a_refused_payment(env, client, adapters, workflow):
    env.db.seed_case(amount="250000.0000")
    env.sign("G1", oid=G1_OID)
    env.sign_g4(client, workflow)
    env.screening.outcome = "potential_match"
    refused(submit(client, adapters), "RESCREEN_HIT")
    assert nonces(env) == 0
    env.screening.outcome = "clear"
    assert submit(client, adapters).json()["status"] == "accepted" and nonces(env) == 1


def test_without_a_seeded_calendar_the_payment_is_refused_not_guessed():
    env = Env(calendar=False)
    env.db.seed_case()
    resp = env.client().post("/pay/instructions", json=request(), headers=support.bearer(support.app_token()))
    assert resp.status_code in (503, 422) and instructions(env) == []


# ---------------------------------------------------------------- the intent
def test_the_intent_publishes_the_server_filled_payment_and_the_g4_evidence_hash(env, client, workflow):
    env.db.seed_case(amount="250000.0000")
    body = client.get("/pay/presentations/PRS-1/intent", headers=workflow).json()
    assert body["amount"] == "250000.0000" and body["currency"] == "USD" and body["amount_usd"] == "250000.0000" and body["g4_required"] is True and body["g4_limit_usd"] == "100000.0000"
    assert body["settlement_ref"] == "STL-PRS-1" and body["beneficiary_record_ref"] == "BEN-1" and body["beneficiary_bank_bic"] == "GMBKAEAA" and body["fee_quote_id"] == "FQ-1"
    assert len(body["instruction_sha256"]) == 64 and len(body["g4_evidence_hash"]) == 64 and body["fee_quote_expires_at"] == "2027-01-15T09:00:00Z"
    again = client.get("/pay/presentations/PRS-1/intent", headers=workflow).json()
    assert again["g4_evidence_hash"] == body["g4_evidence_hash"]
    env.db.execute("UPDATE tfs.approved_case SET amount = '250000.0100'")
    assert client.get("/pay/presentations/PRS-1/intent", headers=workflow).json()["g4_evidence_hash"] != body["g4_evidence_hash"]          # the hash binds the amount
    assert client.get("/pay/presentations/PRS-1/intent", params={"fee_quote_id": "FQ-404"}, headers=workflow).json() == {"error": "NO_FEE_QUOTE"}
    env.db.execute("DELETE FROM tfs.fee_quote")
    assert client.get("/pay/presentations/PRS-1/intent", headers=workflow).status_code == 409
