"""Runner fixes after the first GPT-6-sol critical run (20261128T014056Z): absent fields are confirmed, the kill-switch cleanup is registered before the stop, and ``agents-status`` shows and re-arms."""

from __future__ import annotations

import copy
import dataclasses

import pytest

from tfe2e import agents as A
from tfe2e import cli


def scenario(world, sid):
    return copy.deepcopy(next(s for s in world.scenarios if s.id == sid))


def run_one(w, sc):
    w.scenarios = [sc]
    r = w.runner([sc.id])
    r.run()
    return r, r.results[0]


def failed_steps(res):
    return [(s["action"], s["code"], s["detail"][:100]) for s in res.steps if s["status"] == "failed"]


# ---------------------------------------------------------------------------------------------- B: absent fields are confirmed, never rejected
def test_a_field_saved_as_absent_is_confirmed_not_rejected(world):
    """GPT-6-sol read the printed N/A of ``charter_party_reference`` as absent: docs-service answers 422 NOTHING_TO_REJECT to a reject, so the review aborted for HP-2, RJ-9, SC-1 and SC-9."""
    w = world()
    w.estate.absent_field = "charter_party_reference"
    r, res = run_one(w, scenario(w, "HP-2"))
    assert not failed_steps(res), failed_steps(res)
    case = next(iter(w.estate.cases.values()))
    absent = [f for f in case.fields if f["field_id"] == "charter_party_reference"]
    assert absent and all(f["present"] is False and f["review_status"] == "confirmed" for f in absent)
    assert not any(c[2] == 422 for c in w.estate.calls)                                    # no field review was refused
    assert res.status == "PASS", (res.status, res.reason)


def test_the_fake_refuses_a_reject_of_an_absent_field_like_docs_service(world):
    w = world()
    w.estate.absent_field = "charter_party_reference"
    r, res = run_one(w, scenario(w, "HP-1"))
    case = next(iter(w.estate.cases.values()))
    field = next(f for f in case.fields if f["field_id"] == "charter_party_reference")
    case.reviewed_complete = False
    code, body, _ = w.estate._review(case, field["field_row_id"], {"action": "reject"})
    assert (code, body["error"]) == (422, "NOTHING_TO_REJECT")


def test_a_present_field_is_rejected_only_when_the_scenario_asks_for_it(world):
    w = world()
    w.estate.absent_field = "charter_party_reference"
    sc = scenario(w, "HP-1")
    for a in sc.actions:
        if a.get("action") == "review_every_extracted_field":
            a["reject_fields"] = ["commercial_invoice.total_amount", "charter_party_reference"]           # the second one is absent: still confirmed
    run_one(w, sc)
    case = next(iter(w.estate.cases.values()))
    by = {(f["document_type"], f["field_id"]): f["review_status"] for f in case.fields}
    assert by[("commercial_invoice", "total_amount")] == "rejected"
    assert by[("bill_of_lading", "charter_party_reference")] == "confirmed"
    assert {v for k, v in by.items() if k not in {("commercial_invoice", "total_amount")}} == {"confirmed"}


# ---------------------------------------------------------------------------------------------- C: the re-arm cleanup is registered before the stop
def test_a_stop_that_fails_half_way_never_leaves_the_agent_stopped(world):
    """APIM upgrade: layer 1 written, the gateway write refused, the workbench answered 502 KS_WRITE_FAILED: the cleanup must still re-arm."""
    w = world()
    w.estate.stop_failures = [(502, "KS_WRITE_FAILED")]
    r, res = run_one(w, scenario(w, "WF-2"))
    stop = next(s for s in res.steps if s["action"] == "stop_agent")
    assert stop["status"] == "failed" and stop["code"] == "KS_WRITE_FAILED" and res.status != "PASS"
    assert "examination" not in w.estate.agents_stopped and not w.estate.agents_split                      # the cleanup re-armed it although the stop never reported success
    assert [j["event_type"] for j in w.estate.journal_sys] == ["agent_stopped", "agent_rearmed"]


def test_wf2b_registers_the_cleanup_before_the_stop_too(world):
    w = world()
    w.estate.stop_failures = [(502, "KS_WRITE_FAILED")]
    r, res = run_one(w, scenario(w, "WF-2b"))
    assert res.status != "PASS" and "examination" not in w.estate.agents_stopped and not w.estate.agents_split


def test_the_cleanup_is_registered_before_the_stop_call(world):
    w = world()
    original = w.api.stop_agent
    seen = []

    def spy(persona, agent, reason=None):
        seen.append(("stop", agent, w.estate.agents_stopped.copy()))
        return original(persona, agent, reason)

    w.api.stop_agent = spy
    r, res = run_one(w, scenario(w, "WF-2"))
    assert seen == [("stop", "examination", set())] and res.status == "PASS"
    assert [j["event_type"] for j in w.estate.journal_sys] == ["agent_stopped", "agent_rearmed"]


def test_an_expected_refusal_of_a_stop_drops_the_cleanup_it_registered(world):
    """A 403 (a persona that may not stop) stopped nothing: no pointless re-arm (and journal entry) afterwards."""
    w = world()
    sc = scenario(w, "WF-2b")
    sc.actions = [{"step": 1, "actor": "examiner", "action": "stop_agent", "agent": "sharia", "expect_http": 403, "expect_code": "ROLE_NOT_ALLOWED"}]
    r, res = run_one(w, sc)
    assert next(s for s in res.steps if s["action"] == "stop_agent")["status"] == "expected-refusal"
    assert w.estate.journal_sys == [] and not w.estate.agents_stopped


# ---------------------------------------------------------------------------------------------- agents-status
def lines_of(world_, **kw):
    out = []
    code = A.run_agents_status(world_.api, out=out.append, **kw)
    return code, out


def test_the_status_lists_the_six_agents_and_flags_a_split_state(world):
    w = world()
    code, out = lines_of(w)
    assert code == 0 and len(out) == 7 and out[0].startswith("agent") and all(" running " in line for line in out[1:])
    w.estate.agents_stopped.add("examination")
    w.estate.agents_split.add("examination")
    w.estate.agents_stopped.add("sharia")
    code, out = lines_of(w)
    exam = next(line for line in out if line.startswith("examination"))
    assert code == 0 and "stopped" in exam and "YES" in exam
    assert any(line.startswith("ATTENTION examination") and "--rearm examination" in line for line in out)
    assert any(line.startswith("NOTE sharia") for line in out)


def test_rearm_clears_a_split_state_as_the_head_of_trade_operations_and_reads_it_back(world):
    w = world()
    w.estate.agents_stopped.add("examination")
    w.estate.agents_split.add("examination")
    code, out = lines_of(w, rearm="tf-Examination", reason="operator check")
    assert code == 0 and out[-1] == "agents-status: examination is running again"
    assert ("POST", "/api/agents/examination/rearm", 200) in w.estate.calls and "examination" not in w.estate.agents_stopped and not w.estate.agents_split
    assert w.estate.journal_sys[-1] == {"event_type": "agent_rearmed", "actor": "headops"}


def test_rearm_of_a_running_agent_does_nothing_and_an_unknown_agent_is_refused_before_any_call(world):
    w = world()
    code, out = lines_of(w, rearm="release")
    assert code == 0 and "already running" in out[-1] and not any(c[0] == "POST" for c in w.estate.calls)
    calls_before = len(w.estate.calls)
    code, out = lines_of(w, rearm="../x")
    assert code == 2 and "unknown agent" in out[0] and len(w.estate.calls) == calls_before


def test_a_rearm_that_the_platform_refuses_is_reported_and_exits_1(world):
    w = world()
    w.estate.agents_stopped.add("examination")
    w.estate.agents_split.add("examination")
    original = w.estate._control
    w.estate._control = lambda agent, action, who, body: (502, {"error": "KS_WRITE_FAILED", "detail": "the agent stays stopped"}, None) if action == "rearm" else original(agent, action, who, body)
    code, out = lines_of(w, rearm="examination")
    assert code == 1 and any("re-arm answered HTTP 502 KS_WRITE_FAILED" in line for line in out) and "STILL STOPPED" in out[-1]


def test_the_command_signs_in_only_the_personas_it_needs():
    assert A.personas_for(None) == ["modelowner"] and A.personas_for("examination") == ["headops", "modelowner"]
    assert [A.normalise_agent(x) for x in ("tf-examination", "EXAMINATION", " release ", "nobody", None, "tf-")] == ["examination", "examination", "release", None, None, None]


def test_the_subcommand_parses_and_an_unknown_agent_exits_2_before_any_sign_in(capsys):
    args = cli.build_parser().parse_args(["agents-status", "--env", "demo", "--rearm", "examination", "--auto-sign-in", "--reason", "x"])
    assert (args.command, args.rearm, args.auto_sign_in, args.reason) == ("agents-status", "examination", True, "x")
    config = {"workbench_url": "https://wb.example.test", "workbench_client_id": "00000000-0000-0000-0000-000000000001"}
    import json, tempfile, pathlib
    path = pathlib.Path(tempfile.mkdtemp()) / "cfg.json"
    path.write_text(json.dumps({"environment": "test", **config}), encoding="utf-8")
    assert cli.main(["agents-status", "--config", str(path), "--rearm", "nobody"]) == 2
    assert "unknown agent" in capsys.readouterr().err
