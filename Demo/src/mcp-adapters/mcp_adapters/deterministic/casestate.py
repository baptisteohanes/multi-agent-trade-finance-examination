"""``get_case_state``: the neutral case summary of the supervisor agent (BR-16).

Built only from the narrow reads of ``CaseStateStore`` (``wf.v_case_state``, ``apr.v_gate_status``, the banking calendar, ``tf.step_lease`` and the finding counts) and the
review count of docs-service; every clock is computed from the calendar the workflow itself uses (``tfdemo_common.calendar``), so a number here equals the one the workflow computed.

What it never carries: screening, hold, alert or AML wording or state (the ``HOLD`` overlay is not reported, and ``state`` is the workflow state name), names of
customers or counterparties, document text, or a person's identity (gates carry the required ROLE only). Gate ``G3`` is reported like any other gate; a caller that
writes about it says "awaiting Compliance decision" and nothing more (its instruction). Every value is a code, a number or an instant.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Mapping, Sequence

from tfdemo_common.calendar import BankingCalendar, CalendarConfig, ClockParams, compute_clock_plan

GATE_ORDER = ("G1", "G2", "HSA", "G3", "G4")
_APPROVED_DECISION_OVERRIDES = {"refer_to_HSA": "referred", "rejected": "rejected"}


def _utc(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        text = str(value).strip().replace(" ", "T")
        dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _iso(value: Any) -> str:
    dt = _utc(value)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z") if dt else ""


def _date(value: Any) -> date:
    return value if isinstance(value, date) and not isinstance(value, datetime) else date.fromisoformat(str(value)[:10])


def calendar_for(place_row: Mapping[str, Any], holiday_rows: Sequence[Mapping[str, Any]]) -> BankingCalendar:
    return BankingCalendar(CalendarConfig.from_rows(place_row, holiday_rows))


def gate_status(row: Mapping[str, Any] | None) -> str:
    """Status vocabulary of the tool from one ``apr.v_gate_status`` row: not opened is ``not_started``, an open gate ``pending``, a signed gate ``approved`` unless its decision refers
    the case (``refer_to_HSA`` is ``referred``) or refuses it (``rejected``); a cancelled or expired gate is ``pending`` again (it has to be re-opened: nobody has decided)."""
    if row is None:
        return "not_started"
    if row["status"] == "signed":
        return _APPROVED_DECISION_OVERRIDES.get(str(row.get("decision") or ""), "approved")
    return "pending"


def build_gates(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One entry per gate. ``applicable`` means the gate has been opened for this presentation (a gate that has not opened is not started and not yet applicable; G1 is always applicable)."""
    latest: dict[str, Mapping[str, Any]] = {}
    for r in sorted(rows, key=lambda r: str(r.get("opened_at") or "")):
        latest[str(r["gate"])] = r                         # the most recently opened gate of a kind is the current one
    out = []
    for gate in GATE_ORDER:
        row = latest.get(gate)
        status = gate_status(row)
        out.append({
            "gate": gate, "applicable": gate == "G1" or row is not None, "status": status,
            "waiting_since": _iso(row["opened_at"]) if row is not None and status == "pending" else "",
            "role": str(row["required_role"]) if row is not None else "",
        })
    return out


def build_steps(rows: Sequence[Mapping[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Agent steps from the leases the workflow wrote: running (open and unexpired), closed, or expired without closing."""
    steps = []
    for r in rows:
        closed, expires = _utc(r.get("closed_at")), _utc(r.get("expires_at"))
        status = "closed" if closed else ("running" if expires and expires > now else "expired")
        steps.append({"agent": str(r["agent_name"]), "status": status, "started_at": _iso(r["opened_at"]), "ended_at": _iso(closed)})
    return steps


def build(
    case: Mapping[str, Any],
    gate_rows: Sequence[Mapping[str, Any]],
    calendar: BankingCalendar,
    params: ClockParams,
    now: datetime,
    step_rows: Sequence[Mapping[str, Any]],
    findings: Mapping[str, int],
    field_reviews_pending: int,
) -> dict[str, Any]:
    now = _utc(now) or datetime.now(timezone.utc)
    day0 = _date(case["presentation_date"])
    today = calendar.local_date(now)
    plan = compute_clock_plan(calendar, day0, params)
    issue_by = _utc(case.get("issue_by")) or plan.issue_by.due_at
    deadline_date = calendar.local_date(issue_by)
    # the escalations the workflow has fired by now (it fires every instant already in the past when it starts, so "due" equals "sent")
    escalations = [{"level": c.banking_day, "sent_at": _iso(c.due_at)} for c in plan.escalations if c.due_at <= now]
    elapsed = max(0, int((now - calendar.local_instant(day0, time(0, 0))) / timedelta(minutes=1)))
    return {
        "state": str(case["state"]),
        "banking_day": calendar.banking_days_since(day0, today),
        "banking_days_left": calendar.banking_days_since(today, deadline_date) if deadline_date > today else 0,
        "deadline_at": _iso(issue_by),
        "escalations": escalations,
        "gates": build_gates(gate_rows),
        "findings": {k: int(findings[k]) for k in ("proposed", "accepted", "edited", "rejected")},
        "field_reviews_pending": int(field_reviews_pending),
        "agent_steps": build_steps(step_rows, now),
        "elapsed_minutes": elapsed,
    }
