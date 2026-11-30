"""One agent step: kill switch, lease, conversation, Responses call with ``agent_reference``, MCP approval loop (max 5 rounds), post-checks, proposal.

ORIGIN: LLD agent deployment pack ``workflow/invoke_agent.py`` (see DESIGN-NOTES.md). The sequence is the pack's. Adaptations for the demo:

* **Foundry access** goes through ``runtime.foundry.FoundryGateway``: the agent's own project endpoint, the Function app's user-assigned managed identity (Cognitive Services
  User on the account; PR-04), Global Standard inference (no Provisioned assumption). Real model calls only.
* **Events and journal**: ``agent_step_started``, ``tool_approval_decided``, ``agent_step_completed`` and ``agent_step_failed`` are written through ``emit`` with the Foundry run id
  (the Responses id) and the Durable instance id, so replay correlates Foundry traces with the orchestration.
* **Failures are exceptions**: any Foundry failure, a response that did not complete, or output that is not JSON raises :class:`FoundryStepError`; the orchestrator's retry policy
  applies and, after the retries, the step goes to MANUAL_QUEUE. A deliberate give-up because the model deployment is saturated (:class:`StepThrottled`: 429 until the time budget is used up,
  or no concurrency slot) is also raised by the runner, but the activity handlers return it as data so that Durable does not retry it (RC-2). A 429 is retried inside the call, in the same
  conversation (``_backoff``). The cause is NEVER inferred from the HTTP status: Foundry reports an APIM 401 or 403 as 400 or 424, so the cause is read
  from the APIM gateway logs (architecture 3.1 step 5).
* **Usage** (input, cached input, output tokens) is saved with the proposal and logged with the agent's output-token cap and reasoning effort.
* Correction turns (a re-run with a correction envelope after a correctable check failure) are the orchestrator's job in the examination step; the runner reports
  ``correction_needed`` and does not loop on its own.

``mode`` is ``live`` for every demo step; ``shadow`` is kept as in the pack (a test asserts that an action is never approved in it).
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from tfdemo_common.redact import log_event

from .approval_policies import decide_approval
from .errors import RATE_LIMIT_EXHAUSTED, SLOT_WAIT_EXHAUSTED, FoundryStepError, StepThrottled
from .foundry import FoundryGateway
from .post_checks import run_post_checks
from .registry import AgentRegistry
from .runtime_store import RuntimeStore


@dataclass
class _RateLimit:
    """The 429 bookkeeping of one step run: retries taken and the monotonic time of the first 429 (the start of the time budget)."""

    retries: int = 0
    first_at: float | None = None

_LOG = logging.getLogger("tfdemo.step")
MAX_APPROVAL_ROUNDS = 5
LEASE_MINUTES = 45
RATE_LIMIT_RETRIES = 6                  # 429 from the model deployment: retries of the SAME call in the SAME conversation per step (RC-2); the time budget below usually binds first
RATE_LIMIT_BASE_S = 5.0                 # first back-off; doubles (jittered 50 to 100 %); a ``retry-after`` / ``retry-after-ms`` that is longer wins
RATE_LIMIT_CAP_S = 60.0                 # the exponential part of one wait never exceeds this (a longer ``retry-after`` is honoured in full when the budget allows it)
RATE_LIMIT_BUDGET_S = 180.0             # wall time from the first 429 of a step to giving up (calls and waits together); the step then ends with ONE terminal failure (StepThrottled)
MAX_CONCURRENCY = 2                     # agent steps in flight per model deployment (TF_AGENT_STEP_MAX_CONCURRENCY); 0 disables the cap
SLOT_WAIT_S = 180.0                     # longest a step waits for a concurrency slot (TF_AGENT_STEP_SLOT_WAIT_S)
SLOT_POLL_S = 3.0                       # poll interval while waiting for a slot (jittered)

Emit = Callable[[str, str, "str | None", Mapping[str, Any]], None]      # (presentation_ref, event_type, foundry_run_id, detail)


def response_agent_version(resp: Any) -> str | None:
    agent = getattr(resp, "agent", None)
    version = getattr(agent, "version", None) if agent is not None else None
    return str(version) if version not in (None, "") else None


USAGE_EVENT = "agent_usage"
_UNSAFE = re.compile(r"[^A-Za-z0-9._:/\-]")


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def usage_fields(resp: Any, *, agent: str, version: str, step: str, duration_ms: int | None) -> dict[str, Any]:
    """The usage of ONE step as flat telemetry fields, read from the final ``Response`` (the object of the terminal stream event ``response.completed`` / ``incomplete`` / ``failed``): its id, status,
    ``incomplete_details.reason`` and ``usage`` (input, output, total and, from ``output_tokens_details``, reasoning tokens). A value that is not there is ``None`` (the log line leaves it out).
    Identifiers, counts and enums only: never a prompt, an envelope or an output."""
    usage = getattr(resp, "usage", None)
    out_details = getattr(usage, "output_tokens_details", None) if usage is not None else None
    reason = getattr(getattr(resp, "incomplete_details", None), "reason", None)
    status = getattr(resp, "status", None)
    return {
        "agent": agent, "agent_version": version, "step_id": step, "response_id": getattr(resp, "id", None), "status": status if isinstance(status, str) else None,
        "incomplete_reason": reason if isinstance(reason, str) and reason else None,
        "input_tokens": _count(getattr(usage, "input_tokens", None)), "output_tokens": _count(getattr(usage, "output_tokens", None)),
        "reasoning_tokens": _count(getattr(out_details, "reasoning_tokens", None)), "total_tokens": _count(getattr(usage, "total_tokens", None)),
        "duration_ms": _count(duration_ms),
    }


def log_usage(logger: logging.Logger, fields: Mapping[str, Any]) -> None:
    """The ``agent_usage`` line, built so that the values reach Application Insights on both telemetry paths.

    * The Functions host path (the Python worker's default; this app) forwards the formatted MESSAGE only: the old ``extra={"fields": {...}}`` never arrived, so every line was the bare
      text ``agent_usage``. The message now carries the fields as ``key=value`` (no spaces inside a value), readable in KQL.
    * The OpenTelemetry path (``telemetryMode: OpenTelemetry``) turns TOP-LEVEL ``extra`` keys into ``customDimensions``; a nested dict is not a valid attribute and is dropped. The fields are therefore
      passed flat, as well.
    ``None`` values are left out of both."""
    present = {k: v for k, v in fields.items() if v is not None}
    text = " ".join(f"{k}={(str(v).lower() if isinstance(v, bool) else _UNSAFE.sub('_', str(v))[:80])}" for k, v in present.items())
    logger.log(logging.INFO, f"{USAGE_EVENT} {text}", extra=present)


class AgentStepRunner:
    def __init__(
        self, store: RuntimeStore, gateway: FoundryGateway, registry: AgentRegistry, emit: Emit, *, max_rounds: int = MAX_APPROVAL_ROUNDS, lease_minutes: int = LEASE_MINUTES,
        decide: Callable[..., Any] = decide_approval, checks: Callable[..., Any] = run_post_checks, sleep: Callable[[float], None] = time.sleep,
        max_rate_limit_retries: int = RATE_LIMIT_RETRIES, rate_limit_base_s: float = RATE_LIMIT_BASE_S, rate_limit_cap_s: float = RATE_LIMIT_CAP_S, rate_limit_budget_s: float = RATE_LIMIT_BUDGET_S,
        max_concurrency: int = MAX_CONCURRENCY, slot_wait_s: float = SLOT_WAIT_S, slot_poll_s: float = SLOT_POLL_S,
        monotonic: Callable[[], float] = time.monotonic, rand: Callable[[], float] = random.random, send_max_output_tokens: bool = True, call_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._call_clock = call_clock                                 # times the Foundry call whose response ends the step (``duration_ms`` of the usage line); separate from ``monotonic`` (the 429 budget)
        self._store, self._gateway, self._registry, self._emit = store, gateway, registry, emit
        self._send_max_output_tokens = send_max_output_tokens        # TF_AGENT_SEND_MAX_OUTPUT_TOKENS: send the agent's cap with every Responses call (SC-10)
        self._max_rounds, self._lease_minutes, self._decide, self._checks = max_rounds, lease_minutes, decide, checks
        self._sleep, self._max_rate_limit_retries = sleep, max_rate_limit_retries
        self._rate_limit_base_s, self._rate_limit_cap_s, self._rate_limit_budget_s = rate_limit_base_s, rate_limit_cap_s, rate_limit_budget_s
        self._max_concurrency, self._slot_wait_s, self._slot_poll_s = max_concurrency, slot_wait_s, slot_poll_s
        self._monotonic, self._rand = monotonic, rand

    def run(self, req: Mapping[str, Any]) -> dict[str, Any]:
        """``req = {agent_name, agent_version (optional pin), mode, envelope, instance_id}``. Returns a small JSON-able outcome for the orchestrator."""
        agent, mode, envelope = req["agent_name"], req.get("mode", "live"), req["envelope"]
        pinned = req.get("agent_version") or ""
        pres, step = envelope["presentation_ref"], envelope["step_id"]
        profile = self._registry.get(agent)

        if mode not in ("shadow", "live"):
            return {"outcome": "manual_queue", "reason": "agent version not released for this mode"}
        if not self._store.agent_enabled(agent):                                        # kill switch, layer 1
            return {"outcome": "manual_queue", "reason": "agent stopped"}
        entry = self._store.registry_entry(agent, pinned)
        if entry is None or entry["lifecycle_stage"] not in (("shadow", "live") if mode == "shadow" else ("live",)):
            return {"outcome": "manual_queue", "reason": "agent version not released for this mode"}
        pins = dict(entry["pins"])
        if envelope.get("corpus_snapshot_id"):
            pins["corpus_snapshot"] = envelope["corpus_snapshot_id"]                  # the snapshot the workflow put in the envelope (from the seeded rulebook) is the one the adapters must serve

        base = {"agent": agent, "step_id": step, "instance_id": req.get("instance_id", ""), "mode": mode}
        self._emit(pres, "agent_step_started", None, base)
        lease = self._store.open_lease(pres, step, agent, pinned or "unpinned", mode, pins=pins, minutes=self._lease_minutes)     # this run's own lease (H1): a duplicate delivery of the same work item re-opens the row
        run_id: str | None = None
        conv_id: str | None = None
        limiter = _RateLimit()
        try:
            self._await_slot(profile, pres, step, agent)
            agent_ref: dict[str, Any] = {"agent_reference": {"name": agent, "type": "agent_reference"}}
            if pinned:
                agent_ref["agent_reference"]["version"] = pinned
            items: list[dict[str, Any]] = [{"role": "user", "content": [{"type": "input_text", "text": json.dumps(envelope, ensure_ascii=False)}]}]

            conv_id = self._store.conversation_for(pres, step, agent)
            if conv_id is None:
                conv_id = self._backoff(limiter, agent, step, lambda: self._gateway.create_conversation(profile.short))
                self._store.save_conversation(pres, step, agent, conv_id)
            resp = None
            call_ms: int | None = None
            # The cap that is SENT depends on the flag (false while caps are re-measured: the call carries none); the cap that sizes the stream's runaway volume bound never does: it is always the agent's
            # configured value, so a missing request cap does not turn the bound into the 256,000-character default.
            call_options: dict[str, Any] = {"volume_cap_tokens": profile.max_output_tokens}
            if self._send_max_output_tokens:
                call_options["max_output_tokens"] = profile.max_output_tokens      # the Agent Service does not apply the definition's cap by itself (SC-10)

            def timed_call() -> Any:
                nonlocal call_ms
                started = self._call_clock()
                response = self._gateway.create_response(profile.short, conv_id, items, agent_ref, **call_options)
                call_ms = max(0, int(round((self._call_clock() - started) * 1000)))      # the call that returned (a 429 wait is not part of it)
                return response

            # ONE conversation for the whole step. A 429 inside a call is retried by ``_backoff`` with the SAME input in the SAME conversation (no new conversation per 429, RC-2).
            for _ in range(self._max_rounds + 1):
                resp = self._backoff(limiter, agent, step, timed_call)
                run_id = getattr(resp, "id", None) or run_id
                requests = [it for it in resp.output if it.type == "mcp_approval_request"]
                if not requests:
                    break
                items = []
                for it in requests:
                    args = json.loads(it.arguments or "{}")
                    decision = self._decide(self._store, mode, agent, pres, it.name, args)
                    self._store.log_approval(it.id, pres, step, agent, it.name, hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest(), decision)
                    self._emit(pres, "tool_approval_decided", run_id, {**base, "tool": it.name, "approved": bool(decision.approve), "reason": str(decision.reason)[:200]})
                    items.append({"type": "mcp_approval_response", "approval_request_id": it.id, "approve": decision.approve})
            else:
                self._log_usage(resp, agent, pinned, step, call_ms, profile)
                return self._finish_manual(pres, base, run_id, "too many approval rounds")
            rate_limited = limiter.retries
            # the usage of the final response is logged whatever its status: an incomplete or failed response consumed tokens too (SC-10: a 128K-token partial answer)
            tokens, at_cap = self._log_usage(resp, agent, pinned, step, call_ms, profile)

            if resp.status != "completed":
                # an incomplete, failed or cancelled response leaves its (partial) output in the conversation: the retry must not inherit it (SC-10, a 128K-token partial answer then a 429 cascade)
                reason = getattr(getattr(resp, "incomplete_details", None), "reason", None)
                reason = reason if isinstance(reason, str) and reason else None
                raise FoundryStepError(f"response status {resp.status}" + ("" if reason is None else f" ({reason})"), run_id=run_id, code=reason, discard_conversation=True)
            try:
                output = json.loads(resp.output_text)                                  # strict structured output
            except (ValueError, TypeError):
                raise FoundryStepError("the response is not the strict JSON output", run_id=run_id) from None
            checks = self._checks(agent, envelope, output, self._store, mode)
            usage = getattr(resp, "usage", None)
            version = response_agent_version(resp) or pinned or "unpinned"
            self._store.save_proposal(pres, step, agent, version, entry["instructions_sha256"], output, checks, usage)
            self._emit(pres, "agent_step_completed", run_id, {**base, "status": output.get("status"), "checks_passed": bool(checks.passed), "failed_checks": [f["code"] for f in checks.failures],
                                                            "output_cap_reached": at_cap, "max_output_tokens": profile.max_output_tokens, "reasoning_effort": profile.reasoning_effort, "rate_limit_retries": rate_limited, **tokens})
            return {"outcome": "proposal", "status": output.get("status"), "checks_passed": bool(checks.passed), "failed_checks": [f["code"] for f in checks.failures],
                    "correction_needed": list(checks.correction_items), "run_id": run_id, "output_cap_reached": at_cap, "rate_limit_retries": rate_limited}
        except FoundryStepError as exc:
            if conv_id and (isinstance(exc, StepThrottled) or exc.discard_conversation):
                # gave up on purpose (StepThrottled) or the response ended badly (incomplete, failed, cut, past its deadline or volume bound): a later run of this step (Durable retry, guarded retry, manual
                # resume, replay) starts in a fresh conversation. A fresh conversation repeats the step's MCP tool calls: they are idempotent (see the README)
                self._discard_conversation(profile.short, pres, step, agent, conv_id)
            # the cause travels with the event and the journal: Foundry error code and message (first 200 characters), HTTP status, retry-after, 429 retries taken
            self._emit(pres, "agent_step_failed", exc.run_id or run_id, {**base, "http_status": exc.status, **exc.summary(), "rate_limit_retries": limiter.retries})
            self._log_failed(agent, step, exc.run_id or run_id, req.get("attempt"), exc, exc.status)
            raise
        except Exception as exc:
            self._emit(pres, "agent_step_failed", run_id, {**base, "reason": f"{type(exc).__name__}: {str(exc)[:160]}"})
            self._log_failed(agent, step, run_id, req.get("attempt"), exc, None)
            raise
        finally:
            self._store.close_lease(pres, step, agent, lease)                    # only the lease this run opened: never the one of a run that replaced it (H1, CS22 HP-2)

    def _log_usage(self, resp: Any, agent: str, pinned: str, step: str, call_ms: int | None, profile: Any) -> tuple[dict[str, Any], bool]:
        """Log the ``agent_usage`` line from the FINAL response of the step (the one the stream's terminal event carried) and return ``(tokens, output_cap_reached)`` for the step event."""
        version = response_agent_version(resp) or pinned or "unpinned"
        fields = usage_fields(resp, agent=agent, version=version, step=step, duration_ms=call_ms)
        usage = getattr(resp, "usage", None)
        tokens = {k: getattr(usage, k, None) for k in ("input_tokens", "output_tokens", "total_tokens")} if usage is not None else {}
        at_cap = isinstance(tokens.get("output_tokens"), int) and tokens["output_tokens"] >= profile.max_output_tokens
        log_usage(_LOG, {**fields, "run_id": fields["response_id"], "max_output_tokens": profile.max_output_tokens, "reasoning_effort": profile.reasoning_effort, "output_cap_reached": at_cap})
        return tokens, at_cap

    @staticmethod
    def _log_failed(agent: str, step: str, run_id: str | None, attempt: Any, exc: Exception, http_status: int | None) -> None:
        """The cause of a failed attempt reaches AppTraces (RJ-9: it was only in the SQL journal): agent, attempt (set by the guarded activity), exception type, HTTP status and the first 200
        characters of the message. Never a prompt, an envelope or an output."""
        log_event(_LOG, logging.WARNING, "agent_step_failed", agent=agent, step_id=step, run_id=run_id, attempt=attempt, error=type(exc).__name__, http_status=http_status, error_message=" ".join(str(exc).split())[:200])

    # ------------------------------------------------------------------ 429: one back-off path (RC-2)
    def _delay(self, exc: FoundryStepError, attempt: int) -> float:
        """Wait before retry ``attempt`` (1-based): jittered exponential (50 to 100 % of ``base * 2^(n-1)``, capped), never shorter than the server's ``retry-after`` (plus up to 10 % jitter
        so that parallel steps do not wake together)."""
        expo = min(self._rate_limit_cap_s, self._rate_limit_base_s * (2 ** (attempt - 1))) * (0.5 + 0.5 * self._rand())
        hinted = (exc.retry_after or 0.0) * (1.0 + 0.1 * self._rand())
        return max(expo, hinted)

    def _backoff(self, limiter: "_RateLimit", agent: str, step: str, call: Callable[[], Any]) -> Any:
        """Run one Foundry call; on 429 wait and run THE SAME call again (same conversation, same input). Gives up with :class:`StepThrottled` when the retries or the time budget (wall time
        from the first 429 of the step, calls included) are used up, or when the server's ``retry-after`` alone does not fit in what is left. Other errors propagate unchanged."""
        while True:
            try:
                return call()
            except FoundryStepError as exc:
                if exc.status != 429 or isinstance(exc, StepThrottled):
                    raise
                now = self._monotonic()
                limiter.first_at = now if limiter.first_at is None else limiter.first_at
                remaining = self._rate_limit_budget_s - (now - limiter.first_at)
                delay = self._delay(exc, limiter.retries + 1)
                if limiter.retries >= self._max_rate_limit_retries or delay > remaining:
                    why = "retries used up" if limiter.retries >= self._max_rate_limit_retries else f"next wait {delay:.0f}s exceeds the {max(0.0, remaining):.0f}s left of the {self._rate_limit_budget_s:.0f}s budget"
                    raise StepThrottled(RATE_LIMIT_EXHAUSTED, f"the model deployment kept answering 429 ({why}; {limiter.retries} retries)", status=429, run_id=exc.run_id, code=exc.code,
                                        detail=exc.detail, retry_after=exc.retry_after, retries=limiter.retries) from exc
                limiter.retries += 1
                log_event(_LOG, logging.WARNING, "agent_step_rate_limited", agent=agent, step_id=step, attempt=limiter.retries, wait_s=round(delay, 1), error_code=exc.code)
                self._sleep(delay)

    # ------------------------------------------------------------------ concurrency cap per model deployment
    def _await_slot(self, profile: Any, pres: str, step: str, agent: str) -> None:
        """Wait until this step is among the first ``max_concurrency`` open leases of the agents that share its model deployment (FIFO by lease time); see ``RuntimeStore.lease_queue``.
        Gives up with :class:`StepThrottled` after ``slot_wait_s``, so a saturated deployment ends a step with one clear failure."""
        if self._max_concurrency <= 0:
            return
        agents = self._registry.agents_on(profile.deployment)
        mine = (pres, step, agent)
        started = self._monotonic()
        while True:
            queue = self._store.lease_queue(agents)
            position = queue.index(mine) if mine in queue else 0
            if position < self._max_concurrency:
                return
            waited = self._monotonic() - started
            if waited >= self._slot_wait_s:
                raise StepThrottled(SLOT_WAIT_EXHAUSTED, f"no concurrency slot on model deployment {profile.deployment} within {self._slot_wait_s:.0f}s "
                                    f"(cap {self._max_concurrency}, {position} steps ahead)")
            self._sleep(min(self._slot_poll_s * (0.5 + self._rand()), max(0.0, self._slot_wait_s - waited)))

    def _discard_conversation(self, short: str, pres: str, step: str, agent: str, conversation_id: str | None) -> None:
        """Forget a poisoned conversation (deleted in Foundry on a best-effort basis) so that the next call, in this attempt or in the orchestrator's retry, opens a fresh one."""
        if not conversation_id:
            return
        try:
            self._gateway.delete_conversation(short, conversation_id)
        except Exception:                                   # abandoned either way
            pass
        self._store.mark_conversation_deleted(conversation_id)

    def _finish_manual(self, pres: str, base: Mapping[str, Any], run_id: str | None, reason: str) -> dict[str, Any]:
        self._emit(pres, "agent_step_failed", run_id, {**base, "reason": reason})
        return {"outcome": "manual_queue", "reason": reason, "run_id": run_id}

    def delete_conversations(self, presentation_ref: str) -> int:
        """Called once the decision record is sealed (D3, FR-AGT-05): delete every open conversation of the presentation in its agent's project."""
        count = 0
        for rec in self._store.conversation_records(presentation_ref):
            self._gateway.delete_conversation(self._registry.get(rec["agent_name"]).short, rec["conversation_id"])
            self._store.mark_conversation_deleted(rec["conversation_id"])
            count += 1
        return count
