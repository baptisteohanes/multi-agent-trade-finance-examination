"""The end-of-run snapshot (HP-1 release diagnosis, defect 3): the personas it reads are signed in up front, one unreadable persona never discards the rest, and nothing about a failed read is hidden.

Also the fail-fast cross-check: a case view that hides the examination's findings must not make the runner wait out the G1 timeout.
"""

from __future__ import annotations

import json

from tfe2e import cli
from tfe2e.api import ApiResult
from tfe2e.evidence import DEFAULT_NOTICE_PERSONAS, collect_snapshot, snapshot_plan
from tfe2e.scenarios import load_scenarios, personas_needed
from tfe2e.signin import TAP_MISSING, SignInFailure
from tfe2e.steps import hidden_findings_stop


class RefusingProvider:
    """Hands out the world's tokens, but cannot sign in the refused personas (no Temporary Access Pass): ``TAP_MISSING``, exactly as ``InteractiveProvider`` does under ``--auto-sign-in``."""

    mode = "static"

    def __init__(self, inner, refused):
        self.inner, self.refused, self.requested = inner, set(refused), []

    def get(self, persona, *, step_up=False):
        self.requested.append(persona)
        if persona in self.refused:
            raise SignInFailure(persona, TAP_MISSING, "no Temporary Access Pass was provided for this persona")
        return self.inner.get(persona, step_up=step_up)

    def close(self):
        return None


# ---------------------------------------------------------------------------------------------------------------- the personas are known up front
def test_the_snapshot_needs_no_extra_persona_for_a_scenario_that_reads_only_the_auditors_views():
    assert snapshot_plan(load_scenarios(ids=["HP-1"])[0].runtime).personas == ()
    hp1 = personas_needed(load_scenarios(ids=["HP-1"]))
    assert "payments" not in hp1 and not (set(DEFAULT_NOTICE_PERSONAS) - {"examiner", "tradeops"}) & set(hp1)


def test_the_personas_the_snapshot_reads_join_the_actors_the_pre_sign_in_and_the_tap_check():
    rl3 = personas_needed(load_scenarios(ids=["RL-3"]))
    wf7 = personas_needed(load_scenarios(ids=["WF-7"]))
    assert "payments" in rl3 and set(DEFAULT_NOTICE_PERSONAS) <= set(wf7)


def test_the_actors_command_lists_them_too(capsys):
    assert cli.main(["actors", "-s", "RL-3"]) == 0
    assert "payments" in capsys.readouterr().out.strip().split(",")
    assert cli.main(["actors", "-s", "WF-7"]) == 0
    assert set(DEFAULT_NOTICE_PERSONAS) <= set(capsys.readouterr().out.strip().split(","))


# ---------------------------------------------------------------------------------------------------------------- one unreadable persona does not discard the snapshot
def test_a_persona_without_a_pass_is_one_recorded_error_and_the_auditors_views_survive(world):
    w = world()
    r = w.runner(["WF-7"])
    w.api._tokens = prov = RefusingProvider(w.provider, {"sharia", "compliance"})              # noqa: SLF001
    r.run()
    res = r.results[0]
    assert res.status != "SKIP", res.reason
    assert res.states, "the snapshot was discarded: no state was read"
    assert res.snapshot_errors.get("notices_sharia", "").startswith("SIGN_IN TAP_MISSING")
    assert res.snapshot_errors.get("notices_compliance", "").startswith("SIGN_IN TAP_MISSING")
    assert not {k for k in res.snapshot_errors if k not in ("notices_sharia", "notices_compliance")}, res.snapshot_errors
    assert res.gates or res.steps
    assert prov.requested.count("sharia") == 1                                                  # a final sign-in failure is asked once for the snapshot, not retried in a loop


def test_the_snapshot_errors_are_written_to_the_result_the_summary_and_its_markdown(world):
    w = world()
    r = w.runner(["WF-7"])
    w.api._tokens = RefusingProvider(w.provider, {"headops"})                                     # noqa: SLF001
    summary = r.run()
    result = json.loads((r.out / "results" / "WF-7.json").read_text(encoding="utf-8"))
    assert result["snapshot_errors"]["notices_headops"].startswith("SIGN_IN TAP_MISSING")
    assert result["attempts"][0]["snapshot_errors"]["notices_headops"].startswith("SIGN_IN TAP_MISSING")
    assert summary["scenarios"]["WF-7"]["snapshot_errors"] == result["snapshot_errors"]
    on_disk = json.loads((r.out / "summary.json").read_text(encoding="utf-8"))
    assert "notices_headops" in on_disk["scenarios"]["WF-7"]["snapshot_errors"]
    md = (r.out / "summary.md").read_text(encoding="utf-8")
    assert "could not do" in md and "notices_headops" in md
    assert "TAP_MISSING" in md


def test_a_scenario_that_needs_no_other_persona_never_asks_for_one(world):
    w = world()
    r = w.runner(["HP-1"])
    w.api._tokens = prov = RefusingProvider(w.provider, {"payments", "sharia", "compliance", "approver2", "headops", "examlead"})   # noqa: SLF001
    r.run()
    res = r.results[0]
    assert res.status == "PASS", (res.reason, res.snapshot_errors)
    assert res.snapshot_errors == {}
    assert not set(prov.requested) & {"payments", "sharia", "compliance", "approver2", "headops", "examlead"}


def test_a_snapshot_that_raises_in_the_middle_keeps_what_it_read():
    class Api:
        def replay(self, ref, persona="auditor"):
            return ApiResult(200, {"timeline": [{"kind": "event", "title": "state_changed", "detail": {"to": "SEALED"}}]}, None, {})

        def export(self, ref, persona="auditor"):
            raise RuntimeError("transport reset")

        def case(self, persona, ref):
            return ApiResult(200, {"state": "SEALED"}, None, {})

        def console(self, persona, service, rest, params=None):
            return ApiResult(200, {"instructions": []}, None, {})

        def payment_exceptions(self, persona):
            raise SignInFailure(persona, TAP_MISSING, "no Temporary Access Pass was provided for this persona")

        def notices(self, persona):
            raise SignInFailure(persona, TAP_MISSING, "no Temporary Access Pass was provided for this persona")

    snap = collect_snapshot(Api(), "PRS-1", notice_personas=("examiner",))
    assert snap.state_sequence == ["SEALED"] and snap.case == {"state": "SEALED"} and "pay" in snap.consoles
    assert snap.errors["export"].startswith("RuntimeError") and snap.errors["payments_ops"].startswith("SIGN_IN TAP_MISSING") and snap.errors["notices_examiner"].startswith("SIGN_IN TAP_MISSING")
    assert snap.to_summary()["errors"] == snap.errors


# ---------------------------------------------------------------------------------------------------------------- fail fast when the case view hides findings
def test_a_case_view_that_hides_the_examinations_findings_fails_fast_instead_of_waiting_for_g1(world):
    """The HP-1 earlier-run defect: the examination raised a finding, the workbench's case view listed none, so nobody could decide it and G1 never opened (a 600 s wait)."""
    w = world()
    w.estate.mutations.update({"extra-finding", "findings-hidden"})
    r = w.runner(["HP-1"])
    r.run()
    res = r.results[0]
    assert res.status == "FAIL" and res.classification == "deterministic" and len(res.attempts) == 1       # not rerun: a second run would deadlock the same way
    assert res.attempts[0]["outcome"] == "aborted" and res.attempts[0]["reason"].startswith("FINDINGS_NOT_IN_CASE_VIEW: ") and "EX-9" in res.attempts[0]["reason"]
    assert res.notes["findings_hidden_from_case_view"] == ["EX-9"]
    assert sum(w.clock.slept) < 600


def test_the_cross_check_is_silent_when_the_view_shows_the_findings_or_g1_is_open(world):
    w = world()
    w.estate.mutations.add("extra-finding")
    r = w.runner(["HP-1"])
    r.run()                                                                                        # aborts with UNEXPECTED_FINDING: the view shows EX-9 (the visible-finding path is unchanged)
    assert r.results[0].attempts[0]["reason"].startswith("UNEXPECTED_FINDING")
    from tfe2e import steps as S
    ctx = S.ScenarioContext(w.cfg, w.api, w.seed, w.clock, w.scenarios[0], w.catalog, S.PresentationRun("HP-1", "main", "HP-1"))
    assert hidden_findings_stop(ctx, {"state": "AWAITING_DECISIONS", "findings": [{"finding_id": "F-01"}]}) is None
    assert hidden_findings_stop(ctx, {"state": "AWAITING_DECISIONS", "findings": [], "open_gates": [{"gate": "G1"}]}) is None
    assert hidden_findings_stop(ctx, {"state": "UNDER_EXAMINATION", "findings": []}) is None
