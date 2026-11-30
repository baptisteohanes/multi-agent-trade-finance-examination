from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import World, FakeClock
from fake_estate import FakeEstate
from tfe2e.http import Response

CRITICAL = ["HP-1", "HP-2", "HP-4", "RJ-1", "RJ-9", "RJ-12", "SH-1", "SH-6", "SH-7", "SC-1", "SC-9", "SC-10", "RL-1b", "RL-4", "RL-5", "WF-1b", "WF-2", "WF-2b", "WF-3", "WF-5", "WF-6", "WF-8", "INT-1"]
SUPPORTED = ["HP-1", "HP-2", "HP-3", "HP-4", "RJ-1", "RJ-2", "RJ-8", "RJ-9", "RJ-10", "RJ-12", "SH-1", "SH-2", "SH-3", "SH-6", "SH-7", "SH-8", "SC-1", "SC-9", "SC-10", "RL-1", "RL-1b", "RL-4", "WF-1", "WF-1b",
             "WF-2", "WF-2b", "WF-3", "WF-4", "WF-5", "WF-6", "WF-7", "WF-8", "INT-2", "RJ-11", "SC-7", "RL-3"]


def run(world, ids, **kw):
    w = world(**kw)
    r = w.runner(ids)
    summary = r.run()
    return w, r, summary, {x.scenario: x for x in r.results}


def failing(res):
    return [(c["name"], c["detail"][:120]) for c in res.checks if c["status"] == "fail"] + [(s["action"], s["detail"][:120]) for s in res.steps if s["status"] == "failed"]


def test_the_critical_set_passes_on_a_faithful_estate_except_what_cannot_be_done_from_outside(world):
    w, r, summary, res = run(world, CRITICAL, extra_roles=("examiner:SecondApprover", "sharia:Compliance.Officer"))
    w.cfg.include_eicar = True
    bad = {k: failing(v) for k, v in res.items() if v.status == "FAIL"}
    assert not bad, bad
    assert res["RL-5"].status == "PASS" and res["RL-5"].evidence == "unit-test" and res["RL-5"].coverage == "unit-test" and res["RL-5"].attempts == []    # evidenced by the hub's tests: no presentation, no estate call
    skipped = {k for k, v in res.items() if v.status == "SKIP"}
    assert skipped == {"INT-1"}                                           # INT-1 only because the EICAR file was withheld in this configuration
    assert summary["critical"]["FAIL"] == 0 and summary["critical"]["unit_test_evidence"] == ["RL-5"]
    assert summary["critical"]["verdict"] == "BLOCKED"                    # BLOCKED only because INT-1 was withheld; RL-5 no longer blocks the gate


def test_rl5_is_evidenced_by_the_payment_hub_tests_and_the_critical_gate_accepts_it_with_a_recorded_gap(world):
    """RL-5 needs a direct hub call with an altered instruction, which no workbench action or documented seed operation can produce: the hub's own tests are the evidence (`evidence: unit-test`)."""
    w = world(extra_roles=("examiner:SecondApprover", "sharia:Compliance.Officer"))
    w.cfg.include_eicar = True
    r = w.runner(CRITICAL)
    summary = r.run()
    res = {x.scenario: x for x in r.results}
    assert not {k: failing(v) for k, v in res.items() if v.status == "FAIL"}
    rl5 = res["RL-5"]
    assert (rl5.status, rl5.evidence, rl5.coverage, rl5.attempts, rl5.gates) == ("PASS", "unit-test", "unit-test", [], [])      # no presentation was registered, nothing was called in the estate
    assert rl5.checks[0]["name"] == "unit_test.sim-payment-hub.EVIDENCE_MISMATCH" and rl5.checks[0]["status"] == "pass" and "evidence: unit-test" in rl5.reason
    cmd = w.unit_calls[0]
    assert cmd[1:4] == ["-m", "pytest", "-p"] and any(a.endswith("test_rl5_a_g4_token_over_another_payment_is_refused") for a in cmd) and cmd[-1].endswith("sim-payment-hub")
    assert summary["critical"]["verdict"] == "PASS_WITH_GAPS" and summary["critical"]["SKIP"] == 0                          # accepted, but never a plain PASS: the live-estate proof is a recorded gap
    assert summary["critical"]["unit_test_evidence"] == ["RL-5"] and summary["scenarios"]["RL-5"]["evidence"] == "unit-test" and summary["scenarios"]["HP-1"]["evidence"] == "estate"
    md = (r.out / "summary.md").read_text(encoding="utf-8")
    assert "`evidence: unit-test`): ['RL-5']" in md and "| RL-5 | critical | PASS | unit-test |" in md
    stored = json.loads((r.out / "results" / "RL-5.json").read_text(encoding="utf-8"))
    assert stored["evidence"] == "unit-test" and stored["coverage"] == "unit-test"


@pytest.mark.parametrize("answer, status, classification, verdict", [
    ((1, "1 failed, 1 passed in 0.9s"), "FAIL", "deterministic", "FAIL"),
    ((0, "1 passed in 0.5s"), "FAIL", "deterministic", "FAIL"),                      # a test that did not run is not evidence
    ((2, "ModuleNotFoundError: No module named 'fastapi'"), "SKIP", "UNIT_EVIDENCE_UNAVAILABLE", "BLOCKED"),
    ((127, "interpreter not found"), "SKIP", "UNIT_EVIDENCE_UNAVAILABLE", "BLOCKED"),
])
def test_rl5_unit_evidence_that_fails_or_cannot_run_is_never_a_pass(world, answer, status, classification, verdict):
    w = world()
    w.unit_result = answer
    r = w.runner(["RL-5"])
    summary = r.run()
    res = r.results[0]
    assert (res.status, res.classification, res.evidence) == (status, classification, "unit-test") and res.coverage == "none"
    assert summary["critical"]["verdict"] == verdict
    assert summary["critical"]["unit_test_evidence"] == []


def test_without_unit_evidence_rl5_is_a_skip_again_and_the_critical_gate_is_blocked(world):
    w = world()
    w.cfg.unit_evidence = False
    r = w.runner(["RL-5"])
    summary = r.run()
    assert r.results[0].status == "SKIP" and r.results[0].classification == "NO_DIRECT_SERVICE_ACCESS" and r.results[0].evidence == "estate" and w.unit_calls == []
    assert summary["critical"]["verdict"] == "BLOCKED"


def test_the_unit_evidence_module_runs_the_service_tests_with_its_own_interpreter_and_counts_them():
    from tfe2e import unit_evidence as UE

    ev = UE.for_scenario("RL-5")
    assert ev is not None and ev.service == "sim-payment-hub" and len(ev.tests) == 2 and ev.reason_code == "EVIDENCE_MISMATCH" and UE.for_scenario("HP-1") is None
    seen = []
    ok = UE.run(ev, runner=lambda cmd, cwd, t: (seen.append((list(cmd), cwd.name, t)) or (0, "..\n2 passed, 1 warning in 3.1s")), python="py-for-test")
    assert ok.status == "PASS" and ok.passed == 2 and seen[0][0][:3] == ["py-for-test", "-m", "pytest"] and seen[0][1] == "sim-payment-hub"
    assert UE.run(ev, runner=lambda c, w, t: (0, "1 passed"), python="p").status == "FAIL"
    assert UE.run(ev, runner=lambda c, w, t: (5, "no tests ran"), python="p").classification == "UNIT_EVIDENCE_UNAVAILABLE"


@pytest.mark.skipif(not (Path(__file__).resolve().parents[3] / "src" / "sim-payment-hub" / ".venv").exists(), reason="the payment hub's virtual environment is not installed here")
def test_the_real_payment_hub_tests_back_rl5():
    from tfe2e import unit_evidence as UE

    out = UE.run(UE.for_scenario("RL-5"))
    assert out.status == "PASS" and out.passed == 2, out.reason


def test_with_the_eicar_file_seeded_int1_passes(world):
    w = world(extra_roles=("examiner:SecondApprover", "sharia:Compliance.Officer"))
    w.cfg.include_eicar = True
    r = w.runner(["INT-1"])
    r.run()
    assert r.results[0].status == "PASS", failing(r.results[0])


def test_the_supported_best_effort_and_critical_scenarios_all_pass_with_declared_partial_coverage(world):
    w, r, summary, res = run(world, SUPPORTED, extra_roles=("examiner:SecondApprover", "sharia:Compliance.Officer"))
    bad = {k: failing(v) for k, v in res.items() if v.status != "PASS"}
    assert not bad, bad
    partial = {k for k, v in res.items() if v.coverage == "partial"}
    assert {"HP-1", "RL-4", "SC-10", "WF-1b", "WF-2", "WF-3", "RJ-11"} <= partial          # the gaps are recorded, not hidden
    assert res["HP-2"].coverage == "full"


def test_gate_evidence_carries_ids_age_and_no_token(world):
    w, r, summary, res = run(world, ["HP-2"])
    gates = res["HP-2"].gates
    assert [g["gate"] for g in gates] == ["G1", "G2", "G4"]
    for g in gates:
        assert g["scenarioId"] == "HP-2" and g["token_id"] and g["approver_oid"] and g["durable_instance_id"] == g["presentation_ref"]
        assert g["auth_time_age_s"] is not None and g["auth_time_age_s"] < 300 and g["foundry_run_ids"] is not None
    assert {"examiner", "sharia", "approver2"} <= set(w.provider.step_up_requests)          # every signature asked for a step-up token


def test_results_are_written_per_scenario_with_a_summary_and_never_contain_a_token(world):
    w, r, summary, res = run(world, ["HP-1", "RJ-1", "WF-5"])
    out = r.out
    assert (out / "summary.json").exists() and (out / "summary.md").exists() and (out / "gates.jsonl").exists()
    assert {p.name for p in (out / "results").glob("*.json")} == {"HP-1.json", "RJ-1.json", "WF-5.json"}
    blob = "".join(p.read_text(encoding="utf-8") for p in out.rglob("*") if p.is_file())
    assert "eyJ" not in blob and "Bearer" not in blob
    for t in w.tokens.values():
        assert t.access_token not in blob
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert s["counts"] == {"scenarios": 3, "PASS": 3, "FAIL": 0, "SKIP": 0} and s["signing_method"] == "recorded-interactive"
    assert s["critical"]["verdict"] in ("PASS", "PASS_WITH_GAPS")


def test_a_refused_gate_event_records_the_upstream_code_in_the_step_the_gate_evidence_and_gates_jsonl(world):
    """HP-1 diagnosis: the workbench answered 403 EVENT_NOT_RAISED and the runner dropped ``upstream`` (UNKNOWN_KID), so the cause was invisible. It is now in the step, the abort reason and gates.jsonl."""
    w = world()
    w.estate.mutations.add("event-refused")
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL"
    failed = [s for s in res.steps if s["status"] == "failed"]
    assert failed and failed[0]["code"] == "EVENT_NOT_RAISED" and failed[0]["upstream"] == "UNKNOWN_KID" and "(upstream UNKNOWN_KID)" in failed[0]["detail"]
    assert res.gates and all(g["upstream"] == "UNKNOWN_KID" and "UNKNOWN_KID" in g["outcome"] for g in res.gates)
    assert "UNKNOWN_KID" in res.reason
    lines = [json.loads(x) for x in (r.out / "gates.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    assert lines and all(x["upstream"] == "UNKNOWN_KID" and x["http"] == 403 for x in lines)


def test_a_model_dependent_failure_is_rerun_once_with_a_new_presentation_and_both_ids_recorded(world):
    w = world()
    w.estate.mutations.add("extra-finding-once")                           # the first presentation only gets an unexpected material finding
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "PASS" and len(res.attempts) == 2
    assert res.attempts[0]["failed_checks"] and "oracle.documentary_findings.no_unexpected_material" in res.attempts[0]["failed_checks"]
    assert res.attempts[0]["presentation_ref"] != res.attempts[1]["presentation_ref"] and res.attempts[1]["failed_checks"] == []


def test_a_persistent_model_dependent_failure_is_a_classified_fail_after_exactly_one_rerun(world):
    w = world()
    w.estate.mutations.add("extra-finding")
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "model-dependent" and len(res.attempts) == 2


def test_an_unexpected_finding_fails_fast_with_its_code_instead_of_waiting_for_a_g1_that_cannot_open(world):
    """The workflow opens G1 only after every finding has a decision: the runner must not wait 600 s for it, and must not decide a finding the oracle does not expect."""
    w = world()
    w.estate.mutations.add("extra-finding")
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "model-dependent"
    assert all(a["outcome"] == "aborted" and a["reason"].startswith("UNEXPECTED_FINDING: EX-9 (other, material)") for a in res.attempts), res.attempts
    assert not any(c.finding_decisions for c in w.estate.cases.values())             # the unexpected finding was left undecided
    assert not any(g["gate"] == "G1" for c in w.estate.cases.values() for g in c.gates)
    assert max(w.clock.slept or [0.0]) < 600 and sum(w.clock.slept) < 600             # no gate timeout was waited for
    assert any(c["name"] == "oracle.documentary_findings.no_unexpected_material" for c in res.checks if c["status"] == "fail")


def test_g1_is_waited_for_only_after_the_open_expected_findings_are_decided(world, all_scenarios, catalog):
    """RJ-1 without its explicit approve_findings step: the oracle's finding is still open when sign_gate starts. The runner decides it first (accept), then G1 opens and is signed."""
    import dataclasses
    rj1 = next(s for s in all_scenarios if s.id == "RJ-1")
    trimmed = dataclasses.replace(rj1, actions=[a for a in rj1.actions if a["action"] != "approve_findings"], _origin=rj1)
    from conftest import World
    w = World([trimmed], catalog)
    r = w.runner(["RJ-1"])
    r.run()
    res = r.results[0]
    case = next(iter(w.estate.cases.values()))
    assert [(d["finding_id"], d["action"]) for d in case.finding_decisions] == [("EX-1", "accept")]
    assert [g["decision"] for g in res.gates] == ["refuse"] and res.gates[0]["outcome"] == "signed"
    assert not any(s["status"] == "failed" for s in res.steps), res.steps


def test_a_deterministic_failure_is_not_rerun(world):
    w = world()
    w.estate.mutations.add("no-sod")
    r = w.runner(["RJ-12"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "deterministic" and len(res.attempts) == 1
    assert any(c["name"] == "self_approval" for c in res.checks if c["status"] == "fail")


def test_rj12_passes_on_the_fake_with_the_g1_refusal_recorded_by_oid_and_the_team_lead_as_the_g1_signer(world):
    w, r, summary, res = run(world, ["RJ-12"])
    rj = res["RJ-12"]
    assert rj.status == "PASS", failing(rj)
    names = {c["name"]: c["status"] for c in rj.checks}
    for n in ("self_accept", "self_approval", "approver_of_edited_finding", "both_identities_recorded", "gates"):
        assert names[n] == "pass", (n, names)
    refused = [(s["action"], s["http"], s["code"]) for s in rj.steps if s["status"] == "expected-refusal"]
    assert refused == [("approve_findings", 403, "SELF_APPROVAL"), ("sign_gate", 403, "SELF_APPROVAL")], rj.steps
    case = next(iter(w.estate.cases.values()))
    assert [(t["gate"], t["approver_upn"]) for t in case.tokens] == [("G1", "tf.examlead@example.test")]       # only the team lead's G1 signature exists; the editor's was refused


def _rj12_until_the_edit(world):
    """RJ-12 stopped after its edit step: the examiner has edited F-01 and G1 is open."""
    import dataclasses
    w = world()
    rj12 = next(s for s in w.scenarios if s.id == "RJ-12")
    w.scenarios = [dataclasses.replace(rj12, actions=rj12.actions[:2], _origin=rj12)]
    r = w.runner(["RJ-12"])
    r.run()
    case = next(iter(w.estate.cases.values()))
    g1 = next(g for g in case.gates if g["gate"] == "G1" and g["status"] == "open")
    return w, case, g1


def _sign_g1(w, case, g1, persona):
    return w.api.sign(persona, case.ref, "G1", {"gate_id": g1["gate_id"], "decision": "refuse"}, token=w.api.token(persona, step_up=True).access_token)


def test_the_fake_refuses_an_editors_own_accept_per_finding_but_not_an_edit_or_a_reject(world):
    w, case, g1 = _rj12_until_the_edit(world)
    fid = case.findings[0]["finding_id"]
    assert w.api.finding("examiner", case.ref, fid, {"action": "accept"}).status == 403
    assert w.api.finding("examiner", case.ref, fid, {"action": "accept"}).code == "SELF_APPROVAL"
    assert w.api.finding("examiner", case.ref, fid, {"action": "edit", "reason_code": "WORDING", "edited_text": "Edited again."}).status == 200          # more maker work is allowed
    assert w.api.finding("examiner", case.ref, fid, {"action": "reject", "reason_code": "NOT_A_DISCREPANCY"}).status == 200                          # a reject approves nothing
    assert w.api.finding("examlead", case.ref, fid, {"action": "accept"}).status == 200                                                              # another Examiner may accept


def test_the_fake_refuses_the_editor_at_g1_even_after_another_examiners_later_decision(world):
    w, case, g1 = _rj12_until_the_edit(world)
    fid = case.findings[0]["finding_id"]
    assert w.api.finding("examlead", case.ref, fid, {"action": "accept"}).status == 200                # the latest decision of the finding is now someone else's accept
    refused = _sign_g1(w, case, g1, "examiner")
    assert (refused.status, refused.code) == (403, "SELF_APPROVAL")                                   # any edit ever counts (approval-service repository.py), not the latest decision
    assert _sign_g1(w, case, g1, "examlead").status == 200


def test_incomplete_review_accepted_by_the_estate_is_caught_by_wf4(world):
    w = world()
    w.estate.mutations.add("bulk-confirm")
    r = w.runner(["WF-4"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and any(c["name"].startswith("examination_blocked_until") for c in res.checks if c["status"] == "fail")


def test_a_leak_to_the_relationship_manager_fails_wf5_and_wf8(world):
    w = world()
    w.estate.rm_leak = lambda c: {"hold": bool(c.holds), "gate": "G3"}
    r = w.runner(["WF-5"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "deterministic"
    assert {"rm_projection.neutral_status_only", "rm_projection.crawl"} <= {c["name"] for c in res.checks if c["status"] == "fail"}


def test_a_timeout_is_classified_timing_and_rerun(world):
    w = world()
    w.estate.mutations.add("no-gates")                                     # after G1 no further gate ever opens: the case is stuck
    r = w.runner(["HP-2"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "timing" and len(res.attempts) == 2
    assert "timed out" in res.reason


def test_a_throttled_estate_is_retried_with_backoff_and_the_run_still_passes(world):
    w = world()
    inner = w.http._t.inner
    seen = {"n": 0}
    orig = inner.request

    def flaky(method, url, headers, body, timeout):
        seen["n"] += 1
        if seen["n"] in (1, 2, 5):
            return Response(429, {"Retry-After": "2"}, b'{"error":"RATE_LIMITED"}')
        if seen["n"] == 7:
            return Response(503, {}, b"")
        return orig(method, url, headers, body, timeout)
    inner.request = flaky
    r = w.runner(["HP-1"])
    summary = r.run()
    assert r.results[0].status == "PASS" and summary["http"]["throttled_429"] >= 1 and summary["http"]["retries"] >= 2
    assert any(s >= 2 for s in w.clock.slept)                              # Retry-After honoured


def test_concurrent_presentations_are_capped_and_global_scenarios_run_alone_after_the_pool(world):
    w = world(concurrency=2)
    ids = ["HP-1", "HP-2", "HP-3", "SC-7", "WF-2b", "WF-2"]
    r = w.runner(ids)
    summary = r.run()
    order = [x.scenario for x in r.results]
    assert set(order[-3:]) == {"SC-7", "WF-2b", "WF-2"} and set(order[:3]) == {"HP-1", "HP-2", "HP-3"}
    assert summary["concurrency"] == 2 and summary["http"]["max_in_flight"] <= 4
    sw = [c for c in w.seed_calls if "-Operation" in c]
    assert [c[c.index("-Operation") + 1] for c in sw] == ["set-switch", "restore-switches"]


def test_switch_hooks_are_restored_after_the_snapshot_even_when_the_scenario_fails(world):
    w = world()
    w.estate.mutations.add("no-gates")
    r = w.runner(["SC-7"])
    r.run()
    ops = [c[c.index("-Operation") + 1] for c in w.seed_calls if "-Operation" in c]
    assert ops[0] == "set-switch" and ops[-1] == "restore-switches"
    assert r.results[0].status == "PASS", failing(r.results[0])           # the engine stayed down while the case settled: MANUAL_QUEUE and a pending screening were observed


def test_rl3_applies_the_fee_quote_hook_and_restores_it(world):
    w = world()
    r = w.runner(["RL-3"])
    r.run()
    cmds = [c for c in w.seed_calls if "-Operation" in c]
    assert cmds[0][cmds[0].index("-Name") + 1] == "SIM_TF_FEE_QUOTE_TTL_MINUTES" and cmds[0][cmds[0].index("-Value") + 1] == "0"
    assert cmds[-1][cmds[-1].index("-Operation") + 1] == "restore-switches"
    assert r.results[0].status == "PASS", failing(r.results[0])


def with_manual_release(w, **step):
    """RL-3 with the manual-release action (the runner step ``release_exception_manually``, now part of RL-3.yaml) replaced by one built from ``step``."""
    import dataclasses

    base = next(s for s in w.scenarios if s.id == "RL-3")
    kept = [x for x in base.actions if x.get("action") != "release_exception_manually"]
    w.scenarios = [dataclasses.replace(base, actions=[*kept, {"step": 4, "actor": "payments", "action": "release_exception_manually", **step}])]
    return w.runner(["RL-3"])


def test_rl3_the_manual_release_completes_the_case_through_the_workbench_and_the_workflow(world):
    """Cross-service path of RL-3 as the runner drives it: refused at the hub, exception item listed, switches restored (the blocker is gone), manual release in the workbench, case RELEASED and SEALED."""
    w = world()
    r = with_manual_release(w, clear_blocker=True)
    r.run()
    case = next(iter(w.estate.cases.values()))
    step = next(s for s in r.results[0].steps if s["action"] == "release_exception_manually")
    assert step["status"] == "ok", step
    assert case.state == "SEALED" and [i["status"] for i in case.instructions] == ["released"] and case.exceptions[0]["status"] == "released"
    assert [e["title"] for e in case.events if e["title"] == "payment_submitted"] == ["payment_submitted"]
    assert ("POST", f"/api/payments/PAY-{case.ref[-6:]}/manual-release", 200) in w.estate.calls
    assert w.seed_calls and [c[c.index("-Operation") + 1] for c in w.seed_calls if "-Operation" in c][:3] == ["set-switch", "restore-switches", "restore-switches"]


def test_rl3_the_manual_release_is_refused_while_the_blocker_stands_and_the_case_stays_parked(world):
    w = world()
    r = with_manual_release(w, expect_http=409, expect_code="STILL_BLOCKED")
    r.run()
    case = next(iter(w.estate.cases.values()))
    step = next(s for s in r.results[0].steps if s["action"] == "release_exception_manually")
    assert step["status"] == "expected-refusal" and case.state == "CLEARED" and case.exceptions[0]["status"] == "open" and case.overlays["manual_queue"] is True


def test_wf2_stops_the_agent_checks_the_journal_and_re_arms_it_afterwards(world):
    w = world()
    r = w.runner(["WF-2"])
    r.run()
    assert r.results[0].status in ("PASS",), failing(r.results[0])
    assert "examination" not in w.estate.agents_stopped                    # the cleanup re-armed it
    assert [j["event_type"] for j in w.estate.journal_sys] == ["agent_stopped", "agent_rearmed"]


def test_every_selected_scenario_runs_in_one_pass_without_a_reset_between_them(world):
    w = world()
    ids = ["HP-1", "HP-2", "HP-3", "HP-4", "RJ-1", "RJ-2", "RJ-8", "RJ-9", "RJ-10"]
    r = w.runner(ids)
    summary = r.run()
    assert not [c for c in w.seed_calls if any(str(x).endswith("Reset-Demo.ps1") for x in c)]
    assert all(x.status == "PASS" for x in r.results) and len(r.results) == 9
    assert summary["presentations_registered"] == len(w.estate.cases) and "daily_budget" not in summary and "waves" not in summary


def test_a_scenario_that_asserts_nothing_cannot_pass(world):
    from tfe2e import checks as C
    w = world()
    r = w.runner(["HP-1"])
    orig = C.evaluate
    C.evaluate = lambda cc: []
    try:
        r.run()
    finally:
        C.evaluate = orig
    assert r.results[0].status == "FAIL" and "no check produced evidence" in r.results[0].reason


def test_a_crashing_scenario_is_its_own_fail_and_the_run_goes_on(world):
    w = world()
    from tfe2e import steps as S
    spec = S.ACTIONS["register_presentation"]
    boom = S.ActionSpec(spec.name, lambda ctx, a: (_ for _ in ()).throw(RuntimeError("boom")), spec.capability)
    S.ACTIONS["register_presentation"] = boom
    try:
        r = w.runner(["HP-1", "HP-2"])
        summary = r.run()
    finally:
        S.ACTIONS["register_presentation"] = spec
    assert {x.status for x in r.results} == {"FAIL"} and all(x.classification == "harness" for x in r.results) and summary["counts"]["FAIL"] == 2


def test_the_runner_registers_every_document_and_then_submits_for_examination_once(world):
    """The intake flow is race-free by construction: the orchestration waits at RECEIVED, so the runner registers all documents, then submits (TradeOps "Submit for examination")."""
    w = world()
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "PASS", failing(res)
    calls = [(m, p) for m, p, _ in w.estate.calls if p.endswith("/documents") or p.endswith("/submit")]
    kinds = [p.rsplit("/", 1)[1] for _, p in calls]
    assert kinds.count("submit") == 1 and kinds[-1] == "submit" and kinds.count("documents") >= 2                  # every document first, the submission last
    assert next(s for s in res.steps if s["action"] == "register_presentation")["detail"].endswith("and submitted it for examination")


def test_nothing_is_analysed_until_the_submission_arrives(world):
    w = world()
    scenario = next(s for s in w.scenarios if s.id == "HP-1")
    w.estate._register("tradeops", {"scenario_id": "HP-1", "presentation_date": "2026-11-20"})
    c = next(iter(w.estate.cases.values()))
    assert c.state == "RECEIVED" and c.docs == [] and w.estate._submit(c)[1] == {"error": "NO_DOCUMENTS"}          # an empty case is refused, never sent to the manual queue
    for d in w.catalog.get(scenario.pack_id).documents:
        w.estate._add_doc(c, {"blob_name": d.blob_name, "declared_type": d.declared_type}, None)
    assert c.state == "RECEIVED" and c.fields == [] and not c.overlays["manual_queue"]                          # documents registered, nothing analysed yet
    assert w.estate._submit(c)[0] == 200 and c.state == "EXTRACTED" and c.fields
    assert w.estate._submit(c)[1] == {"error": "NOT_AWAITING_INTAKE"}                                           # a late submission is refused


def test_a_refused_submission_fails_the_scenario_with_the_server_code_and_does_not_wait(world):
    w = world()
    w.estate.mutations.add("submit-refused")
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and "submit for examination: HTTP 409 NOT_AWAITING_INTAKE" in res.reason
    assert max(w.clock.slept or [0]) < 60 and sum(w.clock.slept) < 120                                           # it stops at once


def test_submit_is_only_for_the_trade_operations_officer_in_the_real_registry(world):
    w = world()
    r = w.api.register("tradeops", {"credit_ref": "LC", "amount": "1", "currency": "USD", "scenario_id": "HP-1", "presentation_date": "2026-11-20"})
    ref = r.data["presentation_ref"]
    assert w.api.submit_for_examination("examiner", ref).status == 403 and w.api.submit_for_examination("auditor", ref).status == 403
    assert w.api.submit_for_examination("tradeops", ref).code == "NO_DOCUMENTS"                                  # allowed for TradeOps, refused on its own merits


def test_a_pack_document_can_complete_the_intake_itself(world):
    w = world()
    w.estate._register("tradeops", {"scenario_id": "HP-1", "presentation_date": "2026-11-20"})
    ref = next(iter(w.estate.cases))
    d = w.catalog.get("HP-1").documents[0]
    r = w.api.register_pack_document("tradeops", ref, blob_name=d.blob_name, declared_type=d.declared_type, language_hint=None, complete_intake=True)
    assert r.ok and (r.data or {}).get("intake") == "complete" and w.estate.cases[ref].state == "EXTRACTED"


def test_t12_layout_cache_is_derived_from_the_run_itself(world):
    w = world()
    r = w.runner(["HP-1", "WF-6", "WF-7"])                                   # WF-6 and WF-7 reuse the HP-1 pack: the second and third presentation must not call Layout again
    summary = r.run()
    assert summary["t12_layout_cache"]["status"] == "pass" and summary["t12_layout_cache"]["packs_reused"] == 1
    w2 = world()
    w2.estate.mutations.add("no-layout-cache")
    r2 = w2.runner(["HP-1", "WF-6", "WF-7"])
    s2 = r2.run()
    assert s2["t12_layout_cache"]["status"] == "fail" and "HP-1" in s2["t12_layout_cache"]["not_cached"]
    w3 = world()
    r3 = w3.runner(["HP-1"])
    assert r3.run()["t12_layout_cache"]["status"] == "skip"
