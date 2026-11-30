"""A tiny deterministic simulator of the Durable orchestration context, enough to drive the generator orchestrators in ``tf_workflow/orchestration``.

It implements the context calls the code uses (``get_input``, ``instance_id``, ``current_utc_datetime``, ``call_activity``, ``call_activity_with_retry``, ``create_timer``,
``wait_for_external_event``, ``task_any``) with simulated time: time only moves when the flow waits on a timer or an external event, and activities take no time. Activities are plain
callables supplied by the test. This is test code: the production orchestrators contain no simulation.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


class ActivityFailed(Exception):
    pass


@dataclass(eq=False)
class ActivityTask:
    name: str
    payload: Any
    retry: bool = False


@dataclass(eq=False)
class TimerTask:
    fire_at: datetime
    cancelled: bool = False

    def cancel(self) -> None:
        self.cancelled = True


@dataclass(eq=False)
class EventTask:
    name: str
    payload: Any = None
    done: bool = False
    registered: bool = False             # the task was yielded to the driver (the SDK's ``_add_to_open_tasks`` ran for it)

    @property
    def result(self) -> Any:
        return self.payload

    @property
    def is_completed(self) -> bool:
        return self.done


@dataclass(eq=False)
class AnyTask:
    tasks: list[Any]


@dataclass(eq=False)
class AllTask:
    tasks: list[Any]


class RawEvent:
    """Event data delivered to the orchestrator exactly as given (no encoding): for the tests of malformed data (a doubly encoded string, a list, bytes, ...)."""

    def __init__(self, value: Any) -> None:
        self.value = value


def wire(payload: Any) -> Any:
    """What the real azure-functions-durable 1.7.0 hands the Python orchestrator for ``client.raise_event(id, name, data)``: the client ``json.dumps(data)`` (DurableOrchestrationClient.py:272) and
    posts the result with aiohttp ``json=`` (http_utils.py:115), which encodes it again; the orchestrator decodes once (TaskOrchestrationExecutor.py:198), so the code sees a JSON **string**, not
    the dict that was raised. The simulator delivers the same, so a flow that only works with dicts fails here as it would in Azure."""
    return payload.value if isinstance(payload, RawEvent) else json.dumps(payload)


class Buffered:
    """One slot of the SDK's ``deferred_tasks``: the replay lambda of an early event (an object of its own, so the flow can tell this copy from a newer one)."""

    def __init__(self, payload: Any) -> None:
        self.payload = payload


class Deadlock(Exception):
    """The flow waits for something that can never happen in the scenario."""


@dataclass
class SimContext:
    input: Any
    now: datetime
    activities: dict[str, Callable[[Any], Any]]
    events: list[tuple[datetime, str, Any]] = field(default_factory=list)       # (when, name, payload) raised from outside
    instance_id: str = "PRS-SIM"
    calls: list[tuple[str, Any]] = field(default_factory=list)
    timers: list[TimerTask] = field(default_factory=list)
    retries_per_failure: int = 3
    responder: Callable[["SimContext"], bool] | None = None           # called whenever the flow waits for a person: it may raise events (a scripted human); True = "I did something, ask again"
    deferred_tasks: dict[str, Any] = field(default_factory=dict)      # the SDK's buffer of early events (azure-functions-durable 1.7.0 ``DurableOrchestrationContext.deferred_tasks``): see ``_arrive``
    _open: list[Any] = field(default_factory=list, repr=False)        # the event waits yielded to the driver and not completed (the SDK's ``open_tasks``)
    trace: list[tuple[str, str]] = field(default_factory=list)        # what the orchestrator yielded, in order: ``(kind, name)``; two runs of the same history must give the same trace (replay determinism)

    # -- the context API used by the orchestrators
    def get_input(self) -> Any:
        return self.input

    @property
    def current_utc_datetime(self) -> datetime:
        return self.now

    def call_activity(self, name: str, payload: Any = None) -> ActivityTask:
        return ActivityTask(name, payload)

    def call_activity_with_retry(self, name: str, retry: Any, payload: Any = None) -> ActivityTask:
        return ActivityTask(name, payload, retry=True)

    def create_timer(self, fire_at: datetime) -> TimerTask:
        t = TimerTask(fire_at if fire_at.tzinfo else fire_at.replace(tzinfo=timezone.utc))
        self.timers.append(t)
        return t

    def wait_for_external_event(self, name: str) -> EventTask:
        return EventTask(name)

    def task_any(self, tasks: list[Any]) -> AnyTask:
        return AnyTask(list(tasks))

    def task_all(self, tasks: list[Any]) -> AllTask:
        return AllTask(list(tasks))

    def _respond(self) -> None:
        for _ in range(100):
            if self.responder is None or not self.responder(self):
                return
        raise AssertionError("the scripted human never stops acting")

    # -- the driver
    def _run_activity(self, task: ActivityTask) -> Any:
        self.calls.append((task.name, task.payload))
        attempts = self.retries_per_failure if task.retry else 1
        last: Exception | None = None
        for _ in range(attempts):
            try:
                return self.activities[task.name](task.payload)
            except Exception as exc:          # the activity failed; with retry the host tries again, and the last failure surfaces in the orchestrator
                last = exc
        raise ActivityFailed(str(last)) from last

    def _next_event(self, name: str) -> tuple[datetime, Any] | None:
        pending = sorted((e for e in self.events if e[1] == name and e[0] >= self.now - timedelta(days=3650)), key=lambda e: e[0])
        return (pending[0][0], pending[0][2]) if pending else None

    def _consume(self, name: str, when: datetime) -> None:
        self.events = [e for e in self.events if not (e[1] == name and e[0] == when)]

    def _arrive(self) -> None:
        """The events raised up to ``now`` reach the orchestrator, in time order, the way azure-functions-durable 1.7.0 handles them (``TaskOrchestrationExecutor.set_task_value``): when a task
        waiting for that name is open the event completes it and nothing is kept; when none is open the event is BUFFERED in ``deferred_tasks[name]`` (one slot per name, a later early event
        overwrites it) and is NOT removed when a later wait for the name consumes it (``DurableOrchestrationContext._add_to_open_tasks`` only runs it). The orchestrator code must remove the
        slot itself after it consumed the event (``clocks.forget_consumed_event``): otherwise every later wait for the name completes at once with the same old payload."""
        for when, name, payload in sorted((e for e in self.events if e[0] <= self.now), key=lambda e: e[0]):
            listener = next((t for t in self._open if t.name == name and not t.done), None)
            if listener is not None:
                listener.payload, listener.done = wire(payload), True
                self._open.remove(listener)
            else:
                self.deferred_tasks[name] = Buffered(payload)
            self._consume(name, when)

    def _register(self, tasks: list[Any]) -> None:
        """``_add_to_open_tasks``: a wait that is yielded for the first time becomes open, or completes at once when the SDK buffered an event of that name (the buffered copy stays)."""
        for t in tasks:
            if isinstance(t, EventTask) and not t.registered:
                t.registered = True
                if t.name in self.deferred_tasks:
                    t.payload, t.done = wire(self.deferred_tasks[t.name].payload), True
                else:
                    self._open.append(t)

    def _deliver(self, task: EventTask, when: datetime) -> None:
        payload = self._next_event(task.name)[1]                             # type: ignore[index]
        self._consume(task.name, when)
        task.payload, task.done = wire(payload), True
        if task in self._open:
            self._open.remove(task)

    def run(self, orchestrator: Callable[[Any], Any]) -> Any:
        gen = orchestrator(self)
        send: Any = None
        throw: Exception | None = None
        while True:
            self._arrive()                                   # what was raised up to now is in the history before the flow runs on (a wait it creates next finds the buffered copy)
            try:
                step = gen.throw(throw) if throw is not None else gen.send(send)
            except StopIteration as stop:
                return stop.value
            send, throw = None, None
            self.trace.append((type(step).__name__, getattr(step, "name", "")))
            if isinstance(step, ActivityTask):
                try:
                    send = self._run_activity(step)
                except ActivityFailed as exc:
                    throw = exc
            elif isinstance(step, AllTask):
                results: list[Any] = []
                for task in step.tasks:
                    try:
                        results.append(self._run_activity(task))
                    except ActivityFailed as exc:
                        throw = exc
                        break
                send = None if throw is not None else results
            elif isinstance(step, TimerTask):
                if not step.cancelled:
                    self.now = max(self.now, step.fire_at)
            elif isinstance(step, EventTask):
                self._respond()
                self._register([step])                                  # the wait is open first; what the person raised just now reaches it live (an event raised BEFORE it was created is buffered by `_arrive` at the top of the loop)
                self._arrive()
                if not step.done:
                    nxt = self._next_event(step.name)
                    if nxt is None:
                        raise Deadlock(f"waiting for event {step.name} that is never raised")
                    self.now = max(self.now, nxt[0])
                    self._deliver(step, nxt[0])
                send = step.payload
            elif isinstance(step, AnyTask):
                self._respond()
                self._register(step.tasks)
                self._arrive()
                finished = next((t for t in step.tasks if isinstance(t, EventTask) and t.done), None)
                if finished is not None:                                      # an event was already there (raised before the wait, or buffered by the SDK): the wait ends at once
                    send = finished
                    continue
                best: tuple[datetime, int, Any] | None = None
                for index, t in enumerate(step.tasks):
                    if isinstance(t, TimerTask) and not t.cancelled:
                        when = t.fire_at
                    elif isinstance(t, EventTask):
                        nxt = self._next_event(t.name)
                        if nxt is None:
                            continue
                        when = nxt[0]
                    else:
                        continue
                    if best is None or (when, index) < (best[0], best[1]):
                        best = (when, index, t)
                if best is None:
                    raise Deadlock("task_any with nothing that can complete")
                when, _, winner = best
                self.now = max(self.now, when)
                if isinstance(winner, EventTask):
                    self._deliver(winner, when)
                send = winner
            else:
                raise AssertionError(f"the orchestrator yielded something unexpected: {step!r}")
