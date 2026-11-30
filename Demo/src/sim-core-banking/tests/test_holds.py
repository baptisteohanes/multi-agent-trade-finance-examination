"""Holds: placed only for a run that matched, clocks stored with the hold from data, idempotent, one open hold per presentation."""

from __future__ import annotations

import pytest

import support
from conftest import Env

HOLD = {"presentation_ref": "PRS-1", "run_id": "SR-1", "entity_refs": ["P1"], "reason_code": "SANCTIONS_POTENTIAL_MATCH"}


def test_a_hold_is_placed_for_a_matching_run_with_the_value_screened_and_both_clocks(env, client, adapters):
    env.db.add_run()
    r = client.post("/cbs/holds", json=HOLD, headers=adapters)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"hold_ref", "placed_at", "clocks_started"} and body["clocks_started"] is True and body["placed_at"] == "2027-01-15T08:00:00Z"
    hold = client.get("/cbs/holds", params={"presentation_ref": "PRS-1"}, headers=adapters).json()["holds"][0]
    assert hold["hold_id"] == body["hold_ref"] and hold["amount"] == "250000.0000" and hold["currency"] == "USD" and hold["status"] == "open"
    assert hold["reason_code"] == "SANCTIONS_POTENTIAL_MATCH" and hold["placed_by_agent"] == "screening" and len(hold["evidence_hash"]) == 64
    clocks = {c["clock_type"]: c for c in hold["clocks"]}
    assert clocks["freeze"]["due_at"] == "2027-01-16T08:00:00Z" and clocks["freeze"]["seconds_remaining"] == 86400          # 24 hours, never paused
    assert clocks["eocn"]["due_at"] == "2027-01-22T08:00:00Z"                                                                # fifth banking day after Friday: Friday, same local time


def test_the_eocn_clock_follows_the_calendar_table():
    env = Env(holidays=("2027-01-19",))                                    # a Tuesday holiday pushes the fifth working day to the next Monday
    env.db.add_run()
    env.client().post("/cbs/holds", json=HOLD, headers=support.bearer(support.app_token("Svc.Adapters")))
    assert env.db.execute("SELECT due_at FROM cbs.hold_clock WHERE clock_type = 'eocn'") == [("2027-01-25 08:00:00.000000",)]


def test_the_clock_parameters_are_data(env, client, adapters):
    env.db.insert("dir.app_setting", setting_key="FREEZE_CLOCK_HOURS", setting_value="12")
    env.db.insert("dir.app_setting", setting_key="EOCN_CLOCK_WORKING_DAYS", setting_value="2")
    env.db.add_run()
    client.post("/cbs/holds", json=HOLD, headers=adapters)
    assert env.db.execute("SELECT clock_type, due_at FROM cbs.hold_clock ORDER BY clock_type") == [("eocn", "2027-01-19 08:00:00.000000"), ("freeze", "2027-01-15 20:00:00.000000")]


def test_place_hold_is_idempotent_per_run_and_one_hold_stays_open_per_presentation(env, client, adapters, workflow):
    env.db.add_run("SR-1")
    first = client.post("/cbs/holds", json=HOLD, headers=adapters).json()
    again = client.post("/cbs/holds", json=HOLD, headers=adapters).json()
    assert again["hold_ref"] == first["hold_ref"] and again["clocks_started"] is False
    env.db.add_run("SR-2")                                                   # a later run of the same presentation does not freeze the funds twice
    later = client.post("/cbs/holds", json=dict(HOLD, run_id="SR-2"), headers=workflow).json()
    assert later["hold_ref"] == first["hold_ref"] and later["clocks_started"] is False
    assert env.db.execute("SELECT COUNT(*) FROM cbs.hold") == [(1,)] and env.db.execute("SELECT COUNT(*) FROM cbs.hold_clock") == [(2,)]


def test_the_workflow_may_place_the_fail_safe_hold_and_the_agent_is_recorded_from_the_caller_role(env, client, workflow):
    env.db.add_run()
    assert client.post("/cbs/holds", json=HOLD, headers=workflow).status_code == 200
    assert env.db.execute("SELECT placed_by_agent FROM cbs.hold") == [("workflow",)]


@pytest.mark.parametrize("setup, change, code", [
    ({}, {"run_id": "SR-404"}, "RUN_NOT_FOUND"),
    ({}, {"presentation_ref": "PRS-2"}, "RUN_PRESENTATION_MISMATCH"),
    ({"status": "running", "outcome": None}, {}, "RUN_NOT_COMPLETE"),
    ({"outcome": "clear", "entities": (("P1", "clear"),)}, {}, "RUN_HAS_NO_MATCH"),
    ({"entities": (("P1", "clear"), ("P2", "potential_match"))}, {"entity_refs": ["P1"]}, "ENTITY_NOT_MATCHED"),
    ({}, {"entity_refs": ["P9"]}, "ENTITY_NOT_MATCHED"),
])
def test_a_hold_that_the_screening_data_does_not_support_is_refused(env, client, adapters, setup, change, code):
    env.db.add_run(**setup)
    r = client.post("/cbs/holds", json=dict(HOLD, **change), headers=adapters)
    assert r.status_code == 422 and r.json() == {"error": code}
    assert env.db.execute("SELECT COUNT(*) FROM cbs.hold") == [(0,)]


def test_a_review_level_run_may_be_held(env, client, adapters):
    env.db.add_run(outcome="review", entities=(("P1", "review"),))
    assert client.post("/cbs/holds", json=HOLD, headers=adapters).status_code == 200


def test_without_a_seeded_calendar_the_hold_is_refused_not_guessed():
    env = Env(calendar=False)
    env.db.add_run()
    r = env.client().post("/cbs/holds", json=HOLD, headers=support.bearer(support.app_token("Svc.Adapters")))
    assert r.status_code == 503 and r.json() == {"error": "CALENDAR_NOT_COVERED"} and env.db.execute("SELECT COUNT(*) FROM cbs.hold") == [(0,)]


def test_a_date_outside_the_calendar_coverage_is_refused_too():
    env = Env()
    env.db.execute("UPDATE dir.calendar_place SET coverage_to = '2027-01-16'")
    env.db.add_run()
    assert env.client().post("/cbs/holds", json=HOLD, headers=support.bearer(support.app_token("Svc.Adapters"))).status_code == 503


def test_holds_can_be_read_by_status_and_by_id(env, client, adapters):
    env.db.add_run()
    ref = client.post("/cbs/holds", json=HOLD, headers=adapters).json()["hold_ref"]
    assert client.get(f"/cbs/holds/{ref}", headers=adapters).json()["status"] == "open"
    assert client.get("/cbs/holds", params={"status": "released"}, headers=adapters).json() == {"holds": []}
    assert client.get("/cbs/holds", params={"status": "bogus"}, headers=adapters).status_code == 422
    assert client.get("/cbs/holds/none", headers=adapters).json() == {"error": "HOLD_NOT_FOUND"}


def test_an_unknown_field_or_reason_code_is_refused_without_echo(client, adapters):
    r = client.post("/cbs/holds", json=dict(HOLD, reason_code="BECAUSE"), headers=adapters)
    assert r.status_code == 422 and r.json() == {"error": "INVALID_ARGUMENTS"} and "BECAUSE" not in r.text
    assert client.post("/cbs/holds", json=dict(HOLD, amount="1"), headers=adapters).status_code == 422          # amount and currency are never taken from the caller
