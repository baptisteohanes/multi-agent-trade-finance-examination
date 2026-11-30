"""Reads of the workflow over stored data (portable SQL: ``?`` parameters, runs on SQL Server through pyodbc and on SQLite in the tests).

Own tables are read directly (``wf``, ``tf``). Everything else comes through the narrow dbo-owned views of ``ext/p07/002`` (credit terms, extracted fields, the screening run behind a hold,
AML alerts, goods classes, Murabaha events and rules, the rulebook index, the approved case, fee quotes) and ``dir`` reference tables: each a labelled demo shortcut (interfaces 10.3).
Nothing here writes.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Mapping

from tfdemo_common.calendar import BankingCalendar, CalendarConfig
from tfdemo_common.sql import rows_as_dicts

from .db import Db
from .rules import TRANSPORT_TYPES, layout_strings


def parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00").replace(" ", "T"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def jloads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value) if isinstance(value, (str, bytes)) else value
    except ValueError:
        return default


class CaseData:
    def __init__(self, db: Db, *, clock: Callable[[], datetime] | None = None) -> None:
        self._db = db
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ------------------------------------------------------------------ the case itself
    def presentation(self, ref: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT p.presentation_ref, p.credit_ref, p.presentation_date, p.place, p.amount, p.currency, p.issue_by, p.handoff_target_by, s.state, s.hold_overlay, s.stopped_overlay, "
                        "s.manual_queue_overlay, s.supervisor_risk FROM wf.presentation p JOIN wf.workflow_state s ON s.presentation_ref = p.presentation_ref WHERE p.presentation_ref = ?", (ref,))
            found = rows_as_dicts(cur)
        if not found:
            return None
        r = found[0]
        return {**r, "amount": Decimal(str(r["amount"])), "currency": str(r["currency"]).strip(), "presentation_date": date.fromisoformat(str(r["presentation_date"])[:10]),
                "issue_by": parse_dt(r["issue_by"]), "handoff_target_by": parse_dt(r["handoff_target_by"])}

    def open_presentations(self) -> list[str]:
        """Presentations whose case is still open (a list change re-screens them)."""
        with self._db.tx() as cur:
            cur.execute("SELECT presentation_ref FROM wf.workflow_state WHERE state IN ('UNDER_EXAMINATION','AWAITING_DECISIONS','AWAITING_HSA_RULING','CLEARED') ORDER BY presentation_ref")
            return [r[0] for r in cur.fetchall()]

    def settings(self) -> dict[str, str]:
        with self._db.tx() as cur:
            cur.execute("SELECT setting_key, setting_value FROM dir.app_setting")
            return {str(k): str(v) for k, v in cur.fetchall()}

    def calendar(self, place: str) -> BankingCalendar:
        with self._db.tx() as cur:
            cur.execute("SELECT place, time_zone, weekend_days, coverage_from, coverage_to FROM dir.calendar_place WHERE place = ?", (place,))
            place_rows = rows_as_dicts(cur)
            cur.execute("SELECT calendar_date, is_banking_day FROM dir.holiday_calendar WHERE place = ?", (place,))
            holidays = rows_as_dicts(cur)
        if not place_rows:
            raise LookupError(f"unknown place {place}")
        return BankingCalendar(CalendarConfig.from_rows(place_rows[0], holidays))

    def fx_rows(self) -> list[tuple[str, Decimal]]:
        with self._db.tx() as cur:
            cur.execute("SELECT currency, units_per_usd FROM dir.fx_rate")
            return [(str(c), Decimal(str(r))) for c, r in cur.fetchall()]

    # ------------------------------------------------------------------ credit and extraction (views)
    def credit_terms(self, credit_ref: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT credit_ref, currency, amount, tolerance_plus_pct, tolerance_minus_pct, expiry_date, latest_shipment_date, presentation_days, product, sharia_clause_flag, "
                        "field_46a_text, field_47a_text, status, field_71d_text FROM wf.v_credit_terms WHERE credit_ref = ?", (credit_ref,))
            found = rows_as_dicts(cur)
        return found[0] if found else None

    def fields(self, ref: str) -> list[dict[str, Any]]:
        """The accepted extraction's fields with their reviewed values (the latest submission wins per document and field)."""
        with self._db.tx() as cur:
            cur.execute("SELECT document_id, declared_type, field_id, page_number, value_text, original_text, translation_text, review_status, submitted_at FROM wf.v_extracted_field "
                        "WHERE presentation_ref = ? AND extraction_status = 'accepted' ORDER BY submitted_at", (ref,))
            found = rows_as_dicts(cur)
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for r in found:
            if r["review_status"] == "rejected":
                latest.pop((str(r["document_id"]).lower(), r["field_id"]), None)
                continue
            latest[(str(r["document_id"]).lower(), r["field_id"])] = {**r, "document_id": str(r["document_id"]).lower()}
        return list(latest.values())

    def transport_documents(self, fields: list[Mapping[str, Any]]) -> int:
        return len({f["document_id"] for f in fields if f["declared_type"] in TRANSPORT_TYPES})

    def layout_texts(self, ref: str) -> dict[str, list[str]]:
        with self._db.tx() as cur:
            cur.execute("SELECT document_id, layout_json FROM wf.v_layout_page WHERE presentation_ref = ?", (ref,))
            found = cur.fetchall()
        out: dict[str, list[str]] = {}
        for doc, layout in found:
            out.setdefault(str(doc).lower(), []).extend(layout_strings(layout))
        return out

    # ------------------------------------------------------------------ proposals and decisions
    def proposal(self, ref: str, agent: str) -> dict[str, Any] | None:
        """The newest saved proposal of an agent for the presentation (the model's output after the post-checks, with its versions and usage)."""
        with self._db.tx() as cur:
            cur.execute("SELECT step_id, agent_version, instructions_sha256, output_json, post_checks_json, input_tokens, cached_input_tokens, output_tokens, created_at FROM tf.agent_proposal "
                        "WHERE presentation_ref = ? AND agent_name = ? ORDER BY created_at DESC, step_id DESC", (ref, agent))
            found = rows_as_dicts(cur)
        if not found:
            return None
        r = found[0]
        return {**r, "output": jloads(r["output_json"], {}), "post_checks": jloads(r["post_checks_json"], {})}

    def proposals(self, ref: str) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            cur.execute("SELECT step_id, agent_name, agent_version, instructions_sha256, output_json, post_checks_json, input_tokens, cached_input_tokens, output_tokens, created_at FROM tf.agent_proposal "
                        "WHERE presentation_ref = ? ORDER BY created_at, step_id", (ref,))
            found = rows_as_dicts(cur)
        return [{**r, "output": jloads(r["output_json"], {}), "post_checks": jloads(r["post_checks_json"], {})} for r in found]

    def finding_decisions(self, ref: str) -> dict[str, dict[str, Any]]:
        """The latest decision per finding."""
        with self._db.tx() as cur:
            cur.execute("SELECT decision_id, finding_id, action, editor_oid, editor_upn, reason_code, edited_text, decided_at FROM wf.finding_decision WHERE presentation_ref = ? ORDER BY decided_at, decision_id", (ref,))
            found = rows_as_dicts(cur)
        out: dict[str, dict[str, Any]] = {}
        for r in found:
            out[str(r["finding_id"])] = {**r, "editor_oid": str(r["editor_oid"]).lower()}
        return out

    def editor_oids(self, ref: str) -> list[str]:
        with self._db.tx() as cur:
            cur.execute("SELECT editor_oid FROM wf.finding_decision WHERE presentation_ref = ? AND action = 'edit'", (ref,))
            return sorted({str(r[0]).lower() for r in cur.fetchall()})

    def finding_edit_oids(self, ref: str, finding_id: str) -> list[str]:
        """Everyone who ever edited this finding (any ``edit`` row, not only the latest decision), lower-cased oids."""
        with self._db.tx() as cur:
            cur.execute("SELECT editor_oid FROM wf.finding_decision WHERE presentation_ref = ? AND finding_id = ? AND action = 'edit'", (ref, finding_id))
            return sorted({str(r[0]).lower() for r in cur.fetchall()})

    # ------------------------------------------------------------------ rulebook, Murabaha (views)
    def latest_snapshot(self, corpus: str) -> str | None:
        with self._db.tx() as cur:
            cur.execute("SELECT snapshot_id FROM wf.v_rulebook_passage WHERE corpus = ?", (corpus,))
            ids = sorted({str(r[0]) for r in cur.fetchall()})
        return ids[-1] if ids else None

    def passages(self, snapshot_id: str | None) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            if snapshot_id:
                cur.execute("SELECT snapshot_id, passage_id, corpus, source, clause FROM wf.v_rulebook_passage WHERE snapshot_id = ?", (snapshot_id,))
            else:
                cur.execute("SELECT snapshot_id, passage_id, corpus, source, clause FROM wf.v_rulebook_passage")
            return rows_as_dicts(cur)

    def murabaha_events(self, credit_ref: str) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            cur.execute("SELECT event_type, occurred_at FROM wf.v_murabaha_event WHERE credit_ref = ?", (credit_ref,))
            return [{"event_type": r[0], "occurred_at": parse_dt(r[1])} for r in cur.fetchall()]

    def murabaha_rules(self) -> list[dict[str, Any]]:
        with self._db.tx() as cur:
            cur.execute("SELECT rule_id, version_no, rule_json FROM wf.v_murabaha_rule WHERE active = 1 ORDER BY rule_id")
            return rows_as_dicts(cur)

    # ------------------------------------------------------------------ screening, AML, goods (views)
    def screening_run(self, run_id: str) -> dict[str, Any] | None:
        """The stored run in the shape the post-checks and approval policies read: ``{run_id, presentation_ref, status, results[{entity_ref, result}], tbml{flags}}``."""
        with self._db.tx() as cur:
            cur.execute("SELECT run_id, presentation_ref, status, overall_outcome, entity_ref, outcome, tbml_flags_json, explain_json FROM wf.v_screening_result WHERE run_id = ?", (str(run_id),))
            found = rows_as_dicts(cur)
        if not found:
            return None
        results, flags = [], []
        for r in found:
            if r["entity_ref"] is None:
                if r["tbml_flags_json"]:                                   # the run's own row (no entity) carries the TBML flags
                    flags = jloads(r["tbml_flags_json"], []) or []
                continue
            explain = jloads(r["explain_json"], {}) or {}
            outcome = str(r["outcome"])
            results.append({"entity_ref": str(r["entity_ref"]), "result": "no_match" if outcome == "clear" else ("confirmed_match" if explain.get("confirmed") else "potential_match")})
        head = found[0]
        return {"run_id": head["run_id"], "presentation_ref": head["presentation_ref"], "status": "complete" if head["status"] == "completed" else "pending", "overall_outcome": head["overall_outcome"],
                "results": results, "tbml": {"flags": [{"rule_id": f.get("rule_id"), "result": f.get("result")} for f in flags]}}

    def alert_exists(self, ref: str, run_id: str, alert_type: str) -> bool:
        with self._db.tx() as cur:
            cur.execute("SELECT 1 FROM wf.v_aml_alert WHERE presentation_ref = ? AND screening_run_id = ? AND alert_type = ?", (ref, str(run_id), str(alert_type)))
            return cur.fetchone() is not None

    def goods_with_class(self, ref: str, classification: str) -> bool:
        with self._db.tx() as cur:
            cur.execute("SELECT 1 FROM wf.v_goods_class WHERE presentation_ref = ? AND classification = ?", (ref, classification))
            return cur.fetchone() is not None

    # ------------------------------------------------------------------ approved case, fee quote (views)
    def approved_case_row(self, ref: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT presentation_ref, credit_ref, beneficiary_id, amount, currency, amount_usd, g4_required, settlement_ref, bank_bic FROM wf.v_approved_case WHERE presentation_ref = ?", (ref,))
            found = rows_as_dicts(cur)
        return found[0] if found else None

    def fee_quote_row(self, quote_id: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT fee_quote_id, presentation_ref, amount, currency, expires_at FROM wf.v_fee_quote WHERE fee_quote_id = ?", (str(quote_id),))
            found = rows_as_dicts(cur)
        return {**found[0], "expires_at": parse_dt(found[0]["expires_at"])} if found else None

    def latest_fee_quote(self, ref: str) -> dict[str, Any] | None:
        with self._db.tx() as cur:
            cur.execute("SELECT fee_quote_id, presentation_ref, amount, currency, quoted_at, expires_at FROM wf.v_fee_quote WHERE presentation_ref = ? ORDER BY quoted_at DESC, fee_quote_id DESC", (ref,))
            found = rows_as_dicts(cur)
        return {**found[0], "expires_at": parse_dt(found[0]["expires_at"])} if found else None

    def now(self) -> datetime:
        return self._clock()
