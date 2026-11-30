"""Banking calendar and clock plan (Details section 5, interfaces section 6.3).

All times come from data: the place of presentation (default Dubai, ``Asia/Dubai``), its weekend rule (default Saturday and Sunday), the
holiday table ``dir.holiday_calendar`` and the settings in ``dir.app_setting``. There is no demo clock.

Numbering. The presentation day is **day 0**, whether or not it is a banking day. Banking day *n* is the *n*-th banking day strictly after day 0
(a weekend or holiday is skipped). Planner defaults (read from ``dir.app_setting`` by :meth:`ClockParams.from_settings`):

* escalation instants: 09:00 local on banking days 2, 3 and 4;
* ``issue_by``: 17:00 local on banking day 5 (the day-5 breach instant);
* ``handoff_target_by`` = ``issue_by`` minus 4 hours; the issuance cut-off is ``issue_by`` minus the 2-hour issuance margin;
* freeze clock 24 hours and EOCN clock 5 working days from a potential match, never paused (:func:`freeze_deadline`, :func:`eocn_deadline`).

Catch-up on start (:func:`catch_up`): every escalation and breach instant that is already in the past fires immediately and is recorded with
``caught_up: true``; the supervisor risk becomes ``high`` once the day-5 breach has fired; the pending instants are returned so the
orchestrator can chain durable timers of at most 5 days (:func:`next_timer`; Python durable timers are limited to 6 days).

Coverage. The holiday table must cover the run date minus 30 days to plus 90 days. Any lookup outside the covered range, and any calendar
without coverage dates, raises :class:`CalendarCoverageError` (seed and orchestrator fail fast rather than guess a banking day).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

_WEEKDAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}
UTC = timezone.utc


class CalendarCoverageError(ValueError):
    """The calendar does not cover the requested date range (fail fast; never guess a banking day)."""


def parse_weekend(text: str) -> frozenset[int]:
    days = set()
    for part in text.split(","):
        key = part.strip().upper()[:3]
        if key not in _WEEKDAYS:
            raise ValueError(f"unknown weekday {part!r}")
        days.add(_WEEKDAYS[key])
    return frozenset(days)


def _to_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


@dataclass(frozen=True)
class CalendarConfig:
    place: str
    time_zone: str
    weekend_days: frozenset[int]
    holidays: frozenset[date] = frozenset()                # non-banking dates besides the weekend rule
    special_working_days: frozenset[date] = frozenset()    # banking days that fall on the weekend
    coverage_from: date | None = None
    coverage_to: date | None = None

    @classmethod
    def from_rows(cls, place_row: Mapping[str, Any], holiday_rows: Iterable[Mapping[str, Any]] = ()) -> "CalendarConfig":
        """Build from ``dir.calendar_place`` (one row) and ``dir.holiday_calendar`` rows (``calendar_date``, ``is_banking_day``)."""
        holidays, special = set(), set()
        for row in holiday_rows:
            d = _to_date(row["calendar_date"])
            (special if bool(row.get("is_banking_day")) else holidays).add(d)
        return cls(
            place=str(place_row["place"]),
            time_zone=str(place_row["time_zone"]),
            weekend_days=parse_weekend(str(place_row.get("weekend_days") or "SAT,SUN")),
            holidays=frozenset(holidays),
            special_working_days=frozenset(special),
            coverage_from=_to_date(place_row.get("coverage_from")),
            coverage_to=_to_date(place_row.get("coverage_to")),
        )


class BankingCalendar:
    def __init__(self, config: CalendarConfig) -> None:
        self.config = config
        self.zone = ZoneInfo(config.time_zone)

    # ---------------------------------------------------------------- coverage
    def require_covered(self, d: date) -> None:
        c = self.config
        if c.coverage_from is None or c.coverage_to is None:
            raise CalendarCoverageError(f"calendar for {c.place} has no coverage dates (holiday table not seeded)")
        if not (c.coverage_from <= d <= c.coverage_to):
            raise CalendarCoverageError(f"{d.isoformat()} is outside the calendar coverage {c.coverage_from.isoformat()}..{c.coverage_to.isoformat()} for {c.place}")

    def assert_run_date_covered(self, run_date: date, back_days: int = 30, forward_days: int = 90) -> None:
        """Seed and orchestrator check: the table must cover run date - 30 days to run date + 90 days."""
        self.require_covered(run_date - timedelta(days=back_days))
        self.require_covered(run_date + timedelta(days=forward_days))

    # ---------------------------------------------------------------- banking days
    def is_banking_day(self, d: date) -> bool:
        self.require_covered(d)
        if d in self.config.special_working_days:
            return True
        return d.weekday() not in self.config.weekend_days and d not in self.config.holidays

    def next_banking_day(self, d: date) -> date:
        """The first banking day strictly after ``d``."""
        return self.add_banking_days(d, 1)

    def on_or_after_banking_day(self, d: date) -> date:
        return d if self.is_banking_day(d) else self.next_banking_day(d)

    def add_banking_days(self, d: date, n: int) -> date:
        """The ``n``-th banking day strictly after ``d`` (``n = 0`` returns ``d`` itself, banking day or not)."""
        if n < 0:
            raise ValueError("n must not be negative")
        current, counted = d, 0
        while counted < n:
            current += timedelta(days=1)
            if self.is_banking_day(current):
                counted += 1
        return current

    def banking_days_since(self, day0: date, d: date) -> int:
        """Number of banking days in ``(day0, d]``; 0 when ``d`` is not after day 0. The banking day number of ``d`` when ``d`` is a banking day."""
        count, current = 0, day0
        while current < d:
            current += timedelta(days=1)
            if self.is_banking_day(current):
                count += 1
        return count

    # ---------------------------------------------------------------- instants
    def local_instant(self, d: date, at: time) -> datetime:
        """Timezone-aware UTC instant of local date ``d`` at local wall time ``at``."""
        return datetime.combine(d, at, tzinfo=self.zone).astimezone(UTC)

    def local_date(self, instant: datetime) -> date:
        if instant.tzinfo is None:
            raise ValueError("instant must be timezone-aware")
        return instant.astimezone(self.zone).date()


@dataclass(frozen=True)
class ClockParams:
    escalation_days: tuple[int, ...] = (2, 3, 4)
    escalation_time: time = time(9, 0)
    issue_by_day: int = 5
    issue_by_time: time = time(17, 0)
    handoff_lead: timedelta = timedelta(hours=4)
    issuance_margin: timedelta = timedelta(hours=2)
    freeze: timedelta = timedelta(hours=24)
    eocn_working_days: int = 5
    timer_chain_max: timedelta = timedelta(days=5)
    coverage_back_days: int = 30
    coverage_forward_days: int = 90

    @classmethod
    def from_settings(cls, settings: Mapping[str, str]) -> "ClockParams":
        """Parse ``dir.app_setting`` values (keys as in ``012_defaults.sql``); missing keys keep the planner default."""
        d = cls()

        def hhmm(key: str, default: time) -> time:
            raw = settings.get(key)
            return time.fromisoformat(raw) if raw else default

        def integer(key: str, default: int) -> int:
            raw = settings.get(key)
            return int(raw) if raw not in (None, "") else default

        days_raw = settings.get("ESCALATION_BANKING_DAYS")
        return cls(
            escalation_days=tuple(int(x) for x in days_raw.split(",")) if days_raw else d.escalation_days,
            escalation_time=hhmm("ESCALATION_LOCAL_TIME", d.escalation_time),
            issue_by_day=integer("ISSUE_BY_BANKING_DAY", d.issue_by_day),
            issue_by_time=hhmm("ISSUE_BY_LOCAL_TIME", d.issue_by_time),
            handoff_lead=timedelta(hours=integer("HANDOFF_LEAD_HOURS", 4)),
            issuance_margin=timedelta(hours=integer("ISSUANCE_MARGIN_HOURS", 2)),
            freeze=timedelta(hours=integer("FREEZE_CLOCK_HOURS", 24)),
            eocn_working_days=integer("EOCN_CLOCK_WORKING_DAYS", d.eocn_working_days),
            timer_chain_max=timedelta(days=integer("TIMER_CHAIN_MAX_DAYS", 5)),
            coverage_back_days=integer("CALENDAR_COVERAGE_BACK_DAYS", d.coverage_back_days),
            coverage_forward_days=integer("CALENDAR_COVERAGE_FORWARD_DAYS", d.coverage_forward_days),
        )


@dataclass(frozen=True)
class ClockInstant:
    name: str            # escalation_2 | escalation_3 | escalation_4 | issue_by
    kind: str            # "escalation" | "breach"
    due_at: datetime     # UTC
    banking_day: int


@dataclass(frozen=True)
class ClockPlan:
    presentation_date: date
    place: str
    escalations: tuple[ClockInstant, ...]
    issue_by: ClockInstant
    handoff_target_by: datetime
    issuance_cutoff: datetime

    def firing(self) -> tuple[ClockInstant, ...]:
        """The instants that fire an event: the escalations and the day-5 breach."""
        return (*self.escalations, self.issue_by)

    def clock_rows(self) -> list[tuple[str, datetime]]:
        """Rows for ``wf.clock`` ``(clock_type, due_at)``: the firing instants plus the handoff target (a deadline, not an event)."""
        rows = [(c.name, c.due_at) for c in self.escalations]
        rows.append(("handoff_target", self.handoff_target_by))
        rows.append((self.issue_by.name, self.issue_by.due_at))
        return rows


def compute_clock_plan(cal: BankingCalendar, presentation_date: date, params: ClockParams | None = None) -> ClockPlan:
    params = params or ClockParams()
    escalations = []
    for n in sorted(params.escalation_days):
        d = cal.add_banking_days(presentation_date, n)
        escalations.append(ClockInstant(f"escalation_{n}", "escalation", cal.local_instant(d, params.escalation_time), n))
    issue_day = cal.add_banking_days(presentation_date, params.issue_by_day)
    issue_by = ClockInstant("issue_by", "breach", cal.local_instant(issue_day, params.issue_by_time), params.issue_by_day)
    return ClockPlan(
        presentation_date=presentation_date,
        place=cal.config.place,
        escalations=tuple(escalations),
        issue_by=issue_by,
        handoff_target_by=issue_by.due_at - params.handoff_lead,
        issuance_cutoff=issue_by.due_at - params.issuance_margin,
    )


@dataclass(frozen=True)
class FiredClock:
    clock: ClockInstant
    caught_up: bool

    @property
    def event_type(self) -> str:
        return "breach_fired" if self.clock.kind == "breach" else "escalation_fired"

    def event(self) -> dict[str, Any]:
        return {"event_type": self.event_type, "clock": self.clock.name, "due_at": self.clock.due_at.isoformat(), "caught_up": self.caught_up}


@dataclass(frozen=True)
class CatchUp:
    fired: tuple[FiredClock, ...]
    pending: tuple[ClockInstant, ...]
    supervisor_risk: str            # "high" once the day-5 breach has fired, else "normal"

    @property
    def next_due(self) -> ClockInstant | None:
        return self.pending[0] if self.pending else None


def _validate_now(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(UTC)


def catch_up(plan: ClockPlan, now: datetime) -> CatchUp:
    """On start: fire every instant at or before ``now`` immediately (``caught_up: true``); return the rest as pending, in time order."""
    now = _validate_now(now)
    fired, pending = [], []
    for instant in plan.firing():
        (fired if instant.due_at <= now else pending).append(instant)
    breached = any(c.kind == "breach" for c in fired)
    return CatchUp(
        fired=tuple(FiredClock(c, True) for c in fired),
        pending=tuple(sorted(pending, key=lambda c: c.due_at)),
        supervisor_risk="high" if breached else "normal",
    )


def due_now(plan: ClockPlan, now: datetime, already_fired: Iterable[str] = ()) -> tuple[FiredClock, ...]:
    """Instants that became due after start (a timer woke up): ``caught_up`` is false because they fire on time."""
    now = _validate_now(now)
    done = set(already_fired)
    return tuple(FiredClock(c, False) for c in plan.firing() if c.name not in done and c.due_at <= now)


@dataclass(frozen=True)
class TimerStep:
    fire_at: datetime
    final: bool          # True when ``fire_at`` is the target itself, False when another chained timer is needed


def next_timer(now: datetime, target: datetime, max_span: timedelta = timedelta(days=5)) -> TimerStep:
    """One durable timer toward ``target``, at most ``max_span`` long; chain further timers until ``final``."""
    now, target = _validate_now(now), _validate_now(target)
    if target <= now + max_span:
        return TimerStep(max(target, now), True)
    return TimerStep(now + max_span, False)


def freeze_deadline(match_at: datetime, params: ClockParams | None = None) -> datetime:
    """Freeze clock: 24 hours of absolute time from the potential match. Never paused."""
    return _validate_now(match_at) + (params or ClockParams()).freeze


def eocn_deadline(cal: BankingCalendar, match_at: datetime, params: ClockParams | None = None) -> datetime:
    """EOCN clock: the same local wall time on the 5th working day after the local date of the match. Never paused.

    Working days are banking days; a match on a non-banking day counts from the next banking day."""
    params = params or ClockParams()
    match_at = _validate_now(match_at)
    local = match_at.astimezone(cal.zone)
    due_date = cal.add_banking_days(local.date(), params.eocn_working_days)
    return datetime.combine(due_date, local.timetz().replace(tzinfo=None), tzinfo=cal.zone).astimezone(UTC)


# ------------------------------------------------------------------------------------------------ pre-checks
@dataclass(frozen=True)
class PreCheckFinding:
    code: str
    detail: dict[str, str] = field(default_factory=dict)


def precheck_presentation(
    cal: BankingCalendar,
    *,
    presentation_date: date,
    lc_expiry_date: date,
    shipment_date: date | None = None,
    latest_shipment_date: date | None = None,
    presentation_days: int = 21,
) -> list[PreCheckFinding]:
    """Deterministic date pre-checks from the LC master data (a banking-calendar aid, not a rulebook).

    * ``EXPIRED_CREDIT``: the presentation is after the expiry date, which moves to the next banking day when it falls on a non-banking day;
    * ``LATE_SHIPMENT``: the shipment date is after the latest shipment date;
    * ``LATE_PRESENTATION``: the presentation is more than ``presentation_days`` calendar days after shipment (the last day also moves to the
      next banking day when it is not a banking day).
    """
    findings: list[PreCheckFinding] = []
    effective_expiry = cal.on_or_after_banking_day(lc_expiry_date)
    if presentation_date > effective_expiry:
        findings.append(PreCheckFinding("EXPIRED_CREDIT", {"expiry": lc_expiry_date.isoformat(), "effective_expiry": effective_expiry.isoformat()}))
    if shipment_date is not None:
        if latest_shipment_date is not None and shipment_date > latest_shipment_date:
            findings.append(PreCheckFinding("LATE_SHIPMENT", {"shipment": shipment_date.isoformat(), "latest": latest_shipment_date.isoformat()}))
        last_day = cal.on_or_after_banking_day(shipment_date + timedelta(days=presentation_days))
        if presentation_date > last_day:
            findings.append(PreCheckFinding("LATE_PRESENTATION", {"shipment": shipment_date.isoformat(), "last_day": last_day.isoformat()}))
    return findings
