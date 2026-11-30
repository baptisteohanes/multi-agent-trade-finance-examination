"""SQL of sim-core-banking (schemas ``cbs`` and ``aml``: SELECT, INSERT, UPDATE, DELETE; plus the read-only grants of interfaces section 10.3 and the one added here, see README).

Reads of other schemas: ``apr.approval_token`` (the stored signed tokens; demo shortcut), ``scr.screening_run`` and ``scr.screening_result`` (the run a hold or alert refers
to: new demo shortcut recorded in the change record), ``scr.goods_classification_result`` (support for a dual-use alert), ``dir.*`` (shared reference tables).
Portable SQL only; every function takes the cursor of a transaction opened by the caller.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Mapping

from tfdemo_common.calendar import BankingCalendar, CalendarConfig, ClockParams
from tfdemo_common.appsettings import load_settings
from tfdemo_common.hashing import evidence_hash

from .db import dec, guid, iso, jloads, money, new_id, one, rows, stamp, to_dt

SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2}


# ------------------------------------------------------------------ reference data (dir)
def clock_context(cur: Any) -> tuple[ClockParams, BankingCalendar]:
    settings = load_settings(cur)
    place = settings.get("DEFAULT_PLACE", "Dubai")
    place_row = one(cur, "SELECT place, time_zone, weekend_days, coverage_from, coverage_to FROM dir.calendar_place WHERE place = ?", (place,))
    if place_row is None:
        raise LookupError("CALENDAR_NOT_SEEDED")
    holidays = rows(cur, "SELECT calendar_date, is_banking_day FROM dir.holiday_calendar WHERE place = ?", (place,))
    return ClockParams.from_settings(settings), BankingCalendar(CalendarConfig.from_rows(place_row, holidays))


# ------------------------------------------------------------------ the ledger and the screening run (read only)
def ledger_tokens(cur: Any, presentation_ref: str) -> list[str]:
    """Every stored compact JWS of the presentation, in signing order. ``apr.signer_history`` is never read here."""
    return [str(r["token_jws"]) for r in rows(cur, "SELECT token_jws FROM apr.approval_token WHERE presentation_ref = ? ORDER BY signed_at, token_id", (presentation_ref,))]


def get_run(cur: Any, run_id: str) -> dict[str, Any] | None:
    return one(cur, "SELECT run_id, presentation_ref, status, overall_outcome, value_amount, value_currency FROM scr.screening_run WHERE run_id = ?", (run_id,))


def matched_entities(cur: Any, run_id: str) -> set[str]:
    return {str(r["entity_ref"]) for r in rows(cur, "SELECT entity_ref FROM scr.screening_result WHERE run_id = ? AND entity_ref IS NOT NULL AND outcome <> 'clear'", (run_id,))}


def run_tbml_flags(cur: Any, run_id: str) -> list[dict[str, Any]]:
    row = one(cur, "SELECT tbml_flags_json FROM scr.screening_result WHERE run_id = ? AND entity_ref IS NULL", (run_id,))
    return jloads(row["tbml_flags_json"], []) or [] if row else []


def goods_classes(cur: Any, presentation_ref: str) -> set[str]:
    classes: set[str] = set()
    for r in rows(cur, "SELECT classes_json FROM scr.goods_classification_result WHERE presentation_ref = ?", (presentation_ref,)):
        classes.update(jloads(r["classes_json"], []) or [])
    return classes


# ------------------------------------------------------------------ holds
HOLD_COLUMNS = "hold_id, presentation_ref, screening_run_id, amount, currency, reason_code, placed_by_agent, placed_at, status, released_at, release_token_id"


def hold_digest(hold: Mapping[str, Any]) -> str:
    """The ``evidence_hash`` of a G3 ``hold-release`` token: SHA-256 of the canonical JSON of the hold record's identity fields (no timestamps, so the digest is stable).

    The workflow opens the G3 gate with exactly this value (``GET /cbs/holds`` returns it as ``evidence_hash``)."""
    return evidence_hash({"hold_id": guid(hold["hold_id"]), "presentation_ref": hold["presentation_ref"], "screening_run_id": hold["screening_run_id"],
                          "reason_code": hold["reason_code"], "currency": str(hold["currency"]).strip(), "amount": money(hold["amount"])})


def get_hold(cur: Any, hold_id: str) -> dict[str, Any] | None:
    return one(cur, f"SELECT {HOLD_COLUMNS} FROM cbs.hold WHERE hold_id = ?", (guid(hold_id),))


def holds_of(cur: Any, presentation_ref: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
    sql, params, where = f"SELECT {HOLD_COLUMNS} FROM cbs.hold", [], []
    if presentation_ref:
        where.append("presentation_ref = ?")
        params.append(presentation_ref)
    if status:
        where.append("status = ?")
        params.append(status)
    return rows(cur, sql + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY placed_at, hold_id", tuple(params))


def hold_by_run(cur: Any, presentation_ref: str, run_id: str) -> dict[str, Any] | None:
    return one(cur, f"SELECT {HOLD_COLUMNS} FROM cbs.hold WHERE presentation_ref = ? AND screening_run_id = ?", (presentation_ref, run_id))


def open_hold(cur: Any, presentation_ref: str) -> dict[str, Any] | None:
    found = holds_of(cur, presentation_ref, "open")
    return found[0] if found else None


def insert_hold(cur: Any, *, presentation_ref: str, run_id: str, amount: Any, currency: str, reason_code: str, agent: str, now: datetime, freeze_due: datetime, eocn_due: datetime) -> dict[str, Any]:
    hold_id = new_id()
    cur.execute(f"INSERT INTO cbs.hold ({HOLD_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', NULL, NULL)",
                (hold_id, presentation_ref, run_id, dec(amount), currency, reason_code, agent, stamp(now)))
    for clock_type, due in (("freeze", freeze_due), ("eocn", eocn_due)):
        cur.execute("INSERT INTO cbs.hold_clock (hold_id, clock_type, started_at, due_at, fired_at) VALUES (?, ?, ?, ?, NULL)", (hold_id, clock_type, stamp(now), stamp(due)))
    return get_hold(cur, hold_id) or {}


def clocks_of(cur: Any, hold_id: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT clock_type, started_at, due_at, fired_at FROM cbs.hold_clock WHERE hold_id = ? ORDER BY clock_type", (guid(hold_id),))


def release_hold(cur: Any, hold_id: str, token_id: str, now: datetime) -> bool:
    cur.execute("UPDATE cbs.hold SET status = 'released', released_at = ?, release_token_id = ? WHERE hold_id = ? AND status = 'open'", (stamp(now), guid(token_id), guid(hold_id)))
    return cur.rowcount == 1


def hold_view(hold: Mapping[str, Any], clocks: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    out = {"hold_id": guid(hold["hold_id"]), "presentation_ref": hold["presentation_ref"], "screening_run_id": hold["screening_run_id"], "amount": money(hold["amount"]),
           "currency": str(hold["currency"]).strip(), "reason_code": hold["reason_code"], "placed_by_agent": hold["placed_by_agent"], "placed_at": iso(hold["placed_at"]),
           "status": hold["status"], "released_at": iso(hold["released_at"]), "release_token_id": None if hold["release_token_id"] is None else guid(hold["release_token_id"]),
           "evidence_hash": hold_digest(hold), "clocks": []}
    for c in clocks:
        due = to_dt(c["due_at"])
        item = {"clock_type": c["clock_type"], "started_at": iso(c["started_at"]), "due_at": iso(due), "fired_at": iso(c["fired_at"])}
        if now is not None and due is not None:
            item["seconds_remaining"] = int((due - now).total_seconds())      # negative: overdue (the clocks are never paused)
        out["clocks"].append(item)
    return out


# ------------------------------------------------------------------ AML
def alert_by_key(cur: Any, presentation_ref: str, run_id: str, alert_type: str) -> dict[str, Any] | None:
    return one(cur, "SELECT alert_id, presentation_ref, screening_run_id, alert_type, severity, raised_by_agent, status, raised_at, case_id, rule_ids_json, summary FROM aml.aml_alert "
                    "WHERE presentation_ref = ? AND screening_run_id = ? AND alert_type = ?", (presentation_ref, run_id, alert_type))


def case_for(cur: Any, presentation_ref: str, severity: str, now: datetime) -> str:
    """Find or open the one AML case of the presentation and raise its highest severity when the new alert is more severe."""
    case = one(cur, "SELECT case_id, highest_severity FROM aml.aml_case WHERE presentation_ref = ?", (presentation_ref,))
    if case is None:
        case_id = new_id()
        cur.execute("INSERT INTO aml.aml_case (case_id, presentation_ref, status, highest_severity, opened_at, updated_at) VALUES (?, ?, 'open', ?, ?, ?)",
                    (case_id, presentation_ref, severity, stamp(now), stamp(now)))
        return case_id
    top = severity if SEVERITY_RANK[severity] > SEVERITY_RANK[str(case["highest_severity"])] else str(case["highest_severity"])
    cur.execute("UPDATE aml.aml_case SET highest_severity = ?, updated_at = ? WHERE case_id = ?", (top, stamp(now), guid(case["case_id"])))
    return guid(case["case_id"])


def insert_alert(cur: Any, *, presentation_ref: str, run_id: str, alert_type: str, severity: str, agent: str, case_id: str, rule_ids: list[str], summary: str, now: datetime) -> str:
    alert_id = new_id()
    cur.execute("INSERT INTO aml.aml_alert (alert_id, presentation_ref, screening_run_id, alert_type, severity, raised_by_agent, status, raised_at, case_id, rule_ids_json, summary) "
                "VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)", (alert_id, presentation_ref, run_id, alert_type, severity, agent, stamp(now), case_id, json.dumps(rule_ids), summary))
    return alert_id


def alert_view(a: Mapping[str, Any]) -> dict[str, Any]:
    return {"alert_id": guid(a["alert_id"]), "presentation_ref": a["presentation_ref"], "screening_run_id": a["screening_run_id"], "alert_type": a["alert_type"], "severity": a["severity"],
            "raised_by_agent": a["raised_by_agent"], "status": a["status"], "raised_at": iso(a["raised_at"]), "case_id": None if a["case_id"] is None else guid(a["case_id"]),
            "rule_ids": jloads(a["rule_ids_json"], []), "summary": a["summary"]}


def alerts_of(cur: Any, *, presentation_ref: str | None = None, case_id: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT alert_id, presentation_ref, screening_run_id, alert_type, severity, raised_by_agent, status, raised_at, case_id, rule_ids_json, summary FROM aml.aml_alert"
    where, params = [], []
    if presentation_ref:
        where.append("presentation_ref = ?")
        params.append(presentation_ref)
    if case_id:
        where.append("case_id = ?")
        params.append(guid(case_id))
    return [alert_view(a) for a in rows(cur, sql + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY raised_at, alert_id", tuple(params))]


def cases(cur: Any) -> list[dict[str, Any]]:
    out = []
    for c in rows(cur, "SELECT case_id, presentation_ref, status, highest_severity, opened_at, updated_at FROM aml.aml_case ORDER BY opened_at, case_id"):
        n = one(cur, "SELECT COUNT(*) AS n FROM aml.aml_alert WHERE case_id = ?", (guid(c["case_id"]),))
        out.append({"case_id": guid(c["case_id"]), "presentation_ref": c["presentation_ref"], "status": c["status"], "highest_severity": c["highest_severity"],
                    "opened_at": iso(c["opened_at"]), "updated_at": iso(c["updated_at"]), "alerts": int(n["n"]) if n else 0})
    return out


def case_detail(cur: Any, case_id: str) -> dict[str, Any] | None:
    found = [c for c in cases(cur) if c["case_id"] == guid(case_id)]
    if not found:
        return None
    return {**found[0], "alert_list": alerts_of(cur, case_id=case_id)}
