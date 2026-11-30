"""the implementation reconciliation: the fee quote over the real fee schedule (``Demo/data/dataset/reference/fee_rules.json``) and the RL-3 quote-expiry switch."""

from __future__ import annotations

import json
from pathlib import Path

import support
from conftest import Env

FEE_RULES = json.loads((Path(__file__).resolve().parents[3] / "data" / "dataset" / "reference" / "fee_rules.json").read_text(encoding="utf-8"))["rows"]
DATASET = Path(__file__).resolve().parents[3] / "data" / "dataset"


def load_fee_schedule(env: Env) -> None:
    for r in FEE_RULES:
        env.db.insert("tfs.fee_rule", fee_rule_id=r["fee_rule_id"], fee_type=r["fee_type"], currency=r["currency"], rate_pct=None if r["rate_pct"] is None else str(r["rate_pct"]),
                      flat_amount=None if r["flat_amount"] is None else str(r["flat_amount"]), min_amount=None if r["min_amount"] is None else str(r["min_amount"]),
                      max_amount=None if r["max_amount"] is None else str(r["max_amount"]), sharia_basis=r["sharia_basis"], active=1 if r["active"] else 0)


def quote(client, adapters):
    r = client.post("/tf/fee-quotes", json={"presentation_ref": "PRS-1", "settlement_ref": "STL-PRS-1"}, headers=adapters)
    assert r.status_code == 200, r.text
    return r.json()


def test_the_p11_murabaha_scenarios_expose_their_sale_figures_under_the_dataset_keys(env, client, adapters):
    """writes the terms ``cost_price``, ``profit_amount`` and ``selling_price`` (values such as 'USD 2,760.00'); the simulator reads those keys. The legacy keys stay accepted."""
    text = (DATASET / "scenarios" / "_bases" / "murabaha.yaml").read_text(encoding="utf-8")
    assert "profit_pct" in text and "murabaha:" in text
    terms = {"cost_price": "USD 46,000.00", "profit_amount": "USD 2,760.00", "selling_price": "USD 48,760.00", "profit_basis": "fixed lump sum agreed at the time of sale",
             "payment_terms": "single payment 180 days after the sale date", "agency": "none"}
    env.db.seed_case(product="murabaha", amount="46000.0000")
    env.db.insert("tfs.contract", contract_id="MUR-26-00047", credit_ref="LC-1", contract_type="murabaha", customer_name="Gulf Harvest Wholesale LLC", currency="USD", cost_price="46000.0000", status="open")
    for k, v in terms.items():
        env.db.insert("tfs.contract_term", contract_id="MUR-26-00047", term_key=k, term_value=v)
    body = client.get("/tf/credits/LC-1/contracts", headers=adapters).json()
    c = next(x for x in body["contracts"] if x["contract_id"] == "MUR-26-00047")
    assert c["sale_figures"] == {"cost": "46000.0000", "profit": "USD 2,760.00", "sale_price": "USD 48,760.00"}
    assert {t["clause"] for t in c["terms"]} >= set(terms)


def test_a_dataset_scenario_term_set_matches_the_keys_the_simulator_reads():
    """The generator writes the term keys the simulator maps (a drift guard on the generator source)."""
    gen = (DATASET.parent / "generator" / "tfdemo_dataset" / "deal.py").read_text(encoding="utf-8")
    for key in ("cost_price", "profit_amount", "selling_price"):
        assert f'"{key}"' in gen, key


def test_the_dataset_schedule_is_fixed_fees_on_an_actual_cost_basis():
    assert all(r["rate_pct"] is None and r["flat_amount"] is not None and r["sharia_basis"] for r in FEE_RULES)


def test_hp1_the_usd_quote_holds_the_handling_courier_and_messaging_fees_and_not_the_refusal_fee(env, client, adapters):
    env.db.seed_case(amount="46000.0000")
    load_fee_schedule(env)
    body = quote(client, adapters)
    assert [(i["code"], i["amount"]) for i in body["items"]] == [("courier", "45.00"), ("documentary_handling", "150.00"), ("messaging", "25.00")]
    assert body["total"] == "220.00" and body["currency"] == "USD"
    assert all(i["description"] for i in body["items"])                 # every line carries its actual-cost basis from the schedule


def test_the_aed_quote_uses_the_aed_handling_fee(env, client, adapters):
    env.db.seed_case(amount="169000.0000", currency="AED")
    load_fee_schedule(env)
    body = quote(client, adapters)
    assert [(i["code"], i["amount"]) for i in body["items"]] == [("courier", "45.00"), ("documentary_handling", "550.00"), ("messaging", "25.00")] and body["currency"] == "AED"


def test_the_fee_does_not_depend_on_the_amount_of_the_undertaking(env, client, adapters):
    env.db.seed_case(amount="46000.0000")
    load_fee_schedule(env)
    small = quote(client, adapters)["total"]
    env.db.execute("DELETE FROM tfs.fee_quote")
    env.db.execute("UPDATE tfs.approved_case SET amount = '250000.0000'")
    assert quote(client, adapters)["total"] == small == "220.00"


def test_rl3_a_zero_minute_lifetime_gives_a_quote_that_is_expired_when_it_is_issued(env, client, adapters):
    """The runner hook for 'fee quote expired': the seed writes SIM_TF_FEE_QUOTE_TTL_MINUTES = 0; the payment hub then refuses with FEE_QUOTE_EXPIRED (its own suite)."""
    env.db.seed_case(amount="46000.0000")
    load_fee_schedule(env)
    env.db.insert("dir.app_setting", setting_key="SIM_TF_FEE_QUOTE_TTL_MINUTES", setting_value="0")
    first = quote(client, adapters)
    assert first["expires_at"] == "2027-01-15T08:00:00Z"
    assert env.db.execute("SELECT quoted_at = expires_at FROM tfs.fee_quote") == [(1,)]
    quote(client, adapters)
    assert env.db.execute("SELECT COUNT(*) FROM tfs.fee_quote") == [(2,)]                   # an expired quote is never reused: a second quote row was issued
