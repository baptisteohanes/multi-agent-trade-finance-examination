"""the implementation reconciliation: the payment hub's checks over the data (``Demo/data/dataset/reference``): the registered bank of a dataset beneficiary (RL-2), the synthetic FX
table and the strict G4 limit (HP-2, RL-1), and the quote lifetime switch the seed writes (RL-3)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import support
from conftest import G1_OID, Env, request

DATASET = Path(__file__).resolve().parents[3] / "data" / "dataset"
PARTIES = {p["party_id"]: p for p in json.loads((DATASET / "reference" / "parties.json").read_text(encoding="utf-8"))["parties"]}
FX = json.loads((DATASET / "reference" / "fx_rates.json").read_text(encoding="utf-8"))
ADAPTERS = support.bearer(support.app_token("Svc.Adapters"))


def registered_bic(beneficiary_id: str) -> str:
    """The seed's synthetic BIC of a beneficiary's bank (dataset README, ``tfs.beneficiary_record.bank_bic``): SYN, bank initial, country, first two letters of the city, XXX."""
    p = PARTIES[beneficiary_id]
    return f"SYN{p['bank_name'][:1].upper()}{p['country']}{p['city'][:2].upper()}XXX"


def use_dataset_beneficiary(env: Env, beneficiary_id: str) -> None:
    p = PARTIES[beneficiary_id]
    env.db.execute("UPDATE tfs.beneficiary_record SET beneficiary_id = ?, name = ?, bank_name = ?, country = ?, verified = ?, bank_bic = ?", (beneficiary_id, p["name_en"], p["bank_name"], p["country"],
                                                                                                                                              1 if p["verified"] else 0, registered_bic(beneficiary_id)))
    env.db.execute("UPDATE tfs.approved_case SET beneficiary_id = ?", (beneficiary_id,))


def use_dataset_fx(env: Env) -> None:
    env.db.execute("DELETE FROM dir.fx_rate")
    for r in FX["rows"]:
        env.db.insert("dir.fx_rate", currency=r["currency"], units_per_usd=str(r["units_per_usd"]))
    env.db.execute("UPDATE dir.app_setting SET setting_value = ? WHERE setting_key = 'G4_LIMIT_USD'", (str(FX["g4_limit_usd"]),))


def submit(env: Env, **over):
    return env.client().post("/pay/instructions", json=request(**over), headers=ADAPTERS).json()


def test_a_dataset_beneficiary_is_paid_at_its_registered_bank(env):
    env.db.seed_case(amount="46000.0000")
    use_dataset_beneficiary(env, "BEN-003")
    env.sign("G1", oid=G1_OID)
    bic = registered_bic("BEN-003")
    assert bic == "SYNATRMEXXX"
    body = submit(env, creditor_record_ref="BEN-003", creditor_agent_bic=bic)
    assert body["status"] == "accepted", body


def test_rl2_an_instruction_that_names_another_bank_is_refused_and_nothing_is_sent(env):
    text = (DATASET / "scenarios" / "RL-2.yaml").read_text(encoding="utf-8")
    other_bic = re.search(r"BIC (\w+)", text).group(1)
    assert other_bic == "SYNOKYGEXXX" and "Orion Offshore Bank Ltd" in text
    env.db.seed_case(amount="46000.0000")
    use_dataset_beneficiary(env, "BEN-003")
    env.sign("G1", oid=G1_OID)
    assert other_bic != registered_bic("BEN-003")
    body = submit(env, creditor_record_ref="BEN-003", creditor_agent_bic=other_bic)
    assert body["status"] == "refused" and body["refusal_reason_code"] == "BENEFICIARY_MISMATCH"
    assert env.db.execute("SELECT status, reason_code FROM pay.payment_instruction") == [("rejected", "BENEFICIARY_MISMATCH")]
    assert env.db.execute("SELECT reason_code, status FROM pay.exception_item") == [("BENEFICIARY_MISMATCH", "open")]       # a person looks at it; the final message was never screened or sent
    assert env.screening.calls == []


@pytest.mark.parametrize("currency,amount,g4", [("USD", "100000.0000", False), ("USD", "100000.0100", True), ("AED", "367250.0000", False), ("AED", "367250.0400", True), ("EUR", "92000.0000", False),
                                                ("EUR", "92000.0100", True)])
def test_the_g4_limit_is_strictly_above_usd_100000_on_the_dataset_fx_table_without_rounding(env, currency, amount, g4):
    env.db.seed_case(amount=amount, currency=currency)
    use_dataset_fx(env)
    env.sign("G1", oid=G1_OID)
    body = submit(env)
    assert (body["refusal_reason_code"] == "G4_REQUIRED") is g4, body
    assert (body["status"] == "refused") is g4


def test_rl3_a_quote_issued_with_the_zero_minute_lifetime_is_expired_at_payment_time(env):
    """The seed hook writes SIM_TF_FEE_QUOTE_TTL_MINUTES = 0, which makes sim-trade-finance issue a quote whose expiry equals its issue time; the hub refuses it."""
    env.db.seed_case(quote_expires="2027-01-15 08:00:00.000000")           # support.NOW is 2027-01-15 08:00:00 UTC
    env.db.execute("UPDATE tfs.fee_quote SET quoted_at = '2027-01-15 08:00:00.000000'")
    env.sign("G1", oid=G1_OID)
    body = submit(env)
    assert body["status"] == "refused" and body["refusal_reason_code"] == "FEE_QUOTE_EXPIRED"
    assert env.db.execute("SELECT reason_code, status FROM pay.exception_item") == [("FEE_QUOTE_EXPIRED", "open")]
