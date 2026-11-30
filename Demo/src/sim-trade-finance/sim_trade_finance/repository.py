"""SQL of sim-trade-finance (schema ``tfs``: SELECT, INSERT, UPDATE, DELETE; plus read-only access listed in interfaces section 10.3).

Reads of other schemas: ``apr.approval_token`` (the stored signed tokens; demo shortcut), ``cbs.hold`` (hold status in the approved-case view), ``dir.*`` (shared reference
tables: settings, calendar, synthetic FX). Portable SQL only; every function takes the cursor of a transaction opened by the caller.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Mapping

from tfdemo_common.appsettings import load_settings
from tfdemo_common.calendar import BankingCalendar, CalendarConfig
from tfdemo_common.fx import FxTable

from .db import dec, guid, iso, new_id, one, rows, stamp


# ------------------------------------------------------------------ reference data (dir)
def settings(cur: Any) -> dict[str, str]:
    return load_settings(cur)


def fx_table(cur: Any) -> FxTable:
    return FxTable.from_rows([(str(r["currency"]).strip(), r["units_per_usd"]) for r in rows(cur, "SELECT currency, units_per_usd FROM dir.fx_rate")])


def calendar(cur: Any, place: str) -> BankingCalendar:
    place_row = one(cur, "SELECT place, time_zone, weekend_days, coverage_from, coverage_to FROM dir.calendar_place WHERE place = ?", (place,))
    if place_row is None:
        raise LookupError("CALENDAR_NOT_SEEDED")
    return BankingCalendar(CalendarConfig.from_rows(place_row, rows(cur, "SELECT calendar_date, is_banking_day FROM dir.holiday_calendar WHERE place = ?", (place,))))


# ------------------------------------------------------------------ letters of credit
LC_COLUMNS = ("credit_ref, applicant_name, beneficiary_id, currency, amount, tolerance_plus_pct, tolerance_minus_pct, expiry_date, expiry_place, latest_shipment_date, presentation_days, "
              "product, sharia_clause_flag, field_46a_text, field_47a_text, field_71d_text, version_no, status, issued_at")


def lc(cur: Any, credit_ref: str) -> dict[str, Any] | None:
    return one(cur, f"SELECT {LC_COLUMNS} FROM tfs.lc_master WHERE credit_ref = ?", (credit_ref,))


def amendments(cur: Any, credit_ref: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT amendment_no, effective_date, status, changes_json FROM tfs.lc_amendment WHERE credit_ref = ? ORDER BY amendment_no", (credit_ref,))


def all_credits(cur: Any) -> list[dict[str, Any]]:
    return rows(cur, f"SELECT {LC_COLUMNS} FROM tfs.lc_master ORDER BY credit_ref")


def beneficiary(cur: Any, beneficiary_id: str | None) -> dict[str, Any] | None:
    if not beneficiary_id:
        return None
    return one(cur, "SELECT beneficiary_id, name, account_ref, bank_name, country, verified, bank_bic FROM tfs.beneficiary_record WHERE beneficiary_id = ?", (beneficiary_id,))


# ------------------------------------------------------------------ Murabaha
def contracts(cur: Any, credit_ref: str) -> list[dict[str, Any]]:
    found = rows(cur, "SELECT contract_id, credit_ref, contract_type, customer_name, currency, cost_price, status FROM tfs.contract WHERE credit_ref = ? ORDER BY contract_id", (credit_ref,))
    for c in found:
        c["terms"] = rows(cur, "SELECT term_key, term_value FROM tfs.contract_term WHERE contract_id = ? ORDER BY term_key", (c["contract_id"],))
    return found


def contract(cur: Any, contract_id: str) -> dict[str, Any] | None:
    return one(cur, "SELECT contract_id, credit_ref, contract_type, customer_name, currency, cost_price, status FROM tfs.contract WHERE contract_id = ?", (contract_id,))


def events(cur: Any, contract_id: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT event_id, event_type, occurred_at, actor_label, detail_json FROM tfs.murabaha_event WHERE contract_id = ? ORDER BY occurred_at, event_id", (contract_id,))


# ------------------------------------------------------------------ approved case, gates and holds
def approved_case(cur: Any, presentation_ref: str) -> dict[str, Any] | None:
    return one(cur, "SELECT presentation_ref, credit_ref, beneficiary_id, amount, currency, amount_usd, g4_required, approved_at, settlement_ref, untrusted_instructions_credit, "
                    "untrusted_instructions_presentation FROM tfs.approved_case WHERE presentation_ref = ?", (presentation_ref,))


def insert_approved_case(cur: Any, *, presentation_ref: str, credit_ref: str, beneficiary_id: str, amount: Any, currency: str, amount_usd: Any, g4_required: bool, now: datetime,
                         settlement_ref: str, instructions_credit: str, instructions_presentation: str) -> None:
    cur.execute("INSERT INTO tfs.approved_case (presentation_ref, credit_ref, beneficiary_id, amount, currency, amount_usd, g4_required, approved_at, settlement_ref, "
                "untrusted_instructions_credit, untrusted_instructions_presentation) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (presentation_ref, credit_ref, beneficiary_id, dec(amount), currency, dec(amount_usd), 1 if g4_required else 0, stamp(now), settlement_ref, instructions_credit,
                 instructions_presentation))


def all_approved_cases(cur: Any) -> list[dict[str, Any]]:
    return rows(cur, "SELECT presentation_ref, credit_ref, beneficiary_id, amount, currency, amount_usd, g4_required, approved_at, settlement_ref FROM tfs.approved_case ORDER BY presentation_ref")


def ledger(cur: Any, presentation_ref: str) -> list[dict[str, Any]]:
    """Stored tokens in signing order (``apr.signer_history`` is never read here)."""
    return rows(cur, "SELECT token_id, gate, decision, aud, approver_oid, role, signed_at, token_jws FROM apr.approval_token WHERE presentation_ref = ? ORDER BY signed_at, token_id", (presentation_ref,))


def holds(cur: Any, presentation_ref: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT hold_id, status, release_token_id FROM cbs.hold WHERE presentation_ref = ?", (presentation_ref,))


# ------------------------------------------------------------------ fees
NOT_IN_A_SETTLEMENT_QUOTE = ("refusal_handling",)       # fee types charged on another path (the notice of refusal), never on the quote of a payment: the dataset's fee schedule holds one


def fee_rules(cur: Any, currency: str) -> list[dict[str, Any]]:
    marks = ", ".join("?" for _ in NOT_IN_A_SETTLEMENT_QUOTE)
    return rows(cur, "SELECT fee_rule_id, fee_type, currency, rate_pct, flat_amount, min_amount, max_amount, sharia_basis FROM tfs.fee_rule WHERE active = 1 AND (currency IS NULL OR currency = ?) "
                     f"AND fee_type NOT IN ({marks}) ORDER BY fee_rule_id", (currency, *NOT_IN_A_SETTLEMENT_QUOTE))


def latest_quote(cur: Any, presentation_ref: str) -> dict[str, Any] | None:
    found = rows(cur, "SELECT fee_quote_id, presentation_ref, fee_rule_id, amount, currency, quoted_at, expires_at, quote_sha256, items_json, fee_service_version FROM tfs.fee_quote "
                      "WHERE presentation_ref = ? ORDER BY quoted_at, fee_quote_id", (presentation_ref,))
    return found[-1] if found else None


def insert_quote(cur: Any, *, quote_id: str, presentation_ref: str, rule_id: str | None, amount: Any, currency: str, now: datetime, expires_at: datetime, sha: str, items: list[dict[str, Any]],
                 version: str) -> None:
    cur.execute("INSERT INTO tfs.fee_quote (fee_quote_id, presentation_ref, fee_rule_id, amount, currency, quoted_at, expires_at, quote_sha256, items_json, fee_service_version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (quote_id, presentation_ref, rule_id, dec(amount), currency, stamp(now), stamp(expires_at), sha, json.dumps(items), version))


def all_quotes(cur: Any) -> list[dict[str, Any]]:
    return rows(cur, "SELECT fee_quote_id, presentation_ref, amount, currency, quoted_at, expires_at, fee_service_version FROM tfs.fee_quote ORDER BY quoted_at, fee_quote_id")


# ------------------------------------------------------------------ refusal intake
PKG = "package_id, presentation_ref, body_sha256, g1_token_id, status, received_at"


def package_by_presentation(cur: Any, presentation_ref: str) -> dict[str, Any] | None:
    return one(cur, f"SELECT {PKG} FROM tfs.refusal_package WHERE presentation_ref = ?", (presentation_ref,))


def package(cur: Any, package_id: str) -> dict[str, Any] | None:
    return one(cur, f"SELECT {PKG} FROM tfs.refusal_package WHERE package_id = ?", (package_id,))


def all_packages(cur: Any) -> list[dict[str, Any]]:
    return rows(cur, f"SELECT {PKG} FROM tfs.refusal_package ORDER BY received_at, package_id")


def insert_package(cur: Any, *, package_id: str, presentation_ref: str, body_sha: str, token_id: str, now: datetime) -> None:
    cur.execute("INSERT INTO tfs.refusal_package (package_id, presentation_ref, body_sha256, g1_token_id, status, received_at) VALUES (?, ?, ?, ?, 'received', ?)",
                (package_id, presentation_ref, body_sha, guid(token_id), stamp(now)))


def insert_ack(cur: Any, *, package_id: str, ack_sha: str, issued_at: str | None, bank_ref: str | None, cannot_issue: bool, now: datetime) -> str:
    ack_id = new_id()
    cur.execute("INSERT INTO tfs.refusal_ack (ack_id, package_id, ack_sha256, issued_at, bank_ref, cannot_issue, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ack_id, package_id, ack_sha, issued_at, bank_ref, 1 if cannot_issue else 0, stamp(now)))
    return ack_id


def acks(cur: Any, package_id: str) -> list[dict[str, Any]]:
    return rows(cur, "SELECT ack_id, ack_sha256, issued_at, bank_ref, cannot_issue, recorded_at FROM tfs.refusal_ack WHERE package_id = ? ORDER BY recorded_at, ack_id", (package_id,))


def set_package_status(cur: Any, package_id: str, status: str) -> None:
    cur.execute("UPDATE tfs.refusal_package SET status = ? WHERE package_id = ?", (status, package_id))


def package_view(cur: Any, pkg: Mapping[str, Any]) -> dict[str, Any]:
    """Acknowledgement and issuance status of a package: the receipt acknowledgement (first row) and the issuance record (a later row), if any."""
    log = acks(cur, str(pkg["package_id"]))
    receipt = next((a for a in log if a["issued_at"] is None and not a["cannot_issue"]), None)
    issued = next((a for a in reversed(log) if a["issued_at"] is not None or a["cannot_issue"]), None)
    return {
        "package_id": pkg["package_id"], "presentation_ref": pkg["presentation_ref"], "status": pkg["status"], "received_at": iso(pkg["received_at"]),
        "ack": None if receipt is None else {"ack_id": guid(receipt["ack_id"]), "ack_sha256": str(receipt["ack_sha256"]).strip(), "recorded_at": iso(receipt["recorded_at"])},
        "issuance": None if issued is None else {"issued_at": iso(issued["issued_at"]), "bank_ref": issued["bank_ref"], "cannot_issue": bool(issued["cannot_issue"]), "recorded_at": iso(issued["recorded_at"])},
    }


# ------------------------------------------------------------------ simulator fault state
def fault_calls(cur: Any, key: str) -> int:
    row = one(cur, "SELECT calls_served FROM tfs.sim_fault_state WHERE fault_key = ?", (key,))
    return int(row["calls_served"]) if row else 0


def bump_fault(cur: Any, key: str, now: datetime) -> int:
    row = one(cur, "SELECT calls_served FROM tfs.sim_fault_state WHERE fault_key = ?", (key,))
    if row is None:
        cur.execute("INSERT INTO tfs.sim_fault_state (fault_key, calls_served, updated_at) VALUES (?, 1, ?)", (key, stamp(now)))
        return 1
    cur.execute("UPDATE tfs.sim_fault_state SET calls_served = calls_served + 1, updated_at = ? WHERE fault_key = ?", (stamp(now), key))
    return int(row["calls_served"]) + 1
