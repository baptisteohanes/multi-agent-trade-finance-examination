"""the implementation reconciliation: the hold clocks (SC-1, SC-9) over the holiday table (``Demo/data/dataset/reference/holiday_calendar.json``) and its coverage window."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import support
from conftest import Env

CAL = json.loads((Path(__file__).resolve().parents[3] / "data" / "dataset" / "reference" / "holiday_calendar.json").read_text(encoding="utf-8"))
HOLD = {"presentation_ref": "PRS-1", "run_id": "SR-1", "entity_refs": ["P1"], "reason_code": "SANCTIONS_POTENTIAL_MATCH"}


def dataset_env(placed_at: datetime) -> Env:
    env = Env(calendar=False)
    p = CAL["place"]
    env.db.insert("dir.calendar_place", place=p["place"], time_zone=p["time_zone"], weekend_days=p["weekend_days"], coverage_from=p["coverage_from"], coverage_to=p["coverage_to"], label=p["label"])
    for h in CAL["holidays"]:
        env.db.insert("dir.holiday_calendar", place=p["place"], calendar_date=h["date"], name=h["name"], is_banking_day=0)
    env.clock = placed_at
    env.db.add_run()
    return env


def clocks(env: Env) -> dict[str, str]:
    return dict(env.db.execute("SELECT clock_type, due_at FROM cbs.hold_clock"))


def test_sc1_the_freeze_clock_is_24_hours_and_the_eocn_clock_skips_the_dataset_national_day_holidays():
    placed = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)                  # a Monday; 2 and 3 December are National Day holidays in the dataset
    env = dataset_env(placed)
    assert env.client().post("/cbs/holds", json=HOLD, headers=support.bearer(support.app_token("Svc.Adapters"))).status_code == 200
    due = clocks(env)
    assert due["freeze"] == "2026-12-01 08:00:00.000000"                          # 24 hours, never paused, holidays or not
    assert due["eocn"] == "2026-12-09 08:00:00.000000"                            # 1 Dec, then 4, 7, 8 and 9 December: five working days, the two holidays and the weekend skipped


def test_the_eocn_clock_without_the_holidays_would_end_two_days_earlier():
    env = Env()                                                                   # the generic test calendar has no holiday in December 2026
    env.clock = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)
    env.db.add_run()
    env.client().post("/cbs/holds", json=HOLD, headers=support.bearer(support.app_token("Svc.Adapters")))
    assert clocks(env)["eocn"] == "2026-12-07 08:00:00.000000"


def test_a_hold_outside_the_dataset_calendar_coverage_is_not_placed_with_a_guessed_clock():
    env = dataset_env(datetime(2027, 8, 2, 8, 0, tzinfo=timezone.utc))            # after coverage_to (2027-07-31)
    r = env.client().post("/cbs/holds", json=HOLD, headers=support.bearer(support.app_token("Svc.Adapters")))
    assert r.status_code == 503 and env.db.execute("SELECT COUNT(*) FROM cbs.hold") == [(0,)]
