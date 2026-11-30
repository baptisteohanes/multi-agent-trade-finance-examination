"""Banking calendar for the dataset: Dubai, Saturday and Sunday weekend, holidays from ``reference/holiday_calendar.json``.

Independent of ``tfdemo_common.calendar`` (the tests cross-check the two). All dates are real dates; nothing is read from a clock except
where a caller passes ``date.today()`` explicitly.
"""

from __future__ import annotations

from datetime import date, timedelta

from .common import parse_date, reference

_WEEKDAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}


class CalendarCoverageError(ValueError):
    """The run date (or a derived date) is outside the holiday table's coverage; the seed must fail fast."""


class BankingCalendar:
    def __init__(self, data: dict | None = None) -> None:
        data = data or reference("holiday_calendar")
        place = data["place"]
        self.place = place["place"]
        self.time_zone = place["time_zone"]
        self.weekend = frozenset(_WEEKDAYS[p.strip().upper()[:3]] for p in place["weekend_days"].split(","))
        self.coverage_from = parse_date(place["coverage_from"])
        self.coverage_to = parse_date(place["coverage_to"])
        self.holidays = {parse_date(h["date"]): h["name"] for h in data["holidays"]}

    # -- coverage -------------------------------------------------------------------------------------------------------------
    def require_covered(self, d: date) -> None:
        if not (self.coverage_from <= d <= self.coverage_to):
            raise CalendarCoverageError(f"{d.isoformat()} is outside the calendar coverage {self.coverage_from.isoformat()}..{self.coverage_to.isoformat()}")

    def assert_run_date_covered(self, run_date: date, back_days: int = 30, forward_days: int = 90) -> None:
        self.require_covered(run_date - timedelta(days=back_days))
        self.require_covered(run_date + timedelta(days=forward_days))

    # -- banking days ---------------------------------------------------------------------------------------------------------
    def is_banking_day(self, d: date) -> bool:
        self.require_covered(d)
        return d.weekday() not in self.weekend and d not in self.holidays

    def on_or_before(self, d: date) -> date:
        while not self.is_banking_day(d):
            d -= timedelta(days=1)
        return d

    def snap_back(self, d: date) -> date:
        """Previous banking day for a *document* date. Outside the table's coverage only the weekend rule applies (document dates may precede the
        coverage window by a few weeks; no decision depends on them, so no coverage error is raised)."""
        while d.weekday() in self.weekend or d in self.holidays:
            d -= timedelta(days=1)
        return d

    def on_or_after(self, d: date) -> date:
        while not self.is_banking_day(d):
            d += timedelta(days=1)
        return d

    def add_banking_days(self, d: date, n: int) -> date:
        """``n`` banking days after (n > 0) or before (n < 0) ``d``; ``d`` itself need not be a banking day."""
        step = 1 if n >= 0 else -1
        remaining = abs(n)
        cur = d
        while remaining:
            cur += timedelta(days=step)
            if self.is_banking_day(cur):
                remaining -= 1
        return cur

    def banking_days_between(self, start: date, end: date) -> int:
        """Banking days strictly after ``start`` up to and including ``end`` (0 when end <= start)."""
        n, cur = 0, start
        while cur < end:
            cur += timedelta(days=1)
            if self.is_banking_day(cur):
                n += 1
        return n

    def presentation_date(self, run_date: date, banking_days_offset: int) -> date:
        """Day 0 of a presentation: the last banking day on or before the run date, moved by ``banking_days_offset`` banking days (<= 0)."""
        base = self.on_or_before(run_date)
        return self.add_banking_days(base, banking_days_offset) if banking_days_offset else base
