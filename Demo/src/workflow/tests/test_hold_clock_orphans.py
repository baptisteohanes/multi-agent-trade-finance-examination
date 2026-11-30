"""``GateStore.fire_hold_clock`` and a deleted case: the orphaned orchestration of a case that Reset-Demo (or a partial purge) deleted must not fail on its hold clocks."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest

from tf_workflow.services.gates import GateStore

NOW = datetime(2026, 11, 26, 22, 0, tzinfo=timezone.utc)
HOLD = {"hold_id": "HLD-1", "clocks": [{"clock_type": "freeze", "started_at": NOW.isoformat(), "due_at": (NOW + timedelta(hours=24)).isoformat()},
                                       {"clock_type": "eocn", "started_at": NOW.isoformat(), "due_at": (NOW + timedelta(days=5)).isoformat()}]}


def gates(world) -> GateStore:
    return GateStore(world.db, world.events, clock=world.clock)


def wipe_case(world) -> None:
    for table in ("hold_clock", "clock", "workflow_state", "presentation"):                 # what Reset-Demo does: every row of the case is gone
        world.sql.raw.execute(f"DELETE FROM {table}")


def test_a_hold_clock_of_a_deleted_case_is_orphaned_writes_nothing_and_warns(world, caplog):
    world.repo.start(world.start_body())
    store = gates(world)
    store.add_hold_clocks("PRS-1", HOLD)
    wipe_case(world)
    events_before = world.sql.q("SELECT COUNT(*) FROM workflow_event")
    with caplog.at_level(logging.WARNING, logger="tf_workflow.clocks"):
        out = store.fire_hold_clock("PRS-1", "HLD-1", "freeze", caught_up=False, due_at=NOW + timedelta(hours=24))
    assert out == {"recorded": False, "orphaned": True}
    assert world.sql.q("SELECT COUNT(*) FROM workflow_event") == events_before
    gone = [r for r in caplog.records if r.getMessage().startswith("clock_case_gone")]
    assert len(gone) == 1 and gone[0].presentation_ref == "PRS-1" and gone[0].clock == "freeze:HLD-1"


def test_a_missing_hold_clock_row_of_an_existing_case_is_still_a_data_defect(world):
    world.repo.start(world.start_body())
    store = gates(world)
    with pytest.raises(KeyError):
        store.fire_hold_clock("PRS-1", "HLD-NOPE", "freeze", caught_up=False, due_at=NOW)


def test_a_normal_hold_clock_firing_is_unchanged_and_idempotent(world):
    world.repo.start(world.start_body())
    store = gates(world)
    store.add_hold_clocks("PRS-1", HOLD)
    first = store.fire_hold_clock("PRS-1", "HLD-1", "eocn", caught_up=False, due_at=NOW + timedelta(days=5))
    assert first == {"recorded": True, "supervisor_risk": "high"}
    assert store.fire_hold_clock("PRS-1", "HLD-1", "eocn", caught_up=False, due_at=NOW + timedelta(days=5)) == {"recorded": False}
