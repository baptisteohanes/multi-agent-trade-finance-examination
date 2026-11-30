"""Read-only access to the case tables (interfaces section 10.3, row ``workbench``: read-only on ``wf``, ``tf``, ``apr``, ``doc``; owner of ``dir``).

Every statement is a plain ``SELECT`` with an explicit column list taken from :data:`READS` and ``?`` parameters, so the same text runs on SQL Server through pyodbc and, in the unit tests,
on SQLite (schemas attached under their names). No join and no vendor syntax: rows of different tables are combined in Python. ``READS`` is also what the schema test compares with the real
DDL in ``Demo/data/schema`` (a renamed or missing column fails the test, not the demo). The signed JWS and the nonce of an approval token are never selected; no document text is logged here.

The workbench never writes to these tables: decisions go to ``approval-service`` or ``workflow`` and field edits to ``docs-service`` (the only writers).
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from tfdemo_common.appsettings import load_settings
from tfdemo_common.calendar import BankingCalendar, CalendarConfig
from tfdemo_common.fx import FxTable
from tfdemo_common.journal import JournalEntry, JournalWriter, format_at
from tfdemo_common.sql import rows_as_dicts

# table -> the columns this module selects. The schema test checks every entry against Demo/data/schema (base files and ext/ ALTERs).
READS: Mapping[str, tuple[str, ...]] = {
    "wf.presentation": ("presentation_ref", "credit_ref", "presentation_date", "place", "amount", "currency", "scenario_id", "received_at", "issue_by", "handoff_target_by"),
    "wf.workflow_state": ("presentation_ref", "state", "hold_overlay", "stopped_overlay", "manual_queue_overlay", "supervisor_risk", "state_since"),
    "wf.workflow_event": ("event_id", "presentation_ref", "event_type", "occurred_at", "actor", "caught_up", "foundry_run_id", "detail_json"),
    "wf.clock": ("presentation_ref", "clock_type", "due_at", "fired_at", "caught_up"),
    "wf.notice": ("notice_id", "presentation_ref", "kind", "gate", "recipient_role", "subject", "body", "deadline_at", "deep_link", "created_at", "read_at", "recipient_oid"),
    "wf.journal": ("presentation_ref", "seq", "event_type", "actor", "payload_hash", "prev_hash", "entry_hash", "at", "foundry_run_id"),
    "wf.decision_record": ("record_id", "presentation_ref", "record_type", "blob_container", "blob_name", "sha256", "created_at"),
    "wf.finding_decision": ("decision_id", "presentation_ref", "finding_id", "action", "editor_oid", "editor_upn", "reason_code", "edited_text", "decided_at"),
    "tf.agent_proposal": ("presentation_ref", "step_id", "agent_name", "agent_version", "output_json", "post_checks_json", "created_at"),
    "tf.tool_approval_log": ("approval_request_id", "presentation_ref", "step_id", "agent_name", "tool_name", "arguments_sha256", "approved", "reason", "decided_at"),
    "apr.approval_gate": ("gate_id", "presentation_ref", "gate", "opened_at", "evidence_hash", "required_role", "deadline", "status", "closed_at"),
    "apr.v_token_public": ("token_id", "gate_id", "presentation_ref", "gate", "aud", "decision", "approver_oid", "approver_upn", "role", "signed_at"),
    "doc.document": ("document_id", "presentation_ref", "sha256", "declared_type", "language_hint", "content_type", "size_bytes", "page_count", "malware_status", "prompt_shield_status",
                     "layout_status", "intake_source", "created_at", "malware_signature", "shield_detail", "layout_error"),
    "doc.extracted_field": ("extracted_field_id", "presentation_ref", "document_id", "field_id", "page_number", "value_text", "original_text", "translation_text", "bbox_json", "confidence",
                            "reason_codes", "review_status", "reviewed_at", "present", "value_type", "currency", "unit", "calendar", "transliteration"),
    "doc.field_review": ("review_id", "extracted_field_id", "presentation_ref", "reviewer_oid", "reviewer_upn", "action", "reviewed_at"),
    "doc.field_catalogue": ("catalogue_version", "field_id", "document_type", "label"),
    "dir.calendar_place": ("place", "time_zone", "weekend_days", "coverage_from", "coverage_to"),
    "dir.holiday_calendar": ("place", "calendar_date", "is_banking_day"),
    "dir.fx_rate": ("currency", "units_per_usd"),
    "dir.app_setting": ("setting_key", "setting_value"),
}

TERMINAL_STATES = frozenset({"SEALED", "CLOSED_NO_RELEASE"})
ESCALATION_EVENTS = ("escalation_fired", "breach_fired")


def _cols(table: str) -> str:
    return ", ".join(READS[table])


def iso(value: Any) -> str | None:
    """A UTC ISO 8601 instant with millisecond precision (``...Z``) from a pyodbc ``datetime`` (naive, UTC) or a SQLite text. ``None`` stays ``None``."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        return value.isoformat()
    else:
        text = str(value).replace(" ", "T")
        text = text[:-1] + "+00:00" if text.endswith("Z") else text
        parsed = datetime.fromisoformat(text)
    parsed = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S.") + f"{parsed.microsecond // 1000:03d}Z"


def to_datetime(value: Any) -> datetime | None:
    text = iso(value)
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text and "T" in text else None


def to_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _guid(value: Any) -> str | None:
    return None if value is None else str(value).lower()


def _json(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value) if isinstance(value, (str, bytes)) else value
    except ValueError:
        return default


def _num(value: Any) -> Any:
    return str(value) if isinstance(value, Decimal) else value


class Reads:
    """Reads bound to one cursor (one connection per request)."""

    def __init__(self, cursor: Any) -> None:
        self._cur = cursor

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        self._cur.execute(sql, tuple(params))
        return rows_as_dicts(self._cur)

    # ------------------------------------------------------------------ cases
    def cases(self, limit: int = 200, ref: str | None = None) -> list[dict[str, Any]]:
        where, params = ("WHERE presentation_ref = ?", (ref,)) if ref else ("", ())
        pres = self._rows(f"SELECT {_cols('wf.presentation')} FROM wf.presentation {where} ORDER BY received_at DESC", params)
        states = {r["presentation_ref"]: r for r in self._rows(f"SELECT {_cols('wf.workflow_state')} FROM wf.workflow_state {where}", params)}
        out = []
        for p in pres[:limit]:
            s = states.get(p["presentation_ref"], {})
            out.append({
                "presentation_ref": p["presentation_ref"], "credit_ref": p["credit_ref"], "presentation_date": to_date(p["presentation_date"]).isoformat() if p["presentation_date"] else None,
                "place": p["place"], "amount": _num(p["amount"]), "currency": str(p["currency"]).strip(), "scenario_id": p["scenario_id"], "received_at": iso(p["received_at"]),
                "issue_by": iso(p["issue_by"]), "handoff_target_by": iso(p["handoff_target_by"]),
                "state": s.get("state") or "RECEIVED", "hold": bool(s.get("hold_overlay")), "stopped": bool(s.get("stopped_overlay")), "manual_queue": bool(s.get("manual_queue_overlay")),
                "supervisor_risk": s.get("supervisor_risk") or "normal", "state_since": iso(s.get("state_since")),
            })
        return out

    def case(self, ref: str) -> dict[str, Any] | None:
        found = self.cases(1, ref)
        return found[0] if found else None

    def clocks(self, ref: str | None = None) -> list[dict[str, Any]]:
        where, params = ("WHERE presentation_ref = ?", (ref,)) if ref else ("", ())
        rows = self._rows(f"SELECT {_cols('wf.clock')} FROM wf.clock {where} ORDER BY due_at", params)
        return [{"presentation_ref": r["presentation_ref"], "clock_type": r["clock_type"], "due_at": iso(r["due_at"]), "fired_at": iso(r["fired_at"]), "caught_up": None if r["caught_up"] is None else bool(r["caught_up"])} for r in rows]

    def gates(self, ref: str | None = None, *, open_only: bool = False) -> list[dict[str, Any]]:
        conds, params = [], []
        if ref:
            conds.append("presentation_ref = ?")
            params.append(ref)
        if open_only:
            conds.append("status = 'open'")
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        rows = self._rows(f"SELECT {_cols('apr.approval_gate')} FROM apr.approval_gate {where} ORDER BY opened_at", params)
        return [{"gate_id": _guid(r["gate_id"]), "presentation_ref": r["presentation_ref"], "gate": r["gate"], "opened_at": iso(r["opened_at"]), "evidence_hash": str(r["evidence_hash"]).strip(),
                 "required_role": r["required_role"], "deadline": iso(r["deadline"]), "status": r["status"], "closed_at": iso(r["closed_at"])} for r in rows]

    def tokens(self, ref: str) -> list[dict[str, Any]]:
        """Signed decisions of a presentation: who signed which gate with which decision. The compact JWS and the nonce are not selected."""
        rows = self._rows(f"SELECT {_cols('apr.v_token_public')} FROM apr.v_token_public WHERE presentation_ref = ? ORDER BY signed_at", (ref,))
        return [{"token_id": _guid(r["token_id"]), "gate_id": _guid(r["gate_id"]), "gate": r["gate"], "aud": r["aud"], "decision": r["decision"], "approver_oid": _guid(r["approver_oid"]),
                 "approver_upn": r["approver_upn"], "role": r["role"], "signed_at": iso(r["signed_at"])} for r in rows]

    def proposals(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('tf.agent_proposal')} FROM tf.agent_proposal WHERE presentation_ref = ? ORDER BY created_at", (ref,))
        return [{"step_id": r["step_id"], "agent": r["agent_name"], "agent_version": r["agent_version"], "output": _json(r["output_json"], {}), "post_checks": _json(r["post_checks_json"], {}),
                 "created_at": iso(r["created_at"])} for r in rows]

    def finding_decisions(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('wf.finding_decision')} FROM wf.finding_decision WHERE presentation_ref = ? ORDER BY decided_at", (ref,))
        return [{"decision_id": _guid(r["decision_id"]), "finding_id": r["finding_id"], "action": r["action"], "editor_oid": _guid(r["editor_oid"]), "editor_upn": r["editor_upn"],
                 "reason_code": r["reason_code"], "edited_text": r["edited_text"], "decided_at": iso(r["decided_at"])} for r in rows]

    # ------------------------------------------------------------------ documents and fields
    def documents(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('doc.document')} FROM doc.document WHERE presentation_ref = ? ORDER BY created_at", (ref,))
        return [{"document_id": _guid(r["document_id"]), "sha256": str(r["sha256"]).strip(), "declared_type": r["declared_type"], "language_hint": r["language_hint"], "content_type": r["content_type"],
                 "size_bytes": int(r["size_bytes"]), "page_count": r["page_count"], "malware_status": r["malware_status"], "prompt_shield_status": r["prompt_shield_status"],
                 "layout_status": r["layout_status"], "intake_source": r["intake_source"], "created_at": iso(r["created_at"]), "quarantined": r["malware_status"] in ("infected", "error"),
                 "malware_signature": r["malware_signature"], "shield_detail": r["shield_detail"], "layout_error": r["layout_error"]} for r in rows]

    def fields(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('doc.extracted_field')} FROM doc.extracted_field WHERE presentation_ref = ? ORDER BY document_id, page_number, field_id", (ref,))
        labels = {(r["field_id"], r["document_type"]): r["label"] for r in self._rows(f"SELECT {_cols('doc.field_catalogue')} FROM doc.field_catalogue")}
        doc_types = {d["document_id"]: d["declared_type"] for d in self.documents(ref)}
        out = []
        for r in rows:
            doc_id = _guid(r["document_id"])
            bbox = _json(r["bbox_json"])
            out.append({
                "field_row_id": _guid(r["extracted_field_id"]), "document_id": doc_id, "document_type": doc_types.get(doc_id), "field_id": r["field_id"],
                "label": labels.get((r["field_id"], doc_types.get(doc_id)), r["field_id"]), "page": r["page_number"], "present": bool(r["present"]) if r["present"] is not None else True,
                "value": r["value_text"], "original": r["original_text"], "translation": r["translation_text"], "transliteration": r["transliteration"], "value_type": r["value_type"],
                "currency": r["currency"], "unit": r["unit"], "calendar": r["calendar"], "bbox": bbox, "confidence": None if r["confidence"] is None else float(r["confidence"]),
                "reason_codes": [c for c in str(r["reason_codes"] or "").split(",") if c], "review_status": r["review_status"], "reviewed_at": iso(r["reviewed_at"]),
            })
        return out

    def field_labels(self) -> dict[tuple[str, str], str]:
        """Field labels of the catalogue, keyed by (field id, document type); the review screen shows the label next to the field id."""
        return {(r["field_id"], r["document_type"]): r["label"] for r in self._rows(f"SELECT {_cols('doc.field_catalogue')} FROM doc.field_catalogue")}

    def field_reviews(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('doc.field_review')} FROM doc.field_review WHERE presentation_ref = ? ORDER BY reviewed_at", (ref,))
        return [{"review_id": _guid(r["review_id"]), "field_row_id": _guid(r["extracted_field_id"]), "reviewer_oid": _guid(r["reviewer_oid"]), "reviewer_upn": r["reviewer_upn"], "action": r["action"],
                 "reviewed_at": iso(r["reviewed_at"])} for r in rows]

    # ------------------------------------------------------------------ replay
    def events(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('wf.workflow_event')} FROM wf.workflow_event WHERE presentation_ref = ? ORDER BY event_id", (ref,))
        return [{"event_id": int(r["event_id"]), "event_type": r["event_type"], "at": iso(r["occurred_at"]), "actor": r["actor"], "caught_up": None if r["caught_up"] is None else bool(r["caught_up"]),
                 "foundry_run_id": r["foundry_run_id"], "detail": _json(r["detail_json"], {})} for r in rows]

    def escalation_events(self, limit: int = 200) -> list[dict[str, Any]]:
        marks = ", ".join("?" for _ in ESCALATION_EVENTS)
        rows = self._rows(f"SELECT {_cols('wf.workflow_event')} FROM wf.workflow_event WHERE event_type IN ({marks}) ORDER BY event_id DESC", ESCALATION_EVENTS)
        return [{"event_id": int(r["event_id"]), "presentation_ref": r["presentation_ref"], "event_type": r["event_type"], "at": iso(r["occurred_at"]),
                 "caught_up": None if r["caught_up"] is None else bool(r["caught_up"]), "detail": _json(r["detail_json"], {})} for r in rows[:limit]]

    def journal(self, ref: str) -> list[JournalEntry]:
        return JournalWriter().read_chain(self._cur, ref)

    def decision_records(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('wf.decision_record')} FROM wf.decision_record WHERE presentation_ref = ? ORDER BY created_at", (ref,))
        return [{"record_id": _guid(r["record_id"]), "record_type": r["record_type"], "blob_container": r["blob_container"], "blob_name": r["blob_name"], "sha256": str(r["sha256"]).strip(),
                 "created_at": iso(r["created_at"])} for r in rows]

    def tool_approvals(self, ref: str) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('tf.tool_approval_log')} FROM tf.tool_approval_log WHERE presentation_ref = ? ORDER BY decided_at", (ref,))
        return [{"approval_request_id": r["approval_request_id"], "step_id": r["step_id"], "agent": r["agent_name"], "tool": r["tool_name"], "arguments_sha256": str(r["arguments_sha256"]).strip(),
                 "approved": bool(r["approved"]), "reason": r["reason"], "decided_at": iso(r["decided_at"])} for r in rows]

    # ------------------------------------------------------------------ notices
    def notices(self, recipient_oid: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._rows(f"SELECT {_cols('wf.notice')} FROM wf.notice WHERE recipient_oid = ? ORDER BY created_at DESC", (recipient_oid.lower(),))
        return [{"notice_id": _guid(r["notice_id"]), "presentation_ref": r["presentation_ref"], "kind": r["kind"], "gate": r["gate"], "recipient_role": r["recipient_role"], "subject": r["subject"],
                 "body": r["body"], "deadline_at": iso(r["deadline_at"]), "deep_link": r["deep_link"], "created_at": iso(r["created_at"]), "read": r["read_at"] is not None} for r in rows[:limit]]

    # ------------------------------------------------------------------ reference data
    def settings(self) -> dict[str, str]:
        return load_settings(self._cur)

    def fx(self) -> FxTable:
        rows = self._rows(f"SELECT {_cols('dir.fx_rate')} FROM dir.fx_rate")
        return FxTable.from_rows((str(r["currency"]).strip(), str(r["units_per_usd"])) for r in rows) if rows else FxTable.default()

    def calendar(self, place: str) -> BankingCalendar | None:
        places = self._rows(f"SELECT {_cols('dir.calendar_place')} FROM dir.calendar_place WHERE place = ?", (place,))
        if not places:
            return None
        holidays = self._rows(f"SELECT {_cols('dir.holiday_calendar')} FROM dir.holiday_calendar WHERE place = ?", (place,))
        return BankingCalendar(CalendarConfig.from_rows(places[0], holidays))


class CaseRepository:
    """Opens one connection per request and closes it after. ``connect`` is ``SqlConnectionFactory.connect`` in production."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    @contextmanager
    def session(self) -> Iterator[Reads]:
        connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                yield Reads(cursor)
            finally:
                try:
                    cursor.close()
                except Exception:
                    pass
        finally:
            try:
                connection.rollback()        # reads only: end the implicit transaction instead of leaving it open
            except Exception:
                pass
            connection.close()


def journal_rows(entries: Iterable[JournalEntry]) -> list[dict[str, Any]]:
    """The chain as the browser recomputes it: every field of the hash input, the stored ``entry_hash`` and the fixed-width UTC instant that went into the hash."""
    return [{"presentation_ref": e.presentation_ref, "seq": e.seq, "event_type": e.event_type, "actor": e.actor, "payload_hash": e.payload_hash, "prev_hash": e.prev_hash,
             "entry_hash": e.entry_hash, "at": format_at(e.at), "foundry_run_id": e.foundry_run_id} for e in entries]
