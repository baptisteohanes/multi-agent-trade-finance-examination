"""Errors of the runtime. They are explicit so that a step fails CLOSED: nothing in this package returns a made-up value when a dependency is missing."""

from __future__ import annotations


class DependencyNotBuilt(RuntimeError):
    """A store method whose backing service is not built yet (a later task). The caller fails the check or the step; it never receives a substitute value.

    Raised only for data that belongs to the other agents' checks (sequence rules, screening runs, holds, payments, citations). The extraction path never reaches
    these methods; a test asserts that every other agent's check fails with this error rather than passing."""

    def __init__(self, what: str, task: str) -> None:
        super().__init__(f"{what} needs {task}, which is not built yet")
        self.what = what
        self.task = task


class StoreRefused(RuntimeError):
    """A backing service refused a post-check read as invalid (HTTP 422), for example a malformed identifier in the agent's output. The same read is refused again, so nothing retries it: the
    check records the failure and the step ends with its normal outcome. ``code`` and ``detail`` are the service's own (the detail names the parameter, never a submitted value)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class FoundryStepError(RuntimeError):
    """The Foundry call failed (HTTP error or an unusable response). The activity lets it propagate so the orchestrator's retry policy applies; after the retries the
    step goes to MANUAL_QUEUE. ``run_id`` is the Foundry response id when one exists, for the journal. The cause is never inferred from the status: Foundry reports an
    APIM 401 or 403 as 400 or 424 (architecture section 3.1 step 5), so the cause is read from the APIM gateway logs."""

    def __init__(
        self, message: str, *, status: int | None = None, run_id: str | None = None, code: str | None = None, detail: str | None = None, retry_after: float | None = None,
        discard_conversation: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.discard_conversation = discard_conversation    # the response ended badly (incomplete, failed, cut, runaway): the step runner forgets the conversation, so the retry starts fresh (SC-10)
        self.run_id = run_id
        self.code = code                    # Foundry ``error.code`` (for example ``AgentIdentityDisabled``, ``invalid_audience``, ``rate_limit_exceeded``); never inferred
        self.detail = detail                # the first 200 characters of ``error.message``; the service's own diagnostic text, never document content or credentials
        self.retry_after = retry_after      # seconds from a ``retry-after`` header (429), when present

    def summary(self) -> dict[str, object]:
        """The cause as the step result and the journal carry it: only the keys that are known."""
        out: dict[str, object] = {"reason": str(self)[:200]}
        for key, value in (("http_status", self.status), ("error_code", self.code), ("error_detail", self.detail), ("retry_after_s", self.retry_after)):
            if value is not None:
                out[key] = value
        return out


RATE_LIMIT_EXHAUSTED = "MODEL_RATE_LIMITED"       # the model deployment kept answering 429 until the step's retry budget ran out
SLOT_WAIT_EXHAUSTED = "MODEL_CAPACITY_BUSY"       # the step never got a concurrency slot of its model deployment within its wait budget
STREAM_DEADLINE = "STREAM_DEADLINE"               # one streamed model call ran past TF_AGENT_STREAM_DEADLINE_S (or produced no event for that long): retryable, in a fresh conversation
OUTPUT_RUNAWAY = "OUTPUT_RUNAWAY"                 # one streamed model call produced far more text than the agent's max_output_tokens allows (degenerate repetition): retryable, in a fresh conversation


class StepThrottled(FoundryStepError):
    """The step gave up on purpose because the model deployment is saturated (429 until the budget ran out, or no concurrency slot within the wait budget).

    It is a TERMINAL, single failure: the activity handlers turn it into data (``manual_queue`` for the extraction step, ``failed`` for a fan-out step) instead of raising, so Durable's
    retry policy does not start 3 more attempts that each back off again (RC-2 of the CS22 the final deployment diagnosis). ``reason_code`` is one of the constants above."""

    def __init__(self, reason_code: str, message: str, *, status: int | None = None, run_id: str | None = None, code: str | None = None, detail: str | None = None,
                 retry_after: float | None = None, retries: int = 0) -> None:
        super().__init__(message, status=status, run_id=run_id, code=code, detail=detail, retry_after=retry_after)
        self.reason_code = reason_code
        self.retries = retries

    def summary(self) -> dict[str, object]:
        out = super().summary()
        out["throttle"] = self.reason_code
        return out
