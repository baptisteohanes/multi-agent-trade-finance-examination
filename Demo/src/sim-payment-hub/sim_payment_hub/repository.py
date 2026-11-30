"""SQL of sim-payment-hub (schema ``pay``: SELECT, INSERT, UPDATE, DELETE; plus the read-only grants below).

Reads of other schemas (all read-only demo shortcuts, listed in the README and the change record):
* ``apr.approval_token``: the stored signed tokens, to rebuild the signer set; ``apr.signer_history`` is never read;
* ``cbs.hold``: open holds by presentation (interfaces section 10.3);
* ``tfs.approved_case``, ``tfs.lc_master``, ``tfs.beneficiary_record``, ``tfs.fee_quote``: the approved case, the product, the verified beneficiary and the fee quote **(new row, needs a
  grant in the grants file)**;
* ``dir.*``: settings (the G4 limit), the synthetic FX table, the banking calendar.
Portable SQL only; every function takes the cursor of a transaction opened by the caller.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Mapping

from tfdemo_common.appsettings import load_settings
from tfdemo_common.calendar import BankingCalendar, CalendarConfig
from tfdemo_common.fx import FxTable

from .db import dec, guid, iso, iso_date, money, new_id, one, rows, stamp


# ------------------------------------------------------------------ reference data (dir)
def settings(cur: Any) -> dict[str, str]:
    return load_settings(cur)


def fx_table(cur: Any) -> FxTable:
    return FxTable.from_rows([(str(r["currency"]).strip(), r["units_per_usd"]) for r in rows(cur, "SELECT currency, units_per_usd FROM dir.fx_rate")])


def fx_rates(cur: Any) -> list[dict[str, Any]]:
    return [{"currency": str(r["currency"]).strip(), "units_per_usd": f"{dec(r['units_per_usd']):.8f}"} for r in rows(cur, "SELECT currency, units_per_usd FROM dir.fx_rate ORDER BY currency")]


def calendar(cur: Any, place: str) -> BankingCalendar:
    place_row = one(cur, "SELECT place, time_zone, weekend_days, coverage_from, coverage_to FROM dir.calendar_place WHERE place = ?", (place,))
    if place_row is None:
        raise LookupError("CALENDAR_NOT_SEEDED")
    return BankingCalendar(CalendarConfig.from_rows(place_row, rows(cur, "SELECT calendar_date, is_banking_day FROM dir.holiday_calendar WHERE place = ?", (place,))))


# ------------------------------------------------------------------ the case (tfs, cbs, apr: read only)
def approved_case(cur: Any, presentation_ref: str) -> dict[str, Any] | None:
    return one(cur, "SELECT presentation_ref, credit_ref, beneficiary_id, amount, currency, settlement_ref FROM tfs.approved_case WHERE presentation_ref = ?", (presentation_ref,))


def lc(cur: Any, credit_ref: str) -> dict[str, Any] | None:
    return one(cur, "SELECT credit_ref, applicant_name, product FROM tfs.lc_master WHERE credit_ref = ?", (credit_ref,))


def beneficiary(cur: Any, beneficiary_id: str | None) -> dict[str, Any] | None:
    if not beneficiary_id:
        return None
    return one(cur, "SELECT beneficiary_id, name, bank_name, country, verified, bank_bic FROM tfs.beneficiary_record WHERE beneficiary_id = ?", (beneficiary_id,))


def fee_quote(cur: Any, quote_id: str) -> dict[str, Any] | None:
    return one(cur, "SELECT fee_quote_id, presentation_ref, amount, currency, expires_at FROM tfs.fee_quote WHERE fee_quote_id = ?", (quote_id,))


def latest_fee_quote(cur: Any, presentation_ref: str) -> dict[str, Any] | None:
    found = rows(cur, "SELECT fee_quote_id, presentation_ref, amount, currency, quoted_at, expires_at FROM tfs.fee_quote WHERE presentation_ref = ? ORDER BY quoted_at, fee_quote_id", (presentation_ref,))
    return found[-1] if found else None


def holds(cur: Any, presentation_ref: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT hold_id, status, release_token_id FROM cbs.hold WHERE presentation_ref = ?", (presentation_ref,))


def open_hold_count(cur: Any, presentation_ref: str) -> int:
    row = one(cur, "SELECT COUNT(*) AS n FROM cbs.hold WHERE presentation_ref = ? AND status = 'open'", (presentation_ref,))
    return int(row["n"]) if row else 0


def ledger(cur: Any, presentation_ref: str) -> list[dict[str, Any]]:
    """Stored tokens in signing order. ``apr.signer_history`` is never read here."""
    return rows(cur, "SELECT token_id, token_jws, signed_at FROM apr.approval_token WHERE presentation_ref = ? ORDER BY signed_at, token_id", (presentation_ref,))


# ------------------------------------------------------------------ payment instructions
INSTRUCTION_COLUMNS = ("instruction_id, presentation_ref, idempotency_key, amount, currency, amount_usd, g4_required, beneficiary_id, fee_quote_id, instruction_sha256, g4_token_id, "
                       "final_rescreen_run_id, requested_by_agent, status, reason_code, created_at, value_date, request_json, refusal_detail, attempt_no")


def instruction(cur: Any, instruction_id: str) -> dict[str, Any] | None:
    return one(cur, f"SELECT {INSTRUCTION_COLUMNS} FROM pay.payment_instruction WHERE instruction_id = ?", (guid(instruction_id),))


def instructions_of(cur: Any, presentation_ref: str) -> list[dict[str, Any]]:
    return rows(cur, f"SELECT {INSTRUCTION_COLUMNS} FROM pay.payment_instruction WHERE presentation_ref = ? ORDER BY created_at, instruction_id", (presentation_ref,))


def all_instructions(cur: Any) -> list[dict[str, Any]]:
    return rows(cur, f"SELECT {INSTRUCTION_COLUMNS} FROM pay.payment_instruction ORDER BY created_at, instruction_id")


def insert_instruction(cur: Any, *, presentation_ref: str, attempt_no: int, amount: Any, currency: str, amount_usd: Any, g4_required: bool, beneficiary_id: str, fee_quote_id: str | None,
                       instruction_sha: str, g4_token_id: str | None, rescreen_run_id: str | None, agent: str, status: str, reason_code: str | None, detail: str | None, value_date: str | None,
                       request: Mapping[str, Any], now: datetime) -> str:
    instruction_id = new_id()
    cur.execute(f"INSERT INTO pay.payment_instruction ({INSTRUCTION_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (instruction_id, presentation_ref, f"{presentation_ref}:{attempt_no}", dec(amount), currency, dec(amount_usd), 1 if g4_required else 0, beneficiary_id, fee_quote_id, instruction_sha,
                 None if g4_token_id is None else guid(g4_token_id), rescreen_run_id, agent[:32], status, reason_code, stamp(now), value_date, json.dumps(request, sort_keys=True), (detail or "")[:400] or None,
                 attempt_no))
    return instruction_id


def update_instruction(cur: Any, instruction_id: str, *, status: str, reason_code: str | None, detail: str | None, g4_token_id: str | None, rescreen_run_id: str | None, value_date: str | None,
                       amount: Any, currency: str, amount_usd: Any, g4_required: bool) -> bool:
    """Conditional on the current status: a ``released`` instruction is never rewritten (a concurrent manual release or G4 processing that lost the race must not overwrite the winner). One
    statement, so the check and the write are atomic. Returns False when no row changed (already released, or unknown)."""
    cur.execute("UPDATE pay.payment_instruction SET status = ?, reason_code = ?, refusal_detail = ?, g4_token_id = ?, final_rescreen_run_id = ?, value_date = ?, amount = ?, currency = ?, "
                "amount_usd = ?, g4_required = ? WHERE instruction_id = ? AND status <> 'released'",
                (status, reason_code, (detail or "")[:400] or None, None if g4_token_id is None else guid(g4_token_id), rescreen_run_id, value_date, dec(amount), currency, dec(amount_usd),
                 1 if g4_required else 0, guid(instruction_id)))
    return cur.rowcount == 1


def next_attempt(cur: Any, presentation_ref: str) -> int:
    row = one(cur, "SELECT COUNT(*) AS n FROM pay.payment_instruction WHERE presentation_ref = ?", (presentation_ref,))
    return (int(row["n"]) if row else 0) + 1


def nonce_used(cur: Any, nonce: str) -> bool:
    return one(cur, "SELECT nonce FROM pay.used_nonce WHERE nonce = ?", (guid(nonce),)) is not None


# ------------------------------------------------------------------ exception items
def insert_exception(cur: Any, instruction_id: str, presentation_ref: str, reason_code: str, now: datetime) -> str:
    exception_id = new_id()
    cur.execute("INSERT INTO pay.exception_item (exception_id, instruction_id, presentation_ref, reason_code, status, raised_at, resolved_at, resolved_by_oid) VALUES (?, ?, ?, ?, 'open', ?, NULL, NULL)",
                (exception_id, guid(instruction_id), presentation_ref, reason_code, stamp(now)))
    return exception_id


def open_exception(cur: Any, instruction_id: str) -> dict[str, Any] | None:
    return one(cur, "SELECT exception_id, instruction_id, presentation_ref, reason_code, status FROM pay.exception_item WHERE instruction_id = ? AND status = 'open'", (guid(instruction_id),))


def update_exception_reason(cur: Any, exception_id: str, reason_code: str) -> None:
    cur.execute("UPDATE pay.exception_item SET reason_code = ? WHERE exception_id = ?", (reason_code, guid(exception_id)))


def resolve_exception(cur: Any, exception_id: str, oid: str, now: datetime) -> None:
    cur.execute("UPDATE pay.exception_item SET status = 'released', resolved_at = ?, resolved_by_oid = ? WHERE exception_id = ?", (stamp(now), guid(oid), guid(exception_id)))


def exceptions(cur: Any, status: str | None = None) -> list[dict[str, Any]]:
    sql = ("SELECT e.exception_id, e.instruction_id, e.presentation_ref, e.reason_code, e.status, e.raised_at, e.resolved_at, e.resolved_by_oid, p.amount, p.currency, p.refusal_detail, p.attempt_no "
           "FROM pay.exception_item e JOIN pay.payment_instruction p ON p.instruction_id = e.instruction_id")
    params: tuple = ()
    if status:
        sql += " WHERE e.status = ?"
        params = (status,)
    return [{"exception_id": guid(r["exception_id"]), "instruction_id": guid(r["instruction_id"]), "presentation_ref": r["presentation_ref"], "reason_code": r["reason_code"], "status": r["status"],
             "raised_at": iso(r["raised_at"]), "resolved_at": iso(r["resolved_at"]), "resolved_by_oid": None if r["resolved_by_oid"] is None else guid(r["resolved_by_oid"]),
             "amount": money(r["amount"]), "currency": str(r["currency"]).strip(), "detail": r["refusal_detail"], "attempt_no": r["attempt_no"]}
            for r in rows(cur, sql + " ORDER BY e.raised_at, e.exception_id", params)]


# ------------------------------------------------------------------ views
def instruction_view(i: Mapping[str, Any]) -> dict[str, Any]:
    return {"instruction_id": guid(i["instruction_id"]), "presentation_ref": i["presentation_ref"], "attempt_no": i["attempt_no"], "status": i["status"], "reason_code": i["reason_code"],
            "detail": i["refusal_detail"], "amount": money(i["amount"]), "currency": str(i["currency"]).strip(), "amount_usd": money(i["amount_usd"]), "g4_required": bool(i["g4_required"]),
            "beneficiary_id": i["beneficiary_id"], "fee_quote_id": i["fee_quote_id"], "instruction_sha256": str(i["instruction_sha256"]).strip(),
            "g4_token_id": None if i["g4_token_id"] is None else guid(i["g4_token_id"]), "final_rescreen_run_id": i["final_rescreen_run_id"], "requested_by_agent": i["requested_by_agent"],
            "value_date": iso_date(i["value_date"]), "created_at": iso(i["created_at"])}
