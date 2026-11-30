"""Banking calendar, clock plan and catch-up (Details section 5; scenarios WF-1 and WF-1b), plus the fixed FX table and the G4 limit."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from tfdemo_common.calendar import (
    BankingCalendar, CalendarConfig, CalendarCoverageError, ClockParams, catch_up, compute_clock_plan, due_now, eocn_deadline, freeze_deadline,
    next_timer, parse_weekend, precheck_presentation,
)
from tfdemo_common.fx import G4_LIMIT_USD_DEFAULT, FxTable, UnknownCurrency

DUBAI = ZoneInfo("Asia/Dubai")
UTC = timezone.utc
# November 2026: Wed 18, Thu 19, Fri 20, Sat 21, Sun 22, Mon 23, Tue 24, Wed 25, Thu 26, Fri 27, Sat 28, Sun 29, Mon 30
# 'Test Holiday' is a made-up closure on Mon 23 Nov, used only where a test needs a holiday.


def make_calendar(*, holidays=(), special=(), coverage=(date(2026, 10, 1), date(2027, 3, 31))) -> BankingCalendar:
    return BankingCalendar(
        CalendarConfig("Dubai", "Asia/Dubai", parse_weekend("SAT,SUN"), frozenset(holidays), frozenset(special), coverage[0], coverage[1])
    )


def local(d: date, hh: int = 0, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), tzinfo=DUBAI).astimezone(UTC)


# ------------------------------------------------------------------ banking days
def test_weekend_and_holiday_rules():
    cal = make_calendar(holidays=[date(2026, 11, 23)])
    assert [cal.is_banking_day(date(2026, 11, d)) for d in (19, 20, 21, 22, 23, 24)] == [True, True, False, False, False, True]


def test_special_working_day_on_the_weekend():
    cal = make_calendar(special=[date(2026, 11, 21)])
    assert cal.is_banking_day(date(2026, 11, 21)) and not cal.is_banking_day(date(2026, 11, 22))


def test_add_banking_days_skips_weekends_and_holidays():
    cal = make_calendar()
    assert cal.add_banking_days(date(2026, 11, 20), 1) == date(2026, 11, 23)        # Fri + 1 = Mon
    assert cal.add_banking_days(date(2026, 11, 20), 5) == date(2026, 11, 27)
    assert cal.add_banking_days(date(2026, 11, 21), 1) == date(2026, 11, 23)        # Saturday as day 0: day 1 is Monday
    assert cal.add_banking_days(date(2026, 11, 21), 0) == date(2026, 11, 21)
    holiday = make_calendar(holidays=[date(2026, 11, 23)])
    assert holiday.add_banking_days(date(2026, 11, 20), 1) == date(2026, 11, 24)


def test_banking_days_since_counts_the_days_after_day_zero():
    cal = make_calendar()
    assert cal.banking_days_since(date(2026, 11, 18), date(2026, 11, 18)) == 0
    assert cal.banking_days_since(date(2026, 11, 18), date(2026, 11, 23)) == 3       # Thu, Fri, Mon
    assert cal.banking_days_since(date(2026, 11, 18), date(2026, 11, 22)) == 2       # the weekend adds nothing
    assert cal.banking_days_since(date(2026, 11, 18), date(2026, 11, 26)) == 6


# ------------------------------------------------------------------ coverage fails fast
def test_coverage_is_enforced():
    # run date 2026-11-19: the table must cover 2026-10-20 (30 days back) to 2027-02-17 (90 days forward)
    short_forward = make_calendar(coverage=(date(2026, 10, 20), date(2026, 12, 31)))
    with pytest.raises(CalendarCoverageError):
        short_forward.assert_run_date_covered(date(2026, 11, 19))
    with pytest.raises(CalendarCoverageError):
        short_forward.is_banking_day(date(2027, 1, 4))                                # any lookup outside the range fails too
    with pytest.raises(CalendarCoverageError):
        make_calendar(coverage=(date(2026, 11, 20), date(2027, 6, 1))).assert_run_date_covered(date(2026, 11, 19))   # starts after run date - 30


def test_calendar_without_coverage_dates_fails_fast():
    cal = BankingCalendar(CalendarConfig("Dubai", "Asia/Dubai", parse_weekend("SAT,SUN")))
    with pytest.raises(CalendarCoverageError):
        cal.is_banking_day(date(2026, 11, 19))


def test_coverage_boundaries_are_inclusive():
    cal = make_calendar(coverage=(date(2026, 10, 20), date(2027, 2, 17)))
    cal.assert_run_date_covered(date(2026, 11, 19))


def test_calendar_from_rows():
    cfg = CalendarConfig.from_rows(
        {"place": "Dubai", "time_zone": "Asia/Dubai", "weekend_days": "SAT,SUN", "coverage_from": "2026-10-01", "coverage_to": date(2027, 3, 31)},
        [{"calendar_date": "2026-11-23", "is_banking_day": 0}, {"calendar_date": date(2026, 11, 21), "is_banking_day": 1}],
    )
    cal = BankingCalendar(cfg)
    assert not cal.is_banking_day(date(2026, 11, 23)) and cal.is_banking_day(date(2026, 11, 21))


# ------------------------------------------------------------------ clock plan (day 0, day 2 to 4 escalations, day 5 issue-by)
def test_clock_plan_instants_for_a_weekday_presentation():
    cal = make_calendar()
    plan = compute_clock_plan(cal, date(2026, 11, 18))                               # Wednesday = day 0
    assert [(c.name, c.due_at) for c in plan.escalations] == [
        ("escalation_2", local(date(2026, 11, 20), 9)),                              # Fri
        ("escalation_3", local(date(2026, 11, 23), 9)),                              # Mon
        ("escalation_4", local(date(2026, 11, 24), 9)),                              # Tue
    ]
    assert plan.issue_by.due_at == local(date(2026, 11, 25), 17)                     # Wed, banking day 5
    assert plan.issue_by.due_at == datetime(2026, 11, 25, 13, 0, tzinfo=UTC)         # 17:00 Dubai is 13:00 UTC
    assert plan.handoff_target_by == plan.issue_by.due_at - timedelta(hours=4)
    assert plan.issuance_cutoff == plan.issue_by.due_at - timedelta(hours=2)


def test_day_zero_on_the_weekend_and_with_a_holiday():
    cal = make_calendar(holidays=[date(2026, 11, 23)])
    plan = compute_clock_plan(cal, date(2026, 11, 21))                               # Saturday = day 0; Monday is a holiday
    assert plan.escalations[0].due_at == local(date(2026, 11, 25), 9)                # day 1 Tue 24, day 2 Wed 25
    assert plan.issue_by.due_at == local(date(2026, 11, 30), 17)                     # day 3 Thu 26, day 4 Fri 27, day 5 Mon 30


def test_clock_rows_match_the_wf_clock_types():
    rows = compute_clock_plan(make_calendar(), date(2026, 11, 18)).clock_rows()
    assert [r[0] for r in rows] == ["escalation_2", "escalation_3", "escalation_4", "handoff_target", "issue_by"]


def test_clock_params_from_app_settings():
    p = ClockParams.from_settings({"ESCALATION_BANKING_DAYS": "1,2", "ESCALATION_LOCAL_TIME": "08:30", "ISSUE_BY_BANKING_DAY": "4", "HANDOFF_LEAD_HOURS": "6"})
    assert p.escalation_days == (1, 2) and p.escalation_time == time(8, 30) and p.issue_by_day == 4 and p.handoff_lead == timedelta(hours=6)
    plan = compute_clock_plan(make_calendar(), date(2026, 11, 18), p)
    assert [c.name for c in plan.escalations] == ["escalation_1", "escalation_2"]
    assert ClockParams.from_settings({}) == ClockParams()


# ------------------------------------------------------------------ catch-up on start: WF-1 and WF-1b
def test_wf1_three_banking_days_ago_fires_day_2_and_3_and_chains_day_4():
    cal = make_calendar()
    plan = compute_clock_plan(cal, date(2026, 11, 18))
    now = local(date(2026, 11, 23), 10, 0)                                           # banking day 3, 10:00 local
    result = catch_up(plan, now)
    assert [f.clock.name for f in result.fired] == ["escalation_2", "escalation_3"]
    assert all(f.caught_up for f in result.fired)
    assert [f.event()["event_type"] for f in result.fired] == ["escalation_fired", "escalation_fired"]
    assert [c.name for c in result.pending] == ["escalation_4", "issue_by"]
    assert result.next_due.name == "escalation_4" and result.next_due.due_at == local(date(2026, 11, 24), 9)
    assert result.supervisor_risk == "normal"


def test_wf1b_six_banking_days_ago_fires_everything_and_sets_risk_high():
    cal = make_calendar()
    plan = compute_clock_plan(cal, date(2026, 11, 18))
    now = local(date(2026, 11, 26), 10, 0)                                           # banking day 6
    result = catch_up(plan, now)
    assert [f.clock.name for f in result.fired] == ["escalation_2", "escalation_3", "escalation_4", "issue_by"]
    assert result.fired[-1].event()["event_type"] == "breach_fired" and result.fired[-1].event()["caught_up"] is True
    assert result.pending == () and result.next_due is None
    assert result.supervisor_risk == "high"


def test_catch_up_boundaries_are_inclusive_and_day_zero_has_nothing_due():
    plan = compute_clock_plan(make_calendar(), date(2026, 11, 18))
    assert catch_up(plan, local(date(2026, 11, 18), 23, 59)).fired == ()             # day 0
    exactly = plan.escalations[0].due_at
    assert [f.clock.name for f in catch_up(plan, exactly).fired] == ["escalation_2"]
    assert catch_up(plan, exactly - timedelta(seconds=1)).fired == ()
    day5 = plan.issue_by.due_at
    assert catch_up(plan, day5 - timedelta(seconds=1)).supervisor_risk == "normal"
    assert catch_up(plan, day5).supervisor_risk == "high"


def test_due_now_after_start_is_not_caught_up():
    plan = compute_clock_plan(make_calendar(), date(2026, 11, 18))
    fired = due_now(plan, plan.escalations[1].due_at, already_fired=["escalation_2"])
    assert [(f.clock.name, f.caught_up) for f in fired] == [("escalation_3", False)]


def test_catch_up_needs_an_aware_now():
    with pytest.raises(ValueError):
        catch_up(compute_clock_plan(make_calendar(), date(2026, 11, 18)), datetime(2026, 11, 23, 10))


# ------------------------------------------------------------------ chained durable timers (at most 5 days)
def test_timers_are_chained_in_steps_of_at_most_five_days():
    now = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    near = next_timer(now, now + timedelta(days=2))
    assert near.final and near.fire_at == now + timedelta(days=2)
    far = next_timer(now, now + timedelta(days=12))
    assert not far.final and far.fire_at == now + timedelta(days=5)
    step2 = next_timer(far.fire_at, now + timedelta(days=12))
    assert not step2.final and step2.fire_at == now + timedelta(days=10)
    step3 = next_timer(step2.fire_at, now + timedelta(days=12))
    assert step3.final and step3.fire_at == now + timedelta(days=12)
    assert next_timer(now, now - timedelta(hours=1)).fire_at == now                 # already past: fire now


# ------------------------------------------------------------------ freeze and EOCN clocks
def test_freeze_and_eocn_clocks_are_never_paused():
    cal = make_calendar(holidays=[date(2026, 11, 23)])
    match = local(date(2026, 11, 19), 15, 30)                                        # Thursday 15:30 Dubai
    assert freeze_deadline(match) == match + timedelta(hours=24)
    # 5 working days after Thu 19: Fri 20, (Mon holiday) Tue 24, Wed 25, Thu 26, Fri 27
    assert eocn_deadline(cal, match) == local(date(2026, 11, 27), 15, 30)
    weekend_match = local(date(2026, 11, 21), 10, 0)                                 # Saturday: counting starts from the next banking day
    assert eocn_deadline(make_calendar(), weekend_match) == local(date(2026, 11, 27), 10, 0)


# ------------------------------------------------------------------ pre-checks
def test_prechecks():
    cal = make_calendar()
    assert precheck_presentation(cal, presentation_date=date(2026, 11, 20), lc_expiry_date=date(2026, 12, 31), shipment_date=date(2026, 11, 10), latest_shipment_date=date(2026, 11, 15)) == []
    expired = precheck_presentation(cal, presentation_date=date(2026, 11, 24), lc_expiry_date=date(2026, 11, 20))
    assert [f.code for f in expired] == ["EXPIRED_CREDIT"]
    # expiry on a Saturday moves to Monday, so a Monday presentation is in time
    assert precheck_presentation(cal, presentation_date=date(2026, 11, 23), lc_expiry_date=date(2026, 11, 21)) == []
    late = precheck_presentation(cal, presentation_date=date(2026, 12, 8), lc_expiry_date=date(2027, 1, 31), shipment_date=date(2026, 11, 16), latest_shipment_date=date(2026, 11, 10))
    assert [f.code for f in late] == ["LATE_SHIPMENT", "LATE_PRESENTATION"]
    # 21 days after Fri 6 Nov is Fri 27 Nov: in time on the 27th, late on Mon 30th
    assert precheck_presentation(cal, presentation_date=date(2026, 11, 27), lc_expiry_date=date(2027, 1, 31), shipment_date=date(2026, 11, 6)) == []
    assert [f.code for f in precheck_presentation(cal, presentation_date=date(2026, 11, 30), lc_expiry_date=date(2027, 1, 31), shipment_date=date(2026, 11, 6))] == ["LATE_PRESENTATION"]


# ------------------------------------------------------------------ FX and the G4 limit
def test_default_rates_are_the_synthetic_table():
    fx = FxTable.default()
    assert (fx.units_per_usd("USD"), fx.units_per_usd("AED"), fx.units_per_usd("EUR")) == (Decimal("1"), Decimal("3.6725"), Decimal("0.92"))
    assert "synthetic" in fx.label


def test_conversion_to_usd():
    fx = FxTable.default()
    assert fx.to_usd("367250", "AED") == Decimal("100000.00")
    assert fx.to_usd("92000", "EUR") == Decimal("100000.00")
    assert fx.to_usd(Decimal("1"), "AED") == Decimal("0.27")                          # 0.2723... rounds half-up to cents
    assert fx.to_usd(100, "usd") == Decimal("100.00")


@pytest.mark.parametrize(
    "amount, currency, expected",
    [
        ("100000", "USD", False),            # exactly at the limit: not greater
        ("100000.01", "USD", True),
        ("99999.99", "USD", False),
        ("367250", "AED", False),            # exactly 100,000 USD
        ("367250.01", "AED", True),          # a cent above: rounding to cents must not hide it
        ("367249.99", "AED", False),
        ("92000", "EUR", False),
        ("92000.01", "EUR", True),
        ("0", "USD", False),
    ],
)
def test_g4_applies_strictly_above_the_limit(amount, currency, expected):
    assert FxTable.default().requires_g4(amount, currency) is expected


def test_g4_uses_the_exact_value_not_the_rounded_display_value():
    fx = FxTable.default()
    assert fx.to_usd("367250.01", "AED") == Decimal("100000.00")                      # display value equals the limit...
    assert fx.requires_g4("367250.01", "AED") is True                                 # ...but the decision is exact


def test_custom_limit_and_rows():
    fx = FxTable.from_rows([("usd", "1"), ("aed", "3.6725")])
    assert fx.requires_g4("40000", "USD", limit_usd=Decimal("30000")) is True
    assert G4_LIMIT_USD_DEFAULT == Decimal("100000")
    with pytest.raises(UnknownCurrency):
        fx.requires_g4("1", "EUR")


def test_amounts_must_not_be_floats_or_negative():
    fx = FxTable.default()
    for bad in (1.5, True):
        with pytest.raises(TypeError):
            fx.requires_g4(bad, "USD")
    for bad in ("-1", "nan", "abc"):
        with pytest.raises(ValueError):
            fx.requires_g4(bad, "USD")
    with pytest.raises(ValueError):
        FxTable({"USD": "0"})
