"""RL-3, the whole path: the payment hub refuses the release agent's instruction, the case waits in the manual queue (``manual_payment``), payments operations release the instruction at the hub by hand,
the workbench raises ``payment_manually_released``, the workflow RE-READS the hub (it does not take the workbench's word), and the case is released and sealed.

Real orchestrator, activities and event API under the simulated Durable context; the hub is the harness's fake (its own manual-release checks are tested in sim-payment-hub and in the cross-service test
``Demo/tests/e2e`` / ``workbench/tests/test_manual_release_event.py``).
"""

from __future__ import annotations

import uuid

import pytest

from flow_world import REF, Driver, FlowWorld, Plan, run_case
from test_flow import happy_script, states
from test_flow_g4_reopen import run_with
from tf_workflow.api.events import EventRefused

G1_OK = ("approve", "examiner")


class PaymentsOps(Driver):
    """Once the case waits on the payment hub, the scripted officer tries the event too early and with bad bodies (all refused), releases at the hub, then raises the event as the workbench does."""

    def __init__(self, world: FlowWorld, plan: Plan, *, release: bool = True) -> None:
        super().__init__(world, plan)
        self.release = release
        self.refused: list[str] = []
        self.instruction: str | None = None

    def attempt(self, body: dict) -> str | None:
        try:
            return self.w.event(self.ref, "payment_manually_released", body) and None
        except EventRefused as exc:
            self.refused.append(exc.code)
            return exc.code

    def respond(self, sim) -> bool:
        did = super().respond(sim)
        parked = self.w.bank.payments and self.w.overlays(self.ref)["manual_queue"] and "payments" not in self.handled
        if not parked:
            return did
        self.handled.add("payments")
        self.attempt({})                                                                    # the hub has not released: the workbench cannot make it so
        if not self.release:
            return True
        self.instruction = self.w.bank.manual_release(self.ref)
        self.attempt({"instruction_id": str(uuid.uuid4())})                                 # an instruction the hub does not show as released
        self.attempt({"instruction_id": "not-a-guid"})
        self.attempt({"amount": "1"})
        out = self.w.event(self.ref, "payment_manually_released", {"instruction_id": self.instruction.upper()})
        self.inject(sim, out, "payments")
        return True


def refused_world() -> FlowWorld:
    w = FlowWorld()
    w.seed_case()
    happy_script(w)
    w.bank.hub_refusal = "SANCTIONS_SCREENING_REQUIRED"
    return w


def test_rl3_a_manual_release_at_the_hub_completes_the_case_after_the_workflow_re_reads_the_hub():
    w = refused_world()
    driver = PaymentsOps(w, Plan(g1=G1_OK))
    sim, result = run_with(w, driver)
    assert driver.errors == []
    assert w.manual_reasons()[0] == "RELEASE_REFUSED"                    # the hub's refusal parks the case as manual_payment (post-checks pass: a refusal is not a release)
    assert driver.refused == ["NOT_RELEASED", "INSTRUCTION_NOT_RELEASED", "VALIDATION", "VALIDATION"]
    assert result is not None and result["outcome"] == "RELEASED" and result["phase_outcome"] == "sealed"
    assert states(w)[-3:] == ["CLEARED", "RELEASED", "SEALED"] and w.state() == "SEALED"
    assert [p["status"] for p in w.bank.payments] == ["released"] and len(w.bank.payments) == 1               # the hub row was released, never a second instruction
    submitted = w.details("payment_submitted")
    assert len(submitted) == 1 and submitted[0]["manual"] is True and submitted[0]["submission_ref"] == driver.instruction


def test_rl3_without_the_manual_release_the_event_never_completes_the_case():
    w = refused_world()
    driver = PaymentsOps(w, Plan(g1=G1_OK), release=False)
    sim, result = run_with(w, driver)
    assert driver.refused == ["NOT_RELEASED"] and (result is None or result.get("outcome") != "RELEASED")
    assert w.state() != "RELEASED" and w.state() != "SEALED" and w.details("payment_submitted") == []


def test_the_event_is_refused_when_the_hub_cannot_be_read_and_when_the_case_is_closed():
    w = refused_world()
    run_case(w, Plan(g1=G1_OK))
    w.bank.manual_release(REF)
    w.bank.hub_down = True
    with pytest.raises(EventRefused) as exc:
        w.event(REF, "payment_manually_released", {})
    assert exc.value.status == 503 and exc.value.code == "PAYMENT_STATE_UNAVAILABLE"
    w.bank.hub_down = False
    assert w.event(REF, "payment_manually_released", {}).status == 202                                 # the hub shows the release: accepted
    w.sql.raw.execute("UPDATE workflow_state SET state = 'SEALED' WHERE presentation_ref = ?", (REF,))
    w.sql.raw.commit()
    with pytest.raises(EventRefused) as closed:
        w.event(REF, "payment_manually_released", {})
    assert closed.value.code == "CASE_CLOSED"
