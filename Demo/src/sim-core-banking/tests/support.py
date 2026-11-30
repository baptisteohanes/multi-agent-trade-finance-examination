"""Test doubles and fixtures for sim-core-banking. Fakes live here only: no production code path contains one.

* ``Sqlite``: an in-memory SQLite database whose ATTACHed databases carry the schema names (``cbs``, ``aml``, ``apr``, ``scr``, ``dir``), so the schema-qualified portable SQL runs unchanged.
* Keys and tokens are generated at run time: an RSA key for Entra-shaped tokens and an EC P-256 key for approval tokens (ES256). No tenant, client or user identifier is a real one.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from decimal import Decimal
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from tfdemo_common.hashing import evidence_hash

sqlite3.register_adapter(Decimal, str)

NOW = 1_800_000_000.0                       # 2027-01-15 08:00:00 UTC = 12:00 in Dubai (a Friday)
TENANT = str(uuid.uuid4())
PLATFORM_CLIENT = str(uuid.uuid4())
PLATFORM_URI = "api://tf-platform-demo"
WORKBENCH_CLIENT = str(uuid.uuid4())
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
APPROVAL_KEY = ec.generate_private_key(ec.SECP256R1())
OTHER_APPROVAL_KEY = ec.generate_private_key(ec.SECP256R1())
KID = "https://kv.invalid/keys/tf-approval-signing/" + "0123456789abcdef0123456789abcdef"

ROLE_FOR_GATE = {"G1": "Examiner", "G2": "ShariaBoard", "G3": "Compliance.Officer", "G4": "SecondApprover", "HSA": "ShariaBoard"}
AUD_FOR_GATE = {"G1": "workflow", "G2": "workflow", "G3": "hold-release", "G4": "payment", "HSA": "workflow"}


def app_token(role: str = "Svc.Adapters", **extra: Any) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": PLATFORM_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "idtyp": "app", "azp": str(uuid.uuid4())}
    claims.update(extra)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def user_token(role: str = "Compliance.Officer", *, aud: str | None = None, auth_time_ago: int | None = 10) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": aud or WORKBENCH_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "scp": "access_as_user", "preferred_username": "u@example.test"}
    if auth_time_ago is not None:
        claims["auth_time"] = int(NOW - auth_time_ago)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def with_user(app: str, user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {app}", "X-TF-User-Assertion": user}


def approval_token(gate: str, ref: str, evidence: str, *, oid: str | None = None, role: str | None = None, aud: str | None = None, decision: str | None = None,
                   exp_in: float = 600, nonce: str | None = None, jti: str | None = None, key: Any = None, kid: str = KID, header_kid: str | None = None) -> tuple[str, dict[str, Any]]:
    """An ES256 approval token (interfaces section 7.1) and its claims."""
    claims = {
        "v": 1, "jti": jti or str(uuid.uuid4()), "gate": gate, "aud": aud or AUD_FOR_GATE[gate], "presentation_ref": ref,
        "decision": decision or {"G1": "approve", "G2": "approve", "G3": "release", "G4": "approve", "HSA": "endorsed"}[gate],
        "evidence_hash": evidence, "approver_upn": "approver@example.test", "approver_oid": oid or str(uuid.uuid4()), "role": role or ROLE_FOR_GATE[gate],
        "nonce": nonce or str(uuid.uuid4()), "kid": kid, "iat": int(NOW - 30), "exp": int(NOW + exp_in), "auth_time": int(NOW - 40),
    }
    compact = jwt.encode(claims, key or APPROVAL_KEY, algorithm="ES256", headers={"kid": header_kid or kid, "typ": "JWT"})
    return compact, claims


def digest(value: Any) -> str:
    return evidence_hash(value)


DDL = """
ATTACH DATABASE ':memory:' AS cbs;
ATTACH DATABASE ':memory:' AS aml;
ATTACH DATABASE ':memory:' AS apr;
ATTACH DATABASE ':memory:' AS scr;
ATTACH DATABASE ':memory:' AS dir;
CREATE TABLE dir.app_setting (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL, description TEXT, updated_at TEXT, updated_by TEXT);
CREATE TABLE dir.calendar_place (place TEXT PRIMARY KEY, time_zone TEXT NOT NULL, weekend_days TEXT NOT NULL DEFAULT 'SAT,SUN', coverage_from TEXT, coverage_to TEXT, label TEXT);
CREATE TABLE dir.holiday_calendar (place TEXT NOT NULL, calendar_date TEXT NOT NULL, name TEXT NOT NULL, is_banking_day INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (place, calendar_date));
CREATE TABLE apr.approval_token (token_id TEXT PRIMARY KEY, gate_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, aud TEXT NOT NULL, decision TEXT NOT NULL,
  evidence_hash TEXT NOT NULL, approver_oid TEXT NOT NULL, approver_upn TEXT NOT NULL, role TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE, kid TEXT NOT NULL, iat_utc TEXT, exp_utc TEXT,
  auth_time_utc TEXT, token_jws TEXT NOT NULL, signed_at TEXT NOT NULL);
CREATE TABLE apr.signer_history (token_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, approver_oid TEXT NOT NULL, role TEXT NOT NULL, signed_at TEXT);
CREATE TABLE scr.screening_run (run_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, moment TEXT NOT NULL, requested_by TEXT NOT NULL, settings_id TEXT NOT NULL,
  list_versions_json TEXT, status TEXT NOT NULL DEFAULT 'completed', overall_outcome TEXT, started_at TEXT, completed_at TEXT, value_amount TEXT, value_currency TEXT);
CREATE TABLE scr.screening_result (result_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, subject_role TEXT NOT NULL, subject_name TEXT, publisher TEXT, list_version TEXT,
  matched_entry_ref TEXT, score TEXT, outcome TEXT NOT NULL, tbml_flags_json TEXT, entity_ref TEXT, entity_type TEXT, explain_json TEXT);
CREATE TABLE scr.goods_classification_result (result_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, goods_sha256 TEXT NOT NULL, classes_json TEXT);
CREATE TABLE cbs.hold (hold_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, screening_run_id TEXT NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL, reason_code TEXT NOT NULL,
  placed_by_agent TEXT NOT NULL, placed_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', released_at TEXT, release_token_id TEXT, UNIQUE (presentation_ref, screening_run_id));
CREATE TABLE cbs.hold_clock (hold_id TEXT NOT NULL, clock_type TEXT NOT NULL, started_at TEXT NOT NULL, due_at TEXT NOT NULL, fired_at TEXT, PRIMARY KEY (hold_id, clock_type));
CREATE TABLE cbs.used_nonce (nonce TEXT PRIMARY KEY, token_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, used_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE aml.aml_case (case_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL UNIQUE, status TEXT NOT NULL DEFAULT 'open', highest_severity TEXT NOT NULL DEFAULT 'medium',
  opened_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE aml.aml_alert (alert_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, screening_run_id TEXT NOT NULL, alert_type TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'medium',
  raised_by_agent TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', raised_at TEXT NOT NULL, case_id TEXT, rule_ids_json TEXT, summary TEXT,
  UNIQUE (presentation_ref, screening_run_id, alert_type));
"""


class _Conn:
    """One shared SQLite connection; ``close`` is a no-op because the service opens one connection per unit of work."""

    def __init__(self, raw: sqlite3.Connection) -> None:
        self._raw = raw

    def cursor(self) -> Any:
        return self._raw.cursor()

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        pass


class Sqlite:
    def __init__(self) -> None:
        raw = sqlite3.connect(":memory:", check_same_thread=False)
        raw.executescript(DDL)
        self.raw = raw

    def connect(self) -> _Conn:
        return _Conn(self.raw)

    def execute(self, sql: str, params: tuple = ()) -> list[tuple]:
        cur = self.raw.execute(sql, params)
        rows = cur.fetchall()
        self.raw.commit()
        return rows

    def insert(self, table: str, **values: Any) -> None:
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        self.raw.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(values.values()))
        self.raw.commit()

    # ---------------------------------------------------------------- scenario data
    def seed_calendar(self, holidays: tuple[str, ...] = ()) -> None:
        self.insert("dir.calendar_place", place="Dubai", time_zone="Asia/Dubai", weekend_days="SAT,SUN", coverage_from="2026-11-01", coverage_to="2027-12-31", label="Dubai")
        for d in holidays:
            self.insert("dir.holiday_calendar", place="Dubai", calendar_date=d, name="holiday", is_banking_day=0)

    def add_run(self, run_id: str = "SR-1", ref: str = "PRS-1", *, outcome: str | None = "potential_match", status: str = "completed", value: str | None = "250000.0000", currency: str = "USD",
                entities: tuple[tuple[str, str], ...] = (("P1", "potential_match"),), flags: list[dict] | None = None) -> None:
        self.insert("scr.screening_run", run_id=run_id, presentation_ref=ref, moment="initial", requested_by="screening", settings_id="SET-1", status=status, overall_outcome=outcome,
                    value_amount=value, value_currency=currency)
        for entity, result in entities:
            self.insert("scr.screening_result", result_id=str(uuid.uuid4()), run_id=run_id, subject_role="party", outcome=result, entity_ref=entity, entity_type="party")
        self.insert("scr.screening_result", result_id=str(uuid.uuid4()), run_id=run_id, subject_role="route", outcome="review" if flags else "clear", tbml_flags_json=json.dumps(flags or []))

    def ledger(self, compact: str, claims: dict[str, Any], *, signer_history: bool = True) -> None:
        self.insert("apr.approval_token", token_id=claims["jti"], gate_id=str(uuid.uuid4()), presentation_ref=claims["presentation_ref"], gate=claims["gate"], aud=claims["aud"],
                    decision=claims["decision"], evidence_hash=claims["evidence_hash"], approver_oid=claims["approver_oid"], approver_upn=claims["approver_upn"], role=claims["role"],
                    nonce=claims["nonce"], kid=claims["kid"], token_jws=compact, signed_at=f"2027-01-15 07:{len(self.execute('SELECT 1 FROM apr.approval_token')):02d}:00.000000")
        if signer_history:
            self.insert("apr.signer_history", token_id=claims["jti"], presentation_ref=claims["presentation_ref"], gate=claims["gate"], approver_oid=claims["approver_oid"], role=claims["role"])
