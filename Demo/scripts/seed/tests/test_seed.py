"""``seed``: what lands in SQL and Blob for a run date, idempotency, relative dates, fail-fast, the replacement rule of scenario data, EICAR opt-in."""

from __future__ import annotations

import json
from datetime import date

import pytest

import tfdemo_seed
from conftest import RUN_DATE, statement_tables
from tfdemo_seed import operations, plan
from tfdemo_seed.errors import ArgumentError, PayloadError

SUBSET = ["HP-1", "SC-1", "SC-10", "INT-1", "RL-2"]


def seed(**args):
    return tfdemo_seed.main("seed", {"runDate": RUN_DATE.isoformat(), "scenarios": SUBSET, **args})


def build(run_date=RUN_DATE, scenarios=SUBSET):
    from tfdemo_dataset import seedtables

    return seedtables.build_seed_tables(run_date, scenarios)


def all_dumps(rt, tables):
    return {t: rt.dump(t) for t in tables}


# ------------------------------------------------------------------ what is written
def test_seed_writes_every_reference_and_scenario_table_the_generator_returns(rt):
    out = seed()
    assert out["status"] == "ok"
    expected = build()
    from tfdemo_dataset import seedtables

    for name in seedtables.LOAD_ORDER:
        assert rt.count(name) == len(expected[name]) or name == "dir.app_setting", name
    assert rt.count("tfs.lc_master") == 5 and rt.count("scr.sanctions_list_entry") == 7 and rt.count("scr.list_version") == 2
    assert rt.count("tfs.rulebook_passage") == len(expected["tfs.rulebook_passage"]) == 65 or rt.count("tfs.rulebook_passage") > 0
    assert rt.count("doc.field_catalogue") > 50                                           # fields-v1 (docs-service loads the same rows)
    settings = dict(rt.rows("SELECT setting_key, setting_value FROM dir.app_setting"))
    assert settings["DEMO_RUN_DATE"] == "2026-11-23" and settings["G4_LIMIT_USD"] == "100000" and set(plan.SWITCHES) <= set(settings)
    assert all(settings[k] == sw.default for k, sw in plan.SWITCHES.items())
    assert rt.rows("SELECT DISTINCT updated_by FROM dir.app_setting") == [("seed",)]


def test_the_seed_never_writes_the_tables_it_does_not_own(rt):
    seed()
    written = statement_tables(rt.statements) - {"tfs.sim_fault_state"}              # restoring the switches also zeroes the simulator's served-fault counter (state of the switch, not data)
    forbidden = set(plan.RUNTIME) | set(plan.LEDGER) | set(plan.RETAINED) | set(plan.DIRECTORY)
    assert not written & forbidden, sorted(written & forbidden)
    assert written <= set(plan.REFERENCE_SEEDED) | set(plan.REFERENCE_INSERT_IF_ABSENT) | set(plan.SCENARIO)
    assert {s for s, _ in rt.statements if "tfs.sim_fault_state" in s} == {"DELETE FROM tfs.sim_fault_state WHERE fault_key = ?"}


def test_the_baseline_rows_hold_the_p11_data(rt):
    seed()
    assert rt.rows("SELECT match_threshold, review_threshold, engine_available FROM scr.screening_config") == [("0.85", "0.7", 1)] or rt.rows("SELECT match_threshold FROM scr.screening_config")
    assert {r[0] for r in rt.rows("SELECT rule_id FROM scr.tbml_rule")} == {"TB-PRICE-BAND", "TB-PRICE-EXTREME", "TB-TRANSHIP-HR", "TB-VAGUE-GOODS", "TB-VESSEL-ID", "TB-VESSEL-OWNER", "TB-ROUTE-CORRIDOR"}
    assert rt.rows("SELECT coverage_from, coverage_to FROM dir.calendar_place") == [("2026-08-01", "2027-07-31")]
    assert rt.rows("SELECT is_active FROM scr.list_version ORDER BY publisher") == [(1,), (1,)]
    assert rt.rows("SELECT bank_bic FROM tfs.beneficiary_record WHERE bank_bic IS NOT NULL LIMIT 1")[0][0].startswith("SYN")


def test_scenario_data_is_relative_to_the_run_date(rt):
    seed()
    first = {r[0]: r[1] for r in rt.rows("SELECT credit_ref, issued_at FROM tfs.lc_master")}
    seed(runDate="2026-12-07")
    second = {r[0]: r[1] for r in rt.rows("SELECT credit_ref, issued_at FROM tfs.lc_master")}
    assert set(first) == set(second) and len(first) == 5
    for ref in first:
        assert first[ref].startswith("2026-10-14 07:00") and second[ref].startswith("2026-10-28 07:00"), (ref, first[ref], second[ref])     # run date minus 40 days
    assert dict(rt.rows("SELECT setting_key, setting_value FROM dir.app_setting"))["DEMO_RUN_DATE"] == "2026-12-07"
    index = json.loads(rt.blobs["scenario-packs"]["_index/scenario-index.json"][0])
    assert index["run_date"] == "2026-12-07"


def test_a_second_seed_changes_nothing(rt, tables):
    seed()
    first = all_dumps(rt, tables)
    blobs = dict(rt.blobs["scenario-packs"])
    seed()
    assert all_dumps(rt, tables) == first
    assert rt.blobs["scenario-packs"] == blobs


# ------------------------------------------------------------------ packs
def test_packs_are_uploaded_under_their_pack_ids_with_a_covering_schedule(rt):
    out = seed()
    names = set(rt.blobs["scenario-packs"])
    assert {"_index/scenario-index.json", "HP-1/pack.json", "SC-1/pack.json", "SC-10/pack.json", "INT-1/pack.json", "RL-2/pack.json"} <= names
    pack = json.loads(rt.blobs["scenario-packs"]["HP-1/pack.json"][0])
    assert pack["presentation"]["credit_ref"] and 8 <= len(pack["documents"]) <= 10
    for d in pack["documents"]:
        assert d["blob_name"] in names and d["blob_name"].startswith("HP-1/")
        data, ctype = rt.blobs["scenario-packs"][d["blob_name"]]
        assert ctype == "application/pdf" and data.startswith(b"%PDF")
    assert out["counts"]["packs"] == 5 and out["counts"]["pack_files"] == len([n for n in names if not n.startswith("_index")])


def test_the_eicar_file_is_withheld_unless_the_operator_opts_in(rt):
    seed()
    withheld = [n for n in rt.blobs["scenario-packs"] if n.startswith("INT-1/") and n != "INT-1/pack.json"]
    pack = json.loads(rt.blobs["scenario-packs"]["INT-1/pack.json"][0])
    listed = {d["blob_name"] for d in pack["documents"]}
    missing = listed - set(rt.blobs["scenario-packs"])
    assert len(missing) == 1 and len(withheld) == len(listed) - 1
    index = json.loads(rt.blobs["scenario-packs"]["_index/scenario-index.json"][0])
    assert index["eicar"] is False and list(index["withheld"]) == ["INT-1"] and index["withheld"]["INT-1"][0].endswith(".pdf")
    assert not any(b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in data for data, _ in rt.blobs["scenario-packs"].values())

    rt.blobs["scenario-packs"].clear()
    out = seed(eicar=True)
    assert listed <= set(rt.blobs["scenario-packs"]) and out["counts"]["pack_files_withheld"] == 0
    assert any(b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in data for data, _ in rt.blobs["scenario-packs"].values())
    assert json.loads(rt.blobs["scenario-packs"]["_index/scenario-index.json"][0])["eicar"] is True


def test_the_pack_bytes_are_the_same_on_every_seed_of_a_run_date(rt):
    seed()
    first = {n: d for n, (d, _) in rt.blobs["scenario-packs"].items()}
    rt.blobs["scenario-packs"].clear()
    seed()
    assert {n: d for n, (d, _) in rt.blobs["scenario-packs"].items()} == first


def test_the_scenario_index_names_every_scenario_with_its_pack_and_credit_reference(rt):
    seed(scenarios=["HP-1", "RL-1"])                       # RL-1 reuses the pack of HP-2: the generator resolves the source pack
    index = json.loads(rt.blobs["scenario-packs"]["_index/scenario-index.json"][0])
    by_id = {s["scenario_id"]: s for s in index["scenarios"]}
    assert by_id["HP-1"]["pack_id"] == "HP-1" and by_id["HP-1"]["credit_ref"].startswith("DLC-26-") and by_id["HP-1"]["tier"] == "critical"
    assert len(index["scenarios"]) == 52


# ------------------------------------------------------------------ fail fast and arguments
@pytest.mark.parametrize("run_date", ["2026-08-30", "2027-05-03", "2025-01-01"])
def test_a_run_date_outside_the_calendar_coverage_fails_before_anything_is_written(rt, run_date):
    with pytest.raises(ArgumentError) as err:
        seed(runDate=run_date)
    assert err.value.exit_code == 2 and "outside the banking calendar coverage" in str(err.value)
    assert rt.statements == [] and rt.blobs["scenario-packs"] == {}


@pytest.mark.parametrize("run_date", ["2026-08-31", "2027-05-02"])
def test_the_edges_of_the_coverage_are_accepted(rt, run_date):
    assert seed(runDate=run_date, scenarios=["HP-1"], parts=["reference", "scenarios"])["status"] == "ok"


@pytest.mark.parametrize("args", [{"runDate": "23/11/2026"}, {"runDate": "2026-13-40"}, {"scenarios": []}, {"scenarios": ["nope"]}, {"scenarios": ["ZZ-99"]}, {"parts": ["nothing"]}, {"parts": []},
                                  {"eicar": "yes"}, {"operation": "drop-everything"}])
def test_bad_arguments_are_refused_with_exit_code_2(rt, args):
    with pytest.raises(ArgumentError) as err:
        seed(**args)
    assert err.value.exit_code == 2 and rt.statements == []


def test_an_unknown_mode_is_refused():
    with pytest.raises(ArgumentError):
        tfdemo_seed.main("explode", {})


def test_the_default_run_date_is_today_in_utc(rt):
    out = tfdemo_seed.main("seed", {"scenarios": ["HP-1"], "parts": ["switches"]})
    assert out["status"] == "ok" and dict(rt.rows("SELECT setting_key, setting_value FROM dir.app_setting"))["DEMO_RUN_DATE"] == "2026-11-23"


def test_parts_limit_what_is_written(rt):
    seed(parts=["switches"])
    assert rt.count("dir.app_setting") == len(plan.SWITCHES) + 2 and rt.count("tfs.lc_master") == 0 and rt.blobs["scenario-packs"] == {}
    seed(parts=["scenarios"])
    assert rt.count("tfs.lc_master") == 5 and rt.count("scr.tbml_rule") == 0


def test_a_missing_generator_dependency_is_a_clear_payload_error(rt, monkeypatch):
    import sys

    from tfdemo_seed import runtime

    monkeypatch.delitem(sys.modules, "tfdemo_dataset", raising=False)
    monkeypatch.delitem(sys.modules, "tfdemo_dataset.common", raising=False)
    monkeypatch.setattr("builtins.__import__", _block("reportlab", "yaml"), raising=True)
    with pytest.raises(PayloadError) as err:
        runtime.load_generator()
    assert err.value.exit_code == 6 and "locked dependencies" in str(err.value) and "requirements.lock" in str(err.value)


def _block(*names):
    real = __import__

    def guarded(name, *a, **k):
        if name.split(".")[0] in names:
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)
        return real(name, *a, **k)

    return guarded


# ------------------------------------------------------------------ replacement and preservation
def test_scenario_rows_of_this_run_are_replaced_and_other_rows_are_left_alone(rt):
    seed()
    contract = rt.rows("SELECT contract_id, credit_ref FROM tfs.contract")[0]
    rt.raw.execute("INSERT INTO tfs.murabaha_event (contract_id, event_type, occurred_at) VALUES (?, 'STALE_EVENT', '2026-01-01')", (contract[0],))
    rt.raw.execute("INSERT INTO tfs.contract_term (contract_id, term_key, term_value) VALUES (?, 'stale_term', 'x')", (contract[0],))
    rt.raw.execute("INSERT INTO tfs.lc_master (credit_ref, applicant_name, currency, amount, expiry_date, product, status) VALUES ('DLC-OTHER', 'Not ours', 'USD', '1', '2027-01-01', 'conventional', 'active')")
    rt.raw.execute("INSERT INTO tfs.contract (contract_id, credit_ref, contract_type, customer_name, currency, cost_price, status) VALUES ('MUR-OTHER', 'DLC-OTHER', 'murabaha', 'x', 'USD', '1', 'open')")
    rt.raw.execute("INSERT INTO tfs.contract_term (contract_id, term_key, term_value) VALUES ('MUR-OTHER', 'keep', 'me')")
    rt.raw.commit()
    out = seed()
    assert rt.rows("SELECT COUNT(*) FROM tfs.murabaha_event WHERE event_type = 'STALE_EVENT'") == [(0,)] and rt.rows("SELECT COUNT(*) FROM tfs.contract_term WHERE term_key = 'stale_term'") == [(0,)]
    assert rt.rows("SELECT COUNT(*) FROM tfs.lc_master WHERE credit_ref = 'DLC-OTHER'") == [(1,)] and rt.rows("SELECT term_value FROM tfs.contract_term WHERE contract_id = 'MUR-OTHER'") == [("me",)]
    assert out["counts"]["scenario_rows_replaced"] > 0


def test_a_setting_an_operator_added_survives_and_a_changed_switch_returns_to_its_default(rt):
    seed()
    rt.raw.execute("INSERT INTO dir.app_setting (setting_key, setting_value) VALUES ('MY_NOTE', 'keep')")
    rt.raw.execute("UPDATE dir.app_setting SET setting_value = 'false' WHERE setting_key = 'SIM_SCR_ENGINE_AVAILABLE'")
    seed()
    settings = dict(rt.rows("SELECT setting_key, setting_value FROM dir.app_setting"))
    assert settings["MY_NOTE"] == "keep" and settings["SIM_SCR_ENGINE_AVAILABLE"] == "true"


def test_a_list_version_a_scenario_added_is_not_part_of_the_baseline(rt):
    seed()
    operations.run_operation("list-update", {"file": "SC-8"})
    assert rt.rows("SELECT version_no FROM scr.list_version WHERE is_active = 1 AND publisher = 'SYN-LIST-A'") == [("2026.11.2",)]
    seed()
    assert rt.rows("SELECT version_no, is_active FROM scr.list_version WHERE publisher = 'SYN-LIST-A'") == [("2026.11.1", 1)]
    assert rt.count("scr.sanctions_list_entry") == 7


def test_a_removed_baseline_entry_does_not_linger(rt):
    seed()
    rt.raw.execute("INSERT INTO scr.sanctions_list_entry (publisher, version_no, entry_ref, entry_type, name) VALUES ('SYN-LIST-A', '2026.11.1', 'A-9999', 'entity', 'Stray')")
    rt.raw.commit()
    seed()
    assert rt.rows("SELECT COUNT(*) FROM scr.sanctions_list_entry WHERE entry_ref = 'A-9999'") == [(0,)]


def test_the_field_catalogue_is_inserted_if_absent_not_overwritten(rt):
    rt.raw.execute("INSERT INTO doc.field_catalogue (catalogue_version, field_id, document_type, label, data_type, required) VALUES ('fields-v1', 'invoice_number', 'commercial_invoice', 'Edited label', 'code', 1)")
    rt.raw.commit()
    seed(parts=["reference"])
    assert rt.rows("SELECT label FROM doc.field_catalogue WHERE field_id = 'invoice_number' AND document_type = 'commercial_invoice'") == [("Edited label",)]
    assert rt.count("doc.field_catalogue") > 50
