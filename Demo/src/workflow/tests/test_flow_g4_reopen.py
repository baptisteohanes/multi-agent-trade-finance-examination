"""G4 whose fee quote runs out before the second approver signs: the orchestrator fetches a fresh quote and RE-OPENS G4 (a new gate instance), bounded, journaled, with a notice, fail closed.

Real orchestrator, activities, workflow event service and approval-service; only the outside world is simulated. Time is the simulation's: it moves when the flow waits for a timer or an event.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from flow_world import REF, USERS, FlowWorld, Plan, Driver, Refused, SimContext, Deadlock, names, presentation_orchestrator, run_case
from test_flow import happy_script
from tf_workflow.api.events import EventRefused
from tf_workflow.orchestration.presentation import G4_MAX_REOPENS

G1_OK = ("approve", "examiner")


def g4_world() -> FlowWorld:
    w = FlowWorld()
    w.seed_case(amount="250000.00")
    happy_script(w)
    return w


def g4_gates(w: FlowWorld) -> list[tuple]:
    return w.sql.q("SELECT status, deadline_at FROM gate_context WHERE gate = 'G4' ORDER BY opened_at, gate_id")


def run_with(world: FlowWorld, driver: Driver, ref: str = REF):
    """``run_case`` with a driver the test controls (the scripted humans of ``flow_world`` plus an extra behaviour)."""
    start_input = {"presentation_ref": ref, "clocks": world.start_result["clocks"], "agent_versions": {}}
    table = {n: (lambda method: (lambda payload: getattr(world.activities, method)(payload)))(m) for n, m in names.ACTIVITIES}
    sim = SimContext(start_input, world.now, table, instance_id=ref, responder=driver.respond)
    world.sim = sim
    try:
        result = sim.run(presentation_orchestrator)
    except Deadlock:
        result = None
    finally:
        world.sim = None
        world._base_now = sim.now
    return sim, result


class LateSigner(Driver):
    """Nobody signs the first ``skip`` G4 gates; the one after that is signed at once. On the first gate a token is signed but never delivered (``stale``): it must be refused after the re-open."""

    def __init__(self, world: FlowWorld, plan: Plan, *, skip: int = 1, presign: bool = True) -> None:
        super().__init__(world, plan)
        self.skip, self.presign = skip, presign
        self.stale: str | None = None
        self.stale_result: str | None = None

    def respond(self, sim) -> bool:
        w = self.w
        opened = [g for g in w.gates.gates(self.ref) if g["gate"] == "G4"]
        if len(opened) == 1 and self.presign and self.stale is None and opened[0]["status"] == "open":
            self.stale = w.sign(self.ref, "G4", "approve", "second2")           # signed on the first gate, before it expired; its event is never raised
        if len(opened) >= 2 and self.stale is not None and self.stale_result is None:
            try:
                w.event(self.ref, "g4_decision", {"token_id": self.stale})
                self.stale_result = "ACCEPTED"
            except EventRefused as exc:
                self.stale_result = exc.code
        saved = self.plan.g4
        self.plan.g4 = saved if len(opened) > self.skip else None
        try:
            return super().respond(sim)
        finally:
            self.plan.g4 = saved


# ============================================================================================================== the fee quote runs out, G4 is re-opened, the case is released
SOON = {"G4": timedelta(minutes=5)}                      # the second approver acts five minutes after the gate opens: well inside the life of a re-opened gate


def test_an_expired_g4_quote_is_re_opened_with_a_fresh_quote_and_the_case_is_released():
    w = g4_world()
    driver = LateSigner(w, Plan(g1=G1_OK, g4=("approve", "second"), delay=SOON))
    sim, result = run_with(w, driver)
    assert driver.errors == [] and result["outcome"] == "RELEASED" and len(w.bank.payments) == 1
    gates = g4_gates(w)
    assert [s for s, _ in gates] == ["cancelled", "decided"]                                                        # the first instance is dead, the second decided
    quotes = w.sql.q("SELECT fee_quote_id, quoted_at, expires_at FROM v_fee_quote ORDER BY quoted_at")
    assert len(quotes) == 2 and quotes[0][0] != quotes[1][0] and quotes[1][1] >= quotes[0][2]                       # a fresh quote, issued only after the first expired
    subjects = w.sql.q("SELECT subject_ref FROM gate_context WHERE gate = 'G4' ORDER BY opened_at, gate_id")
    assert [s for (s,) in subjects] == [q[0] for q in quotes]                                                        # each gate binds its own quote
    assert w.manual_reasons() == [] and w.overlays()["manual_queue"] is False


def test_a_token_signed_on_the_replaced_gate_is_refused_after_the_re_open():
    w = g4_world()
    driver = LateSigner(w, Plan(g1=G1_OK, g4=("approve", "second"), delay=SOON))
    run_with(w, driver)
    assert driver.stale is not None and driver.stale_result in ("EXPIRED", "GATE_NOT_OPEN", "EVIDENCE_MISMATCH")      # signed on gate 1 in time, raised after gate 2 opened: never accepted
    assert w.sql.q("SELECT count(*) FROM gate_context WHERE gate = 'G4' AND decided_token_id = ?", (driver.stale,)) == [(0,)]
    assert w.sql.q("SELECT approver_oid FROM approval_token WHERE token_id = (SELECT decided_token_id FROM gate_context WHERE gate = 'G4' AND status = 'decided')") == [(USERS["second"]["oid"],)]     # the decision that counted is the one on the new gate


def test_a_still_valid_token_of_a_cancelled_gate_is_refused_as_gate_not_open_and_spends_no_nonce():
    w = g4_world()
    run_case(w, Plan(g1=G1_OK))                                                                                         # nobody signs: the last gate is open, the earlier ones are cancelled
    last = w.gates.open_gate(REF, "G4")
    w.now = last["opened_at"] + timedelta(minutes=5)                                                                    # inside the life of that gate: the signature is good
    token = w.sign(REF, "G4", "approve", "second")
    assert w.gates.cancel_gate(last["gate_id"]) is True                                                                 # the gate is replaced before the event arrives
    before = w.sql.q("SELECT count(*) FROM used_nonce")
    with pytest.raises(EventRefused) as exc:
        w.event(REF, "g4_decision", {"token_id": token})
    assert exc.value.code == "GATE_NOT_OPEN" and exc.value.status == 409 and w.sql.q("SELECT count(*) FROM used_nonce") == before


def test_the_re_open_is_journaled_with_the_gate_it_replaces_the_reason_and_the_count():
    w = g4_world()
    run_with(w, LateSigner(w, Plan(g1=G1_OK, g4=("approve", "second"), delay=SOON)))
    opened = [d for d in w.details("gate_opened") if d["gate"] == "G4"]
    assert len(opened) == 2 and "reopened" not in opened[0]
    assert opened[1]["reopened"] is True and opened[1]["reason"] == "fee_quote_expired" and opened[1]["reopen_no"] == 1 and opened[1]["previous_gate_id"] == opened[0]["gate_id"]
    assert [d["gate"] for d in w.details("gate_decided")] == ["G1", "G4"]                                           # the cancelled gate never decided


def test_the_second_approver_gets_a_notice_for_the_re_opened_gate_with_the_new_deadline():
    w = g4_world()
    run_with(w, LateSigner(w, Plan(g1=G1_OK, g4=("approve", "second"), delay=SOON)))
    rows = w.sql.q("SELECT kind, recipient_oid, recipient_role, deadline_at FROM notice WHERE gate = 'G4'")
    recipients = {oid for _, oid, _, _ in rows}
    assert recipients and {role for _, _, role, _ in rows} == {"SecondApprover"}
    by_kind = {k: [r for r in rows if r[0] == k] for k in ("gate_opened", "gate_reopened")}
    assert {r[1] for r in by_kind["gate_opened"]} == recipients == {r[1] for r in by_kind["gate_reopened"]}          # every holder of the role is told, twice
    assert {r[3] for r in by_kind["gate_opened"]}.isdisjoint({r[3] for r in by_kind["gate_reopened"]})                # the deadline moved with the quote


def test_the_approval_service_closes_its_own_copy_of_the_expired_gate_and_opens_a_new_one():
    w = g4_world()
    run_with(w, LateSigner(w, Plan(g1=G1_OK, g4=("approve", "second"), delay=SOON), presign=False))
    assert [s for (s,) in w.sql.q("SELECT status FROM approval_gate WHERE gate = 'G4' ORDER BY opened_at, gate_id")] == ["expired", "signed"]


def test_a_gate_signed_in_time_is_not_re_opened_even_when_its_event_reaches_the_orchestrator_after_the_quote_expired():
    w = g4_world()
    sim, result, driver = run_case(w, Plan(g1=G1_OK, g4=("approve", "second"), delay={"G4": timedelta(minutes=90)}))     # signed at once, delivered 90 minutes later; the quote lives 60
    assert driver.errors == [] and result["outcome"] == "RELEASED"
    assert [s for s, _ in g4_gates(w)] == ["decided"] and not any(d.get("reopened") for d in w.details("gate_opened"))
    assert w.sql.q("SELECT count(*) FROM notice WHERE kind = 'gate_reopened'") == [(0,)] and len(w.bank.payments) == 1


def test_a_signature_that_arrives_exactly_when_the_quote_expires_wins_the_tie():
    w = g4_world()
    sim, result, driver = run_case(w, Plan(g1=G1_OK, g4=("approve", "second")))                                         # the default delay equals the quote lifetime
    assert result is not None and [s for s, _ in g4_gates(w)] == ["decided"]


# ============================================================================================================== bounded, and closed on every error
def test_nobody_signs_the_gate_is_re_opened_three_times_and_then_the_case_goes_to_the_manual_queue():
    w = g4_world()
    sim, result, driver = run_case(w, Plan(g1=G1_OK))
    assert result is None and w.bank.payments == [] and w.state() == "CLEARED"
    assert [s for s, _ in g4_gates(w)] == ["cancelled"] * G4_MAX_REOPENS + ["open"]                                     # four gates in all: the first plus three re-opens
    assert w.manual_reasons() == ["G4_QUOTE_EXPIRED_REOPEN_LIMIT"] and w.overlays()["manual_queue"] is True
    assert [d["reopen_no"] for d in w.details("gate_opened") if d.get("reopened")] == [1, 2, 3]
    assert w.sql.q("SELECT count(*) FROM v_fee_quote") == [(4,)]
    recipients = w.sql.q("SELECT count(DISTINCT recipient_oid) FROM notice WHERE gate = 'G4' AND recipient_role = 'SecondApprover'")[0][0]
    assert recipients >= 1 and w.sql.q("SELECT count(*) FROM notice WHERE kind = 'gate_reopened' AND recipient_role = 'SecondApprover'") == [(3 * recipients,)]      # each re-open told every second approver


def test_a_manual_queue_case_at_g4_is_never_paid_by_a_late_signature_on_the_last_gate():
    w = g4_world()
    run_case(w, Plan(g1=G1_OK))
    with pytest.raises(Refused):                                                                                        # the last approval-service gate outlived its quote: nothing can sign it
        w.sign(REF, "G4", "approve", "second")
    assert w.bank.payments == []


def test_a_fee_quote_the_re_open_cannot_obtain_fails_closed_with_the_old_gate_cancelled_and_no_new_one():
    w = g4_world()

    class Breaks(LateSigner):
        def respond(self, sim) -> bool:
            if len([g for g in self.w.gates.gates(self.ref) if g["gate"] == "G4"]) == 1:
                self.w.bank.fee_quote_forbidden = True                                                                 # the fee service starts refusing the workflow after G4 opened
            return super().respond(sim)

    driver = Breaks(w, Plan(g1=G1_OK, g4=("approve", "second")), presign=False)
    sim, result = run_with(w, driver)
    assert result is None and w.bank.payments == [] and w.manual_reasons() == ["G4_REOPEN_FAILED:FEE_QUOTE_UNAVAILABLE"]
    assert [s for s, _ in g4_gates(w)] == ["cancelled"] and w.overlays()["manual_queue"] is True


def test_an_approval_service_refusal_of_the_re_open_fails_closed():
    w = g4_world()
    real = w.approvals.open_gate

    class Closed(LateSigner):
        def respond(self, sim) -> bool:
            if len([g for g in self.w.gates.gates(self.ref) if g["gate"] == "G4"]) == 1:
                from tf_workflow.services.clients import Reply
                self.w.approvals.open_gate = lambda *a, **k: Reply(409, {"error": "GATE_OPEN_DIFFERENT"})              # type: ignore[method-assign]
            return super().respond(sim)

    sim, result = run_with(w, Closed(w, Plan(g1=G1_OK, g4=("approve", "second")), presign=False))
    w.approvals.open_gate = real                                                                                        # type: ignore[method-assign]
    assert result is None and w.manual_reasons() == ["G4_REOPEN_FAILED:GATE_OPEN_DIFFERENT"] and w.bank.payments == []


# ============================================================================================================== the activity on its own
def run_until_manual(w: FlowWorld) -> None:
    run_case(w, Plan(g1=G1_OK))                                                                                         # ends at the re-open limit with the last gate open and past its deadline


def test_the_activity_refuses_to_re_open_a_gate_that_is_not_due():
    w = g4_world()
    run_until_manual(w)
    last = w.gates.open_gate(REF, "G4")
    w.now = last["deadline_at"] - timedelta(minutes=30)
    assert w.activities.reopen_g4({"presentation_ref": REF, "reopen_no": 1}) == {"status": "error", "error": "G4_NOT_EXPIRED"}
    assert w.gates.open_gate(REF, "G4")["gate_id"] == last["gate_id"]                                                    # the live gate is untouched


def test_the_activity_re_opens_a_gate_that_is_due_and_replays_safely_after_the_cancel():
    w = g4_world()
    run_until_manual(w)
    last = w.gates.open_gate(REF, "G4")
    w.now = last["deadline_at"] + timedelta(seconds=1)
    first = w.activities.reopen_g4({"presentation_ref": REF, "reopen_no": 1})
    assert first["status"] == "opened" and first["gate_id"] != last["gate_id"] and first["deadline"]
    assert w.gates.gate(last["gate_id"])["status"] == "cancelled" and w.gates.open_gate(REF, "G4")["gate_id"] == first["gate_id"]
    w.gates.cancel_gate(first["gate_id"])                                                                                # a crash after the cancel: the retry finds no open gate ...
    w.now = w.now + timedelta(hours=2)
    again = w.activities.reopen_g4({"presentation_ref": REF, "reopen_no": 1})
    assert again["status"] == "opened" and again["gate_id"] not in (first["gate_id"], last["gate_id"])                    # ... and opens the successor from the cancelled one


def test_the_activity_reports_a_decided_gate_and_a_case_without_g4():
    w = FlowWorld()
    w.seed_case()
    assert w.activities.reopen_g4({"presentation_ref": REF}) == {"status": "error", "error": "NO_G4_GATE"}
    g = g4_world()
    run_case(g, Plan(g1=G1_OK, g4=("approve", "second")))
    assert g.activities.reopen_g4({"presentation_ref": REF}) == {"status": "decided"}


def test_cancelling_a_gate_is_idempotent_and_only_touches_an_open_gate():
    w = g4_world()
    run_case(w, Plan(g1=G1_OK, g4=("approve", "second")))
    decided = [g for g in w.gates.gates(REF) if g["gate"] == "G4"][0]
    assert w.gates.cancel_gate(decided["gate_id"]) is False and w.gates.gate(decided["gate_id"])["status"] == "decided"


def test_the_demo_has_no_other_clock_than_the_data_and_the_g4_quote_instant_is_internal():
    w = g4_world()
    run_case(w, Plan(g1=G1_OK))
    fired = [d.get("clock") for d in w.details("escalation_fired") + w.details("breach_fired")]
    assert not any(str(c).startswith("g4_quote") for c in fired) and w.sql.q("SELECT count(*) FROM clock WHERE clock_type LIKE 'g4_quote%'") == [(0,)]
    assert not any(json.dumps(d).count("g4_quote") for d in w.details("manual_queue_entered"))
