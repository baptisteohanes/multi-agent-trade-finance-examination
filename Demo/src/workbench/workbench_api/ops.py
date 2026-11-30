"""Operations views (deadline queue, escalations, KPI), the notice feed, the auditor's read-only replay and the evidence export.

Everything here is a read-only projection of existing tables: it creates no data. Deadlines and counts use the real clock and the banking calendar of the place of presentation (no demo clock).
The replay lists proposals, citations, decisions and clock events in the order they happened; the journal is returned with every field of its hash input so that the browser recomputes the chain
itself, and the server verifies it too (``tfdemo_common.journal.verify_chain``). The auditor's export adds the sealed decision records from the ``evidence`` container (hash-checked) and
the ``SYS-KILLSWITCH`` chain of stop and re-arm actions.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import date, datetime, timezone
from typing import Any, Mapping, Protocol

from tfdemo_common.calendar import CalendarCoverageError
from tfdemo_common.journal import verify_chain
from tfdemo_common.tipping_off import scrub_value

from . import cases, roles as R
from .repository import TERMINAL_STATES, Reads, iso, journal_rows

SYSTEM_REF = "SYS-KILLSWITCH"           # journal chain of stop and re-arm actions (workflow, interfaces section 8)


class EvidenceStore(Protocol):
    def read(self, container: str, blob_name: str) -> bytes | None: ...


class AzureEvidenceStore:
    """Read-only access to the ``evidence`` container (``Storage Blob Data Reader`` for ``id-workbench``; interfaces section 12.2)."""

    def __init__(self, account: str, *, client_id: str | None = None, credential: Any = None, service: Any = None) -> None:
        self._account, self._client_id, self._credential, self._service = account, client_id, credential, service

    def _svc(self) -> Any:
        if self._service is None:
            from azure.storage.blob import BlobServiceClient

            from tfdemo_common.sql import build_credential

            self._service = BlobServiceClient(f"https://{self._account}.blob.core.windows.net", credential=self._credential or build_credential(self._client_id))
        return self._service

    def read(self, container: str, blob_name: str) -> bytes | None:
        try:
            return self._svc().get_blob_client(container, blob_name).download_blob().readall()
        except Exception:
            return None


# ------------------------------------------------------------------ queue, escalations, KPI
def _calendars(db: Reads) -> Any:
    cache: dict[str, Any] = {}

    def get(place: str) -> Any:
        if place not in cache:
            cache[place] = db.calendar(place)
        return cache[place]

    return get


def _banking(calendar: Any, case: Mapping[str, Any], today: date) -> tuple[int | None, int | None]:
    if calendar is None or not case.get("presentation_date"):
        return None, None
    try:
        pday = date.fromisoformat(case["presentation_date"])
        day = calendar.banking_days_since(pday, today)
        left = None
        if case.get("issue_by"):
            due = calendar.local_date(datetime.fromisoformat(case["issue_by"].replace("Z", "+00:00")))
            left = calendar.banking_days_since(today, due) if due >= today else -calendar.banking_days_since(due, today)
        return day, left
    except (CalendarCoverageError, ValueError):
        return None, None


def _next_deadline(case: Mapping[str, Any], clocks: list[Mapping[str, Any]]) -> tuple[str | None, str | None]:
    pending = [c for c in clocks if c["fired_at"] is None and c["clock_type"] != "handoff_target" and c["due_at"]]
    if pending:
        first = min(pending, key=lambda c: c["due_at"])
        return first["due_at"], first["clock_type"]
    return (case["issue_by"], "issue_by") if case.get("issue_by") else (None, None)


def manual_queue_detail(events: list[Mapping[str, Any]]) -> dict[str, Any]:
    """What a person needs to decide on a retry, from the journal entries of the case: why and where the latest failure happened, how many resume requests were made and what became of the last one.
    Entries with a ``stage`` are the resume trail (``resume_requested``, ``resumed``, ``resume_refused``, ``cleared``); the others are the failures themselves. Reasons and areas are fixed codes."""
    entered = [e for e in events if e["event_type"] == "manual_queue_entered" and "stage" not in (e["detail"] or {}) and (e["detail"] or {}).get("reason")]
    trail = [e for e in events if e["event_type"] == "manual_queue_entered" and "stage" in (e["detail"] or {})]
    last = entered[-1] if entered else None
    outcome = next((e for e in reversed(trail) if e["detail"]["stage"] in ("resumed", "resume_refused")), None)
    return {"reason": (last["detail"].get("reason") if last else None), "area": (last["detail"].get("area") if last else None), "entered_at": last["at"] if last else None,
            "resume_requests": sum(1 for e in trail if e["detail"]["stage"] == "resume_requested"),
            "last_resume": None if outcome is None else {"stage": outcome["detail"]["stage"], "reason": outcome["detail"].get("reason"), "area": outcome["detail"].get("area"), "at": outcome["at"]}}


def queue(db: Reads, now: datetime, limit: int = 200) -> dict[str, Any]:
    cases = [c for c in db.cases(limit) if c["state"] not in TERMINAL_STATES]
    clocks: dict[str, list[dict[str, Any]]] = {}
    for c in db.clocks():
        clocks.setdefault(c["presentation_ref"], []).append(c)
    gates: dict[str, list[str]] = {}
    for g in db.gates(open_only=True):
        gates.setdefault(g["presentation_ref"], []).append(g["gate"])
    calendar = _calendars(db)
    rows = []
    for c in cases:
        deadline, kind = _next_deadline(c, clocks.get(c["presentation_ref"], []))
        day, left = _banking(calendar(c["place"]), c, now.date())
        row = {"presentation_ref": c["presentation_ref"], "credit_ref": c["credit_ref"], "state": c["state"], "supervisor_risk": c["supervisor_risk"], "deadline": deadline, "deadline_kind": kind,
               "issue_by": c["issue_by"], "overdue": bool(deadline and deadline < iso(now)), "banking_day": day, "banking_days_to_issue_by": left, "open_gates": sorted(gates.get(c["presentation_ref"], [])),
               "overlays": {"hold": c["hold"], "stopped": c["stopped"], "manual_queue": c["manual_queue"]}}
        if c["manual_queue"]:
            row["manual_queue"] = manual_queue_detail(db.events(c["presentation_ref"]))
        rows.append(row)
    rows.sort(key=lambda r: (r["deadline"] is None, r["deadline"] or ""))
    return {"as_of": iso(now), "count": len(rows), "items": rows}


def escalations(db: Reads, now: datetime, limit: int = 100) -> dict[str, Any]:
    cases = {c["presentation_ref"]: c for c in db.cases(1000)}
    events = [{**e, "state": cases[e["presentation_ref"]]["state"]} for e in db.escalation_events(limit) if e["presentation_ref"] in cases]
    due = []
    for c in db.clocks():
        case = cases.get(c["presentation_ref"])
        if case and case["state"] not in TERMINAL_STATES and c["fired_at"] is None and c["due_at"] and c["due_at"] < iso(now) and c["clock_type"] != "handoff_target":
            due.append({"presentation_ref": c["presentation_ref"], "clock_type": c["clock_type"], "due_at": c["due_at"]})
    return {"as_of": iso(now), "events": events, "overdue_unfired": sorted(due, key=lambda d: d["due_at"])}


def kpi(db: Reads, now: datetime) -> dict[str, Any]:
    cases = db.cases(2000)
    open_cases = [c for c in cases if c["state"] not in TERMINAL_STATES]
    by_state: dict[str, int] = {}
    for c in cases:
        by_state[c["state"]] = by_state.get(c["state"], 0) + 1
    open_gates: dict[str, int] = {}
    for g in db.gates(open_only=True):
        open_gates[g["gate"]] = open_gates.get(g["gate"], 0) + 1
    breached = sum(1 for c in open_cases if c["issue_by"] and c["issue_by"] < iso(now))
    ages = [(now - datetime.fromisoformat(c["received_at"].replace("Z", "+00:00"))).total_seconds() / 86400 for c in open_cases if c["received_at"]]
    return {"as_of": iso(now), "total": len(cases), "open": len(open_cases), "by_state": by_state, "open_gates": open_gates, "past_issue_by": breached,
            "high_risk": sum(1 for c in open_cases if c["supervisor_risk"] == "high"), "on_hold_or_stopped": sum(1 for c in open_cases if c["hold"] or c["stopped"] or c["manual_queue"]),
            "average_age_days": round(sum(ages) / len(ages), 1) if ages else None}


# ------------------------------------------------------------------ notices
def notices(db: Reads, oid: str, roles: set[str], limit: int) -> list[dict[str, Any]]:
    rows = db.notices(oid, limit)
    for n in rows:
        n["deep_link"] = n["deep_link"] if isinstance(n["deep_link"], str) and n["deep_link"].startswith("/") and not n["deep_link"].startswith("//") else None
    if R.RM in roles:                    # the RM never receives a gate notice (S9); whatever a row holds goes through the filter as the last line of defence
        return [scrub_value(n) for n in rows if n["recipient_role"] == R.RM]
    return rows


# ------------------------------------------------------------------ replay and export
def _verification(entries: list[Any]) -> dict[str, Any]:
    v = verify_chain(entries)
    return {"ok": v.ok, "count": v.count, "broken_seq": v.broken_seq, "reason": v.reason}


def replay(db: Reads, ref: str) -> dict[str, Any] | None:
    case = db.case(ref)
    entries = db.journal(ref)
    if case is None and not entries:
        return None
    events, tokens, proposals = db.events(ref), db.tokens(ref), db.proposals(ref)
    decisions, reviews, approvals, clocks = db.finding_decisions(ref), db.field_reviews(ref), db.tool_approvals(ref), db.clocks(ref)
    gates = db.gates(ref)
    links = cases.reopen_links(gates, events)
    timeline: list[dict[str, Any]] = []
    for e in events:
        item = {"at": e["at"], "kind": "event", "title": e["event_type"], "actor": e["actor"], "caught_up": e["caught_up"], "foundry_run_id": e["foundry_run_id"], "detail": e["detail"]}
        link = links.get(str((e["detail"] or {}).get("gate_id") or "").lower()) if e["event_type"] == "gate_opened" else None
        if link is not None:
            item["title"] = f"gate_opened ({link['gate']} re-opened, no. {link['reopen_no']})"
            item["reopen"] = link
        timeline.append(item)
    for p in proposals:
        out = p["output"] or {}
        timeline.append({"at": p["created_at"], "kind": "proposal", "title": f"{p['agent']} proposal", "agent": p["agent"], "agent_version": p["agent_version"], "status": out.get("status"),
                         "citation_check": out.get("citation_check"), "post_checks": p["post_checks"], "output": out})
    for t in tokens:
        timeline.append({"at": t["signed_at"], "kind": "decision", "title": f"{t['gate']} {t['decision']}", "gate": t["gate"], "decision": t["decision"], "approver_upn": t["approver_upn"], "role": t["role"],
                         "audience": t["aud"], "token_id": t["token_id"]})
    for d in decisions:
        timeline.append({"at": d["decided_at"], "kind": "finding_decision", "title": f"finding {d['finding_id']} {d['action']}", "finding_id": d["finding_id"], "action": d["action"],
                         "reason_code": d["reason_code"], "editor_upn": d["editor_upn"]})
    for r in reviews:
        timeline.append({"at": r["reviewed_at"], "kind": "field_review", "title": f"field {r['action']}", "action": r["action"], "reviewer_upn": r["reviewer_upn"], "field_row_id": r["field_row_id"]})
    for a in approvals:
        timeline.append({"at": a["decided_at"], "kind": "tool_approval", "title": f"{a['tool']} {'approved' if a['approved'] else 'refused'}", "agent": a["agent"], "tool": a["tool"], "approved": a["approved"], "reason": a["reason"]})
    timeline.sort(key=lambda i: (i["at"] or "", i["kind"]))
    replaced = {link["previous_gate_id"]: gate_id for gate_id, link in links.items() if link["previous_gate_id"]}
    gate_rows = [{**g, "reopen": links.get(g["gate_id"]), "replaced_by": replaced.get(g["gate_id"])} for g in gates]
    return {"presentation_ref": ref, "case": case, "timeline": timeline, "clocks": clocks, "gates": gate_rows, "journal": journal_rows(entries), "journal_verification": _verification(entries),
            "decision_records": db.decision_records(ref)}


def export_bundle(db: Reads, ref: str, store: EvidenceStore | None, *, exported_by: str, now: datetime) -> dict[str, Any] | None:
    base = replay(db, ref)
    if base is None:
        return None
    records = []
    for rec in base["decision_records"]:
        raw = store.read(rec["blob_container"], rec["blob_name"]) if store is not None else None
        entry = {**rec, "content_available": raw is not None, "sha256_matches": None, "content": None}
        if raw is not None:
            entry["sha256_matches"] = hashlib.sha256(raw).hexdigest() == rec["sha256"]
            if entry["sha256_matches"]:
                try:
                    entry["content"] = json.loads(raw.decode("utf-8"))
                except ValueError:
                    entry["content"] = None
        records.append(entry)
    sys_entries = db.journal(SYSTEM_REF) if ref != SYSTEM_REF else []
    return {"export": {"kind": "case-evidence", "presentation_ref": ref, "generated_at": iso(now), "exported_by_oid": exported_by, "read_only": True},
            **{k: v for k, v in base.items() if k != "decision_records"}, "decision_records": records,
            "killswitch_journal": {"presentation_ref": SYSTEM_REF, "journal": journal_rows(sys_entries), "verification": _verification(sys_entries)}}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
