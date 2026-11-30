"""Presentation state in SQL (schema ``wf``; writer: workflow). Every state change and every clock event is written WITH its workflow event and its journal entry in one
transaction, so replay never shows a state without its event (interfaces section 16).

Portable SQL (``?`` parameters; instants generated in Python) so the same statements run on SQL Server through pyodbc and, in unit tests, on SQLite.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

from tfdemo_common.appsettings import load_settings
from tfdemo_common.calendar import BankingCalendar, CalendarCoverageError, CalendarConfig, ClockParams, ClockPlan, compute_clock_plan
from tfdemo_common.sql import is_integrity_error, rows_as_dicts

from .db import Db
from .events import EventRecorder

REF = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
CURRENCY = re.compile(r"^[A-Z]{3}$")
STATES = ("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "CLEARED", "RELEASED", "REFUSED", "SEALED", "AWAITING_HSA_RULING", "CLOSED_NO_RELEASE")
OVERLAYS = {"hold": "hold_overlay", "stopped": "stopped_overlay", "manual_queue": "manual_queue_overlay"}
_LOG = logging.getLogger("tf_workflow.clocks")


class StartRefused(Exception):
    """The start request was refused: ``status`` is the HTTP status, ``code`` a stable reason (the SPA and the runner read ``code``)."""

    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(code if not detail else f"{code}: {detail}")
        self.status, self.code, self.detail = status, code, detail


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _parse_dt(value: Any) -> datetime:
    """A UTC instant from pyodbc (naive ``datetime`` in UTC) or SQLite (text)."""
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def validate_start(body: Mapping[str, Any]) -> dict[str, Any]:
    """Mandatory fields of a presentation. A past presentation date is accepted as data (INT-2); a missing mandatory date is a validation error."""
    errors: list[str] = []
    ref = body.get("presentation_ref")
    if not isinstance(ref, str) or not REF.match(ref):
        errors.append("presentation_ref")
    credit = body.get("credit_ref")
    if not isinstance(credit, str) or not 1 <= len(credit) <= 64:
        errors.append("credit_ref")
    pdate = None
    try:
        pdate = date.fromisoformat(str(body.get("presentation_date")))
    except ValueError:
        errors.append("presentation_date")
    try:
        amount = Decimal(str(body.get("amount")))
        if amount <= 0:
            raise InvalidOperation
    except InvalidOperation:
        errors.append("amount")
        amount = Decimal(0)
    currency = body.get("currency")
    if not isinstance(currency, str) or not CURRENCY.match(currency):
        errors.append("currency")
    place = body.get("place") or None
    if place is not None and (not isinstance(place, str) or not 1 <= len(place) <= 64):
        errors.append("place")
    scenario = body.get("scenario_id") or None
    if scenario is not None and (not isinstance(scenario, str) or len(scenario) > 32):
        errors.append("scenario_id")
    oid = body.get("registered_by_oid") or None
    if oid is not None and not re.match(r"^[0-9a-fA-F-]{36}$", str(oid)):
        errors.append("registered_by_oid")
    if errors:
        raise StartRefused(422, "VALIDATION", ",".join(errors))
    return {"presentation_ref": ref, "credit_ref": credit, "presentation_date": pdate, "amount": amount, "currency": currency, "place": place, "scenario_id": scenario, "registered_by_oid": oid}


class PresentationRepo:
    def __init__(self, db: Db, events: EventRecorder, *, clock: Callable[[], datetime] | None = None) -> None:
        self._db = db
        self._events = events
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ start
    def start(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Register a presentation: calendar coverage, presentation row, state RECEIVED, clock rows and the first event, in one transaction.

        Returns what the orchestrator needs (the clock plan as UTC instants). An existing presentation is returned with ``created: False`` so a retried start does not
        write a second chain."""
        data = validate_start(body)
        now = self._clock()
        with self._db.tx() as cur:
            cur.execute("SELECT place, presentation_date FROM wf.presentation WHERE presentation_ref = ?", (data["presentation_ref"],))
            existing = cur.fetchone()
            if existing:
                return {**self._plan_of(cur, data["presentation_ref"]), "created": False, "presentation_ref": data["presentation_ref"], "place": existing[0]}
            settings = load_settings(cur)
            place = data["place"] or settings.get("DEFAULT_PLACE", "Dubai")
            plan = self._compute_plan(cur, place, data["presentation_date"], settings)
            ref = data["presentation_ref"]
            try:
                cur.execute(
                    "INSERT INTO wf.presentation (presentation_ref, credit_ref, presentation_date, place, amount, currency, scenario_id, received_at, issue_by, handoff_target_by, registered_by_oid) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (ref, data["credit_ref"], data["presentation_date"].isoformat(), place, str(data["amount"]), data["currency"], data["scenario_id"], _stamp(now),
                     _stamp(plan.issue_by.due_at), _stamp(plan.handoff_target_by), data["registered_by_oid"]),
                )
            except Exception as exc:
                if is_integrity_error(exc):
                    raise StartRefused(409, "ALREADY_REGISTERED") from None
                raise
            cur.execute("INSERT INTO wf.workflow_state (presentation_ref, state, instance_id, state_since, updated_at) VALUES (?, 'RECEIVED', ?, ?, ?)", (ref, ref, _stamp(now), _stamp(now)))
            for clock_type, due in plan.clock_rows():
                cur.execute("INSERT INTO wf.clock (presentation_ref, clock_type, due_at) VALUES (?, ?, ?)", (ref, clock_type, _stamp(due)))
            self._events.record(cur, ref, "state_changed", detail={"from": "", "to": "RECEIVED", "reason": "registered"})
            return {"created": True, "presentation_ref": ref, "place": place, "presentation_date": data["presentation_date"].isoformat(), **self._plan_dict(plan)}

    def _compute_plan(self, cur: Any, place: str, presentation_date: date, settings: Mapping[str, str]) -> ClockPlan:
        cur.execute("SELECT place, time_zone, weekend_days, coverage_from, coverage_to FROM dir.calendar_place WHERE place = ?", (place,))
        rows = rows_as_dicts(cur)
        if not rows:
            raise StartRefused(422, "UNKNOWN_PLACE", place)
        cur.execute("SELECT calendar_date, is_banking_day FROM dir.holiday_calendar WHERE place = ?", (place,))
        holidays = rows_as_dicts(cur)
        calendar = BankingCalendar(CalendarConfig.from_rows(rows[0], holidays))
        try:
            return compute_clock_plan(calendar, presentation_date, ClockParams.from_settings(settings))
        except CalendarCoverageError as exc:
            raise StartRefused(422, "CALENDAR_COVERAGE", str(exc)) from None

    @staticmethod
    def _plan_dict(plan: ClockPlan) -> dict[str, Any]:
        return {"clocks": [{"name": c.name, "kind": c.kind, "due_at": c.due_at.astimezone(timezone.utc).isoformat(), "banking_day": c.banking_day} for c in plan.firing()]}

    def _plan_of(self, cur: Any, ref: str) -> dict[str, Any]:
        """The clock plan of an existing presentation, from ``wf.clock`` (escalations and the issue-by breach, with their fired flags)."""
        cur.execute("SELECT clock_type, due_at, fired_at FROM wf.clock WHERE presentation_ref = ? AND clock_type <> 'handoff_target' ORDER BY due_at", (ref,))
        clocks = [{"name": r[0], "kind": "breach" if r[0] == "issue_by" else "escalation", "due_at": _parse_dt(r[1]).isoformat(), "fired": r[2] is not None} for r in cur.fetchall()]
        return {"clocks": clocks}

    # ------------------------------------------------------------------ reads
    def status(self, ref: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute(
                "SELECT p.presentation_ref, p.credit_ref, p.presentation_date, p.place, s.state, s.hold_overlay, s.stopped_overlay, s.manual_queue_overlay, s.supervisor_risk, s.state_since, "
                "p.issue_by, p.handoff_target_by FROM wf.presentation p JOIN wf.workflow_state s ON s.presentation_ref = p.presentation_ref WHERE p.presentation_ref = ?", (ref,))
            rows = rows_as_dicts(cur)
            if not rows:
                return None
            row = rows[0]
            cur.execute("SELECT clock_type, due_at, fired_at, caught_up FROM wf.clock WHERE presentation_ref = ? ORDER BY due_at", (ref,))
            clocks = [{"clock": r[0], "due_at": _parse_dt(r[1]).isoformat(), "fired_at": _parse_dt(r[2]).isoformat() if r[2] else None, "caught_up": None if r[3] is None else bool(r[3])} for r in cur.fetchall()]
        return {
            "presentation_ref": row["presentation_ref"], "credit_ref": row["credit_ref"], "presentation_date": str(row["presentation_date"])[:10], "place": row["place"], "state": row["state"],
            "overlays": {"hold": bool(row["hold_overlay"]), "stopped": bool(row["stopped_overlay"]), "manual_queue": bool(row["manual_queue_overlay"])}, "supervisor_risk": row["supervisor_risk"],
            "state_since": _parse_dt(row["state_since"]).isoformat(), "clocks": clocks,
        }

    # ------------------------------------------------------------------ transitions (each with its event and journal entry)
    def transition(self, ref: str, to_state: str, *, reason: str, expect_from: str | None = None, actor: str | None = None, run_id: str | None = None) -> dict[str, Any]:
        if to_state not in STATES:
            raise ValueError(f"unknown state {to_state}")
        with self._db.tx() as cur:
            cur.execute("SELECT state FROM wf.workflow_state WHERE presentation_ref = ?", (ref,))
            row = cur.fetchone()
            if row is None:
                raise KeyError(ref)
            current = row[0]
            if current == to_state:
                return {"state": to_state, "changed": False}               # replayed activity: idempotent, no second event
            if expect_from is not None and current != expect_from:
                raise ValueError(f"state is {current}, expected {expect_from}")
            now = _stamp(self._clock())
            cur.execute("UPDATE wf.workflow_state SET state = ?, state_since = ?, updated_at = ? WHERE presentation_ref = ?", (to_state, now, now, ref))
            self._events.record(cur, ref, "state_changed", actor=actor, foundry_run_id=run_id, detail={"from": current, "to": to_state, "reason": reason})
            return {"state": to_state, "changed": True, "from": current}

    def set_overlay(self, ref: str, overlay: str, on: bool, *, reason: str, event_type: str | None = None, detail: Mapping[str, Any] | None = None) -> bool:
        column = OVERLAYS[overlay]
        with self._db.tx() as cur:
            cur.execute(f"SELECT {column} FROM wf.workflow_state WHERE presentation_ref = ?", (ref,))
            row = cur.fetchone()
            if row is None:
                raise KeyError(ref)
            if bool(row[0]) == on:
                return False
            cur.execute(f"UPDATE wf.workflow_state SET {column} = ?, updated_at = ? WHERE presentation_ref = ?", (int(on), _stamp(self._clock()), ref))
            if event_type:
                self._events.record(cur, ref, event_type, detail={"reason": reason, **(dict(detail) if detail else {})})
            return True

    def record_clock_fired(self, ref: str, clock_type: str, *, caught_up: bool, due_at: datetime) -> dict[str, Any]:
        """An escalation or the day-5 breach fired. Idempotent per clock: a replayed activity records nothing twice. The breach sets supervisor risk ``high`` (WF-1, WF-1b)."""
        breach = clock_type == "issue_by"
        with self._db.tx() as cur:
            cur.execute("SELECT fired_at FROM wf.clock WHERE presentation_ref = ? AND clock_type = ?", (ref, clock_type))
            row = cur.fetchone()
            if row is None:
                cur.execute("SELECT 1 FROM wf.presentation WHERE presentation_ref = ?", (ref,))
                if cur.fetchone() is None:                                   # the case itself was deleted (Reset-Demo, a partial purge): an orphaned orchestration, not a data defect
                    _LOG.warning("clock_case_gone ref=%s clock=%s", ref, clock_type, extra={"event": "clock_case_gone", "presentation_ref": ref, "clock": clock_type})
                    return {"recorded": False, "orphaned": True}
                raise KeyError(f"{ref}/{clock_type}")                        # the case exists but its clock row does not: a real data defect, keep failing loudly
            if row[0] is not None:
                return {"recorded": False}
            now = _stamp(self._clock())
            cur.execute("UPDATE wf.clock SET fired_at = ?, caught_up = ? WHERE presentation_ref = ? AND clock_type = ?", (now, int(caught_up), ref, clock_type))
            if breach:
                cur.execute("UPDATE wf.workflow_state SET supervisor_risk = 'high', updated_at = ? WHERE presentation_ref = ?", (now, ref))
            self._events.record(cur, ref, "breach_fired" if breach else "escalation_fired", caught_up=caught_up,
                                detail={"clock": clock_type, "due_at": due_at.astimezone(timezone.utc).isoformat(), "caught_up": caught_up, **({"supervisor_risk": "high"} if breach else {})})
            return {"recorded": True, "supervisor_risk": "high" if breach else None}
