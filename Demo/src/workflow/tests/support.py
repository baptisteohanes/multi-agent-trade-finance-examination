"""Test doubles for the workflow app. Fakes live here only: no production code path contains one.

* ``Sqlite``: in-memory SQLite with the ``wf``, ``tf``, ``dir`` tables (same names and columns as the and ext/p07 schema files; the schema prefix is stripped by the cursor
  wrapper) so the repositories' portable SQL and the journal writer run for real.
* ``FakeDocs``, ``FakeGateway``, ``FakeApim``: the other side of the service boundaries.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

NOW = 1_800_000_000.0
TENANT = str(uuid.uuid4())
PLATFORM_CLIENT = str(uuid.uuid4())
WORKBENCH_CLIENT = str(uuid.uuid4())
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def app_token(role: str = "Svc.Workbench", aud: str | None = None) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": aud or PLATFORM_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "idtyp": "app", "azp": str(uuid.uuid4())}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def user_token(role: str = "ModelOwner", *, auth_age: float | None = 10, oid: str | None = None, aud: str | None = None, app_only: bool = False) -> str:
    claims: dict[str, Any] = {"iss": ISSUER, "tid": TENANT, "aud": aud or WORKBENCH_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": oid or str(uuid.uuid4()),
                              "roles": [role], "ver": "2.0"}
    if app_only:
        claims.update(idtyp="app", azp=str(uuid.uuid4()))
    else:
        claims.update(scp="access_as_user", preferred_username="demo.user@example.test")
        if auth_age is not None:
            claims["auth_time"] = int(NOW - auth_age)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def headers(role: str = "Svc.Workbench", assertion: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {app_token(role)}"}
    if assertion:
        h["X-TF-User-Assertion"] = assertion
    return h


DDL = """
CREATE TABLE presentation (presentation_ref TEXT PRIMARY KEY, credit_ref TEXT NOT NULL, presentation_date TEXT NOT NULL, place TEXT NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL,
  scenario_id TEXT, received_at TEXT, issue_by TEXT, handoff_target_by TEXT, registered_by_oid TEXT);
CREATE TABLE workflow_state (presentation_ref TEXT PRIMARY KEY, state TEXT NOT NULL, hold_overlay INTEGER NOT NULL DEFAULT 0, stopped_overlay INTEGER NOT NULL DEFAULT 0,
  manual_queue_overlay INTEGER NOT NULL DEFAULT 0, supervisor_risk TEXT NOT NULL DEFAULT 'normal', instance_id TEXT, state_since TEXT, updated_at TEXT);
CREATE TABLE workflow_event (event_id INTEGER PRIMARY KEY AUTOINCREMENT, presentation_ref TEXT NOT NULL, event_type TEXT NOT NULL, occurred_at TEXT, actor TEXT NOT NULL, caught_up INTEGER,
  foundry_run_id TEXT, detail_json TEXT);
CREATE TABLE clock (presentation_ref TEXT NOT NULL, clock_type TEXT NOT NULL, due_at TEXT NOT NULL, fired_at TEXT, caught_up INTEGER, PRIMARY KEY (presentation_ref, clock_type));
CREATE TABLE journal (presentation_ref TEXT NOT NULL, seq INTEGER NOT NULL, event_type TEXT NOT NULL, actor TEXT NOT NULL, payload_hash TEXT NOT NULL, prev_hash TEXT NOT NULL,
  entry_hash TEXT NOT NULL UNIQUE, at TEXT NOT NULL, foundry_run_id TEXT, PRIMARY KEY (presentation_ref, seq));
CREATE TABLE app_setting (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL);
CREATE TABLE calendar_place (place TEXT PRIMARY KEY, time_zone TEXT NOT NULL, weekend_days TEXT NOT NULL, coverage_from TEXT, coverage_to TEXT);
CREATE TABLE holiday_calendar (place TEXT NOT NULL, calendar_date TEXT NOT NULL, name TEXT, is_banking_day INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (place, calendar_date));
CREATE TABLE step_lease (presentation_ref TEXT NOT NULL, step_id TEXT NOT NULL, agent_name TEXT NOT NULL, agent_version TEXT NOT NULL, corpus_snapshot TEXT, thresholds_version TEXT, mode TEXT NOT NULL,
  opened_at TEXT NOT NULL, expires_at TEXT NOT NULL, closed_at TEXT, PRIMARY KEY (presentation_ref, step_id, agent_name));
CREATE TABLE agent_conversation (presentation_ref TEXT NOT NULL, step_id TEXT NOT NULL, agent_name TEXT NOT NULL, conversation_id TEXT NOT NULL, created_at TEXT NOT NULL, deleted_at TEXT,
  PRIMARY KEY (presentation_ref, step_id, agent_name));
CREATE TABLE tool_approval_log (approval_request_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, step_id TEXT NOT NULL, agent_name TEXT NOT NULL, tool_name TEXT NOT NULL,
  arguments_sha256 TEXT NOT NULL, approved INTEGER NOT NULL, reason TEXT NOT NULL, decided_at TEXT NOT NULL);
CREATE TABLE agent_proposal (presentation_ref TEXT NOT NULL, step_id TEXT NOT NULL, agent_name TEXT NOT NULL, agent_version TEXT NOT NULL, instructions_sha256 TEXT NOT NULL, output_json TEXT NOT NULL,
  post_checks_json TEXT NOT NULL, input_tokens INTEGER, cached_input_tokens INTEGER, output_tokens INTEGER, created_at TEXT NOT NULL, PRIMARY KEY (presentation_ref, step_id, agent_name));
CREATE TABLE agent_switch (agent_name TEXT PRIMARY KEY, enabled INTEGER NOT NULL, changed_by TEXT NOT NULL, changed_at TEXT NOT NULL, reason TEXT NOT NULL);
"""

_PREFIX = re.compile(r"\b(wf|tf|dir|apr)\.(?=[a-z_]+)")


class _Conn:
    def __init__(self, raw: sqlite3.Connection, lock: threading.RLock) -> None:
        self._raw, self._lock = raw, lock

    def cursor(self) -> "_Cursor":
        return _Cursor(self._raw.cursor())

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        pass


class _Cursor:
    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._cur = cur

    def execute(self, sql: str, params: Any = ()) -> "_Cursor":
        self._cur.execute(_PREFIX.sub("", sql), tuple(params))
        return self

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> Any:
        return self._cur.fetchall()

    def close(self) -> None:
        self._cur.close()

    @property
    def description(self) -> Any:
        return self._cur.description

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


class Sqlite:
    def __init__(self) -> None:
        self.raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.raw.executescript(DDL)
        self._lock = threading.RLock()
        self.seed()

    def connect(self) -> _Conn:
        return _Conn(self.raw, self._lock)

    def q(self, sql: str, params: Any = ()) -> list[tuple]:
        return self.raw.execute(sql, params).fetchall()

    def seed(self, *, coverage: tuple[str, str] = ("2026-01-01", "2027-12-31"), holidays: tuple[str, ...] = ()) -> None:
        r = self.raw
        for k, v in (("DEFAULT_PLACE", "Dubai"), ("ESCALATION_BANKING_DAYS", "2,3,4"), ("ESCALATION_LOCAL_TIME", "09:00"), ("ISSUE_BY_BANKING_DAY", "5"),
                     ("ISSUE_BY_LOCAL_TIME", "17:00"), ("HANDOFF_LEAD_HOURS", "4"), ("TIMER_CHAIN_MAX_DAYS", "5"), ("G4_LIMIT_USD", "100000")):
            r.execute("INSERT OR REPLACE INTO app_setting VALUES (?, ?)", (k, v))
        for c, rate in (("USD", "1"), ("AED", "3.6725"), ("EUR", "0.92")):
            r.execute("INSERT OR REPLACE INTO fx_rate VALUES (?, ?)", (c, rate))
        r.execute("INSERT OR REPLACE INTO calendar_place VALUES ('Dubai', 'Asia/Dubai', 'SAT,SUN', ?, ?)", coverage)
        r.execute("DELETE FROM holiday_calendar")
        for h in holidays:
            r.execute("INSERT INTO holiday_calendar VALUES ('Dubai', ?, 'holiday', 0)", (h,))
        for agent in ("extraction", "examination", "sharia", "screening", "release", "supervisor"):
            r.execute("INSERT OR REPLACE INTO agent_switch VALUES (?, 1, 'schema', '2026-01-01 00:00:00.000000', 'initial')", (agent,))
        r.commit()


class FakeDocs:
    def __init__(self) -> None:
        self.analysed: list[str] = []
        self.analyse_result: dict[str, Any] = {"presentation_ref": "", "complete": True, "route_to_examiner": [], "documents": [doc("11111111-0000-4000-8000-000000000001")]}
        self.analyse_error: Exception | None = None
        self.saved: set[tuple[str, str, str]] = set()
        self.saved_error: Exception | None = None                  # raised by extraction_saved (a docs-service refusal or fault)
        self.saved_calls: list[tuple[str, str, str]] = []
        self.rules: list[dict[str, Any]] = []

    def analyse(self, ref: str) -> dict[str, Any]:
        self.analysed.append(ref)
        if self.analyse_error:
            raise self.analyse_error
        return {**self.analyse_result, "presentation_ref": ref}

    def field_rules(self, ref: str) -> list[dict[str, Any]]:
        return self.rules

    def extraction_saved(self, ref: str, document_id: str, extraction_result_id: str) -> bool:
        self.saved_calls.append((ref, document_id, extraction_result_id))
        if self.saved_error:
            raise self.saved_error
        return (ref, document_id, extraction_result_id) in self.saved


def doc(document_id: str, *, malware: str = "clean", shields: str = "clean", layout: str = "ready", declared: str = "commercial_invoice") -> dict[str, Any]:
    return {"document_id": document_id, "declared_type": declared, "sha256": "a" * 64, "page_count": 2, "malware_scan": malware, "prompt_shields": shields, "layout_status": layout,
            "layout_cache_hit": False, "note": ""}


def sdk_response(*, output: list[Any], status: str = "completed", text: str = "", rid: str = "resp_1", usage: Any = None, agent_version: str | None = None) -> Any:
    ns = SimpleNamespace(id=rid, output=output, status=status, output_text=text, usage=usage)
    if agent_version:
        ns.agent = SimpleNamespace(version=agent_version)
    return ns


def approval_request(rid: str, name: str, arguments: str) -> Any:
    return SimpleNamespace(type="mcp_approval_request", id=rid, name=name, arguments=arguments)


def message() -> Any:
    return SimpleNamespace(type="message")


class FakeGateway:
    """Scripted Foundry: each ``create_response`` pops the next scripted response (or raises it)."""

    def __init__(self, responses: list[Any] | None = None) -> None:
        self.responses = list(responses or [])
        self.conversations: list[str] = []
        self.deleted: list[tuple[str, str]] = []
        self.calls: list[dict[str, Any]] = []

    def create_conversation(self, agent_short: str) -> str:
        cid = f"conv_{len(self.conversations) + 1}"
        self.conversations.append(cid)
        return cid

    def create_response(self, agent_short: str, conversation_id: str, items: list[dict[str, Any]], agent_reference: dict[str, Any], *, max_output_tokens: int | None = None,
                        volume_cap_tokens: int | None = None) -> Any:
        self.calls.append({"agent": agent_short, "conversation": conversation_id, "items": items, "agent_reference": agent_reference, "max_output_tokens": max_output_tokens,
                           "volume_cap_tokens": volume_cap_tokens})
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    def delete_conversation(self, agent_short: str, conversation_id: str) -> None:
        self.deleted.append((agent_short, conversation_id))


class FakeApim:
    """The APIM named values behind ARM. ``lag`` makes a GET return the old value that many times after a PUT (the asynchronous write of G0 D22)."""

    def __init__(self, db: Sqlite | None = None, *, lag: int = 0, never_confirm: bool = False) -> None:
        self.values = {a: "running" for a in ("extraction", "examination", "sharia", "screening", "release", "supervisor")}
        self.calls: list[tuple[str, str, Any]] = []
        self.layer1_at_put: dict[str, Any] = {}
        self._pending: dict[str, tuple[str, int]] = {}
        self.db, self.lag, self.never = db, lag, never_confirm
        self.put_errors: list[Exception | None] = []        # consumed one per PUT (``None`` = succeed); empty = always succeed
        self.get_errors: list[Exception | None] = []

    def put(self, agent: str, value: str) -> None:
        self.calls.append(("PUT", agent, value))
        if self.put_errors:
            error = self.put_errors.pop(0)
            if error is not None:
                raise error
        if self.db is not None:
            self.layer1_at_put[value] = self.db.q("SELECT enabled FROM agent_switch WHERE agent_name = ?", (agent,))[0][0]
        if not self.never:
            self._pending[agent] = (value, self.lag)

    def get(self, agent: str) -> str | None:
        self.calls.append(("GET", agent, None))
        if self.get_errors:
            error = self.get_errors.pop(0)
            if error is not None:
                raise error
        if agent in self._pending:
            value, remaining = self._pending[agent]
            if remaining <= 0:
                self.values[agent] = value
                del self._pending[agent]
            else:
                self._pending[agent] = (value, remaining - 1)
        return self.values[agent]


def fixed_clock(at: datetime) -> Callable[[], datetime]:
    return lambda: at


# ---------------------------------------------------------------------------------------------- the state machine's tables (the implementation-T03/T04): own tables, the token ledger and the narrow views as plain tables
EXTRA_DDL = """
CREATE TABLE approval_gate (gate_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, opened_at TEXT NOT NULL, evidence_hash TEXT NOT NULL, required_role TEXT NOT NULL,
  deadline TEXT, status TEXT NOT NULL DEFAULT 'open', closed_at TEXT, allowed_decisions TEXT);
CREATE UNIQUE INDEX uq_open ON approval_gate (presentation_ref, gate) WHERE status = 'open';
CREATE TABLE approval_token (token_id TEXT PRIMARY KEY, gate_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, aud TEXT NOT NULL, decision TEXT NOT NULL,
  evidence_hash TEXT NOT NULL, approver_oid TEXT NOT NULL, approver_upn TEXT NOT NULL, role TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE, kid TEXT NOT NULL, iat_utc TEXT, exp_utc TEXT,
  auth_time_utc TEXT, token_jws TEXT NOT NULL, signed_at TEXT NOT NULL);
CREATE TABLE signer_history (token_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, approver_oid TEXT NOT NULL, role TEXT NOT NULL, signed_at TEXT);
CREATE TABLE user_directory (upn TEXT PRIMARY KEY, oid TEXT NOT NULL UNIQUE, display_name TEXT, roles TEXT NOT NULL, notify_address TEXT, enabled INTEGER NOT NULL DEFAULT 1, synced_at TEXT);
CREATE TABLE fx_rate (currency TEXT PRIMARY KEY, units_per_usd TEXT NOT NULL);
CREATE TABLE used_nonce (nonce TEXT PRIMARY KEY, token_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, used_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE finding_decision (decision_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, finding_id TEXT NOT NULL, action TEXT NOT NULL, editor_oid TEXT NOT NULL, editor_upn TEXT NOT NULL,
  reason_code TEXT, edited_text TEXT, decided_at TEXT NOT NULL);
CREATE TABLE gate_context (gate_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, evidence_hash TEXT NOT NULL, expected_aud TEXT NOT NULL, allowed_decisions TEXT NOT NULL,
  outcome TEXT, subject_ref TEXT, opened_at TEXT NOT NULL, deadline_at TEXT, status TEXT NOT NULL DEFAULT 'open', decided_token_id TEXT, decided_at TEXT);
CREATE TABLE hold_clock (presentation_ref TEXT NOT NULL, hold_id TEXT NOT NULL, clock_type TEXT NOT NULL, started_at TEXT NOT NULL, due_at TEXT NOT NULL, fired_at TEXT, caught_up INTEGER,
  PRIMARY KEY (hold_id, clock_type));
CREATE TABLE refusal_submission (presentation_ref TEXT PRIMARY KEY, refusal_id TEXT NOT NULL, package_sha256 TEXT NOT NULL, package_json TEXT NOT NULL, g1_token_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'built', attempts INTEGER NOT NULL DEFAULT 0, last_http_status INTEGER, last_reason TEXT, accepted_at TEXT, issued_at TEXT, bank_ref TEXT, cannot_issue INTEGER,
  export_blob TEXT, updated_at TEXT);
CREATE TABLE notice (notice_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, kind TEXT NOT NULL, gate TEXT, recipient_oid TEXT NOT NULL, recipient_role TEXT NOT NULL, subject TEXT NOT NULL,
  body TEXT NOT NULL, deadline_at TEXT, deep_link TEXT, created_at TEXT, read_at TEXT, send_status TEXT NOT NULL DEFAULT 'pending', send_attempted_at TEXT, send_detail TEXT);
CREATE TABLE decision_record (record_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, record_type TEXT NOT NULL, blob_container TEXT NOT NULL DEFAULT 'evidence', blob_name TEXT NOT NULL,
  sha256 TEXT NOT NULL, created_at TEXT);
CREATE TABLE v_credit_terms (credit_ref TEXT PRIMARY KEY, currency TEXT, amount TEXT, tolerance_plus_pct TEXT, tolerance_minus_pct TEXT, expiry_date TEXT, latest_shipment_date TEXT, presentation_days INTEGER,
  product TEXT, sharia_clause_flag INTEGER, field_46a_text TEXT, field_47a_text TEXT, status TEXT, field_71d_text TEXT);
CREATE TABLE v_extracted_field (presentation_ref TEXT, document_id TEXT, declared_type TEXT, field_id TEXT, page_number INTEGER, value_text TEXT, original_text TEXT, translation_text TEXT, confidence REAL,
  review_status TEXT, submitted_at TEXT, extraction_status TEXT);
CREATE TABLE v_layout_page (presentation_ref TEXT, document_id TEXT, page_number INTEGER, layout_json TEXT);
CREATE TABLE v_screening_result (run_id TEXT, presentation_ref TEXT, moment TEXT, status TEXT, overall_outcome TEXT, started_at TEXT, entity_ref TEXT, entity_type TEXT, subject_role TEXT, outcome TEXT,
  matched_entry_ref TEXT, score TEXT, tbml_flags_json TEXT, explain_json TEXT);
CREATE TABLE v_aml_alert (presentation_ref TEXT, screening_run_id TEXT, alert_type TEXT, status TEXT);
CREATE TABLE v_goods_class (presentation_ref TEXT, goods_ref TEXT, hs_code TEXT, classification TEXT, needs_human INTEGER);
CREATE TABLE v_murabaha_event (credit_ref TEXT, contract_id TEXT, event_type TEXT, occurred_at TEXT);
CREATE TABLE v_murabaha_rule (rule_id TEXT, version_no INTEGER, rule_json TEXT, active INTEGER);
CREATE TABLE v_rulebook_passage (snapshot_id TEXT, passage_id TEXT, corpus TEXT, source TEXT, clause TEXT);
CREATE TABLE v_approved_case (presentation_ref TEXT PRIMARY KEY, credit_ref TEXT, beneficiary_id TEXT, amount TEXT, currency TEXT, amount_usd TEXT, g4_required INTEGER, settlement_ref TEXT, bank_bic TEXT);
CREATE TABLE v_fee_quote (fee_quote_id TEXT PRIMARY KEY, presentation_ref TEXT, amount TEXT, currency TEXT, quoted_at TEXT, expires_at TEXT);
"""
DDL = DDL + EXTRA_DDL
