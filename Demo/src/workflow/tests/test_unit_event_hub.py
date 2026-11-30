"""Focused unit tests of the event hub and the clock tracker around it (``orchestration/clocks.py``): wait for any of several external events while the clocks keep running.

Driven with the Durable simulator of ``durable_sim.py`` (simulated time, activities are plain callables)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from durable_sim import Deadlock, SimContext
from tf_workflow.activities import names
from tf_workflow.orchestration.clocks import INTERNAL_KINDS, WAKE, ClockTracker, EventHub

UTC = timezone.utc
T0 = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
REF = "PRS-HUB"


class CountingContext(SimContext):
    """A simulator that counts the listeners the code creates per event name."""

    listeners: dict[str, int]

    def wait_for_external_event(self, name: str):
        self.listeners = getattr(self, "listeners", {})
        self.listeners[name] = self.listeners.get(name, 0) + 1
        return super().wait_for_external_event(name)


def clock(name: str, kind: str, due: datetime) -> dict:
    return {"name": name, "kind": kind, "due_at": due.isoformat(), "fired": False}


def drive(body, *, clocks=(), events=(), now=T0, chain_max=None, ctx_class=SimContext):
    """Run ``body(ctx, hub, tracker, log)`` to its end under the simulator. Returns ``(result, ctx, log, activity_calls)``; ``Deadlock`` surfaces as the string ``"deadlock"``."""
    log: list = []
    fired_calls: list = []
    table = {names.RECORD_CLOCK_FIRED: lambda p: fired_calls.append(p) or {"recorded": True}}
    ctx = ctx_class({}, now, table, events=list(events), instance_id=REF)
    tracker = ClockTracker(REF, list(clocks)) if chain_max is None else ClockTracker(REF, list(clocks), chain_max=chain_max)

    def hook(c, fired, caught_up):
        log.append(("hook", [f.name for f in fired], caught_up))
        return
        yield                                                          # a generator, as the production hook is

    tracker.hook = hook
    hub = EventHub(ctx, tracker)

    def orchestrator(c):
        return (yield from body(c, hub, tracker, log))

    try:
        result = ctx.run(orchestrator)
    except Deadlock:
        result = "deadlock"
    return result, ctx, log, fired_calls


def ev(minutes: int, name: str, payload=None):
    return (T0 + timedelta(minutes=minutes), name, {} if payload is None else payload)


# ------------------------------------------------------------------------------------------------ events
def test_the_first_of_the_wanted_events_wins_and_carries_its_payload():
    def body(ctx, hub, tracker, log):
        return (yield from hub.wait_any(["g1_decision", "g2_decision"]))

    result, *_ = drive(body, events=[ev(30, "g2_decision", {"token_id": "t2"}), ev(10, "g1_decision", {"token_id": "t1"})])
    assert result == ("g1_decision", {"token_id": "t1"})


def test_an_event_nobody_waits_for_is_not_delivered_and_a_flow_that_waits_only_for_it_is_parked():
    def body(ctx, hub, tracker, log):
        return (yield from hub.wait_any(["g1_decision"]))

    assert drive(body, events=[ev(5, "g3_release", {"token_id": "t"})])[0] == "deadlock"


def test_events_are_delivered_one_per_wait_in_the_order_they_were_raised():
    def body(ctx, hub, tracker, log):
        first = yield from hub.wait_any(["a", "b"])
        second = yield from hub.wait_any(["a", "b"])
        return first[0], second[0], ctx.current_utc_datetime

    result, *_ = drive(body, events=[ev(20, "a", {"n": 2}), ev(5, "b", {"n": 1})])
    assert result == ("b", "a", T0 + timedelta(minutes=20))


def test_the_names_are_deduplicated_and_one_listener_per_name_is_kept_until_it_delivers():
    def body(ctx, hub, tracker, log):
        yield from hub.wait_any(["a", "a", "b"])                       # a wins
        return (yield from hub.wait_any(["b", "a"]))                    # b is waited on again: its listener is the same one

    result, ctx, *_ = drive(body, events=[ev(1, "a"), ev(2, "b")], ctx_class=CountingContext)
    assert result[0] == "b" and ctx.listeners == {"a": 2, "b": 1}      # a delivered once and was listened to again for the second wait; b never had a second listener


def test_a_duplicate_delivery_of_a_handled_token_is_dropped_and_the_wait_goes_on():
    def body(ctx, hub, tracker, log):
        first = yield from hub.wait_any(["g4_decision"])
        second = yield from hub.wait_any(["g4_decision"])
        return first[1]["token_id"], second[1]["token_id"], sorted(hub.seen_tokens)

    result, *_ = drive(body, events=[ev(1, "g4_decision", {"token_id": "t1"}), ev(2, "g4_decision", {"token_id": "t1"}), ev(3, "g4_decision", {"token_id": "t2"})])
    assert result == ("t1", "t2", ["t1", "t2"])


def test_a_payload_without_a_token_is_never_treated_as_a_duplicate():
    def body(ctx, hub, tracker, log):
        a = yield from hub.wait_any(["list_changed"])
        b = yield from hub.wait_any(["list_changed"])
        return a[1], b[1], hub.seen_tokens

    result, *_ = drive(body, events=[ev(1, "list_changed", {"version_no": "1"}), ev(2, "list_changed", {"version_no": "1"})])
    assert result == ({"version_no": "1"}, {"version_no": "1"}, set())


# ------------------------------------------------------------------------------------------------ clocks while waiting
def test_a_clock_that_comes_due_while_waiting_fires_through_the_activity_and_the_hook_and_the_wait_continues():
    def body(ctx, hub, tracker, log):
        out = yield from hub.wait_any(["g1_decision"])
        return out[0], ctx.current_utc_datetime

    clocks = [clock("escalation_4", "escalation", T0 + timedelta(minutes=10)), clock("issue_by", "breach", T0 + timedelta(minutes=20))]
    result, ctx, log, calls = drive(body, clocks=clocks, events=[ev(30, "g1_decision", {"token_id": "t"})])
    assert result == ("g1_decision", T0 + timedelta(minutes=30))
    assert [c["clock"] for c in calls] == ["escalation_4", "issue_by"] and all(c["caught_up"] is False for c in calls)
    assert log == [("hook", ["escalation_4"], False), ("hook", ["issue_by"], False)]


def test_a_clock_never_fires_before_its_instant_and_a_cancelled_timer_is_not_waited_on():
    def body(ctx, hub, tracker, log):
        out = yield from hub.wait_any(["g1_decision"])
        return out[0], [c.name for c in tracker.pending]

    clocks = [clock("issue_by", "breach", T0 + timedelta(hours=5))]
    result, ctx, log, calls = drive(body, clocks=clocks, events=[ev(30, "g1_decision", {"token_id": "t"})])
    assert result == ("g1_decision", ["issue_by"]) and calls == [] and log == []


def test_a_far_clock_is_reached_through_chained_timers_and_fires_once_at_its_instant():
    def body(ctx, hub, tracker, log):
        out = yield from hub.wait_any(["g1_decision"])
        return out[0], ctx.current_utc_datetime

    clocks = [clock("issue_by", "breach", T0 + timedelta(days=12))]
    result, ctx, log, calls = drive(body, clocks=clocks, events=[ev(60 * 24 * 14, "g1_decision", {"token_id": "t"})], chain_max=timedelta(days=5))
    assert [c["clock"] for c in calls] == ["issue_by"] and log == [("hook", ["issue_by"], False)]
    assert len([t for t in ctx.timers if not t.cancelled]) >= 3 and result[0] == "g1_decision"                  # 5 + 5 + 2 days: links end without firing anything


def test_nothing_pending_and_no_event_is_a_parked_flow():
    def body(ctx, hub, tracker, log):
        return (yield from hub.wait_any(["g1_decision"]))

    assert drive(body)[0] == "deadlock"


# ------------------------------------------------------------------------------------------------ internal instants
def test_an_internal_instant_wakes_the_wait_without_a_record_a_notice_or_a_hook():
    def body(ctx, hub, tracker, log):
        out = yield from hub.wait_any(["g4_decision"])
        return out, ctx.current_utc_datetime, [c.name for c in tracker.pending]

    clocks = [clock("g4_quote:0", "g4_quote", T0 + timedelta(minutes=60))]
    result, ctx, log, calls = drive(body, clocks=clocks, events=[ev(120, "g4_decision", {"token_id": "t"})])
    assert result == ((WAKE, {}), T0 + timedelta(minutes=60), []) and calls == [] and log == []
    assert "g4_quote" in INTERNAL_KINDS


def test_the_wake_is_remembered_when_another_caller_fired_the_instant_and_returns_exactly_once():
    def body(ctx, hub, tracker, log):
        yield ctx.create_timer(T0 + timedelta(minutes=90))              # some other part of the flow lets time pass ...
        yield from tracker.fire_due(ctx)                                 # ... and fires what is due there (not in the hub)
        first = yield from hub.wait_any(["g4_decision"])                 # the wake must not be lost
        second = yield from hub.wait_any(["g4_decision"])
        return first[0], second[0]

    clocks = [clock("g4_quote:0", "g4_quote", T0 + timedelta(minutes=60))]
    result, *_ = drive(body, clocks=clocks, events=[ev(200, "g4_decision", {"token_id": "t"})])
    assert result == (WAKE, "g4_decision")


def test_an_internal_instant_does_not_hide_an_ordinary_clock_that_fires_in_the_same_pass():
    def body(ctx, hub, tracker, log):
        out = yield from hub.wait_any(["g4_decision"])
        return out[0]

    clocks = [clock("g4_quote:0", "g4_quote", T0 + timedelta(minutes=60)), clock("escalation_4", "escalation", T0 + timedelta(minutes=60))]
    result, ctx, log, calls = drive(body, clocks=clocks, events=[ev(300, "g4_decision", {"token_id": "t"})])
    assert result == WAKE and [c["clock"] for c in calls] == ["escalation_4"] and log == [("hook", ["escalation_4"], False)]


# ------------------------------------------------------------------------------------------------ the tracker
def test_a_clock_is_added_once_per_name_dropped_by_name_or_prefix_and_kept_in_due_order():
    tracker = ClockTracker(REF, [])
    assert tracker.add("freeze:H1", "hold_freeze", T0 + timedelta(hours=24)) is True and tracker.add("freeze:H1", "hold_freeze", T0 + timedelta(hours=1)) is False
    tracker.add("eocn:H1", "hold_eocn", T0 + timedelta(hours=5))
    tracker.add("g4_quote:0", "g4_quote", T0 + timedelta(hours=1))
    assert [c.name for c in tracker.pending] == ["g4_quote:0", "eocn:H1", "freeze:H1"] and tracker.next_pending().name == "g4_quote:0"
    tracker.drop_prefix("g4_quote:")
    tracker.drop("eocn:H1")
    assert [c.name for c in tracker.pending] == ["freeze:H1"]
    tracker.drop("absent")
    assert [c.name for c in tracker.pending] == ["freeze:H1"]


def test_an_already_fired_clock_is_not_tracked_and_a_naive_instant_is_taken_as_utc():
    tracker = ClockTracker(REF, [{"name": "a", "kind": "escalation", "due_at": "2026-11-20T08:00:00", "fired": True}, {"name": "b", "kind": "breach", "due_at": "2026-11-21T08:00:00Z"}])
    assert [c.name for c in tracker.pending] == ["b"] and tracker.pending[0].due_at == datetime(2026, 11, 21, 8, tzinfo=UTC)
    naive = ClockTracker(REF, [])
    naive.add("n", "escalation", datetime(2026, 11, 22, 8))
    assert naive.pending[0].due_at.tzinfo is UTC or naive.pending[0].due_at.utcoffset() == timedelta(0)


def test_the_catch_up_pass_marks_the_activity_and_the_hook_as_caught_up():
    def body(ctx, hub, tracker, log):
        fired = yield from tracker.fire_due(ctx, caught_up=True)
        return [c.name for c in fired]

    clocks = [clock("escalation_2", "escalation", T0 - timedelta(days=1)), clock("issue_by", "breach", T0 + timedelta(days=2))]
    result, ctx, log, calls = drive(body, clocks=clocks)
    assert result == ["escalation_2"] and calls[0]["caught_up"] is True and log == [("hook", ["escalation_2"], True)]
