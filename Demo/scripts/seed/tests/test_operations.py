"""Scenario hooks: simulator switches, the SC-8 list update, RL-3 quote expiry. Each is checked against what the real simulator code reads afterwards."""

from __future__ import annotations

import json

import pytest

import tfdemo_seed
from conftest import RUN_DATE
from tfdemo_seed import plan
from tfdemo_seed.errors import ArgumentError


def op(operation, **args):
    return tfdemo_seed.main("seed", {"operation": operation, **args})


def seed_baseline():
    return tfdemo_seed.main("seed", {"runDate": RUN_DATE.isoformat(), "scenarios": ["HP-1"], "parts": ["reference", "switches"]})


def setting(rt, key):
    return dict(rt.rows("SELECT setting_key, setting_value FROM dir.app_setting")).get(key)


# ------------------------------------------------------------------ switches
def test_set_switch_writes_the_validated_value_with_seed_as_the_author(rt):
    out = op("set-switch", name="SIM_SCR_ENGINE_AVAILABLE", value="false")
    assert out == {"status": "ok", "counts": {"switches_set": 1}} and setting(rt, "SIM_SCR_ENGINE_AVAILABLE") == "false"
    assert rt.rows("SELECT updated_by FROM dir.app_setting WHERE setting_key = 'SIM_SCR_ENGINE_AVAILABLE'") == [("seed",)]
    op("set-switch", name="SIM_SCR_ENGINE_AVAILABLE", value="true")
    assert setting(rt, "SIM_SCR_ENGINE_AVAILABLE") == "true" and rt.count("dir.app_setting") == 1


@pytest.mark.parametrize("name,value", [("SIM_SCR_ENGINE_AVAILABLE", "perhaps"), ("SIM_TF_FEE_QUOTE_TTL_MINUTES", "-5"), ("SIM_TF_FEE_QUOTE_TTL_MINUTES", "1441"), ("SIM_TF_REFUSAL_FAULT", "http_404"),
                                        ("SIM_TF_REFUSAL_FAULT_FIRST_N", "21"), ("G4_LIMIT_USD", "1"), ("DEFAULT_PLACE", "Atlantis"), ("", "x"), ("sim_scr_engine_available", "true")])
def test_only_the_simulator_switches_with_valid_values_can_be_set(rt, name, value):
    with pytest.raises(ArgumentError) as err:
        op("set-switch", name=name, value=value)
    assert err.value.exit_code == 2 and rt.count("dir.app_setting") == 0


def test_a_new_fault_setting_starts_the_served_call_count_again(rt):
    rt.raw.execute("INSERT INTO tfs.sim_fault_state (fault_key, calls_served) VALUES ('SIM_TF_REFUSAL_FAULT', 5)")
    rt.raw.commit()
    op("set-switch", name="SIM_TF_REFUSAL_FAULT", value="http_5xx")
    assert rt.count("tfs.sim_fault_state") == 0


def test_restore_switches_puts_every_default_back(rt):
    for name, value in (("SIM_SCR_ENGINE_AVAILABLE", "false"), ("SIM_TF_FEE_QUOTE_TTL_MINUTES", "0"), ("SIM_TF_REFUSAL_FAULT_FIRST_N", "2")):
        op("set-switch", name=name, value=value)
    assert op("restore-switches")["counts"] == {"switches_restored": len(plan.SWITCHES)}
    assert all(setting(rt, k) == sw.default for k, sw in plan.SWITCHES.items())


def test_the_engine_switch_is_what_sim_screening_reads(rt):
    from sim_screening import repository

    seed_baseline()
    cur = rt.raw.cursor()
    assert repository.load_config(cur).engine_available is True
    op("set-switch", name="SIM_SCR_ENGINE_AVAILABLE", value="false")
    assert repository.load_config(cur).engine_available is False
    op("restore-switches")
    assert repository.load_config(cur).engine_available is True


# ------------------------------------------------------------------ SC-8
def test_the_list_update_creates_the_version_the_dataset_names_and_keeps_the_old_one(rt):
    seed_baseline()
    out = op("list-update", file="SC-8")
    assert out["counts"] == {"list_updates_applied": 1, "list_entries_added": 1, "list_entries_copied": 5}
    assert rt.rows("SELECT version_no, is_active, label FROM scr.list_version WHERE publisher = 'SYN-LIST-A' ORDER BY version_no") == [
        ("2026.11.1", 0, "Synthetic consolidated list A (demo)"), ("2026.11.2", 1, "Synthetic consolidated list A (demo), update adding one entry")]
    assert rt.count("scr.sanctions_list_entry") == 5 + 2 + 6                               # list A v1 (5), list B (2), list A v2 (6)
    new = rt.rows("SELECT name, aliases_json, identifiers_json, country FROM scr.sanctions_list_entry WHERE entry_ref = 'A-0006'")
    assert new == [("Santos Highland Coffee Ltda", json.dumps(["Highland Coffee Santos"]), json.dumps({"registration": "SYN-REG-XR-9012"}), "XR")]
    assert rt.rows("SELECT version_no FROM scr.list_version WHERE publisher = 'SYN-LIST-B'") == [("2026.11.1",)]


def test_the_list_update_is_idempotent(rt):
    seed_baseline()
    op("list-update", file="SC-8")
    before = rt.dump("scr.sanctions_list_entry"), rt.dump("scr.list_version")
    assert op("list-update", file="SC-8")["counts"] == {"list_updates_applied": 0, "list_updates_already_present": 1}
    assert (rt.dump("scr.sanctions_list_entry"), rt.dump("scr.list_version")) == before


def test_sim_screening_reads_the_update_and_screens_the_hp1_beneficiary_against_it(rt):
    """The state the hook leaves is what sim-screening's own repository and engine read: the entry matches the HP-1 beneficiary, the baseline did not."""
    from sim_screening import engine, repository

    seed_baseline()
    cur = rt.raw.cursor()
    subject = {"parties": [{"party_ref": "PB", "role": "beneficiary", "original_name": "Santos Highland Coffee Ltda", "variants": [], "country": "BR", "identifiers": []}]}
    assert engine.run_screening(subject, repository.load_data(cur)).overall == "clear"
    op("list-update", file="SC-8")
    out = engine.run_screening(subject, repository.load_data(cur))
    hit = out.results[0]
    assert out.overall == "potential_match" and hit.entry.entry_ref == "A-0006" and hit.entry.publisher == "SYN-LIST-A" and hit.score >= 0.85
    assert {(v.publisher, v.version_no) for v in repository.load_data(cur).versions} == {("SYN-LIST-A", "2026.11.2"), ("SYN-LIST-B", "2026.11.1")}


def test_the_digest_is_the_one_sim_screening_stores_for_a_version_it_creates(rt):
    from sim_screening import repository

    seed_baseline()
    op("list-update", file="SC-8")
    cur = rt.raw.cursor()
    stored = rt.rows("SELECT sha256 FROM scr.list_version WHERE publisher = 'SYN-LIST-A' AND version_no = '2026.11.2'")[0][0]
    entries = repository.entries_of(cur, "SYN-LIST-A", "2026.11.2")
    digest = repository.list_sha([{"entry_ref": e["entry_ref"], "entry_type": e["entry_type"], "name": e["name"], "aliases": json.loads(e["aliases_json"]), "script": e["script"],
                                   "country": e["country"], "identifiers": json.loads(e["identifiers_json"])} for e in entries])
    assert stored == digest


@pytest.mark.parametrize("name", ["sc-8", "../etc/passwd", "SC-8.json", "SC-99", "ZZ-1"])
def test_a_list_update_must_be_a_dataset_file_by_scenario_id(rt, name):
    seed_baseline()
    with pytest.raises(ArgumentError):
        op("list-update", file=name)


def test_the_list_update_defaults_to_the_sc8_file(rt):
    seed_baseline()
    assert op("list-update")["counts"]["list_updates_applied"] == 1 and setting(rt, "DEMO_RUN_DATE") == "2026-11-23"


def test_the_list_update_needs_the_baseline_first(rt):
    with pytest.raises(ArgumentError):
        op("list-update", file="SC-8")


def test_restore_lists_returns_to_the_baseline(rt):
    seed_baseline()
    op("list-update", file="SC-8")
    out = op("restore-lists")
    assert out["counts"] == {"list_entries_removed": 6, "list_versions_removed": 1}
    assert rt.rows("SELECT publisher, version_no, is_active FROM scr.list_version ORDER BY publisher") == [("SYN-LIST-A", "2026.11.1", 1), ("SYN-LIST-B", "2026.11.1", 1)]


# ------------------------------------------------------------------ RL-3
def test_expire_fee_quote_puts_the_expiry_in_the_past_and_only_for_that_presentation(rt):
    rt.raw.execute("INSERT INTO tfs.fee_quote (fee_quote_id, presentation_ref, amount, currency, quoted_at, expires_at, quote_sha256) VALUES ('FQ-1', 'PRS-A', '1', 'USD', 'a', '2026-11-23 10:30:00', 'c')")
    rt.raw.execute("INSERT INTO tfs.fee_quote (fee_quote_id, presentation_ref, amount, currency, quoted_at, expires_at, quote_sha256) VALUES ('FQ-2', 'PRS-B', '1', 'USD', 'a', '2026-11-23 10:30:00', 'c')")
    rt.raw.commit()
    assert op("expire-fee-quote", presentationRef="PRS-A")["counts"] == {"fee_quotes_expired": 1}
    assert rt.rows("SELECT fee_quote_id, expires_at FROM tfs.fee_quote ORDER BY fee_quote_id") == [("FQ-1", "2026-11-23 09:29:00"), ("FQ-2", "2026-11-23 10:30:00")]


@pytest.mark.parametrize("ref", ["", "PRS A", "PRS-1'; DROP TABLE x;--", "x" * 40])
def test_expire_fee_quote_validates_the_reference(rt, ref):
    with pytest.raises(ArgumentError):
        op("expire-fee-quote", presentationRef=ref)


def test_expire_fee_quote_without_a_quote_says_so(rt):
    with pytest.raises(ArgumentError) as err:
        op("expire-fee-quote", presentationRef="PRS-NONE")
    assert "no fee quote" in str(err.value)


def test_a_zero_minute_quote_lifetime_is_a_valid_switch_value(rt):
    op("set-switch", name="SIM_TF_FEE_QUOTE_TTL_MINUTES", value="0")
    assert setting(rt, "SIM_TF_FEE_QUOTE_TTL_MINUTES") == "0"


def test_unknown_operations_are_refused(rt):
    with pytest.raises(ArgumentError):
        op("open-a-hold")
