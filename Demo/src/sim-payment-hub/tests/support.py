"""Test doubles and fixtures for sim-payment-hub. Fakes live here only: no production code path contains one.

* ``Sqlite``: an in-memory SQLite database whose ATTACHed databases carry the schema names (``pay``, ``tfs``, ``cbs``, ``apr``, ``dir``), so the schema-qualified portable SQL runs unchanged.
* ``FakeScreening``: the ``/scr/rescreen`` answer the hub sees; the real client is tested separately against a fake HTTP session.
* Keys and tokens are generated at run time: an RSA key for Entra-shaped tokens and an EC P-256 key for approval tokens (ES256). No tenant, client or user identifier is a real one.
"""

from __future__ import annotations

import sqlite3
import uuid
from decimal import Decimal
from typing import Any, Mapping

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from sim_payment_hub.screening import ScreeningUnavailable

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
DECISION_FOR_GATE = {"G1": "approve", "G2": "approve", "G3": "release", "G4": "approve", "HSA": "endorsed"}


def app_token(role: str = "Svc.Adapters", **extra: Any) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": PLATFORM_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "idtyp": "app", "azp": str(uuid.uuid4())}
    claims.update(extra)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def user_token(role: str = "PaymentsOps", *, aud: str | None = None, auth_time_ago: int | None = 10, oid: str | None = None) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": aud or WORKBENCH_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": oid or str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "scp": "access_as_user", "preferred_username": "u@example.test"}
    if auth_time_ago is not None:
        claims["auth_time"] = int(NOW - auth_time_ago)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def with_user(app: str, user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {app}", "X-TF-User-Assertion": user}


def approval_token(gate: str, ref: str, evidence: str, *, oid: str | None = None, role: str | None = None, aud: str | None = None, decision: str | None = None,
                   exp_in: float = 600, nonce: str | None = None, jti: str | None = None, key: Any = None, kid: str = KID) -> tuple[str, dict[str, Any]]:
    """An ES256 approval token (interfaces section 7.1) and its claims."""
    claims = {
        "v": 1, "jti": jti or str(uuid.uuid4()), "gate": gate, "aud": aud or AUD_FOR_GATE[gate], "presentation_ref": ref, "decision": decision or DECISION_FOR_GATE[gate],
        "evidence_hash": evidence, "approver_upn": "approver@example.test", "approver_oid": oid or str(uuid.uuid4()), "role": role or ROLE_FOR_GATE[gate],
        "nonce": nonce or str(uuid.uuid4()), "kid": kid, "iat": int(NOW - 30), "exp": int(NOW + exp_in), "auth_time": int(NOW - 40),
    }
    return jwt.encode(claims, key or APPROVAL_KEY, algorithm="ES256", headers={"kid": kid, "typ": "JWT"}), claims


class FakeScreening:
    """The final re-screen. ``outcome`` is the ``overall_outcome`` of a completed run; ``status`` ``pending`` or ``raises`` simulate an engine that cannot answer."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.outcome = "clear"
        self.status = "complete"
        self.raises = False

    def rescreen(self, *, presentation_ref: str, run_id: str, parties: list[dict[str, Any]]) -> Mapping[str, Any]:
        self.calls.append({"presentation_ref": presentation_ref, "run_id": run_id, "parties": parties})
        if self.raises:
            raise ScreeningUnavailable("down")
        return {"run_id": run_id, "status": self.status, "overall_outcome": self.outcome if self.status == "complete" else None, "moment": "final", "results": []}


DDL = """
ATTACH DATABASE ':memory:' AS pay;
ATTACH DATABASE ':memory:' AS tfs;
ATTACH DATABASE ':memory:' AS cbs;
ATTACH DATABASE ':memory:' AS apr;
ATTACH DATABASE ':memory:' AS dir;
CREATE TABLE dir.app_setting (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL, description TEXT, updated_at TEXT, updated_by TEXT);
CREATE TABLE dir.calendar_place (place TEXT PRIMARY KEY, time_zone TEXT NOT NULL, weekend_days TEXT NOT NULL DEFAULT 'SAT,SUN', coverage_from TEXT, coverage_to TEXT, label TEXT);
CREATE TABLE dir.holiday_calendar (place TEXT NOT NULL, calendar_date TEXT NOT NULL, name TEXT NOT NULL, is_banking_day INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (place, calendar_date));
CREATE TABLE dir.fx_rate (currency TEXT PRIMARY KEY, units_per_usd TEXT NOT NULL);
CREATE TABLE apr.approval_token (token_id TEXT PRIMARY KEY, gate_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, aud TEXT NOT NULL, decision TEXT NOT NULL,
  evidence_hash TEXT NOT NULL, approver_oid TEXT NOT NULL, approver_upn TEXT NOT NULL, role TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE, kid TEXT NOT NULL, iat_utc TEXT, exp_utc TEXT,
  auth_time_utc TEXT, token_jws TEXT NOT NULL, signed_at TEXT NOT NULL);
CREATE TABLE apr.signer_history (token_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, approver_oid TEXT NOT NULL, role TEXT NOT NULL, signed_at TEXT);
CREATE TABLE cbs.hold (hold_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, screening_run_id TEXT NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL, reason_code TEXT NOT NULL,
  placed_by_agent TEXT NOT NULL, placed_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', released_at TEXT, release_token_id TEXT);
CREATE TABLE tfs.lc_master (credit_ref TEXT PRIMARY KEY, applicant_name TEXT NOT NULL, product TEXT NOT NULL DEFAULT 'conventional');
CREATE TABLE tfs.beneficiary_record (beneficiary_id TEXT PRIMARY KEY, name TEXT NOT NULL, bank_name TEXT, country TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 1, bank_bic TEXT);
CREATE TABLE tfs.approved_case (presentation_ref TEXT PRIMARY KEY, credit_ref TEXT NOT NULL, beneficiary_id TEXT NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL, settlement_ref TEXT);
CREATE TABLE tfs.fee_quote (fee_quote_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL, quoted_at TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE pay.payment_instruction (instruction_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, amount TEXT NOT NULL, currency TEXT NOT NULL,
  amount_usd TEXT NOT NULL, g4_required INTEGER NOT NULL, beneficiary_id TEXT NOT NULL, fee_quote_id TEXT, instruction_sha256 TEXT NOT NULL, g4_token_id TEXT, final_rescreen_run_id TEXT,
  requested_by_agent TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'received', reason_code TEXT, created_at TEXT NOT NULL, value_date TEXT, request_json TEXT, refusal_detail TEXT, attempt_no INTEGER);
CREATE TABLE pay.used_nonce (nonce TEXT PRIMARY KEY, token_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, used_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE pay.exception_item (exception_id TEXT PRIMARY KEY, instruction_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, reason_code TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
  raised_at TEXT NOT NULL, resolved_at TEXT, resolved_by_oid TEXT);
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

    def ledger(self, compact: str, claims: dict[str, Any], *, signer_history: bool = True) -> None:
        n = self.execute("SELECT COUNT(*) FROM apr.approval_token")[0][0]
        self.insert("apr.approval_token", token_id=claims["jti"], gate_id=str(uuid.uuid4()), presentation_ref=claims["presentation_ref"], gate=claims["gate"], aud=claims["aud"],
                    decision=claims["decision"], evidence_hash=claims["evidence_hash"], approver_oid=claims["approver_oid"], approver_upn=claims["approver_upn"], role=claims["role"],
                    nonce=claims["nonce"], kid=claims["kid"], token_jws=compact, signed_at=f"2027-01-15 07:{n:02d}:00.000000")
        if signer_history:
            self.insert("apr.signer_history", token_id=claims["jti"], presentation_ref=claims["presentation_ref"], gate=claims["gate"], approver_oid=claims["approver_oid"], role=claims["role"])

    # ---------------------------------------------------------------- scenario data
    def seed_reference(self, holidays: tuple[str, ...] = ()) -> None:
        self.insert("dir.calendar_place", place="Dubai", time_zone="Asia/Dubai", weekend_days="SAT,SUN", coverage_from="2026-11-01", coverage_to="2027-12-31", label="Dubai")
        for d in holidays:
            self.insert("dir.holiday_calendar", place="Dubai", calendar_date=d, name="holiday", is_banking_day=0)
        for ccy, rate in (("USD", "1.00000000"), ("AED", "3.67250000"), ("EUR", "0.92000000")):
            self.insert("dir.fx_rate", currency=ccy, units_per_usd=rate)
        self.insert("dir.app_setting", setting_key="G4_LIMIT_USD", setting_value="100000")

    def seed_case(self, ref: str = "PRS-1", credit: str = "LC-1", *, product: str = "conventional", amount: str = "50000.0000", currency: str = "USD", quote_expires: str = "2027-01-15 09:00:00.000000") -> None:
        self.insert("tfs.lc_master", credit_ref=credit, applicant_name="Atlas Imports LLC", product=product)
        self.insert("tfs.beneficiary_record", beneficiary_id="BEN-1", name="Harbour Foods FZE", bank_name="Gulf Merchant Bank", country="AE", verified=1, bank_bic="GMBKAEAA")
        self.insert("tfs.approved_case", presentation_ref=ref, credit_ref=credit, beneficiary_id="BEN-1", amount=amount, currency=currency, settlement_ref=None)
        self.insert("tfs.fee_quote", fee_quote_id="FQ-1", presentation_ref=ref, amount="115.00", currency=currency, quoted_at="2027-01-15 08:00:00.000000", expires_at=quote_expires)
