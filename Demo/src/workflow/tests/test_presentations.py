from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from conftest import World
from tf_workflow.api.service import ApiResult
from tf_workflow.services.presentations import StartRefused
from tfdemo_common.journal import JournalWriter


def events(world: World, ref: str = "PRS-1") -> list[tuple[str, dict | None, int | None]]:
    rows = world.sql.q("SELECT event_type, detail_json, caught_up FROM workflow_event WHERE presentation_ref = ? ORDER BY event_id", (ref,))
    return [(t, json.loads(d) if d else None, c) for t, d, c in rows]


def chain_ok(world: World, ref: str = "PRS-1") -> bool:
    with world.db.tx() as cur:
        return JournalWriter().verify(cur, ref).ok


def test_start_registers_state_clocks_and_first_event_in_one_transaction(world):
    out = world.repo.start(world.start_body())
    assert out["created"] is True and out["presentation_ref"] == "PRS-1"
    assert world.sql.q("SELECT state, instance_id FROM workflow_state") == [("RECEIVED", "PRS-1")]
    clocks = dict(world.sql.q("SELECT clock_type, due_at FROM clock"))
    assert set(clocks) == {"escalation_2", "escalation_3", "escalation_4", "handoff_target", "issue_by"}
    # presentation Friday 2026-11-20 (Dubai weekend Sat and Sun): banking day 2 = Tuesday 24 Nov 09:00 Dubai = 05:00 UTC
    assert clocks["escalation_2"].startswith("2026-11-24 05:00:00") and clocks["issue_by"].startswith("2026-11-27 13:00:00")
    assert [c["name"] for c in out["clocks"]] == ["escalation_2", "escalation_3", "escalation_4", "issue_by"]
    assert events(world) == [("state_changed", {"from": "", "to": "RECEIVED", "reason": "registered"}, None)]
    assert chain_ok(world)


def test_start_is_idempotent_and_does_not_write_a_second_chain_entry(world):
    first = world.repo.start(world.start_body())
    again = world.repo.start(world.start_body())
    assert again["created"] is False and [c["name"] for c in again["clocks"]] == [c["name"] for c in first["clocks"]]
    assert world.sql.q("SELECT COUNT(*) FROM presentation") == [(1,)] and len(events(world)) == 1


@pytest.mark.parametrize("override, field", [({"presentation_date": None}, "presentation_date"), ({"presentation_date": "not-a-date"}, "presentation_date"), ({"credit_ref": ""}, "credit_ref"),
                                             ({"amount": "-1"}, "amount"), ({"currency": "usd"}, "currency"), ({"presentation_ref": "bad ref!"}, "presentation_ref")])
def test_a_missing_or_malformed_mandatory_field_is_a_validation_error(world, override, field):
    with pytest.raises(StartRefused) as e:
        world.repo.start(world.start_body(**override))
    assert e.value.status == 422 and e.value.code == "VALIDATION" and field in e.value.detail
    assert world.sql.q("SELECT COUNT(*) FROM presentation") == [(0,)]


def test_a_presentation_date_in_the_past_is_accepted_as_data(world):
    out = world.repo.start(world.start_body(presentation_date="2026-11-12"))     # INT-2
    assert out["created"] is True


def test_registration_has_no_daily_ceiling(world):
    for i in range(1, 51):                                                          # more than the 48 of the removed ceiling (removed 2026-11-27)
        assert world.repo.start(world.start_body(f"PRS-{i}"))["created"] is True
    assert world.sql.q("SELECT COUNT(*) FROM presentation") == [(50,)]


def test_a_date_outside_the_calendar_coverage_is_refused(world):
    world.sql.seed(coverage=("2026-11-01", "2026-12-31"))
    with pytest.raises(StartRefused) as e:
        world.repo.start(world.start_body(presentation_date="2026-06-01"))
    assert (e.value.status, e.value.code) == (422, "CALENDAR_COVERAGE")
    with pytest.raises(StartRefused) as e:
        world.repo.start(world.start_body(place="Atlantis"))
    assert e.value.code == "UNKNOWN_PLACE"


def test_holidays_move_the_instants(world):
    world.sql.seed(holidays=("2026-11-24",))                                           # Tuesday is a holiday: escalation 2 is Wednesday
    out = world.repo.start(world.start_body())
    assert out["clocks"][0]["due_at"].startswith("2026-11-25T05:00:00")


def test_transition_writes_state_event_and_journal_and_is_idempotent(world):
    world.repo.start(world.start_body())
    first = world.repo.transition("PRS-1", "EXTRACTED", reason="extraction completed", expect_from="RECEIVED", run_id="resp_9")
    assert first["changed"] is True
    assert world.repo.transition("PRS-1", "EXTRACTED", reason="replay", expect_from="RECEIVED")["changed"] is False        # a replayed activity records nothing twice
    assert events(world)[-1] == ("state_changed", {"from": "RECEIVED", "to": "EXTRACTED", "reason": "extraction completed"}, None)
    assert world.sql.q("SELECT foundry_run_id FROM journal WHERE seq = 2") == [("resp_9",)]
    assert chain_ok(world) and len(events(world)) == 2
    with pytest.raises(ValueError):
        world.repo.transition("PRS-1", "RELEASED", reason="x", expect_from="RECEIVED")


def test_manual_queue_overlay_keeps_the_state_and_is_idempotent(world):
    world.repo.start(world.start_body())
    assert world.repo.set_overlay("PRS-1", "manual_queue", True, reason="NO_DOCUMENTS", event_type="manual_queue_entered") is True
    assert world.repo.set_overlay("PRS-1", "manual_queue", True, reason="NO_DOCUMENTS", event_type="manual_queue_entered") is False
    st = world.repo.status("PRS-1")
    assert st["state"] == "RECEIVED" and st["overlays"]["manual_queue"] is True
    assert [e[0] for e in events(world)] == ["state_changed", "manual_queue_entered"]


def test_clock_events_record_caught_up_and_the_breach_sets_supervisor_risk_high(world):
    world.repo.start(world.start_body())
    due = datetime(2026, 11, 24, 5, 0, tzinfo=timezone.utc)
    assert world.repo.record_clock_fired("PRS-1", "escalation_2", caught_up=True, due_at=due)["recorded"] is True
    assert world.repo.record_clock_fired("PRS-1", "escalation_2", caught_up=True, due_at=due)["recorded"] is False
    out = world.repo.record_clock_fired("PRS-1", "issue_by", caught_up=False, due_at=due)
    assert out["supervisor_risk"] == "high" and world.repo.status("PRS-1")["supervisor_risk"] == "high"
    ev = events(world)
    assert ev[1][0] == "escalation_fired" and ev[1][1]["caught_up"] is True and ev[1][2] == 1
    assert ev[2][0] == "breach_fired" and ev[2][2] == 0 and chain_ok(world)
    clocks = {c["clock"]: c for c in world.repo.status("PRS-1")["clocks"]}
    assert clocks["escalation_2"]["caught_up"] is True and clocks["escalation_3"]["fired_at"] is None


def test_status_of_an_unknown_presentation_is_none(world):
    assert world.repo.status("PRS-NOPE") is None


def test_a_clock_firing_for_a_deleted_case_is_orphaned_writes_nothing_and_warns_once(world, caplog):
    import logging

    world.repo.start(world.start_body())
    for table in ("clock", "workflow_state", "presentation"):                      # what Reset-Demo does to the case (rows gone; the Durable instance lives on)
        world.sql.raw.execute(f"DELETE FROM {table}")
    before = world.sql.q("SELECT COUNT(*) FROM workflow_event")
    with caplog.at_level(logging.WARNING, logger="tf_workflow.clocks"):
        out = world.repo.record_clock_fired("PRS-1", "escalation_2", caught_up=False, due_at=datetime(2026, 11, 24, 5, 0, tzinfo=timezone.utc))
    assert out == {"recorded": False, "orphaned": True} and world.sql.q("SELECT COUNT(*) FROM workflow_event") == before
    gone = [r for r in caplog.records if r.getMessage().startswith("clock_case_gone")]
    assert len(gone) == 1 and gone[0].presentation_ref == "PRS-1" and gone[0].clock == "escalation_2" and "ref=PRS-1" in gone[0].getMessage() and "clock=escalation_2" in gone[0].getMessage()


def test_an_orphaned_firing_writes_no_event_and_no_journal_entry(world):
    world.repo.start(world.start_body("PRS-GONE"))
    for table in ("clock", "workflow_state", "presentation"):
        world.sql.raw.execute(f"DELETE FROM {table}")
    events_before, journal_before = world.sql.q("SELECT COUNT(*) FROM workflow_event"), world.sql.q("SELECT COUNT(*) FROM journal")
    assert world.repo.record_clock_fired("PRS-GONE", "issue_by", caught_up=True, due_at=datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc))["orphaned"] is True
    assert (world.sql.q("SELECT COUNT(*) FROM workflow_event"), world.sql.q("SELECT COUNT(*) FROM journal")) == (events_before, journal_before)


def test_a_missing_clock_row_of_an_existing_presentation_is_still_a_data_defect(world):
    world.repo.start(world.start_body())
    with pytest.raises(KeyError):
        world.repo.record_clock_fired("PRS-1", "escalation_9", caught_up=False, due_at=datetime(2026, 11, 24, 5, 0, tzinfo=timezone.utc))
    assert world.repo.record_clock_fired("PRS-1", "escalation_2", caught_up=False, due_at=datetime(2026, 11, 24, 5, 0, tzinfo=timezone.utc))["recorded"] is True       # a normal firing is unchanged


def test_start_through_the_api_returns_the_orchestration_input(world):
    res = world.api.start(world.start_body())
    assert isinstance(res, ApiResult) and res.status == 201 and res.start_input["presentation_ref"] == "PRS-1" and len(res.start_input["clocks"]) == 4
    assert world.api.start(world.start_body()).status == 200
