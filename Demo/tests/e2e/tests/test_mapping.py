from __future__ import annotations

import json
from pathlib import Path

import pytest

from tfe2e import plan, steps as S
from tfe2e.scenarios import PackCatalog, load_scenarios
from tfe2e.config import RunConfig
from conftest import RUN_DATE

SCS = load_scenarios()


def test_52_scenarios_23_critical_one_file_each():
    assert len(SCS) == 52 and sum(s.critical for s in SCS) == 23
    assert len({s.id for s in SCS}) == 52
    crit = {"HP-1", "HP-2", "HP-4", "RJ-1", "RJ-9", "RJ-12", "SH-1", "SH-6", "SH-7", "SC-1", "SC-9", "SC-10", "RL-1b", "RL-4", "RL-5", "WF-1b", "WF-2", "WF-2b", "WF-3", "WF-5", "WF-6", "WF-8", "INT-1"}
    assert {s.id for s in SCS if s.critical} == crit


def test_dry_run_every_scenario_maps_to_runner_steps_and_checks():
    errors = [p for p in plan.validate(SCS) if p.severity == "error"]
    assert errors == [], [str(e) for e in errors]


def test_a_subset_validates_against_every_known_scenario_for_its_pack_origin():
    subset = [s for s in SCS if s.id in ("WF-2", "WF-2b")]
    assert subset and all(isinstance(s.pack, dict) for s in subset)                                      # both reuse another scenario's pack
    origins = {s.pack_id for s in subset}
    assert not origins & {s.id for s in subset}                                                          # ... which is not in the subset
    errors = [p for p in plan.validate(subset, known_ids=[s.id for s in SCS]) if p.severity == "error"]
    assert errors == [], [str(e) for e in errors]
    assert [p for p in plan.validate(subset) if "unknown scenario" in p.message]                          # without the known ids the old check still sees only the subset


def test_a_pack_origin_that_no_scenario_has_is_still_an_error_with_known_ids():
    sc = load_scenarios(ids=["WF-2"])[0]
    sc.pack = {"from": "NOPE-9"}
    msgs = [p.message for p in plan.validate([sc], known_ids=[s.id for s in SCS]) if p.severity == "error"]
    assert any("unknown scenario NOPE-9" in m for m in msgs)


def test_the_cli_validates_a_subset_run_against_all_scenarios(capsys):
    from tfe2e import cli

    assert cli.main(["dry-run", "--scenario", "WF-2,WF-2b"]) == 0
    out = capsys.readouterr().out
    assert "unknown scenario" not in out and "2 scenario(s)" in out


def test_dry_run_with_the_real_pack_catalogue_finds_every_pack(catalog):
    errors = [p for p in plan.validate(SCS, catalog) if p.severity == "error"]
    assert errors == [], [str(e) for e in errors]
    assert catalog.get("HP-1").credit_ref.startswith("DLC-") and catalog.get("WF-1").presentation_date != catalog.get("HP-1").presentation_date


def test_dry_run_catches_an_unknown_action_a_bad_decision_word_and_an_unmapped_key():
    sc = load_scenarios(ids=["HP-1"])[0]
    sc.actions = [*sc.actions, {"step": 9, "actor": "tradeops", "action": "teleport"}, {"step": 10, "actor": "examiner", "action": "sign_gate", "gate": "G1", "decision": "maybe"},
                  {"step": 11, "actor": "wizard", "action": "sign_gate", "gate": "G1", "decision": "compliant"}]
    sc.expected = {"runtime": {"states": ["RECEIVED"], "new_unmapped_key": 1}}
    msgs = [p.message for p in plan.validate([sc]) if p.severity == "error"]
    assert any("teleport" in m for m in msgs) and any("maybe" in m for m in msgs) and any("wizard" in m for m in msgs) and any("new_unmapped_key" in m for m in msgs)


def test_every_action_in_the_scenario_files_is_registered_with_a_capability():
    used = {a["action"] for s in SCS for a in s.actions}
    assert used <= set(S.ACTIONS), used - set(S.ACTIONS)
    assert {S.ACTIONS[a].capability for a in used} <= {"public", "seed-op", "extra-role", "observe", "direct-service"}


def test_actions_that_cannot_run_from_outside_the_vnet_are_declared_not_faked():
    direct = {n for n, spec in S.ACTIONS.items() if spec.capability == "direct-service"}
    assert direct == {"replay_token", "submit_with_altered_instruction", "tamper_signer_history"}
    rl5 = next(s for s in SCS if s.id == "RL-5")
    assert S.preflight(rl5, RunConfig(), True).startswith("NO_DIRECT_SERVICE_ACCESS")


def test_exclusive_resources_serialise_the_scenarios_that_change_global_state():
    ex = {s.id: S.exclusive_resources(s) for s in SCS if S.exclusive_resources(s)}
    assert ex["SC-7"] == {"switches"} and ex["SC-8"] == {"lists"} and ex["WF-2"] == {"agents"} and ex["WF-2b"] == {"agents"} and ex["RL-3"] == {"switches"}
    assert set(ex) == {"SC-7", "SC-8", "WF-2", "WF-2b", "RL-3"}


def test_a_scenario_that_needs_a_seed_hook_is_skipped_when_hooks_are_off():
    for sid in ("SC-7", "RL-3"):
        sc = next(s for s in SCS if s.id == sid)
        assert S.preflight(sc, RunConfig(), False).startswith("SEED_OP_UNAVAILABLE")


def test_coverage_table_classifies_every_scenario_and_names_the_gaps():
    rows = {r.scenario: r for r in plan.coverage(SCS)}
    assert len(rows) == 52
    assert rows["HP-2"].level == "automated" and rows["RL-5"].level == "unit-test evidence" and rows["RL-5"].unit_evidence == "sim-payment-hub" and rows["RL-5"].blocked is None
    assert not [r.scenario for r in rows.values() if r.level == "not-runnable"]                    # nothing is left that is neither run nor evidenced
    assert "tamper_signer_history" in rows["RL-1b"].step_gaps and "extra role examiner:SecondApprover" in rows["RL-1b"].needs
    assert "attempt_g3_release(wrong_audience)" in rows["SC-10"].step_gaps
    assert "fault_modes" in rows["RJ-11"].not_automated and "xss_string_rendered_inert" in rows["WF-3"].partial
    md = plan.coverage_markdown(list(rows.values()))
    assert md.count("\n") == 53


def test_banking_dates_come_from_the_pack_not_from_the_runner(catalog):
    wf1, wf1b, hp1 = catalog.get("WF-1"), catalog.get("WF-1b"), catalog.get("HP-1")
    assert wf1b.presentation_date < wf1.presentation_date < hp1.presentation_date or wf1b.presentation_date < hp1.presentation_date
    assert catalog.get("INT-2~date-missing").presentation_date is None


def test_pack_catalogue_round_trips_through_json(catalog, tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(catalog.to_json()), encoding="utf-8")
    back = PackCatalog.from_file(p)
    assert back.ids() == catalog.ids() and back.get("HP-1").documents[0].blob_name == catalog.get("HP-1").documents[0].blob_name


def test_the_eicar_document_is_marked_raw_so_it_is_withheld_unless_the_seed_wrote_it(catalog):
    assert any(d.raw for d in catalog.get("INT-1").documents)
    assert not any(d.raw for d in catalog.get("HP-1").documents)


def test_unknown_scenario_id_is_an_error_not_a_silent_skip():
    with pytest.raises(KeyError):
        load_scenarios(ids=["HP-1", "NOPE-9"])


def test_scenario_reusing_a_pack_reads_the_oracle_of_the_pack_owner():
    rj12 = next(s for s in SCS if s.id == "RJ-12")
    assert rj12.pack_id == "RJ-1" and [f["id"] for f in rj12.oracle["documentary_findings"]] == ["F-01"]
