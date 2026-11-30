"""``reset``: runtime data deleted, ledger tables never touched, switches and lists restored, relative dates re-seeded."""

from __future__ import annotations

import json
import re

import pytest

import tfdemo_seed
from conftest import RUN_DATE, statement_tables
from tfdemo_seed import plan
from tfdemo_seed.errors import ArgumentError

SUBSET = ["HP-1", "SC-1"]
GUID = "11111111-2222-4333-8444-555555555555"


def seed(**args):
    return tfdemo_seed.main("seed", {"runDate": RUN_DATE.isoformat(), "scenarios": SUBSET, **args})


def reset(**args):
    return tfdemo_seed.main("reset", {"runDate": RUN_DATE.isoformat(), "scenarios": SUBSET, **args})


def exec_(rt, sql, params=()):
    rt.raw.execute(sql, params)
    rt.raw.commit()


def populate_runtime(rt):
    """One row in every kind of table: runtime, ledger, retained, directory."""
    exec_(rt, "INSERT INTO wf.presentation (presentation_ref, credit_ref, presentation_date, place, amount, currency) VALUES ('PRS-20261123-AAAAAA', 'DLC-26-00001', '2026-11-23', 'Dubai', '46000', 'USD')")
    exec_(rt, "INSERT INTO wf.workflow_state (presentation_ref, state) VALUES ('PRS-20261123-AAAAAA', 'RECEIVED')")
    exec_(rt, "INSERT INTO wf.workflow_event (presentation_ref, event_type, actor) VALUES ('PRS-20261123-AAAAAA', 'registered', 'x')")
    exec_(rt, "INSERT INTO wf.clock (presentation_ref, clock_type, due_at) VALUES ('PRS-20261123-AAAAAA', 'issue_by', '2026-11-30 13:00:00')")
    exec_(rt, "INSERT INTO apr.approval_gate (gate_id, presentation_ref, gate) VALUES (?, 'PRS-20261123-AAAAAA', 'G1')", (GUID,))
    exec_(rt, "INSERT INTO apr.signer_history (token_id, presentation_ref, gate, approver_oid, role) VALUES (?, 'PRS-20261123-AAAAAA', 'G1', ?, 'Examiner')", (GUID, GUID))
    exec_(rt, "INSERT INTO apr.approval_token (token_id, gate_id, presentation_ref, gate) VALUES (?, ?, 'PRS-20261123-AAAAAA', 'G1')", (GUID, GUID))
    exec_(rt, "INSERT INTO wf.journal (presentation_ref, seq, event_type, actor, payload_hash, prev_hash, entry_hash, at) VALUES ('PRS-20261123-AAAAAA', 1, 'registered', 'x', 'p', 'z', 'e1', '2026-11-23')")
    exec_(rt, "INSERT INTO cbs.used_nonce (nonce, token_id, presentation_ref, gate) VALUES (?, ?, 'PRS-20261123-AAAAAA', 'G3')", (GUID, GUID))
    exec_(rt, "INSERT INTO pay.used_nonce (nonce, token_id, presentation_ref, gate) VALUES (?, ?, 'PRS-20261123-AAAAAA', 'G4')", (GUID, GUID))
    exec_(rt, "INSERT INTO tf.agent_switch (agent_name, enabled, changed_by, reason) VALUES ('examination', 0, 'workflow', 'stopped for the demo')")
    exec_(rt, "INSERT INTO tfs.fee_quote (fee_quote_id, presentation_ref, amount, currency, quoted_at, expires_at, quote_sha256) VALUES ('FQ-1', 'PRS-20261123-AAAAAA', '220', 'USD', 'a', 'b', 'c')")
    exec_(rt, "INSERT INTO tfs.approved_case (presentation_ref, credit_ref, beneficiary_id, amount, currency, amount_usd, g4_required) VALUES ('PRS-20261123-AAAAAA', 'DLC-26-00001', 'BEN-1', '1', 'USD', '1', 0)")
    exec_(rt, "INSERT INTO cbs.hold (hold_id, presentation_ref, screening_run_id, amount, currency, reason_code, placed_by_agent) VALUES (?, 'PRS-20261123-AAAAAA', 'SR-1', '1', 'USD', 'x', 'screening')", (GUID,))
    exec_(rt, "INSERT INTO cbs.hold_clock (hold_id, clock_type, started_at, due_at) VALUES (?, 'freeze', 'a', 'b')", (GUID,))
    exec_(rt, "INSERT INTO scr.screening_run (run_id, presentation_ref, moment, requested_by, settings_id) VALUES ('SR-1', 'PRS-20261123-AAAAAA', 'initial', 'screening', 'default-v1')")
    exec_(rt, "INSERT INTO scr.screening_result (result_id, run_id, subject_role, outcome) VALUES ('r1', 'SR-1', 'applicant', 'clear')")
    exec_(rt, "INSERT INTO pay.payment_instruction (instruction_id, presentation_ref, idempotency_key, amount, currency, amount_usd, g4_required, beneficiary_id, instruction_sha256, requested_by_agent) VALUES (?, 'PRS-20261123-AAAAAA', 'k', '1', 'USD', '1', 0, 'BEN-1', 's', 'release')", (GUID,))
    exec_(rt, "INSERT INTO pay.exception_item (exception_id, instruction_id, presentation_ref, reason_code) VALUES (?, ?, 'PRS-20261123-AAAAAA', 'OPEN_HOLD')", (GUID, GUID))
    exec_(rt, "INSERT INTO doc.document (document_id, presentation_ref) VALUES (?, 'PRS-20261123-AAAAAA')", (GUID,))
    exec_(rt, "INSERT INTO dir.user_directory (upn, oid, display_name, roles, enabled) VALUES ('tf.tradeops@x.test', ?, 'Trade ops', '[\"TradeOps.Officer\"]', 1)", (GUID,))


def test_reset_deletes_every_runtime_table_and_nothing_that_must_survive(rt):
    seed()
    populate_runtime(rt)
    before = {t: rt.dump(t) for t in (*plan.LEDGER, *plan.RETAINED, *plan.DIRECTORY, *plan.REFERENCE_SEEDED) if t not in ("dir.app_setting", "scr.list_version")}
    out = reset()
    assert out["status"] == "ok" and out["counts"]["reset_rows_deleted"] == 15 and out["counts"]["reset_tables_missing"] == 0
    for t in plan.RUNTIME:
        assert rt.count(t) == 0, f"{t} still has rows"
    for t, rows in before.items():
        assert rt.dump(t) == rows, f"{t} changed"                      # ledger, nonces, kill switches, directory, reference data: untouched
    assert rt.count("apr.approval_token") == 1 and rt.count("wf.journal") == 1 and rt.count("tf.agent_switch") == 1 and rt.count("dir.user_directory") == 1


def test_no_statement_of_a_reset_names_a_ledger_table_or_a_retained_one(rt):
    seed()
    populate_runtime(rt)
    rt.statements.clear()
    reset()
    text = "\n".join(sql for sql, _ in rt.statements)
    for t in (*plan.LEDGER, *plan.RETAINED, *plan.DIRECTORY):
        assert t not in text, f"a reset statement mentions {t}"
    assert not re.search(r"\b(TRUNCATE|DROP|ALTER)\b", text, re.IGNORECASE)
    assert {t for t in statement_tables(rt.statements) if t in plan.RUNTIME} == set(plan.RUNTIME)


def test_a_reset_deletes_children_before_parents_in_the_statements_it_sends(rt):
    seed()
    populate_runtime(rt)
    rt.statements.clear()
    reset()
    deletes = [m.group(1) for sql, _ in rt.statements if (m := re.match(r"DELETE FROM ([a-z]+\.[a-z_]+)$", sql))]
    assert [t for t in deletes if t in plan.RUNTIME] == list(plan.RUNTIME)


def test_the_kill_switch_state_is_the_workflows_and_survives(rt):
    seed()
    populate_runtime(rt)
    reset()
    assert rt.rows("SELECT agent_name, enabled, changed_by FROM tf.agent_switch") == [("examination", 0, "workflow")]


def test_the_served_fault_count_starts_again(rt):
    seed()
    populate_runtime(rt)
    exec_(rt, "INSERT INTO tfs.sim_fault_state (fault_key, calls_served) VALUES ('SIM_TF_REFUSAL_FAULT', 3)")
    reset()
    assert rt.count("tfs.sim_fault_state") == 0


def test_switches_and_lists_return_to_the_baseline(rt):
    seed()
    for name, value in (("SIM_SCR_ENGINE_AVAILABLE", "false"), ("SIM_TF_FEE_QUOTE_TTL_MINUTES", "0"), ("SIM_TF_REFUSAL_FAULT", "http_5xx")):
        tfdemo_seed.main("seed", {"operation": "set-switch", "name": name, "value": value})
    tfdemo_seed.main("seed", {"operation": "list-update", "file": "SC-8"})
    assert rt.count("scr.list_version") == 3
    reset()
    settings = dict(rt.rows("SELECT setting_key, setting_value FROM dir.app_setting"))
    assert all(settings[k] == sw.default for k, sw in plan.SWITCHES.items())
    assert rt.rows("SELECT version_no, is_active FROM scr.list_version ORDER BY publisher") == [("2026.11.1", 1), ("2026.11.1", 1)] and rt.count("scr.sanctions_list_entry") == 7
    assert settings["DEMO_RESET_AT"] == "2026-11-23T09:30:00Z"


def test_relative_dates_are_seeded_again_for_a_new_run_date_and_the_packs_follow(rt):
    seed()
    first_pack = rt.blobs["scenario-packs"]["HP-1/pack.json"][0]
    reset(runDate="2026-12-07")
    assert {r[0][:10] for r in rt.rows("SELECT issued_at FROM tfs.lc_master")} == {"2026-10-28"}
    assert dict(rt.rows("SELECT setting_key, setting_value FROM dir.app_setting"))["DEMO_RUN_DATE"] == "2026-12-07"
    assert rt.blobs["scenario-packs"]["HP-1/pack.json"][0] != first_pack
    assert json.loads(rt.blobs["scenario-packs"]["_index/scenario-index.json"][0])["run_date"] == "2026-12-07"


def test_the_layout_cache_container_is_never_written_or_emptied(rt):
    seed()
    rt.blobs["layout"]["ab" * 32 + ".json"] = (b"{}", "application/json")
    reset()
    assert list(rt.blobs["layout"]) == ["ab" * 32 + ".json"]


def test_reseed_can_be_switched_off_and_packs_can_be_skipped(rt):
    seed()
    packs_before = dict(rt.blobs["scenario-packs"])
    exec_(rt, "UPDATE tfs.lc_master SET applicant_name = 'edited'")
    out = reset(reseed=False)
    assert rt.rows("SELECT DISTINCT applicant_name FROM tfs.lc_master") == [("edited",)] and "scenario_rows" not in out["counts"]
    out = reset(packs=False)
    assert rt.rows("SELECT DISTINCT applicant_name FROM tfs.lc_master") != [("edited",)] and "packs" not in out["counts"] and rt.blobs["scenario-packs"] == packs_before


def test_an_uncovered_run_date_fails_before_anything_is_deleted(rt):
    seed()
    populate_runtime(rt)
    rt.statements.clear()
    with pytest.raises(ArgumentError):
        reset(runDate="2027-06-01")
    assert rt.statements == [] and rt.count("wf.presentation") == 1


def test_an_older_schema_without_some_runtime_tables_is_tolerated_and_reported(rt):
    seed()
    rt.raw.execute("DROP TABLE wf.hold_clock")
    out = reset()
    assert out["counts"]["reset_tables_missing"] == 1


def test_a_reset_twice_is_the_same_as_once(rt, tables):
    seed()
    populate_runtime(rt)
    reset()
    first = {t: rt.dump(t) for t in tables}
    reset()
    second = {t: rt.dump(t) for t in tables}
    assert {t: v for t, v in first.items() if t != "dir.app_setting"} == {t: v for t, v in second.items() if t != "dir.app_setting"}


@pytest.mark.parametrize("args", [{"reseed": "no"}, {"packs": 1}])
def test_flags_must_be_booleans(rt, args):
    with pytest.raises(ArgumentError):
        reset(**args)
