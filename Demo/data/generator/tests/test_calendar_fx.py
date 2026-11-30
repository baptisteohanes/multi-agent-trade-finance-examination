"""(d) dates are relative and calendar-valid; the calendar and FX table behave as Details section 5 specifies and agree with tfdemo_common."""

from __future__ import annotations

import re
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from conftest import RUN_DATE
from tfdemo_dataset import packs
from tfdemo_dataset.bankcal import BankingCalendar, CalendarCoverageError
from tfdemo_dataset.common import SCENARIO_DIR, load_json, REFERENCE_DIR
from tfdemo_dataset.deal import load_scenarios, resolve
from tfdemo_dataset.fx import FxTable

COMMON = Path(__file__).resolve().parents[3] / "src" / "common"
RUN_DATES = [date(2026, 8, 31), RUN_DATE, date(2026, 11, 28), date(2026, 12, 4), date(2027, 1, 4), date(2027, 3, 15), date(2027, 5, 2)]


def test_no_absolute_date_in_any_scenario_definition():
    iso = re.compile(r"\b(19|20)\d{2}-\d{2}-\d{2}\b")
    for p in list(SCENARIO_DIR.rglob("*.yaml")):
        assert not iso.search(p.read_text(encoding="utf-8")), f"{p.name} holds an absolute date; use offsets from the run date"


def test_weekend_and_holidays(cal):
    assert not cal.is_banking_day(date(2026, 11, 28)) and not cal.is_banking_day(date(2026, 11, 29))        # Saturday, Sunday
    assert cal.is_banking_day(date(2026, 11, 27))                                                              # a Friday is a banking day (Sat-Sun weekend)
    assert not cal.is_banking_day(date(2026, 12, 2)) and not cal.is_banking_day(date(2026, 12, 3))          # National Day
    assert not cal.is_banking_day(date(2027, 1, 1))
    assert cal.add_banking_days(date(2026, 12, 1), 1) == date(2026, 12, 4)
    assert cal.add_banking_days(date(2026, 12, 4), -1) == date(2026, 12, 1)
    assert cal.presentation_date(date(2026, 11, 28), 0) == date(2026, 11, 27)                                  # a Saturday run date -> Friday
    assert cal.presentation_date(date(2026, 11, 23), -3) == date(2026, 11, 18)


def test_calendar_covers_every_supported_run_period_and_fails_fast_outside(cal):
    for rd in RUN_DATES:
        cal.assert_run_date_covered(rd)                                       # run date - 30 .. + 90 inside the table
        assert cal.coverage_from <= rd - timedelta(days=30) and rd + timedelta(days=90) <= cal.coverage_to
    with pytest.raises(CalendarCoverageError):
        cal.assert_run_date_covered(date(2026, 8, 30))
    with pytest.raises(CalendarCoverageError):
        cal.assert_run_date_covered(date(2027, 5, 3))
    with pytest.raises(CalendarCoverageError):
        packs.scenario_packs(date(2028, 1, 1))


def test_holiday_table_is_labelled_and_estimates_are_marked():
    data = load_json(REFERENCE_DIR / "holiday_calendar.json")
    assert "SYNTHETIC" in data["label"] and "ESTIMATES" in data["label"]
    for h in data["holidays"]:
        assert (("estimated" in h["name"].lower()) == h["est"]) or not h["est"], h
        assert date.fromisoformat(h["date"]).weekday() < 5, f"{h['date']} is on a weekend; it adds nothing"


@pytest.mark.parametrize("run_date", RUN_DATES)
def test_presentation_dates_are_banking_days_and_every_scenario_resolves(cal, fx, run_date):
    for sid, sc in load_scenarios().items():
        if sc["pack"] != "own":
            continue
        for variant in [None, *(sc.get("variants") or {})]:
            res = resolve(sc, run_date, cal, fx, int(sc["seq"]), variant=variant)
            off = int(sc["presentation"]["banking_days_offset"])
            if res.presentation_date is None:
                assert sc["presentation"].get("date_missing") or sc["variants"][variant]["presentation"]["date_missing"]
                continue
            assert cal.is_banking_day(res.presentation_date), (sid, run_date)
            assert res.presentation_date <= run_date
            assert cal.banking_days_between(res.presentation_date, cal.on_or_before(run_date)) == -off if off <= 0 else True
            # derived dates are plain dates around the presentation date: documents are never dated after it (UCP 600 Art. 14(i))
            for key in ("on_board", "invoice", "insurance", "inspection", "origin", "packing", "draft", "benef_cert"):
                assert res.anchors[key] <= res.presentation_date, (sid, key)
            assert res.anchors["expiry"] > res.anchors["presentation"] or sid in ("RJ-4",)


def test_wf1_and_wf1b_offsets_are_banking_days_back_from_the_run_date(built, cal):
    assert cal.banking_days_between(built["WF-1"].resolved.presentation_date, RUN_DATE) == 3
    assert cal.banking_days_between(built["WF-1b"].resolved.presentation_date, RUN_DATE) == 6
    assert cal.banking_days_between(built["INT-2"].resolved.presentation_date, RUN_DATE) == 12
    assert built["INT-2~date-missing"].resolved.presentation_date is None
    assert built["INT-2~date-missing"].intake["presentation"]["presentation_date"] is None


def test_documents_move_with_the_run_date(cal, fx):
    sc = load_scenarios()["RJ-1"]
    a = resolve(sc, date(2026, 11, 23), cal, fx, 11)
    b = resolve(sc, date(2026, 12, 7), cal, fx, 11)
    assert (b.presentation_date - a.presentation_date).days > 0
    for key in ("on_board", "expiry", "latest_shipment"):
        assert b.anchors[key] - b.presentation_date == a.anchors[key] - a.presentation_date            # the same offsets from day 0
    assert (b.presentation_date - b.anchors["on_board"]).days == 29


def test_same_run_date_gives_identical_files_and_a_new_run_date_does_not(built, cal, fx):
    sc = load_scenarios()["HP-1"]
    again = packs.build_pack(resolve(sc, RUN_DATE, cal, fx, 1))
    assert [f.sha256 for f in again.files] == [f.sha256 for f in built["HP-1"].files]
    other = packs.build_pack(resolve(sc, date(2026, 12, 1), cal, fx, 1))
    assert [f.sha256 for f in other.files] != [f.sha256 for f in built["HP-1"].files]


# -------------------------------------------------------------------------------------------------------------- FX and G4
def test_fx_table_and_g4_rule(fx):
    assert fx.rates == {"USD": Decimal("1.0"), "AED": Decimal("3.6725"), "EUR": Decimal("0.92")} and fx.g4_limit_usd == Decimal("100000")
    assert load_json(REFERENCE_DIR / "fx_rates.json")["label"] == "synthetic, not a market rate"
    assert fx.requires_g4("100000", "USD") is False and fx.requires_g4("100000.01", "USD") is True       # strictly greater than the limit
    assert fx.requires_g4("367250", "AED") is False and fx.requires_g4("367250.01", "AED") is True
    assert fx.requires_g4("350000", "AED") is False and str(fx.to_usd("350000", "AED")) == "95302.93"
    assert fx.requires_g4("95000", "EUR") is True and str(fx.to_usd("95000", "EUR")) == "103260.87"
    with pytest.raises(TypeError):
        fx.requires_g4(95000.0, "EUR")


def test_scenario_amounts_against_the_g4_limit(built, fx):
    expect = {"HP-1": False, "HP-2": True, "HP-3": False, "HP-4": True}
    for sid, g4 in expect.items():
        c = built[sid].resolved.credit
        assert fx.requires_g4(c["amount"], c["currency"]) is g4, sid
    assert built["HP-3"].resolved.credit["currency"] == "AED" and built["HP-4"].resolved.credit["currency"] == "EUR"


# -------------------------------------------------------------------------------------------------------------- cross-check with tfdemo_common
@pytest.mark.skipif(not (COMMON / "tfdemo_common" / "calendar.py").is_file(), reason="tfdemo_common is not in the checkout")
def test_calendar_and_fx_agree_with_tfdemo_common(cal, fx):
    sys.path.insert(0, str(COMMON))
    try:
        from tfdemo_common.calendar import BankingCalendar as CommonCal, CalendarConfig, precheck_presentation
        from tfdemo_common.fx import FxTable as CommonFx
    finally:
        sys.path.remove(str(COMMON))
    data = load_json(REFERENCE_DIR / "holiday_calendar.json")
    place = {**data["place"], "coverage_from": date.fromisoformat(data["place"]["coverage_from"]), "coverage_to": date.fromisoformat(data["place"]["coverage_to"])}
    rows = [{"place": "Dubai", "calendar_date": date.fromisoformat(h["date"]), "name": h["name"], "is_banking_day": 0} for h in data["holidays"]]
    common = CommonCal(CalendarConfig.from_rows(place, rows))
    d = cal.coverage_from
    while d <= cal.coverage_to:
        assert common.is_banking_day(d) == cal.is_banking_day(d), d
        d += timedelta(days=1)
    assert common.add_banking_days(date(2026, 11, 23), 5) == cal.add_banking_days(date(2026, 11, 23), 5)
    cfx = CommonFx.default()
    for ccy in ("USD", "AED", "EUR"):
        assert cfx.units_per_usd(ccy) == fx.rates[ccy]
    for amt, ccy in (("100000", "USD"), ("367250.01", "AED"), ("95000", "EUR"), ("350000", "AED")):
        assert cfx.requires_g4(amt, ccy) == fx.requires_g4(amt, ccy)
    # the pre-check code of tfdemo_common sees RJ-1 as late and HP-1 as in time
    from conftest import RUN_DATE as rd
    rj = packs.build_pack(resolve(load_scenarios()["RJ-1"], rd, cal, fx, 11)).resolved
    ship = max(s["on_board"] for s in rj.shipments)
    codes = {f.code for f in precheck_presentation(common, presentation_date=rj.presentation_date, lc_expiry_date=rj.credit["expiry"], shipment_date=ship,
                                                  latest_shipment_date=rj.credit["latest_shipment"], presentation_days=rj.credit["presentation_days"])}
    assert codes == {"LATE_PRESENTATION"}
    hp = resolve(load_scenarios()["HP-1"], rd, cal, fx, 1)
    ship = max(s["on_board"] for s in hp.shipments)
    assert precheck_presentation(common, presentation_date=hp.presentation_date, lc_expiry_date=hp.credit["expiry"], shipment_date=ship,
                                 latest_shipment_date=hp.credit["latest_shipment"], presentation_days=hp.credit["presentation_days"]) == []
