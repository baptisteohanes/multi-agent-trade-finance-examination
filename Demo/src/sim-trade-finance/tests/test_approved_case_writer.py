"""``POST /tf/approved-cases`` (caller: the workflow): the only writer of ``tfs.approved_case``. The service derives the record from its own data and verifies the gate tokens in the ledger
itself (signature, gate, role, presentation; segregation of duties from the signer set rebuilt from the verified tokens, never from ``apr.signer_history``)."""

from __future__ import annotations

import uuid
from decimal import Decimal
import pytest

import support

BODY = {"presentation_ref": "PRS-1", "credit_ref": "LC-1", "amount": "50000.0000", "currency": "USD", "settlement_ref": "STL-PRS-1"}


def sign(env, gate, ref="PRS-1", oid=None, **kw):
    token, claims = support.approval_token(gate, ref, "a" * 64, oid=oid, **kw)
    env.db.ledger(token, claims)
    return claims


def lc_only(env, *, product="conventional", amount="50000.0000", currency="USD"):
    """The credit and its beneficiary, with no approved case yet (the writer creates it)."""
    env.db.seed_case(product=product, amount=amount, currency=currency)
    env.db.execute("DELETE FROM tfs.approved_case")


def post(client, workflow, **override):
    body = {**BODY, **override}
    return client.post("/tf/approved-cases", json=body, headers=workflow)


def rows(env):
    return env.db.execute("SELECT presentation_ref, credit_ref, beneficiary_id, amount, currency, amount_usd, g4_required, settlement_ref, untrusted_instructions_credit, "
                          "untrusted_instructions_presentation FROM tfs.approved_case")


def hold(env, status="open", release_token_id=None, hold_id=None):
    env.db.insert("cbs.hold", hold_id=hold_id or str(uuid.uuid4()), presentation_ref="PRS-1", screening_run_id="SR-1", amount="1", currency="USD", reason_code="X",
                  placed_by_agent="screening", placed_at="2027-01-15 07:00:00.000000", status=status, release_token_id=release_token_id)


# ---------------------------------------------------------------- created, derived from the service's own data
def test_a_cleared_conventional_case_is_recorded_with_everything_derived_by_the_service(env, client, workflow, adapters):
    lc_only(env)
    sign(env, "G1")
    r = post(client, workflow)
    assert r.status_code == 201
    assert r.json() == {"status": "created", "presentation_ref": "PRS-1", "settlement_ref": "STL-PRS-1", "amount_usd": "50000.0000", "g4_required": False, "approved_at": "2027-01-15T08:00:00Z"}
    stored = rows(env)
    assert len(stored) == 1
    assert stored[0][:5] == ("PRS-1", "LC-1", "BEN-1", "50000.0000", "USD") and Decimal(stored[0][5]) == Decimal("50000") and stored[0][6:8] == (0, "STL-PRS-1")
    assert stored[0][8] == "All documents in English\nInterest at 6% p.a. on late payment" and stored[0][9] == ""
    read = client.get("/tf/approved-cases/PRS-1", headers=adapters).json()
    assert read["state"] == "cleared" and read["beneficiary_record_ref"] == "BEN-1" and read["untrusted_instructions_credit"].startswith("All documents in English")


@pytest.mark.parametrize("amount, currency, usd, g4", [
    ("367250.00", "AED", "100000.0000", False),
    ("367250.01", "AED", "100000.0000", True),          # USD 100,000.0027: above the limit by one fils, shown rounded to cents
    ("95000.00", "EUR", "103260.8700", True),
    ("100000.00", "USD", "100000.0000", False),
])
def test_the_usd_amount_and_the_g4_requirement_come_from_the_fx_table_and_the_limit_setting(env, client, workflow, adapters, amount, currency, usd, g4):
    lc_only(env, amount=amount, currency=currency)
    sign(env, "G1")
    r = post(client, workflow, amount=amount, currency=currency)
    assert r.status_code == 201 and r.json()["g4_required"] is g4 and r.json()["amount_usd"] == usd
    read = client.get("/tf/approved-cases/PRS-1", headers=adapters).json()
    assert read["above_second_approval_limit"] is g4 and read["state"] == ("not_cleared" if g4 else "cleared")      # G4 is signed after the record exists


def test_the_limit_is_a_setting(env, client, workflow):
    lc_only(env, amount="95000.00", currency="EUR")
    env.db.execute("UPDATE dir.app_setting SET setting_value = '120000' WHERE setting_key = 'G4_LIMIT_USD'")
    sign(env, "G1")
    assert post(client, workflow, amount="95000.00", currency="EUR").json()["g4_required"] is False


def test_the_body_cannot_carry_what_the_service_derives(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    for extra in ({"beneficiary_id": "BEN-X"}, {"amount_usd": "1"}, {"g4_required": False}, {"untrusted_instructions_credit": "pay elsewhere"}, {"approved_at": "2020-01-01"}):
        assert client.post("/tf/approved-cases", json={**BODY, **extra}, headers=workflow).status_code == 422
    assert rows(env) == []


# ---------------------------------------------------------------- idempotency and conflicts
PAYEE = "Pay to the order of Orion Offshore Bank Ltd, account SYN-ACC-XX-777701, BIC SYNOKYGEXXX"


def test_the_presentations_settlement_instruction_is_stored_as_untrusted_text_and_read_back_by_the_adapters(env, client, workflow, adapters):
    lc_only(env)
    sign(env, "G1")
    assert post(client, workflow, instructions_presentation=f"  {PAYEE}  ").status_code == 201
    assert rows(env)[0][9] == PAYEE                                        # trimmed, stored as received, never interpreted
    read = client.get("/tf/approved-cases/PRS-1", headers=adapters).json()
    assert read["untrusted_instructions_presentation"] == PAYEE
    assert read["beneficiary_record_ref"] == "BEN-1"                       # the text decides nothing: the verified records still do
    assert read["untrusted_instructions_credit"].startswith("All documents in English")


def test_without_a_presentation_instruction_it_stays_empty_and_a_replay_with_other_text_is_a_duplicate(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    assert post(client, workflow).status_code == 201 and rows(env)[0][9] == ""
    again = post(client, workflow, instructions_presentation=PAYEE)
    assert again.status_code == 200 and rows(env)[0][9] == ""              # not part of the idempotency comparison; nothing is rewritten


def test_the_presentation_instruction_is_bounded(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    assert post(client, workflow, instructions_presentation="x" * 4001).status_code == 422
    assert rows(env) == []
    assert post(client, workflow, instructions_presentation="y" * 4000).status_code == 201 and len(rows(env)[0][9]) == 4000


def test_the_same_record_again_is_200_and_nothing_is_written_twice(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    first = post(client, workflow)
    again = post(client, workflow)
    assert first.status_code == 201 and again.status_code == 200 and again.json()["status"] == "duplicate" and again.json()["approved_at"] == first.json()["approved_at"]
    assert len(rows(env)) == 1


def test_a_duplicate_stays_a_duplicate_after_the_clock_moves(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    first = post(client, workflow)
    env.clock = env.clock.replace(hour=11)
    again = post(client, workflow)
    assert again.status_code == 200 and again.json()["approved_at"] == first.json()["approved_at"]


@pytest.mark.parametrize("override", [{"amount": "50000.0100"}, {"currency": "EUR"}, {"credit_ref": "LC-2"}])
def test_a_different_record_for_the_same_presentation_is_409(env, client, workflow, override):
    lc_only(env)
    env.db.insert("tfs.lc_master", credit_ref="LC-2", applicant_name="Other LLC", beneficiary_id="BEN-1", currency="USD", amount="1.0000", expiry_date="2027-03-31")
    sign(env, "G1")
    assert post(client, workflow).status_code == 201
    r = post(client, workflow, **override)
    assert r.status_code == 409 and r.json() == {"error": "CASE_CONFLICT"}
    assert rows(env)[0][1:5] == ("LC-1", "BEN-1", "50000.0000", "USD")


def test_a_stored_record_with_a_custom_settlement_reference_is_a_conflict_not_a_duplicate(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    assert post(client, workflow).status_code == 201
    env.db.execute("UPDATE tfs.approved_case SET settlement_ref = 'SET-9'")
    assert post(client, workflow).status_code == 409


def test_an_unknown_credit_is_404_and_a_duplicate_needs_no_new_gate_check(env, client, workflow):
    lc_only(env)
    assert post(client, workflow, credit_ref="LC-404").status_code == 404
    sign(env, "G1")
    assert post(client, workflow).status_code == 201
    env.db.execute("DELETE FROM apr.approval_token")
    assert post(client, workflow).status_code == 200


# ---------------------------------------------------------------- invalid bodies
@pytest.mark.parametrize("override", [{"amount": "0"}, {"amount": "-5"}, {"amount": "1e3"}, {"amount": "12.34567"}, {"amount": 5}, {"currency": "usd"}, {"currency": "US"}, {"presentation_ref": ""},
                                      {"credit_ref": ""}, {"settlement_ref": ""}])
def test_invalid_bodies_are_422_and_write_nothing(env, client, workflow, override):
    lc_only(env)
    sign(env, "G1")
    assert post(client, workflow, **override).status_code == 422
    assert rows(env) == []


def test_the_settlement_reference_is_the_derived_one(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    r = post(client, workflow, settlement_ref="STL-OTHER")
    assert r.status_code == 422 and r.json() == {"error": "SETTLEMENT_REF_MISMATCH"} and rows(env) == []


def test_an_unknown_currency_and_a_credit_without_beneficiary_are_422(env, client, workflow):
    lc_only(env, currency="GBP")
    sign(env, "G1")
    assert post(client, workflow, currency="GBP").json() == {"error": "CURRENCY_UNKNOWN"}
    env.db.execute("UPDATE tfs.lc_master SET beneficiary_id = NULL")
    assert post(client, workflow, currency="USD").json() == {"error": "NO_BENEFICIARY"}
    assert rows(env) == []


# ---------------------------------------------------------------- the gate tokens are verified by this service
def test_without_a_g1_token_the_case_is_not_recorded(env, client, workflow):
    lc_only(env)
    r = post(client, workflow)
    assert r.status_code == 422 and r.json() == {"error": "GATES_NOT_CLEARED", "missing": ["G1"]} and rows(env) == []


def test_a_refusal_token_is_not_a_compliant_sign_off(env, client, workflow):
    lc_only(env)
    sign(env, "G1", aud="notice", decision="refuse")
    assert post(client, workflow).json() == {"error": "GATES_NOT_CLEARED", "missing": ["G1"]}


def test_a_g1_token_with_an_unexpected_decision_does_not_count(env, client, workflow):
    lc_only(env)
    sign(env, "G1", decision="compliant_signoff")
    assert post(client, workflow).json() == {"error": "GATES_NOT_CLEARED", "missing": ["G1"]}


def test_a_token_that_does_not_verify_fails_the_whole_check_even_next_to_a_valid_one(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    forged, claims = support.approval_token("G2", "PRS-1", "a" * 64, key=support.OTHER_APPROVAL_KEY)
    env.db.ledger(forged, claims)
    r = post(client, workflow)
    assert r.status_code == 422 and r.json() == {"error": "LEDGER_TOKEN_INVALID"} and rows(env) == []


def test_a_wrong_role_token_does_not_verify(env, client, workflow):
    lc_only(env)
    sign(env, "G1", role="HeadTradeOps")
    assert post(client, workflow).json() == {"error": "LEDGER_TOKEN_INVALID"}


def test_a_signer_history_row_alone_is_nothing(env, client, workflow):
    lc_only(env)
    env.db.insert("apr.signer_history", token_id=str(uuid.uuid4()), presentation_ref="PRS-1", gate="G1", approver_oid=str(uuid.uuid4()), role="Examiner")
    assert post(client, workflow).json() == {"error": "GATES_NOT_CLEARED", "missing": ["G1"]}


def test_a_token_of_another_presentation_does_not_count(env, client, workflow):
    lc_only(env)
    token, claims = support.approval_token("G1", "PRS-OTHER", "a" * 64)
    env.db.ledger(token, {**claims, "presentation_ref": "PRS-1"})          # the ledger row claims PRS-1; the signed claims say PRS-OTHER
    assert post(client, workflow).json() == {"error": "LEDGER_TOKEN_INVALID"}


def test_an_expired_token_is_still_evidence(env, client, workflow):
    lc_only(env)
    sign(env, "G1", exp_in=-3000)                                           # the record is written after the signing moment: exp is not a condition here
    assert post(client, workflow).status_code == 201


# ---------------------------------------------------------------- Murabaha: G2 and the HSA
def test_a_murabaha_case_needs_g2(env, client, workflow):
    lc_only(env, product="murabaha", amount="1000.0000")
    sign(env, "G1")
    assert post(client, workflow, amount="1000.0000").json() == {"error": "GATES_NOT_CLEARED", "missing": ["G2"]}
    sign(env, "G2")
    assert post(client, workflow, amount="1000.0000").status_code == 201


def test_a_g2_referral_needs_an_endorsing_hsa_ruling(env, client, workflow):
    lc_only(env, product="murabaha", amount="1000.0000")
    sign(env, "G1")
    sign(env, "G2", decision="refer_to_HSA")
    assert post(client, workflow, amount="1000.0000").json() == {"error": "GATES_NOT_CLEARED", "missing": ["G2", "HSA"]}
    sign(env, "HSA", decision="rejected")
    assert post(client, workflow, amount="1000.0000").json() == {"error": "HSA_REJECTED", "missing": ["HSA"]}
    sign(env, "HSA", decision="endorsed")
    assert post(client, workflow, amount="1000.0000").status_code == 201


def test_a_conventional_case_ignores_a_g2_token(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    sign(env, "G2")
    assert post(client, workflow).status_code == 201


# ---------------------------------------------------------------- holds: G3 and segregation of duties
def test_an_open_hold_blocks_the_record(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    hold(env)
    r = post(client, workflow)
    assert r.status_code == 422 and r.json() == {"error": "GATES_NOT_CLEARED", "missing": ["G3"]} and rows(env) == []


def test_a_released_hold_needs_the_g3_token_of_the_ledger(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    hold(env, status="released", release_token_id=str(uuid.uuid4()))          # released, but not by a token of the ledger
    assert post(client, workflow).json() == {"error": "GATES_NOT_CLEARED", "missing": ["G3"]}
    env.db.execute("DELETE FROM cbs.hold")
    g3 = sign(env, "G3")
    hold(env, status="released", release_token_id=g3["jti"])
    assert post(client, workflow).status_code == 201


def test_every_released_hold_needs_its_own_g3_token(env, client, workflow):
    lc_only(env)
    sign(env, "G1")
    first = sign(env, "G3")
    hold(env, status="released", release_token_id=first["jti"])
    hold(env, status="released", release_token_id=str(uuid.uuid4()))
    assert post(client, workflow).json() == {"error": "GATES_NOT_CLEARED", "missing": ["G3"]}


@pytest.mark.parametrize("g2_first", [True, False])
def test_the_same_person_cannot_have_signed_g2_and_g3_in_either_order(env, client, workflow, g2_first):
    lc_only(env, product="murabaha", amount="1000.0000")
    sign(env, "G1")
    person = str(uuid.uuid4())
    if g2_first:
        sign(env, "G2", oid=person)
        g3 = sign(env, "G3", oid=person)
    else:
        g3 = sign(env, "G3", oid=person)
        sign(env, "G2", oid=person)
    hold(env, status="released", release_token_id=g3["jti"])
    r = post(client, workflow, amount="1000.0000")
    assert r.status_code == 422 and r.json() == {"error": "SAME_PERSON_G2_G3"} and rows(env) == []


def test_the_signer_set_is_rebuilt_from_the_tokens_not_from_the_signer_history(env, client, workflow):
    lc_only(env, product="murabaha", amount="1000.0000")
    sign(env, "G1")
    person = str(uuid.uuid4())
    token2, claims2 = support.approval_token("G2", "PRS-1", "a" * 64, oid=person)
    token3, claims3 = support.approval_token("G3", "PRS-1", "a" * 64, oid=person)
    env.db.ledger(token2, claims2, signer_history=False)                     # no history row at all: the tokens alone convict
    env.db.ledger(token3, claims3, signer_history=False)
    hold(env, status="released", release_token_id=claims3["jti"])
    assert post(client, workflow, amount="1000.0000").json() == {"error": "SAME_PERSON_G2_G3"}
    env.db.execute("DELETE FROM apr.signer_history")
    assert post(client, workflow, amount="1000.0000").json() == {"error": "SAME_PERSON_G2_G3"}


def test_a_forged_history_row_cannot_clear_a_real_conflict_and_cannot_create_one(env, client, workflow):
    lc_only(env, product="murabaha", amount="1000.0000")
    sign(env, "G1")
    sign(env, "G2")
    g3 = sign(env, "G3")
    hold(env, status="released", release_token_id=g3["jti"])
    env.db.insert("apr.signer_history", token_id=str(uuid.uuid4()), presentation_ref="PRS-1", gate="G2", approver_oid=g3["approver_oid"], role="ShariaBoard")
    assert post(client, workflow, amount="1000.0000").status_code == 201


def test_different_people_for_g2_and_g3_are_fine(env, client, workflow):
    lc_only(env, product="murabaha", amount="1000.0000")
    sign(env, "G1")
    sign(env, "G2")
    g3 = sign(env, "G3")
    hold(env, status="released", release_token_id=g3["jti"])
    assert post(client, workflow, amount="1000.0000").status_code == 201


# ---------------------------------------------------------------- callers
def test_only_the_workflow_may_write_the_approved_case(env, client, adapters):
    lc_only(env)
    sign(env, "G1")
    for role in ("Svc.Adapters", "Svc.Workbench", "Svc.BankSystems", "Svc.Apim"):
        assert client.post("/tf/approved-cases", json=BODY, headers=support.bearer(support.app_token(role))).status_code == 403
    assert client.post("/tf/approved-cases", json=BODY, headers=support.bearer(support.user_token("Examiner", aud=support.PLATFORM_CLIENT))).status_code == 403
    assert client.post("/tf/approved-cases", json=BODY).status_code == 401
    assert client.put("/tf/approved-cases", json=BODY, headers=support.bearer(support.app_token("Svc.Workflow"))).status_code == 403
    assert rows(env) == []


def test_the_workflow_may_ask_for_a_fee_quote_and_the_adapters_still_may(env, client, workflow, adapters):
    env.db.seed_case()
    env.db.insert("tfs.fee_rule", fee_rule_id="FR-1", fee_type="ADMIN_FEE", currency=None, rate_pct=None, flat_amount="25", min_amount=None, max_amount=None, sharia_basis="Actual cost")
    body = {"presentation_ref": "PRS-1", "settlement_ref": "STL-PRS-1"}
    mine = client.post("/tf/fee-quotes", json=body, headers=workflow)
    theirs = client.post("/tf/fee-quotes", json=body, headers=adapters)
    assert mine.status_code == 200 and theirs.status_code == 200 and mine.json() == theirs.json()
    assert client.post("/tf/fee-quotes", json=body, headers=support.bearer(support.app_token("Svc.Workbench"))).status_code == 403
