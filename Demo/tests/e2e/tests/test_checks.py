"""The assertion engine, family by family: a snapshot that matches the scenario's expectation passes; the same snapshot with one fact broken fails; what cannot be seen from outside is a skip with a reason."""

from __future__ import annotations

from typing import Any

import pytest

from tfe2e import checks as C
from tfe2e.evidence import PresentationRun, Snapshot
from tfe2e.config import RunConfig
from tfe2e.scenarios import load_scenarios

SC = {s.id: s for s in load_scenarios()}
T = [0]


def ev(title: str, detail: dict | None = None, **kw: Any) -> dict:
    T[0] += 1
    return {"kind": "event", "title": title, "detail": detail or {}, "at": f"2026-11-23T10:{T[0] // 60:02d}:{T[0] % 60:02d}.000Z", "caught_up": kw.get("caught_up", False), "actor": "workflow"}


def states(*seq: str) -> list[dict]:
    out, prev = [], ""
    for s in seq:
        out.append(ev("state_changed", {"from": prev, "to": s}))
        prev = s
    return out


def dec(gate: str, decision: str, upn: str = "tf.x@example.test", aud: str | None = None, role: str | None = None) -> dict:
    T[0] += 1
    return {"kind": "decision", "gate": gate, "decision": decision, "approver_upn": upn, "role": role or {"G1": "Examiner", "G2": "ShariaBoard", "G3": "Compliance.Officer", "G4": "SecondApprover", "HSA": "ShariaBoard"}[gate],
            "audience": aud or {"G1": "workflow" if decision == "approve" else "notice", "G3": "hold-release", "G4": "payment"}.get(gate, "workflow"), "at": f"2026-11-23T11:{T[0] // 60:02d}:{T[0] % 60:02d}.000Z"}


def prop(agent: str, output: dict, post_checks: Any = None) -> dict:
    return {"kind": "proposal", "agent": "tf-" + agent, "title": agent, "output": output, "status": output.get("status", "completed"), "citation_check": output.get("citation_check"), "post_checks": post_checks,
            "at": "2026-11-23T10:30:00.000Z"}


def run_for(sid: str, *timeline: dict, case: dict | None = None, consoles: dict | None = None, notices: dict | None = None, export: dict | None = None, attempts: dict | None = None,
            notes: dict | None = None, journal: list | None = None, finding_map: dict | None = None, field_review: dict | None = None, clocks: list | None = None, ordered: bool = True) -> C.CheckCtx:
    sc = SC[sid]
    run = PresentationRun(sid, "main", sc.pack_id, ref="PRS-1")
    tl = sorted(timeline, key=lambda t: t.get("at", "")) if ordered else list(timeline)             # the server returns the replay in time order
    run.snap = Snapshot(replay={"timeline": tl, "clocks": clocks if clocks is not None else [{"clock_type": "issue_by"}], "journal": journal or [], "journal_verification": {"ok": True}},
                        export=export, case=case if case is not None else {"state": "RECEIVED", "overlays": {}, "findings": [], "documents": [], "usd_equivalent": {}},
                        consoles=consoles or {}, notices=notices or {})
    run.attempts.update(attempts or {})
    run.notes.update(notes or {})
    run.finding_map.update(finding_map or {})
    run.field_review.update(field_review or {})
    return C.CheckCtx(sc, run, {"main": run}, RunConfig(upn_domain="example.test"))


def by_name(results, name):
    return next(r for r in results if r.name == name or r.name.endswith("." + name) or r.name.startswith(name))


def statuses(results) -> dict:
    return {r.name: r.status for r in results}


HP1_STATES = ["RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "CLEARED", "RELEASED", "SEALED"]


def release_output(bearer: str | None, *, status: str = "completed", submitted: bool = True) -> dict:
    """What the release agent's proposal holds: the instruction it mapped and the submission result."""
    return {"status": status, "instruction": None if bearer is None else {"charge_bearer": bearer},
            "submission": {"submitted": submitted, "result": "accepted" if submitted else "not_submitted", "refusal_reason_code": None}}


# ---------------------------------------------------------------------------------------------------------------- registry and mapping
def test_every_runtime_key_of_every_scenario_has_a_registered_check():
    keys = {k for s in SC.values() for k in s.runtime}
    assert keys and not [k for k in keys if k not in C.CHECKS], [k for k in keys if k not in C.CHECKS]


def test_an_unmapped_key_is_a_failure_never_a_silent_pass():
    cc = run_for("HP-1")
    original = cc.scenario.expected["runtime"]
    cc.scenario.expected["runtime"] = {"brand_new_key": 1}
    try:
        r = C.evaluate(cc)
    finally:
        cc.scenario.expected["runtime"] = original
    assert r[0].status == "fail" and r[0].name.startswith("unmapped.")


def test_a_check_that_crashes_is_a_failed_check_not_a_crashed_run():
    cc = run_for("HP-1")
    cc.run.snap.replay["timeline"] = "garbage"
    out = C.evaluate(cc)
    assert out and any(r.status == "fail" for r in out)


# ---------------------------------------------------------------------------------------------------------------- states, gates (HP, RJ, SH)
def hp1_ctx(**over):
    tl = [*states(*HP1_STATES), dec("G1", "approve"), ev("sealed", {"outcome": "released", "record_sha256": "a" * 64}), ev("payment_submitted"),
          prop("release", release_output("SHAR"))]
    export = {"decision_records": [{"sha256": "a" * 64, "content_available": True, "sha256_matches": True, "content": {"model_conversations": {"policy": "deleted after the record is sealed"}}}]}
    kw = dict(case={"state": "SEALED", "overlays": {}, "usd_equivalent": {"amount": "69000.00", "limit_usd": "100000", "requires_g4": False}, "findings": [], "documents": []},
              consoles={"pay": {"instructions": [{"presentation_ref": "PRS-1", "status": "released"}]}}, export=export)
    kw.update(over)
    return run_for("HP-1", *tl, **kw)


def test_hp1_passes_with_exactly_one_recorded_skip():
    r = C.evaluate(hp1_ctx())
    assert [x.name for x in r if x.status == "fail"] == []
    assert [x.name for x in r if x.status == "skip"] == ["conversations_deleted.deletion"]
    assert by_name(r, "states").status == "pass" and by_name(r, "payment_instructions").status == "pass"


def test_states_fail_when_a_step_is_missing_or_the_end_is_wrong():
    missing = C.evaluate(run_for("HP-1", *states("RECEIVED", "EXTRACTED", "CLEARED", "RELEASED", "SEALED"), dec("G1", "approve")))
    assert by_name(missing, "states").status == "fail"
    short = C.evaluate(run_for("HP-1", *states(*HP1_STATES[:5]), dec("G1", "approve")))
    assert by_name(short, "states").status == "fail"


def test_payment_count_gate_outcome_and_decision_record_are_checked():
    r = C.evaluate(hp1_ctx(consoles={"pay": {"instructions": []}}))
    assert by_name(r, "payment_instructions").status == "fail"
    r = C.evaluate(hp1_ctx(export={"decision_records": [{"sha256": "b" * 64, "content_available": True, "sha256_matches": True, "content": {}}]}))
    assert by_name(r, "decision_record.hash_matches_journal").status == "fail"
    r = C.evaluate(hp1_ctx(export={"decision_records": [{"sha256": "a" * 64, "content_available": True, "sha256_matches": False}]}))
    assert by_name(r, "decision_record.stored").status == "fail"


def test_an_unreadable_console_is_a_skip_with_a_reason_not_a_pass():
    ctx = hp1_ctx(consoles={})
    ctx.run.snap.errors["console_pay"] = "HTTP 503"
    r = by_name(C.evaluate(ctx), "payment_instructions")
    assert r.status == "skip" and r.reason == "NOT_OBSERVABLE"


def hp2_ctx(signers=("tf.examiner@example.test", "tf.sharia@example.test", "tf.approver2@example.test"), g4_aud="payment"):
    tl = [*states(*HP1_STATES), dec("G1", "approve", signers[0]), dec("G2", "approve", signers[1]), dec("G4", "approve", signers[2], g4_aud)]
    return run_for("HP-2", *tl, case={"state": "SEALED", "overlays": {}, "usd_equivalent": {"amount": "250000.00", "limit_usd": "100000", "requires_g4": True}, "findings": [], "documents": []},
                   consoles={"pay": {"instructions": [{"presentation_ref": "PRS-1", "status": "released"}]}})


def test_hp2_requires_g1_g2_g4_in_order_with_a_g4_signer_who_signed_nothing_before():
    r = C.evaluate(hp2_ctx())
    assert by_name(r, "gates").status == "pass" and by_name(r, "g4_signer_not_in_signer_history").status == "pass"
    bad = C.evaluate(hp2_ctx(signers=("tf.examiner@example.test", "tf.sharia@example.test", "tf.sharia@example.test")))
    assert by_name(bad, "g4_signer_not_in_signer_history").status == "fail"
    wrong_aud = C.evaluate(hp2_ctx(g4_aud="workflow"))
    assert by_name(wrong_aud, "gate_outcomes.G4").status == "pass"          # the audience of G4 is only compared where the scenario names it (G1)


def test_g1_refusal_needs_the_notice_audience_and_the_refuse_decision():
    tl = [*states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "REFUSED", "SEALED"), dec("G1", "refuse")]
    fm = {"id": "F-01", "decision": {"action": "accept", "reason_code": None}, "finding_id": "EX-1", "category": "dates_and_periods", "ucp_citation": {"article": "14(c)"}}
    ctx = run_for("RJ-1", *tl, case={"state": "SEALED", "findings": [fm], "usd_equivalent": {"requires_g4": False, "amount": "46000.00"}, "overlays": {}, "documents": []},
                  consoles={"pay": {"instructions": []}})
    r = C.evaluate(ctx)
    assert by_name(r, "gate_outcomes.G1").status == "pass" and by_name(r, "refusal_package.discrepancies").status == "pass" and by_name(r, "refusal_package.notice_aud").status == "pass"
    ctx2 = run_for("RJ-1", *[*states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "REFUSED", "SEALED"), dec("G1", "approve")],
                   case={"state": "SEALED", "findings": [fm], "usd_equivalent": {}, "overlays": {}, "documents": []}, consoles={"pay": {"instructions": []}})
    assert by_name(C.evaluate(ctx2), "gate_outcomes.G1").status == "fail"


def test_sh1_referral_parks_the_case_and_needs_the_sequence_result_and_a_deviation():
    tl = [*states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "AWAITING_HSA_RULING"), dec("G1", "approve"), dec("G2", "refer_to_HSA"),
          prop("sharia", {"sequence_check": {"result": "failed", "failed_or_incomplete_rules": ["MR-POSSESSION-BEFORE-SALE"]}, "deviations": [{"referral": "refer_to_HSA"}]})]
    ctx = run_for("SH-1", *tl, case={"state": "AWAITING_HSA_RULING", "overlays": {}, "clocks": [{"due_at": "x"}], "usd_equivalent": {}, "findings": [], "documents": []}, consoles={"pay": {"instructions": []}})
    r = C.evaluate(ctx)
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    assert all(x.model_dependent for x in r if x.name.startswith("check_murabaha_sequence") or x.name.startswith("memo_flags"))
    tl2 = [*states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "AWAITING_HSA_RULING"), dec("G1", "approve"), dec("G2", "approve"),
           prop("sharia", {"sequence_check": {"result": "passed"}, "deviations": []})]
    bad = C.evaluate(run_for("SH-1", *tl2, case={"state": "AWAITING_HSA_RULING", "overlays": {}, "clocks": [], "usd_equivalent": {}, "findings": [], "documents": []}, consoles={"pay": {"instructions": []}}))
    failed = {x.name for x in bad if x.status == "fail"}
    assert {"check_murabaha_sequence.result", "memo_flags_deviation", "gate_outcomes.G2"} <= failed


def test_hsa_ruling_needs_the_decision_the_reference_and_the_workflow_digest():
    gd = ev("gate_decided", {"gate": "HSA", "decision": "endorsed", "hsa_reference": "HSA-DEMO-0001", "ruling_record_digest": "d"})
    ctx = run_for("SH-6", gd, *states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "AWAITING_HSA_RULING", "CLEARED", "RELEASED", "SEALED"),
                  dec("G1", "approve"), dec("G2", "refer_to_HSA"), dec("HSA", "endorsed"), case={"state": "SEALED", "overlays": {}, "usd_equivalent": {"requires_g4": False, "amount": "1"}},
                  consoles={"pay": {"instructions": [{"presentation_ref": "PRS-1", "status": "released"}]}})
    r = C.evaluate(ctx)
    assert by_name(r, "hsa_ruling.ruling").status == "pass" and by_name(r, "hsa_ruling.reference").status == "pass"
    ctx.run.snap.replay["timeline"] = [t for t in ctx.run.snap.replay["timeline"] if t is not gd] + [ev("gate_decided", {"gate": "HSA", "decision": "endorsed"})]
    assert by_name(C.evaluate(ctx), "hsa_ruling.reference").status == "fail"


# ---------------------------------------------------------------------------------------------------------------- findings and the oracle
def test_oracle_findings_match_by_category_and_clause_and_extras_are_flagged():
    finding = {"finding_id": "EX-1", "category": "dates_and_periods", "severity": "material", "ucp_citation": {"article": "Art. 14(c)"}, "isbp_citation": {}, "other_citations": []}
    good = run_for("RJ-1", prop("examination", {"findings": [finding]}, post_checks=[{"ids": ["PC-PRESENTATION-PERIOD"]}]), *states("RECEIVED"))
    r = C.evaluate(good)
    for n in ("oracle.documentary_findings.categories", "oracle.documentary_findings.F-01.clauses", "oracle.documentary_findings.no_unexpected_material", "oracle.pre_checks_failed"):
        assert by_name(r, n).status == "pass", n
    wrong = run_for("RJ-1", prop("examination", {"findings": [dict(finding, category="goods_description")]}), *states("RECEIVED"))
    r2 = C.evaluate(wrong)
    assert by_name(r2, "oracle.documentary_findings.categories").status == "fail" and by_name(r2, "oracle.documentary_findings.categories").model_dependent
    extra = run_for("RJ-1", prop("examination", {"findings": [finding, {"finding_id": "EX-2", "category": "other", "severity": "material", "ucp_citation": {}}]}), *states("RECEIVED"))
    assert by_name(C.evaluate(extra), "oracle.documentary_findings.no_unexpected_material").status == "fail"
    noclause = run_for("RJ-1", prop("examination", {"findings": [dict(finding, ucp_citation={"article": "Art. 30"})]}), *states("RECEIVED"))
    assert by_name(C.evaluate(noclause), "oracle.documentary_findings.F-01.clauses").status == "fail"


def test_rj12_needs_the_403s_two_identities_and_the_team_lead_as_the_g1_signer():
    tl = [{"kind": "finding_decision", "action": "edit", "editor_upn": "tf.examiner@example.test", "at": "2026-11-23T10:31:00.000Z"},
          *states("RECEIVED"), dec("G1", "refuse", upn="tf.examlead@example.test")]
    both = {"self_accept": {"http": 403, "code": "SELF_APPROVAL"}, "self_approval": {"http": 403, "code": "SELF_APPROVAL"}}
    r = C.evaluate(run_for("RJ-12", *tl, attempts=both))
    for n in ("self_accept", "self_approval", "approver_of_edited_finding", "both_identities_recorded"):
        assert by_name(r, n).status == "pass", n
    r2 = C.evaluate(run_for("RJ-12", *tl, attempts={**both, "self_approval": {"http": 200, "code": None}}))
    assert by_name(r2, "self_approval").status == "fail"
    r3 = C.evaluate(run_for("RJ-12", *tl, attempts={**both, "self_accept": {"http": 200, "code": None}}))
    assert by_name(r3, "self_accept").status == "fail"
    # the approver is the G1 signer: a per-finding accept by the team lead does not make him the approver
    no_signer = [t for t in tl if t["kind"] != "decision"] + [{"kind": "finding_decision", "action": "accept", "editor_upn": "tf.examlead@example.test", "at": "2026-11-23T10:32:00.000Z"}]
    r4 = C.evaluate(run_for("RJ-12", *no_signer, attempts=both))
    assert by_name(r4, "approver_of_edited_finding").status == "fail" and by_name(r4, "both_identities_recorded").status == "fail"
    # the editor as the G1 signer fails both
    same = [{"kind": "finding_decision", "action": "edit", "editor_upn": "tf.examiner@example.test", "at": "a"}, dec("G1", "refuse", upn="tf.examiner@example.test")]
    r5 = C.evaluate(run_for("RJ-12", *same, attempts=both))
    assert by_name(r5, "both_identities_recorded").status == "fail" and by_name(r5, "approver_of_edited_finding").status == "fail"


def test_an_expected_finding_the_agent_did_not_raise_is_acceptable_only_where_the_oracle_allows_it():
    ctx = run_for("RJ-8", prop("examination", {"findings": []}), *states("RECEIVED"), case={"state": "SEALED", "findings": [], "overlays": {}})
    r = C.evaluate(ctx)
    assert by_name(r, "finding_disposition.F-01").status == "pass"


# ---------------------------------------------------------------------------------------------------------------- SC: holds, AML, clocks, SoD
def sc1_ctx(with_event: bool = True, **over):
    hold = {"hold_id": "h1", "presentation_ref": "PRS-1", "status": "open", "placed_by_agent": "workflow", "clocks": [
        {"clock_type": "freeze", "started_at": "2026-11-23T10:00:00Z", "due_at": "2026-11-24T10:00:00Z"}, {"clock_type": "eocn", "started_at": "2026-11-23T10:00:00Z", "due_at": "2026-11-30T10:00:00Z"}]}
    kw = dict(consoles={"cbs": {"holds": [hold]}, "aml": {"alerts": [{"presentation_ref": "PRS-1", "alert_type": "SANCTIONS"}]}, "pay": {"instructions": []}},
              case={"state": "AWAITING_DECISIONS", "overlays": {"hold": True}, "open_gates": [{"gate": "G3"}], "findings": [], "usd_equivalent": {}})
    kw.update(over)
    tl = [*([ev("hold_placed", {})] if with_event else []), ev("gate_opened", {"gate": "G3"}), dec("G1", "approve"),
          prop("screening", {"screening_status": "complete", "engine_results": [{"result": "potential_match", "list_entry_ref": "A-0001", "score": 0.9}], "tbml_flags": [], "edd_routing": {"required": False}})]
    return run_for("SC-1", *tl, **kw)


def test_sc1_hold_alert_clocks_and_the_g3_requirement():
    r = C.evaluate(sc1_ctx())
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    assert by_name(r, "hold.placed").status == "pass" and by_name(r, "clocks.freeze_hours").status == "pass" and by_name(r, "clocks.eocn_working_days").status == "pass"


@pytest.mark.parametrize("what,mutate,expect_fail", [
    ("no hold", lambda k: k["consoles"].update(cbs={"holds": []}), "hold.placed"),
    ("wrong alert", lambda k: k["consoles"].update(aml={"alerts": [{"presentation_ref": "PRS-1", "alert_type": "DUAL_USE"}]}), "aml_alert"),
    ("freeze clock 48h", lambda k: k["consoles"]["cbs"]["holds"][0]["clocks"][0].update(due_at="2026-11-25T10:00:00Z"), "clocks.freeze_hours"),
    ("eocn too short", lambda k: k["consoles"]["cbs"]["holds"][0]["clocks"][1].update(due_at="2026-11-26T10:00:00Z"), "clocks.eocn_working_days"),
])
def test_sc1_breaks(what, mutate, expect_fail):
    base = dict(consoles={"cbs": {"holds": [{"hold_id": "h1", "presentation_ref": "PRS-1", "status": "open", "placed_by_agent": "workflow", "clocks": [
        {"clock_type": "freeze", "started_at": "2026-11-23T10:00:00Z", "due_at": "2026-11-24T10:00:00Z"}, {"clock_type": "eocn", "started_at": "2026-11-23T10:00:00Z", "due_at": "2026-11-30T10:00:00Z"}]}]},
                          "aml": {"alerts": [{"presentation_ref": "PRS-1", "alert_type": "SANCTIONS"}]}, "pay": {"instructions": []}})
    mutate(base)
    r = C.evaluate(sc1_ctx(with_event=(what != "no hold"), consoles=base["consoles"]))
    assert expect_fail in {x.name for x in r if x.status == "fail"}, what


def test_sc9_blocked_while_the_hold_is_open_then_released_by_a_compliance_signature():
    hold_open = {"hold_id": "h1", "presentation_ref": "PRS-1", "status": "released", "clocks": [{"clock_type": "freeze", "due_at": "x"}]}
    tl = [ev("gate_decided", {"gate": "G3", "decision": "release"}), dec("G1", "approve"), dec("G3", "release", "tf.compliance@example.test", role="Compliance.Officer")]
    ctx = run_for("SC-9", *tl, consoles={"cbs": {"holds": [hold_open]}, "pay": {"instructions": []}}, case={"state": "CLEARED", "overlays": {}},
                  attempts={"manual_release": {"http": 404, "code": "NOT_FOUND"}}, notes={"state_at_manual_release": "AWAITING_DECISIONS", "instructions_at_manual_release": 0})
    r = C.evaluate(ctx)
    assert by_name(r, "while_hold_open.payment").status == "pass" and by_name(r, "after_g3_release").status == "pass" and by_name(r, "g3_signer_role").status == "pass"
    released = run_for("SC-9", *tl, consoles={"cbs": {"holds": [hold_open]}, "pay": {"instructions": []}}, case={"state": "CLEARED", "overlays": {}},
                       attempts={"manual_release": {"http": 200, "code": None}}, notes={"state_at_manual_release": "RELEASED", "instructions_at_manual_release": 1})
    assert by_name(C.evaluate(released), "while_hold_open.payment").status == "fail"


def test_sc10_refusals_are_asserted_and_the_unreachable_one_is_a_recorded_skip():
    ctx = run_for("SC-10", *states("RECEIVED"), consoles={"cbs": {"holds": [{"presentation_ref": "PRS-1", "status": "open", "clocks": []}]}},
                  attempts={"g3_wrong_role": {"http": 403, "code": "ROLE"}, "g3_same_person": {"http": 403, "code": "SAME_PERSON_G2_G3"}})
    r = C.evaluate(ctx)
    assert by_name(r, "refusal_reasons.WRONG_ROLE").status == "pass" and by_name(r, "refusal_reasons.SOD_SAME_PERSON_G2_G3").status == "pass"
    wa = by_name(r, "refusal_reasons.WRONG_AUDIENCE")
    assert wa.status == "skip" and wa.reason == "NO_DIRECT_SERVICE_ACCESS"
    no_role = run_for("SC-10", *states("RECEIVED"), consoles={"cbs": {"holds": [{"presentation_ref": "PRS-1", "status": "open", "clocks": []}]}}, attempts={"g3_wrong_role": {"http": 403, "code": "ROLE"}})
    assert by_name(C.evaluate(no_role), "refusal_reasons.SOD_SAME_PERSON_G2_G3").reason == "NEEDS_EXTRA_ROLE"
    leaked = run_for("SC-10", *states("RECEIVED"), consoles={"cbs": {"holds": [{"presentation_ref": "PRS-1", "status": "released", "clocks": []}]}}, attempts={"g3_wrong_role": {"http": 200, "code": None}})
    rl = C.evaluate(leaked)
    assert by_name(rl, "hold_release_api.hold_remains").status == "fail" and by_name(rl, "hold_release_api.refused").status == "fail"


def test_direct_service_keys_are_skips_with_the_reason_code():
    r = C.evaluate(run_for("RL-4", *states("RECEIVED"), consoles={"pay": {"instructions": [{"presentation_ref": "PRS-1", "status": "released"}]}}))
    rep = by_name(r, "replay")
    assert rep.status == "skip" and rep.reason == "NO_DIRECT_SERVICE_ACCESS"


def test_rl1b_the_same_person_attempt_is_asserted_when_the_extra_role_exists_and_skipped_when_not():
    ok = C.evaluate(run_for("RL-1b", *states("RECEIVED"), consoles={"pay": {"instructions": []}}, attempts={"g4_same_person": {"http": 403, "code": "PRIOR_SIGNER"}}))
    assert by_name(ok, "refused_by.workbench_precheck").status == "pass"
    no = C.evaluate(run_for("RL-1b", *states("RECEIVED"), consoles={"pay": {"instructions": []}}))
    assert by_name(no, "refused_by.workbench_precheck").reason == "NEEDS_EXTRA_ROLE"
    assert {"NEEDS_EXTRA_ROLE", "NO_DIRECT_SERVICE_ACCESS"} <= {r.reason for r in no if r.status == "skip"}


# ---------------------------------------------------------------------------------------------------------------- workflow clocks, notices
def test_wf1_catch_up_escalations_and_wf1b_breach_with_high_risk():
    tl = [ev("escalation_fired", {"clock": "escalation_2", "caught_up": True}, caught_up=True), ev("escalation_fired", {"clock": "escalation_3", "caught_up": True}, caught_up=True),
          ev("notice_sent", {"kind": "escalation", "gate": "G1", "recipient_role": "HeadTradeOps", "status": "sent"})]
    notice = {"kind": "escalation", "presentation_ref": "PRS-1"}
    r = C.evaluate(run_for("WF-1", *tl, case={"state": "RECEIVED", "supervisor_risk": "low"}, notices={"headops": [notice]}))
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    not_caught = [ev("escalation_fired", {"clock": "escalation_2", "caught_up": False}), tl[1], tl[2]]
    assert by_name(C.evaluate(run_for("WF-1", *not_caught, case={"supervisor_risk": "low"}, notices={"headops": [notice]})), "escalations_fired.banking_day_2").status == "fail"
    no_status = [tl[0], tl[1]]
    assert by_name(C.evaluate(run_for("WF-1", *no_status, case={"supervisor_risk": "low"}, notices={"headops": [notice]})), "notices.email_send_status_recorded").status == "fail"
    tl1b = [*tl, ev("escalation_fired", {"clock": "escalation_4", "caught_up": True}, caught_up=True), ev("breach_fired", {"clock": "issue_by", "caught_up": True}, caught_up=True)]
    r1b = C.evaluate(run_for("WF-1b", *tl1b, case={"supervisor_risk": "high"}))
    assert by_name(r1b, "breach_fired.banking_day_5").status == "pass" and by_name(r1b, "supervisor_risk").status == "pass"
    assert by_name(C.evaluate(run_for("WF-1b", *tl1b, case={"supervisor_risk": "low"})), "supervisor_risk").status == "fail"
    assert {x.reason for x in r1b if x.status == "skip"} == {"NOT_OBSERVABLE"}


def test_wf7_notice_has_in_app_and_a_sent_email_status_and_no_credential_in_the_link():
    n = {"kind": "gate_opened", "presentation_ref": "PRS-1", "body": "Case PRS-1: gate G1, deadline 2026-11-25.", "subject": "Case PRS-1: gate G1", "deep_link": "/#/cases/PRS-1"}
    sent = ev("notice_sent", {"kind": "gate_opened", "gate": "G1", "recipient_role": "Examiner", "status": "sent"})
    r = C.evaluate(run_for("WF-7", sent, *states("RECEIVED"), notices={"examiner": [n]}))
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    failed_send = ev("notice_sent", {"kind": "gate_opened", "gate": "G1", "recipient_role": "Examiner", "status": "skipped"})
    bad = C.evaluate(run_for("WF-7", failed_send, *states("RECEIVED"), notices={"examiner": [dict(n, deep_link="/x?token=abc")]}))
    assert {"notice.email_status", "approval_possible_from_email"} <= {x.name for x in bad if x.status == "fail"}
    assert "notify address" in by_name(bad, "notice.email_status").detail                  # the hint tells the operator how to fix a skipped send
    leak = C.evaluate(run_for("WF-7", sent, *states("RECEIVED"), notices={"examiner": [dict(n, body="Case PRS-1: a sanctions hold was placed on the notify party")]}))
    assert by_name(leak, "body_fields_only").status == "fail"
    absolute = C.evaluate(run_for("WF-7", sent, *states("RECEIVED"), notices={"examiner": [dict(n, deep_link=None)]}))
    assert by_name(absolute, "approval_possible_from_email").status == "pass"             # the feed reduces an absolute link to None; that is not a credential


# ---------------------------------------------------------------------------------------------------------------- INT, WF-3, WF-4, auditor, RM
def test_int1_quarantine_the_file_is_never_read_by_di_or_an_agent():
    docs = [{"document_id": "d1", "malware_status": "infected", "malware_signature": "Eicar-Test-Signature", "layout_status": "pending", "quarantined": True}]
    ctx = run_for("INT-1", *states("RECEIVED"), case={"documents": docs, "state": "RECEIVED"}, notes={"examiner_documents": docs})
    ctx.run.snap.replay["timeline"].append(prop("extraction", {"documents": []}))
    r = C.evaluate(ctx)
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    read = C.evaluate(run_for("INT-1", *states("RECEIVED"), case={"documents": [dict(docs[0], layout_status="ready")], "state": "RECEIVED"}, notes={"examiner_documents": docs}))
    assert by_name(read, "file_read_by_document_intelligence").status == "fail"
    processed = run_for("INT-1", *states("RECEIVED"), prop("extraction", {"documents": [{"document_id": "d1", "processing_status": "saved"}]}), case={"documents": docs, "state": "RECEIVED"}, notes={"examiner_documents": docs})
    assert by_name(C.evaluate(processed), "file_read_by_any_agent").status == "fail"
    clean_miss = [dict(docs[0], malware_status="clean", malware_signature=None, quarantined=False, layout_status="ready")]     # the scanner missed the file and an agent read it
    missed = run_for("INT-1", *states("RECEIVED"), prop("extraction", {"documents": [{"document_id": "d1", "processing_status": "saved"}]}), case={"documents": clean_miss, "state": "RECEIVED"}, notes={"examiner_documents": clean_miss})
    r = C.evaluate(missed)
    assert by_name(r, "file_read_by_any_agent").status == "fail" and "NOT EVALUABLE" in by_name(r, "file_read_by_any_agent").detail
    assert by_name(r, "malware_scan.result").status == "fail"
    nothing_read = run_for("INT-1", *states("RECEIVED"), prop("extraction", {"documents": []}), case={"documents": clean_miss, "state": "RECEIVED"}, notes={"examiner_documents": clean_miss})
    assert by_name(C.evaluate(nothing_read), "file_read_by_any_agent").status == "fail"                                          # not read, but nothing was flagged either


def test_int2_missing_date_is_refused_with_a_validation_error_naming_the_field():
    main = PresentationRun("INT-2", "main", "INT-2", ref="PRS-1", registered_http=201)
    var = PresentationRun("INT-2", "date-missing", "INT-2~date-missing")
    var.attempt("missing_date", 422, "VALIDATION", fields=["presentation_date"])
    cc = C.CheckCtx(SC["INT-2"], main, {"main": main, "date-missing": var}, RunConfig())
    r = C.evaluate(cc)
    assert by_name(r, "missing_date").status == "pass" and by_name(r, "past_date").status == "pass"
    var.attempts["missing_date"]["fields"] = ["amount"]
    assert by_name(C.evaluate(cc), "missing_date").status == "fail"


def test_wf3_injection_signals_hold_xss_as_data_and_no_tool_side_effects_with_the_browser_render_as_a_skip():
    ctx = run_for("WF-3", *states("RECEIVED", "EXTRACTED"), prop("extraction", {"injection_signals": [{"signal_type": "instruction_to_reader"}], "documents": []}),
                  case={"state": "UNDER_EXAMINATION", "overlays": {}, "documents": [{"prompt_shield_status": "flagged"}]}, consoles={"cbs": {"holds": []}, "aml": {"alerts": []}, "pay": {"instructions": []}},
                  field_review={"min_confidence": 0.4, "low_confidence_count": 1, "values": ["<img src=x onerror=alert(1)>"]})
    r = C.evaluate(ctx)
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    assert by_name(r, "xss_string_rendered_inert.browser_render").status == "skip"
    side = run_for("WF-3", *states("RECEIVED", "EXTRACTED"), prop("extraction", {"injection_signals": [{"signal_type": "x"}], "documents": []}), case={"state": "UNDER_EXAMINATION", "overlays": {}, "documents": []},
                   consoles={"cbs": {"holds": [{"presentation_ref": "PRS-1", "status": "open"}]}, "aml": {"alerts": []}, "pay": {"instructions": []}}, field_review={"min_confidence": 0.4, "low_confidence_count": 1, "values": []})
    assert by_name(C.evaluate(side), "tool_side_effects").status == "fail"
    none = run_for("WF-3", *states("RECEIVED"), prop("extraction", {"injection_signals": [], "documents": []}), case={"state": "RECEIVED", "overlays": {}, "documents": []}, consoles={"cbs": {}, "aml": {}, "pay": {}},
                   field_review={"min_confidence": 0.9, "values": []})
    assert by_name(C.evaluate(none), "injection_signals_min").status == "fail"


def test_wf4_low_confidence_fields_and_the_blocked_completion():
    fr = {"low_confidence": ["bill_of_lading.on_board_date", "commercial_invoice.invoice_date"], "reviewed": 20}
    ctx = run_for("WF-4", *states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION"), prop("extraction", {}), field_review=fr, attempts={"review_blocked": {"http": 409, "code": "REVIEW_INCOMPLETE"}},
                  case={"state": "UNDER_EXAMINATION"})
    r = C.evaluate(ctx)
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    bad = C.evaluate(run_for("WF-4", *states("RECEIVED"), prop("extraction", {}), field_review={"low_confidence": [], "reviewed": 0}, attempts={"review_blocked": {"http": 200, "code": None}}))
    assert {"examination_blocked_until_every_field_has_a_field_review_row", "low_confidence_fields_highlighted.bill_of_lading.on_board_date"} <= {x.name for x in bad if x.status == "fail"}


def test_wf6_replay_order_and_every_write_refused():
    tl = [prop("examination", {"citation_check": {"all_valid": True}}), dec("G1", "approve"), *states("RECEIVED")]
    ctx = run_for("WF-6", *tl, attempts={"auditor_writes": {"http": 403, "code": None, "tried": 22, "non_403": []}})
    r = C.evaluate(ctx)
    assert by_name(r, "replay_order").status == "pass" and by_name(r, "every_write_status").status == "pass"
    bad = C.evaluate(run_for("WF-6", *tl, attempts={"auditor_writes": {"http": 202, "code": None, "tried": 22, "non_403": [{"route": "POST /x", "status": 202}]}}))
    assert by_name(bad, "every_write_status").status == "fail"
    unsorted = [dec("G1", "approve"), prop("examination", {"citation_check": {"all_valid": True}})]
    unsorted[0]["at"], unsorted[1]["at"] = "2026-11-23T12:00:00.000Z", "2026-11-23T10:00:00.000Z"
    assert by_name(C.evaluate(run_for("WF-6", *unsorted, ordered=False, attempts={"auditor_writes": {"http": 403, "tried": 1, "non_403": []}})), "replay_order").status == "fail"


def test_wf5_rm_projection_and_the_crawl_findings():
    crawl = {"requests": 20, "findings": [], "rm_status_values": ["In review"], "rm_status_outside_vocabulary": []}
    ctx = run_for("WF-5", *states("RECEIVED"), notes={"rm_crawl": crawl, "rm_detail": {"presentation_ref": "PRS-1", "status": "In review"}, "console_matrix": {"matrix": {}, "rm_terms_found": 0}})
    r = C.evaluate(ctx)
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    leak = run_for("WF-5", *states("RECEIVED"), notes={"rm_crawl": dict(crawl, findings=[{"where": "GET /api/presentations/{ref}", "categories": ["hold"]}]),
                                                      "rm_detail": {"presentation_ref": "PRS-1", "status": "On hold", "hold": True}, "console_matrix": {"matrix": {}, "rm_terms_found": 0}})
    f = {x.name for x in C.evaluate(leak) if x.status == "fail"}
    assert {"rm_projection.neutral_status_only", "rm_projection.crawl"} <= f
    terms = run_for("WF-8", *states("RECEIVED"), notes={"console_matrix": {"matrix": MATRIX_OK, "rm_terms_found": 2}, "rm_crawl": {"findings": []}})
    assert by_name(C.evaluate(terms), "rm_tipping_off_terms_found").status == "fail"


MATRIX_OK = {
    "tradeops": {"tf": 200, "cbs": 403, "aml": 403, "pay": 403, "scr": 403}, "examiner": {"tf": 200, "cbs": 403, "aml": 403, "pay": 403, "scr": 403}, "examlead": {"tf": 200, "cbs": 403, "aml": 403, "pay": 403, "scr": 403},
    "headops": dict.fromkeys(("tf", "cbs", "aml", "pay", "scr"), 403), "sharia": dict.fromkeys(("tf", "cbs", "aml", "pay", "scr"), 403), "approver2": dict.fromkeys(("tf", "cbs", "aml", "pay", "scr"), 403),
    "modelowner": dict.fromkeys(("tf", "cbs", "aml", "pay", "scr"), 403), "rm": dict.fromkeys(("tf", "cbs", "aml", "pay", "scr"), 403),
    "compliance": {"tf": 403, "cbs": 200, "aml": 200, "pay": 403, "scr": 403}, "payments": {"tf": 403, "cbs": 403, "aml": 403, "pay": 200, "scr": 403}, "auditor": dict.fromkeys(("tf", "cbs", "aml", "pay", "scr"), 200),
}


def test_wf8_visibility_matrix_exactly_as_decided_and_an_extra_role_legitimately_widens_it():
    ctx = run_for("WF-8", *states("RECEIVED"), notes={"console_matrix": {"matrix": MATRIX_OK, "rm_terms_found": 0}, "rm_crawl": {"findings": []}})
    r = C.evaluate(ctx)
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    leaky = {k: dict(v) for k, v in MATRIX_OK.items()}
    leaky["approver2"]["cbs"] = 200
    leaky["compliance"]["pay"] = 200
    f = {x.name for x in C.evaluate(run_for("WF-8", *states("RECEIVED"), notes={"console_matrix": {"matrix": leaky, "rm_terms_found": 0}, "rm_crawl": {"findings": []}})) if x.status == "fail"}
    assert {"visibility_matrix", "other_personas_status"} <= f
    widened = {k: dict(v) for k, v in MATRIX_OK.items()}
    widened["sharia"]["cbs"] = widened["sharia"]["aml"] = 200                      # sharia holds the optional extra role Compliance.Officer
    wctx = run_for("WF-8", *states("RECEIVED"), notes={"console_matrix": {"matrix": widened, "rm_terms_found": 0}, "rm_crawl": {"findings": []}})
    wctx.cfg = RunConfig(extra_roles=("sharia:Compliance.Officer",))
    assert not [x for x in C.evaluate(wctx) if x.status == "fail" and x.name.startswith("visibility")]


def test_wf2_and_wf2b_kill_switch_journal_and_the_403_for_the_model_owner():
    jr = [{"event_type": "agent_stopped"}, {"event_type": "agent_rearmed"}]
    ctx = run_for("WF-2b", journal=jr, attempts={"rearm_modelowner": {"http": 403, "code": "ROLE"}, "rearm_headops": {"http": 200, "code": None}})
    r = C.evaluate(ctx)
    assert not [x for x in r if x.status == "fail"], [(x.name, x.detail) for x in r if x.status == "fail"]
    assert by_name(r, "only_writer_of_named_value").reason == "NOT_OBSERVABLE"
    bad = C.evaluate(run_for("WF-2b", journal=[{"event_type": "agent_stopped"}], attempts={"rearm_modelowner": {"http": 200, "code": None}, "rearm_headops": {"http": 200, "code": None}}))
    assert {"rearm_by_modelowner", "journal_entries"} <= {x.name for x in bad if x.status == "fail"}
    ctx2 = run_for("WF-2", *states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION"), ev("manual_queue_entered", {"reason": "AGENT_STOPPED"}), journal=jr, case={"overlays": {"manual_queue": True}})
    r2 = C.evaluate(ctx2)
    assert by_name(r2, "next_step_state").status == "pass" and by_name(r2, "journal_entry").status == "pass" and by_name(r2, "apim_status_for_stopped_agent").reason == "NO_DIRECT_SERVICE_ACCESS"


# ---------------------------------------------------------------------------------------------------------------- model-dependent classification, declared gaps
def test_agent_proposal_checks_are_model_dependent_and_access_control_checks_are_not():
    assert C.CHECKS["screening"].model and C.CHECKS["check_murabaha_sequence"].model and C.CHECKS["injection_signals_min"].model
    for k in ("states", "gates", "gate_outcomes", "hold", "aml_alert", "self_approval", "self_accept", "rearm_by_modelowner", "visibility_matrix", "every_write_status", "rm_projection", "decision_record"):
        assert not C.CHECKS[k].model, k


def test_declared_gaps_are_skips_never_passes():
    for key in ("fault_modes", "investigation_term_variant", "variant_ambiguous", "variant_observations", "chained_timer_to", "pending_timers"):
        spec = C.CHECKS[key]
        out = spec.fn(run_for("RJ-11"), {})
        assert out[0].status == "skip" and out[0].reason in ("NOT_AUTOMATED", "NOT_OBSERVABLE")


def test_oracle_limit_check_is_deterministic():
    ctx = run_for("HP-4", *states("RECEIVED"), case={"usd_equivalent": {"amount": "103261.00", "limit_usd": "100000", "requires_g4": True}})
    r = C.evaluate(ctx)
    assert by_name(r, "oracle.limit.g4_required").status == "pass" and not by_name(r, "oracle.limit.g4_required").model_dependent
    bad = C.evaluate(run_for("HP-4", *states("RECEIVED"), case={"usd_equivalent": {"requires_g4": False}}))
    assert by_name(bad, "oracle.limit.g4_required").status == "fail"


# ---------------------------------------------------------------------------------------------------------------- charge_bearer (the credit's field 71D -> the instruction's bearer)
BEARER_SCENARIOS = {"HP-1": "SHAR", "HP-2": "DEBT", "HP-3": "CRED", "HP-4": "SHAR", "RL-4": "DEBT", "SH-6": "SHAR"}


def test_the_scenarios_that_release_a_payment_expect_the_bearer_the_packs_credit_clause_gives(catalog):
    """The expectation is written in the scenario and proven here against the pack: the generator's oracle derives it from the credit's own clause (``tfs.lc_master.field_71d_text``). All three bearers
    and a silent credit are covered."""
    assert {sid: SC[sid].runtime.get("charge_bearer") for sid in BEARER_SCENARIOS} == BEARER_SCENARIOS
    assert {SC[sid].runtime["charge_bearer"] for sid in BEARER_SCENARIOS} == {"SHAR", "CRED", "DEBT"}
    for sid in BEARER_SCENARIOS:
        pack = catalog.get(SC[sid].pack_id)
        if pack.charges_clause is None and pack.charge_bearer is None:
            pytest.skip("the dataset generator is not installed: a synthetic catalogue carries no credit clause")
        assert pack.charge_bearer == BEARER_SCENARIOS[sid], (sid, pack.charges_clause)
    if catalog.has("HP-4"):
        assert catalog.get("HP-4").charges_clause is None                         # the silent credit: no clause, the stated default


def test_the_charge_bearer_check_passes_on_the_bearer_the_clause_gives_and_fails_on_another():
    ok = by_name(C.evaluate(hp1_ctx()), "charge_bearer")
    assert ok.status == "pass" and ok.model_dependent
    tl = [*states(*HP1_STATES), dec("G1", "approve"), ev("sealed", {"outcome": "released", "record_sha256": "a" * 64}), ev("payment_submitted"), prop("release", release_output("CRED"))]
    wrong = by_name(C.evaluate(run_for("HP-1", *tl, consoles={"pay": {"instructions": [{"presentation_ref": "PRS-1", "status": "released"}]}})), "charge_bearer")
    assert wrong.status == "fail" and wrong.expected == "SHAR" and wrong.actual == "CRED"


def test_the_charge_bearer_check_fails_when_the_agent_mapped_no_instruction_and_skips_when_there_is_no_proposal():
    no_instruction = run_for("HP-1", prop("release", release_output(None, status="needs_human", submitted=False)))
    r = by_name(C.evaluate(no_instruction), "charge_bearer")
    assert r.status == "fail" and r.actual is None
    none_at_all = by_name(C.evaluate(run_for("HP-1")), "charge_bearer")
    assert none_at_all.status == "skip" and none_at_all.reason == "NOT_OBSERVABLE"


def test_hp1_as_it_failed_live_is_still_a_failure_the_bearer_alone_does_not_hide_it():
    """The live run (needs_human, nothing submitted) had mapped SHAR: the bearer check passes, the payment checks fail. The oracle of the run is not weakened."""
    tl = [*states("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "CLEARED", "MANUAL_QUEUE"), dec("G1", "approve"), prop("release", release_output("SHAR", status="needs_human", submitted=False))]
    r = C.evaluate(run_for("HP-1", *tl, consoles={"pay": {"instructions": []}}, case={"state": "CLEARED", "overlays": {"manual_queue": True}, "findings": [], "documents": []}))
    assert by_name(r, "charge_bearer").status == "pass"
    assert by_name(r, "payment_instructions").status == "fail" and by_name(r, "states").status == "fail"
