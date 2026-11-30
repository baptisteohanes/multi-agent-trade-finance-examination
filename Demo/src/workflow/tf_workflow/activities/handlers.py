"""Durable activities of the workflow app. Plain methods on :class:`WorkflowActivities` (testable without the Functions host); ``function_app.py`` registers them.

Every activity is idempotent where Durable can replay it (a retried or replayed call changes nothing a second time): state changes are guarded by the current state, clock events by
``wf.clock.fired_at``, leases are re-opened, gates are remembered per ``gate_id``, notices per occurrence. All writes carry their workflow event and journal entry in the same transaction.
The business behind the activities lives in ``tf_workflow.services.caseops``.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Mapping

from runtime.errors import StepThrottled
from runtime.invoke_agent import AgentStepRunner
from tf_workflow.services.caseops import CaseOps
from tf_workflow.services.docs_client import DocsClient
from tf_workflow.services.presentations import PresentationRepo

GUARDED_ATTEMPTS = 3
GUARDED_BACKOFF_S = (2.0, 6.0)


class WorkflowActivities:
    def __init__(self, runner: AgentStepRunner, docs: DocsClient, presentations: PresentationRepo, ops: CaseOps | None = None, *, sleep: Callable[[float], None] = time.sleep) -> None:
        self._runner, self._docs, self._presentations, self._ops, self._sleep = runner, docs, presentations, ops, sleep

    @property
    def ops(self) -> CaseOps:
        if self._ops is None:
            raise RuntimeError("the case operations are not wired")
        return self._ops

    # ------------------------------------------------------------------ the slice (RECEIVED to EXTRACTED)
    def analyse_documents(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Layout and Prompt Shields for every registered document (docs-service; cache hit by SHA-256 skips Document Intelligence). A failure raises and is retried."""
        return self._docs.analyse(payload["presentation_ref"])

    def run_agent_step(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """The extraction step. A Foundry failure raises (Durable's retry applies), EXCEPT a deliberate give-up because the model deployment is saturated (429 until the budget ran out, or no
        concurrency slot): that is returned as ``manual_queue`` data with its reason code, so Durable does not multiply it by 3 more attempts that back off again (RC-2)."""
        try:
            return self._runner.run(payload)
        except StepThrottled as exc:
            return {"outcome": "manual_queue", "reason": exc.reason_code, "error_code": exc.code, "error_detail": (exc.detail or str(exc))[:200], "http_status": exc.status,
                    "rate_limit_retries": exc.retries}

    def run_agent_step_guarded(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """One agent step of the fan-out. It never raises: after three attempts a failure is returned as data
        (``outcome: failed`` with the Foundry error code and detail), so the other agents' results are not lost with it. A model-deployment give-up (:class:`StepThrottled`: 429 budget used up or no
        concurrency slot) is final at once: the runner already backed off, so the three attempts do not start again (RC-2). A proposal comes back with a small ``summary`` the orchestrator plans with."""
        agent, ref = payload["agent_name"], payload["envelope"]["presentation_ref"]
        last: Exception | None = None
        for attempt in range(GUARDED_ATTEMPTS):
            try:
                out = dict(self._runner.run({**payload, "attempt": attempt + 1}))          # the attempt number rides in the request for the agent_step_failed log
                if out.get("outcome") == "proposal":
                    out["summary"] = self.ops.proposal_summary(agent, ref)
                return out
            except StepThrottled as exc:
                return {"outcome": "failed", "error": type(exc).__name__, "error_detail": (exc.detail or str(exc))[:200], "error_code": exc.reason_code, "rate_limit_retries": exc.retries}
            except Exception as exc:
                last = exc
                if attempt < GUARDED_ATTEMPTS - 1:
                    self._sleep(GUARDED_BACKOFF_S[min(attempt, len(GUARDED_BACKOFF_S) - 1)])
        return {"outcome": "failed", "error": type(last).__name__, "error_detail": str(last)[:200], "error_code": getattr(last, "code", None)}

    def record_transition(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._presentations.transition(payload["presentation_ref"], payload["to_state"], reason=payload["reason"], expect_from=payload.get("expect_from"), run_id=payload.get("run_id"))

    def set_overlay(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        changed = self._presentations.set_overlay(payload["presentation_ref"], payload["overlay"], bool(payload["on"]), reason=payload["reason"], event_type=payload.get("event_type"), detail=payload.get("detail"))
        return {"changed": changed}

    def record_clock_fired(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """An escalation, the day-5 breach, the refusal handoff target or a hold clock fired (a name ``freeze:<hold>`` or ``eocn:<hold>`` is a hold clock). The notice follows in its own activity."""
        due = datetime.fromisoformat(str(payload["due_at"]).replace("Z", "+00:00"))
        name = str(payload["clock"])
        if ":" in name:
            kind, hold_id = name.split(":", 1)
            return self.ops.fire_hold_clock(payload["presentation_ref"], hold_id, kind, caught_up=bool(payload["caught_up"]), due_at=due)
        return self._presentations.record_clock_fired(payload["presentation_ref"], name, caught_up=bool(payload["caught_up"]), due_at=due)

    def delete_agent_conversations(self, payload: Mapping[str, Any]) -> int:
        return self._runner.delete_conversations(payload["presentation_ref"])

    # ------------------------------------------------------------------ 
    def build_envelope(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.build_envelope(payload)

    def case_facts(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.case_facts(payload)

    def open_gate(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.open_gate(payload)

    def sync_holds(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.sync_holds(payload)

    def create_approved_case(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.create_approved_case(payload)

    def reopen_g4(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.reopen_g4(payload)

    def record_manual_resume(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.record_manual_resume(payload)

    def release_hold(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.release_hold(payload)

    def submit_refusal(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.submit_refusal(payload)

    def export_refusal(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.export_refusal(payload)

    def record_issuance(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.record_issuance(payload)

    def record_release(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.record_release(payload)

    def payment_state(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.payment_state(payload)

    def notify_clock(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.notify_clock(payload)

    def seal(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self.ops.seal(payload)
