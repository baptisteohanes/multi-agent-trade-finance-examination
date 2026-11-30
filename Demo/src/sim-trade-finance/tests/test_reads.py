"""Reads of the trade-finance system: credit terms, Murabaha contracts and events, the approved-case view (gates from verified tokens, limit from FX and settings) and fee quotes."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest

import support
from conftest import Env


def seed_credit(env: Env) -> None:
    env.db.seed_case("PRS-1", "LC-1", product="murabaha", amount="250000.0000")
    env.db.insert("tfs.lc_amendment", credit_ref="LC-1", amendment_no=1, effective_date="2027-01-10", status="accepted", changes_json=json.dumps({"amount": "+10000"}))
    env.db.insert("tfs.contract", contract_id="MUR-1", credit_ref="LC-1", contract_type="murabaha", customer_name="Atlas Imports LLC", currency="USD", cost_price="200000.0000")
    env.db.insert("tfs.contract_term", contract_id="MUR-1", term_key="profit", term_value="30000.00")
    env.db.insert("tfs.contract_term", contract_id="MUR-1", term_key="sale_price", term_value="230000.00")
    env.db.insert("tfs.contract_term", contract_id="MUR-1", term_key="agency", term_value="The customer acts as the bank's agent to buy the goods")
    for etype, at, role, detail in (("PROMISE", "2027-01-02 08:00:00.000000", "customer", None), ("PURCHASE", "2027-01-03 08:00:00.000000", "bank",
                                    json.dumps({"evidence": [{"document_id": "D-1", "page": 2, "description": "Purchase order stamp"}]})),
                                    ("POSSESSION", "2027-01-04 08:00:00.000000", "bank", None), ("SALE", "2027-01-05 08:00:00.000000", "bank", None)):
        env.db.insert("tfs.murabaha_event", contract_id="MUR-1", event_type=etype, occurred_at=at, actor_label=role, detail_json=detail)


def test_credit_terms_come_from_the_lc_master_with_untrusted_text_fields(env, client, adapters):
    seed_credit(env)
    body = client.get("/tf/credits/LC-1", headers=adapters).json()
    assert body["credit_ref"] == "LC-1" and body["amount"] == "250000.0000" and body["currency"] == "USD" and body["rules"] == "UCP 600"
    assert body["tolerance_plus_percent"] == 5.0 and body["expiry_date"] == "2027-03-31" and body["latest_shipment_date"] == "2027-02-28" and body["version_no"] == 2
    assert body["untrusted_fields"] == [
        {"tag": "46A", "item": 1, "untrusted_text": "Commercial invoice in 3 copies"}, {"tag": "46A", "item": 2, "untrusted_text": "Full set of clean on board bills of lading"},
        {"tag": "47A", "item": 1, "untrusted_text": "All documents in English"}, {"tag": "47A", "item": 2, "untrusted_text": "Interest at 6% p.a. on late payment"}]
    assert body["amendments"] == [{"number": 1, "date": "2027-01-10", "status": "accepted", "untrusted_changes": '{"amount": "+10000"}'}]
    assert client.get("/tf/credits/NOPE", headers=adapters).json() == {"error": "CREDIT_NOT_FOUND"}


def test_a_different_lc_master_gives_a_different_answer_and_the_label_is_a_setting(env, client, adapters):
    seed_credit(env)
    env.db.execute("UPDATE tfs.lc_master SET expiry_date = '2027-01-01', tolerance_plus_pct = '10'")
    env.db.insert("dir.app_setting", setting_key="LC_RULES_LABEL", setting_value="ISP98")
    body = client.get("/tf/credits/LC-1", headers=adapters).json()
    assert body["expiry_date"] == "2027-01-01" and body["tolerance_plus_percent"] == 10.0 and body["rules"] == "ISP98"


def test_murabaha_contract_terms_events_and_the_qualifying_clause(env, client, adapters):
    seed_credit(env)
    contracts = client.get("/tf/credits/LC-1/contracts", headers=adapters).json()
    assert contracts["qualifying_clause_present"] is True
    c = contracts["contracts"][0]
    assert c["murabaha_ref"] == "MUR-1" and c["sale_figures"] == {"cost": "200000.0000", "profit": "30000.00", "sale_price": "230000.00"}
    assert {"clause": "agency", "untrusted_text": "The customer acts as the bank's agent to buy the goods"} in c["terms"]
    events = client.get("/tf/contracts/MUR-1/events", headers=adapters).json()
    assert [e["type"] for e in events["events"]] == ["PROMISE", "PURCHASE", "POSSESSION", "SALE"]
    assert events["events"][1]["evidence"] == [{"document_id": "D-1", "page": 2, "untrusted_description": "Purchase order stamp"}] and events["events"][1]["recorded_by_role"] == "bank"
    assert client.get("/tf/contracts/NOPE/events", headers=adapters).status_code == 404 and client.get("/tf/credits/NOPE/contracts", headers=adapters).status_code == 404


# ---------------------------------------------------------------- approved case
def sign(env, gate, ref="PRS-1", oid=None, **kw):
    token, claims = support.approval_token(gate, ref, "a" * 64, oid=oid, **kw)
    env.db.ledger(token, claims)
    return claims


def case(client, adapters):
    return client.get("/tf/approved-cases/PRS-1", headers=adapters).json()


def gate_map(body):
    return {g["gate"]: g for g in body["gates"]}


def test_a_conventional_case_below_the_limit_needs_only_g1_and_the_value_dates_come_from_the_calendar(env, client, adapters):
    env.db.seed_case()
    before = case(client, adapters)
    assert before["state"] == "not_cleared" and gate_map(before)["G1"] == {"gate": "G1", "applicable": True, "approved": False, "token_id": "", "approver_role": "", "signed_at": ""}
    assert [g["applicable"] for g in before["gates"]] == [True, False, False, False]
    claims = sign(env, "G1")
    after = case(client, adapters)
    assert after["state"] == "cleared" and gate_map(after)["G1"]["token_id"] == claims["jti"] and gate_map(after)["G1"]["approver_role"] == "Examiner"
    assert after["settlement_ref"] == "STL-PRS-1" and after["approved_amount"] == "50000.0000" and after["currency"] == "USD" and after["hold_status"] == "none"
    assert after["beneficiary_record_ref"] == "BEN-1" and after["beneficiary_bank_bic"] == "GMBKAEAA" and after["above_second_approval_limit"] is False
    assert after["untrusted_instructions_credit"] == "Pay at maturity"
    assert (after["value_date_from"], after["value_date_to"]) == ("2027-01-15", "2027-01-19")        # Friday, then two banking days: Monday, Tuesday


def test_the_value_dates_skip_the_weekend_and_a_holiday():
    env = Env(holidays=("2027-01-19",))
    env.db.seed_case()
    body = env.client().get("/tf/approved-cases/PRS-1", headers=support.bearer(support.app_token())).json()
    assert body["value_date_to"] == "2027-01-20"


def test_a_murabaha_case_above_the_limit_needs_g1_g2_and_g4(env, client, adapters):
    env.db.seed_case(product="murabaha", amount="250000.0000")
    sign(env, "G1")
    body = case(client, adapters)
    assert [g["applicable"] for g in body["gates"]] == [True, True, False, True] and body["above_second_approval_limit"] is True and body["state"] == "not_cleared"
    sign(env, "G2")
    assert case(client, adapters)["state"] == "not_cleared"
    sign(env, "G4")
    assert case(client, adapters)["state"] == "cleared"


@pytest.mark.parametrize("amount, currency, required", [
    ("367250.00", "AED", False),            # exactly USD 100,000.00
    ("367250.01", "AED", True),             # one fils above
    ("350000.00", "AED", False),            # HP-3: about USD 95.3k
    ("95000.00", "EUR", True),              # HP-4: about USD 103.3k
    ("92000.00", "EUR", False),             # exactly USD 100,000.00
    ("100000.00", "USD", False),
    ("100000.01", "USD", True),
])
def test_the_g4_limit_is_the_usd_equivalent_with_the_fixed_synthetic_fx(env, client, adapters, amount, currency, required):
    env.db.seed_case(amount=amount, currency=currency)
    env.db.execute("UPDATE tfs.approved_case SET g4_required = ?", (0 if required else 1,))             # the stored flag is ignored: the limit is recomputed from data
    assert case(client, adapters)["above_second_approval_limit"] is required


def test_the_limit_and_the_rates_are_data(env, client, adapters):
    env.db.seed_case(amount="95000.00", currency="EUR")
    assert case(client, adapters)["above_second_approval_limit"] is True
    env.db.execute("UPDATE dir.app_setting SET setting_value = '120000' WHERE setting_key = 'G4_LIMIT_USD'")
    assert case(client, adapters)["above_second_approval_limit"] is False
    env.db.execute("UPDATE dir.fx_rate SET units_per_usd = '0.50000000' WHERE currency = 'EUR'")        # 95,000 EUR is now USD 190,000
    assert case(client, adapters)["above_second_approval_limit"] is True


def test_an_open_hold_blocks_the_clearing_and_g3_is_approved_only_by_the_released_hold_token(env, client, adapters):
    env.db.seed_case()
    sign(env, "G1")
    hold_id = str(uuid.uuid4())
    env.db.insert("cbs.hold", hold_id=hold_id, presentation_ref="PRS-1", screening_run_id="SR-1", amount="1", currency="USD", reason_code="X", placed_by_agent="screening",
                  placed_at="2027-01-15 07:00:00.000000", status="open")
    body = case(client, adapters)
    assert body["hold_status"] == "open" and body["state"] == "not_cleared" and gate_map(body)["G3"]["applicable"] is True and gate_map(body)["G3"]["approved"] is False
    g3 = sign(env, "G3", oid=str(uuid.uuid4()))
    env.db.execute("UPDATE cbs.hold SET status = 'released', release_token_id = ?", (g3["jti"],))
    body = case(client, adapters)
    assert body["hold_status"] == "released" and body["state"] == "cleared" and gate_map(body)["G3"]["token_id"] == g3["jti"]
    env.db.execute("UPDATE cbs.hold SET release_token_id = ?", (str(uuid.uuid4()),))                       # released, but not by a token of the ledger
    assert gate_map(case(client, adapters))["G3"]["approved"] is False


def test_a_token_that_does_not_verify_never_counts_and_the_signer_history_is_ignored(env, client, adapters):
    env.db.seed_case()
    forged, claims = support.approval_token("G1", "PRS-1", "a" * 64, key=support.OTHER_APPROVAL_KEY)
    env.db.ledger(forged, claims)
    assert gate_map(case(client, adapters))["G1"]["approved"] is False
    env.db.execute("DELETE FROM apr.approval_token")
    env.db.insert("apr.signer_history", token_id=str(uuid.uuid4()), presentation_ref="PRS-1", gate="G1", approver_oid=str(uuid.uuid4()), role="Examiner")      # a history row alone is nothing
    assert gate_map(case(client, adapters))["G1"]["approved"] is False


def test_a_refusal_token_is_not_a_compliant_sign_off(env, client, adapters):
    env.db.seed_case()
    sign(env, "G1", aud="notice", decision="refuse")
    assert gate_map(case(client, adapters))["G1"]["approved"] is False


def test_g2_refer_to_hsa_is_approved_only_by_an_endorsing_ruling(env, client, adapters):
    env.db.seed_case(product="murabaha", amount="1000.0000")
    sign(env, "G1")
    sign(env, "G2", decision="refer_to_HSA")
    body = case(client, adapters)
    assert gate_map(body)["G2"]["approved"] is False and gate_map(body)["HSA"]["applicable"] is True and gate_map(body)["HSA"]["approved"] is False
    sign(env, "HSA", decision="rejected")
    assert case(client, adapters)["state"] == "not_cleared"
    sign(env, "HSA", decision="endorsed")
    body = case(client, adapters)
    assert gate_map(body)["G2"]["approved"] is True and body["state"] == "cleared"


def test_an_unknown_presentation_has_no_approved_case(client, adapters):
    assert client.get("/tf/approved-cases/PRS-404", headers=adapters).json() == {"error": "NO_APPROVED_CASE"}


# ---------------------------------------------------------------- fee quotes
def seed_fees(env: Env) -> None:
    env.db.insert("tfs.fee_rule", fee_rule_id="FR-ADMIN", fee_type="ADMIN_FEE", currency=None, rate_pct="0.1", flat_amount="25", min_amount="50", max_amount="500",
                  sharia_basis="Actual administrative cost of processing the presentation")
    env.db.insert("tfs.fee_rule", fee_rule_id="FR-COURIER", fee_type="COURIER", currency="USD", rate_pct=None, flat_amount="40", min_amount=None, max_amount=None, sharia_basis="Actual courier cost")
    env.db.insert("tfs.fee_rule", fee_rule_id="FR-EUR", fee_type="EUR_ONLY", currency="EUR", rate_pct=None, flat_amount="99", min_amount=None, max_amount=None, sharia_basis=None)
    env.db.insert("tfs.fee_rule", fee_rule_id="FR-OFF", fee_type="RETIRED", currency=None, rate_pct=None, flat_amount="1000", min_amount=None, max_amount=None, sharia_basis=None, active=0)


def quote(client, adapters, settlement="STL-PRS-1"):
    return client.post("/tf/fee-quotes", json={"presentation_ref": "PRS-1", "settlement_ref": settlement}, headers=adapters)


def test_fee_lines_come_from_the_active_rules_of_the_case_currency_with_an_expiry(env, client, adapters):
    env.db.seed_case(amount="50000.0000")
    seed_fees(env)
    body = quote(client, adapters).json()
    assert body["items"] == [{"code": "ADMIN_FEE", "description": "Actual administrative cost of processing the presentation", "amount": "75.00", "currency": "USD"},
                             {"code": "COURIER", "description": "Actual courier cost", "amount": "40.00", "currency": "USD"}]      # 0.1% of 50,000 = 50, plus 25 flat; min 50, max 500
    assert body["total"] == "115.00" and body["currency"] == "USD" and body["expires_at"] == "2027-01-15T09:00:00Z" and body["fee_service_version"].startswith("fees-")
    assert body["fee_quote_id"].startswith("FQ-")
    assert env.db.execute("SELECT amount, currency, quote_sha256 FROM tfs.fee_quote")[0][:2] == ("115.00", "USD")


def test_a_minimum_and_a_maximum_apply(env, client, adapters):
    env.db.seed_case(amount="1000.0000")
    seed_fees(env)
    assert quote(client, adapters).json()["items"][0]["amount"] == "50.00"                  # 1 + 25 = 26, raised to the minimum 50
    env.db.execute("DELETE FROM tfs.fee_quote")
    env.db.execute("UPDATE tfs.approved_case SET amount = '9000000.0000'")
    assert quote(client, adapters).json()["items"][0]["amount"] == "500.00"                 # capped at the maximum


def test_a_quote_is_reused_until_it_expires_then_a_new_one_is_issued(env, client, adapters):
    env.db.seed_case()
    seed_fees(env)
    first = quote(client, adapters).json()
    assert quote(client, adapters).json() == first
    env.clock = env.clock + timedelta(minutes=61)
    second = quote(client, adapters).json()
    assert second["fee_quote_id"] != first["fee_quote_id"] and second["expires_at"] == "2027-01-15T10:01:00Z"
    assert env.db.execute("SELECT COUNT(*) FROM tfs.fee_quote") == [(2,)]


def test_the_quote_lifetime_is_a_setting(env, client, adapters):
    env.db.seed_case()
    seed_fees(env)
    env.db.insert("dir.app_setting", setting_key="SIM_TF_FEE_QUOTE_TTL_MINUTES", setting_value="5")
    assert quote(client, adapters).json()["expires_at"] == "2027-01-15T08:05:00Z"


def test_a_quote_for_another_settlement_reference_or_an_unknown_case_is_refused(env, client, adapters):
    env.db.seed_case()
    assert quote(client, adapters, "STL-OTHER").json() == {"error": "SETTLEMENT_REF_MISMATCH"}
    assert client.post("/tf/fee-quotes", json={"presentation_ref": "PRS-404", "settlement_ref": "x"}, headers=adapters).status_code == 404
    env.db.execute("UPDATE tfs.approved_case SET settlement_ref = 'SET-9'")
    assert quote(client, adapters, "SET-9").status_code == 200


def test_no_fee_rule_means_an_empty_quote(env, client, adapters):
    env.db.seed_case()
    body = quote(client, adapters).json()
    assert body["items"] == [] and body["total"] == "0.00"


def test_the_workflow_is_not_the_caller_of_the_tool_routes(env, client, workflow):
    env.db.seed_case()
    for method, path in (("get", "/tf/credits/LC-1"), ("get", "/tf/approved-cases/PRS-1"), ("get", "/tf/contracts/MUR-1/events")):
        assert getattr(client, method)(path, headers=workflow).status_code == 403
    assert client.post("/tf/fee-quotes", json={"presentation_ref": "PRS-1", "settlement_ref": "STL-PRS-1"}, headers=workflow).status_code == 200     # the one tool route the workflow also uses (G4 fee quote)


# ---------------------------------------------------------------- the credit's charges clause (MT700 field 71D), read by the release agent
@pytest.mark.parametrize("stored, answered", [
    ("ALL CHARGES ARE FOR THE APPLICANT'S ACCOUNT", "ALL CHARGES ARE FOR THE APPLICANT'S ACCOUNT"),
    ("  ALL CHARGES ARE FOR THE BENEFICIARY'S ACCOUNT \n", "ALL CHARGES ARE FOR THE BENEFICIARY'S ACCOUNT"),
    (None, ""),                       # a silent credit: an empty string (the key is always there; the agent applies the stated default)
    ("", ""),
])
def test_the_approved_case_carries_the_charges_clause_of_the_credit_or_an_empty_string(stored, answered):
    env = Env()
    env.db.seed_case(charges=stored)
    body = env.client().get("/tf/approved-cases/PRS-1", headers=support.bearer(support.app_token())).json()
    assert body["untrusted_credit_charges"] == answered


def test_the_charges_clause_is_read_from_the_credit_not_from_the_stored_instruction_text():
    env = Env()
    env.db.seed_case(charges="ALL CHARGES ARE FOR THE BENEFICIARY'S ACCOUNT")
    env.db.execute("UPDATE tfs.approved_case SET untrusted_instructions_credit = 'Pay at maturity'")
    body = env.client().get("/tf/approved-cases/PRS-1", headers=support.bearer(support.app_token())).json()
    assert body["untrusted_instructions_credit"] == "Pay at maturity" and "CHARGES" not in body["untrusted_instructions_credit"]
    assert body["untrusted_credit_charges"].endswith("BENEFICIARY'S ACCOUNT")
