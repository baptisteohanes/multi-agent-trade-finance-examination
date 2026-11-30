"""Banking-day clocks inside the orchestration: catch-up on start, chained durable timers, escalations and the day-5 breach (Details section 5, interfaces 6.3), plus the clocks that start
later (the refusal handoff target, the 24 h freeze and 5-working-day EOCN clocks of every hold) and the event hub of the human decisions.

There is NO demo clock. Every instant comes from data (``tfdemo_common.calendar`` computed the plan at registration, core banking reports the hold clocks; the orchestrator receives them as
input or as activity results). The orchestrator only reads ``context.current_utc_datetime`` (deterministic on replay). On start every instant that is already past fires immediately with
``caught_up: true``; for the rest one durable timer of at most ``TIMER_CHAIN_MAX_DAYS`` (default 5; Python durable timers are limited to 6 days) is created toward the next instant and
chained until the instant is due.

The clocks run inside the SAME orchestration as the presentation flow: every place where the flow waits for an external event waits together with the next clock timer, so a clock fires on
time while a case waits for a human, and the freeze and EOCN clocks are never paused by a state change. The functions here are generators used with ``yield from``; they take the Durable
context as a parameter so a test can drive them with a simulated context.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Generator, Iterable

from tfdemo_common.calendar import next_timer

from ..activities import names

_LOG = logging.getLogger("tf_workflow.events")
MAX_DECODE_LEVELS = 2                                # a raised event reaches the orchestrator as a JSON string (see ``decode_event_data``); one more level is tolerated, never a third


class InvalidEventPayload(dict):
    """The (empty) payload handed to the flow when an event's data could not be decoded to a JSON object. It behaves as ``{}``, but the flow can tell it from a legitimately empty payload and
    must never act on it as a decision (gate events park the case in the manual queue with ``EVENT_PAYLOAD_INVALID``)."""


def decode_event_data(raw: Any) -> tuple[dict[str, Any] | None, bool]:
    """Normalise the data of a raised event to a dict: ``(payload, valid)``.

    azure-functions-durable 1.7.0 delivers the data of ``raise_event`` to the Python orchestrator as a JSON **string**, not as the dict the workflow API raised: the client does
    ``json.dumps(event_data)`` (``models/DurableOrchestrationClient.py:272``) and then posts it with aiohttp ``json=`` (``models/utils/http_utils.py:115``), which encodes it a second time; the
    orchestrator decodes once (``models/TaskOrchestrationExecutor.py:198``, ``df_loads(directive_result.Input)``) and so sees the first encoding. This function is the single place that undoes it:
    a ``dict`` is kept; ``bytes``/``str`` is JSON-decoded, at most ``MAX_DECODE_LEVELS`` times while the result is still a string (a doubly encoded string); ``None`` or an empty string is an empty
    payload (an event without data). Anything else (not JSON, a list, a number, a string that never becomes an object) is invalid: ``(None, False)``."""
    value = raw
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return None, False
    for _ in range(MAX_DECODE_LEVELS):
        if not isinstance(value, str):
            break
        if not value.strip():
            return {}, True
        try:
            value = json.loads(value)
        except ValueError:
            return None, False
    if value is None:
        return {}, True
    if isinstance(value, dict):
        return value, True
    return None, False


def normalise_event(ctx: Any, name: str, raw: Any) -> dict[str, Any]:
    """The payload of event ``name`` as a dict. A payload that cannot be decoded is logged (event name and Python type only, never the content: it may carry a token) and becomes an
    ``InvalidEventPayload`` (empty): the caller must not treat it as a decision."""
    payload, valid = decode_event_data(raw)
    if valid:
        return payload if payload is not None else {}
    if not getattr(ctx, "is_replaying", False):                               # the orchestrator replays: warn once, not on every replay
        _LOG.warning("event_payload_invalid event=%s payload_type=%s", name, type(raw).__name__)
    return InvalidEventPayload()


_BUFFER_DRIFT_WARNED = False


def buffered_event(ctx: Any, name: str) -> Any:
    """The SDK's buffered copy of external event ``name`` at this moment (``None`` when there is none), taken when the flow creates its wait: that copy is what the wait will complete with.

    azure-functions-durable 1.7.0 buffers an external event that arrives while no ``wait_for_external_event`` of that name is open: ``TaskOrchestrationExecutor.set_task_value`` stores a replay lambda
    in ``context.deferred_tasks[name]`` (``models/TaskOrchestrationExecutor.py:214``; ONE slot per name, a plain ``dict``) and ``DurableOrchestrationContext._add_to_open_tasks`` runs it when the
    next wait for that name is yielded (``models/DurableOrchestrationContext.py:792-794``) but never removes it. An SDK without ``deferred_tasks`` is tolerated (``None``, one structured warning per
    process): the flow then relies on the repeat guards of ``presentation.Case``."""
    global _BUFFER_DRIFT_WARNED
    store = getattr(ctx, "deferred_tasks", None)
    if isinstance(store, dict):
        return store.get(name)
    if not _BUFFER_DRIFT_WARNED:
        _BUFFER_DRIFT_WARNED = True
        _LOG.warning("event_buffer_unavailable event=%s sdk_attribute=deferred_tasks context_type=%s", name, type(ctx).__name__)
    return None


def forget_consumed_event(ctx: Any, name: str, buffered: Any) -> None:
    """Remove the buffered copy ``buffered`` (see ``buffered_event``) of event ``name`` after the flow consumed it. Without this every later wait for the same name would complete at once with the
    same old payload (a case parked after a failed issuance looped on it ~1,600 times).

    Only the copy the consumed wait started with is removed: an event of the same name that was buffered AFTER the wait was created (a newer slot, that is not ``buffered``) is a different delivery and
    stays for the next wait. Pure in-memory bookkeeping in orchestrator code: no action is emitted and it runs at the same point of the generator on every replay, so replay stays deterministic."""
    store = getattr(ctx, "deferred_tasks", None)
    if buffered is not None and isinstance(store, dict) and store.get(name) is buffered:
        del store[name]


CHAIN_MAX = timedelta(days=5)
INTERNAL_KINDS = frozenset({"g4_quote", "intake_deadline"})   # orchestration-only instants: no ``wf.clock`` row, no notice, no supervisor run; they only wake the flow (the G4 fee quote ran out; the intake window closed)
WAKE = "clock_wake"                                  # what ``EventHub.wait_any`` returns when an internal instant came due (not an external event)


def utc_now(ctx: Any) -> datetime:
    now = ctx.current_utc_datetime
    return now if now.tzinfo else now.replace(tzinfo=timezone.utc)


class CaseGone(Exception):
    """The presentation this orchestration belongs to no longer exists in SQL (Reset-Demo or a partial purge deleted it): the clock writer answered ``orphaned``. Raised by
    ``ClockTracker.fire_due`` before any notice or supervisor run; ``presentation_orchestrator`` catches it at the top and completes the instance."""

    def __init__(self, presentation_ref: str) -> None:
        super().__init__(f"case gone: {presentation_ref}")
        self.presentation_ref = presentation_ref


@dataclass
class ClockInstant:
    name: str            # escalation_2 | escalation_3 | escalation_4 | issue_by | handoff_target | freeze:<hold id> | eocn:<hold id> | g4_quote:<n> (internal)
    kind: str            # escalation | breach | handoff | hold_freeze | hold_eocn | g4_quote (internal)
    due_at: datetime
    fired: bool = False


def parse_instants(raw: list[dict[str, Any]]) -> list[ClockInstant]:
    out = []
    for c in raw:
        due = datetime.fromisoformat(str(c["due_at"]).replace("Z", "+00:00"))
        out.append(ClockInstant(c["name"], c["kind"], due if due.tzinfo else due.replace(tzinfo=timezone.utc), bool(c.get("fired", False))))
    return sorted(out, key=lambda c: c.due_at)


Hook = Callable[[Any, "list[ClockInstant]", bool], Generator[Any, Any, None]]


class ClockTracker:
    """In-orchestration state of the clocks (rebuilt identically on replay: it is a function of the input and of the yields)."""

    def __init__(self, presentation_ref: str, raw: list[dict[str, Any]], *, chain_max: timedelta = CHAIN_MAX) -> None:
        self.ref = presentation_ref
        self.pending = [c for c in parse_instants(raw) if not c.fired]
        self.chain_max = chain_max
        self.hook: Hook | None = None                      # called after a batch of clocks fired: ``hook(ctx, fired, caught_up)`` (notices, the supervisor)
        self.wake = False                                  # an internal instant came due: the next wait returns so the orchestrator looks at it (never lost when another caller fires it first)

    def next_pending(self) -> ClockInstant | None:
        return self.pending[0] if self.pending else None

    def add(self, name: str, kind: str, due_at: datetime) -> bool:
        """Start a clock that begins later (a hold's clocks, the refusal handoff target). Idempotent per name; returns whether it was added."""
        if any(c.name == name for c in self.pending):
            return False
        self.pending.append(ClockInstant(name, kind, due_at if due_at.tzinfo else due_at.replace(tzinfo=timezone.utc)))
        self.pending.sort(key=lambda c: c.due_at)
        return True

    def drop(self, name: str) -> None:
        """Stop tracking a clock that no longer applies (the refusal was handed over before its target; a hold was released and its clocks are met)."""
        self.pending = [c for c in self.pending if c.name != name]

    def drop_prefix(self, prefix: str) -> None:
        self.pending = [c for c in self.pending if not c.name.startswith(prefix)]

    def fire_due(self, ctx: Any, *, caught_up: bool = False) -> Generator[Any, Any, list[ClockInstant]]:
        """Fire every pending instant at or before now. ``caught_up`` is True only for the start-up pass (past instants of a back-dated presentation)."""
        now = utc_now(ctx)
        fired: list[ClockInstant] = []
        for clock in [c for c in self.pending if c.due_at <= now]:
            if clock.kind in INTERNAL_KINDS:                 # nothing to record or announce: the flow only has to wake up and act
                self.pending.remove(clock)
                self.wake = True
                continue
            result = yield ctx.call_activity_with_retry(names.RECORD_CLOCK_FIRED, RETRY, {"presentation_ref": self.ref, "clock": clock.name, "due_at": clock.due_at.isoformat(), "caught_up": caught_up})
            if isinstance(result, dict) and result.get("orphaned"):
                raise CaseGone(self.ref)                    # the case was deleted under this instance: no notice, no supervisor step, nothing more to wait for (the orchestrator ends it)
            self.pending.remove(clock)
            fired.append(clock)
        if fired and self.hook is not None:
            yield from self.hook(ctx, fired, caught_up)
        return fired

    def timer_for_next(self, ctx: Any) -> tuple[Any, bool] | None:
        """One durable timer toward the next instant: ``(timer, final)``. ``final`` is False when the timer is a link of a chain (nothing fires when it ends)."""
        nxt = self.next_pending()
        if nxt is None:
            return None
        step = next_timer(utc_now(ctx), nxt.due_at, self.chain_max)
        return ctx.create_timer(step.fire_at), step.final


def wait_event(ctx: Any, clocks: ClockTracker, event_name: str) -> Generator[Any, Any, Any]:
    """Wait for ONE external event while the clocks keep running. Returns the event payload."""
    buffered = buffered_event(ctx, event_name)
    event = ctx.wait_for_external_event(event_name)
    while True:
        armed = clocks.timer_for_next(ctx)
        if armed is None:
            raw = yield event
            forget_consumed_event(ctx, event_name, buffered)
            return normalise_event(ctx, event_name, raw)
        timer, _ = armed
        winner = yield ctx.task_any([event, timer])
        if winner is event:
            timer.cancel()
            forget_consumed_event(ctx, event_name, buffered)
            return normalise_event(ctx, event_name, event.result)
        yield from clocks.fire_due(ctx)                 # a chain link ends without firing anything; the next loop arms the next link


class EventHub:
    """Wait for ANY of several external events together with the clocks.

    One listener per event name is created when first needed and kept until it delivers: a new ``wait_for_external_event`` for the same name while an earlier one is still pending would let the
    abandoned listener swallow the next event. A delivery that carries a ``token_id`` already handled is dropped (the workflow API re-raises an event whose first raise it could not confirm; the
    token, not the delivery, is the unit of work)."""

    def __init__(self, ctx: Any, clocks: ClockTracker) -> None:
        self.ctx, self.clocks = ctx, clocks
        self._listeners: dict[str, Any] = {}
        self._buffered: dict[str, Any] = {}                 # name -> the SDK's buffered copy the listener was created with (see ``buffered_event``)
        self.seen_tokens: set[str] = set()

    def _listener(self, name: str) -> Any:
        if name not in self._listeners:
            self._buffered[name] = buffered_event(self.ctx, name)
            self._listeners[name] = self.ctx.wait_for_external_event(name)
        return self._listeners[name]

    def wait_any(self, event_names: Iterable[str]) -> Generator[Any, Any, tuple[str, Any]]:
        wanted = list(dict.fromkeys(event_names))
        while True:
            if self.clocks.wake:                                            # an internal instant (the G4 fee quote ran out) came due: let the orchestrator act on it
                self.clocks.wake = False
                return WAKE, {}
            listeners = {n: self._listener(n) for n in wanted}
            armed = self.clocks.timer_for_next(self.ctx)
            candidates = list(listeners.values()) + ([armed[0]] if armed else [])
            winner = yield self.ctx.task_any(candidates)
            for name, task in listeners.items():
                if winner is task:
                    if armed:
                        armed[0].cancel()
                    del self._listeners[name]
                    forget_consumed_event(self.ctx, name, self._buffered.pop(name, None))      # the SDK keeps an early event for ever (see ``buffered_event``): without this the next wait for ``name`` gets it again
                    payload = normalise_event(self.ctx, name, task.result)      # a raised event arrives as a JSON string (see ``decode_event_data``): every event goes through here
                    token = payload.get("token_id")
                    if token:
                        if token in self.seen_tokens:
                            break                                       # a duplicate delivery: wait on
                        self.seen_tokens.add(str(token))
                    return name, payload
            else:
                yield from self.clocks.fire_due(self.ctx)               # the timer won; a chain link ends without firing anything and the next round arms the next link


def run_clocks_only(ctx: Any, clocks: ClockTracker) -> Generator[Any, Any, None]:
    """Park the flow (nothing else can happen) while the remaining clocks fire; return when none is pending."""
    while True:
        armed = clocks.timer_for_next(ctx)
        if armed is None:
            return
        yield armed[0]
        yield from clocks.fire_due(ctx)


def _retry_options() -> Any:
    from azure.durable_functions import RetryOptions

    return RetryOptions(first_retry_interval_in_milliseconds=10_000, max_number_of_attempts=3)


RETRY = _retry_options()
