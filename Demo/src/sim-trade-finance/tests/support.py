"""Test doubles and fixtures for sim-trade-finance. Fakes live here only: no production code path contains one.

* ``Sqlite``: an in-memory SQLite database whose ATTACHed databases carry the schema names (``tfs``, ``apr``, ``cbs``, ``dir``), so the schema-qualified portable SQL runs unchanged.
* Keys and tokens are generated at run time: an RSA key for Entra-shaped tokens and an EC P-256 key for approval tokens (ES256). No tenant, client or user identifier is a real one.
"""

from __future__ import annotations

import sqlite3
import uuid
from decimal import Decimal
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec, rsa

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


def user_token(role: str = "Examiner", *, aud: str | None = None, auth_time_ago: int | None = 10) -> str:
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
                   exp_in: float = 600, nonce: str | None = None, jti: str | None = None, key: Any = None, kid: str = KID) -> tuple[str, dict[str, Any]]:
    """An ES256 approval token (interfaces section 7.1) and its claims."""
    claims = {
        "v": 1, "jti": jti or str(uuid.uuid4()), "gate": gate, "aud": aud or AUD_FOR_GATE[gate], "presentation_ref": ref, "decision": decision or DECISION_FOR_GATE[gate],
        "evidence_hash": evidence, "approver_upn": "approver@example.test", "approver_oid": oid or str(uuid.uuid4()), "role": role or ROLE_FOR_GATE[gate],
        "nonce": nonce or str(uuid.uuid4()), "kid": kid, "iat": int(NOW - 30), "exp": int(NOW + exp_in), "auth_time": int(NOW - 40),
    }
    return jwt.encode(claims, key or APPROVAL_KEY, algorithm="ES256", headers={"kid": kid, "typ": "JWT"}), claims


DDL = """
ATTACH DATABASE ':memory:' AS tfs;
ATTACH DATABASE ':memory:' AS apr;
ATTACH DATABASE ':memory:' AS cbs;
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
CREATE TABLE tfs.lc_master (credit_ref TEXT PRIMARY KEY, applicant_name TEXT NOT NULL, beneficiary_id TEXT, currency TEXT NOT NULL, amount TEXT NOT NULL, tolerance_plus_pct TEXT NOT NULL DEFAULT '0',
  tolerance_minus_pct TEXT NOT NULL DEFAULT '0', expiry_date TEXT NOT NULL, expiry_place TEXT, latest_shipment_date TEXT, presentation_days INTEGER NOT NULL DEFAULT 21,
  product TEXT NOT NULL DEFAULT 'conventional', sharia_clause_flag INTEGER NOT NULL DEFAULT 0, field_46a_text TEXT, field_47a_text TEXT, field_71d_text TEXT, version_no INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'active', issued_at TEXT);
CREATE TABLE tfs.lc_amendment (credit_ref TEXT NOT NULL, amendment_no INTEGER NOT NULL, effective_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'accepted', changes_json TEXT NOT NULL,
  PRIMARY KEY (credit_ref, amendment_no));
CREATE TABLE tfs.beneficiary_record (beneficiary_id TEXT PRIMARY KEY, name TEXT NOT NULL, account_ref TEXT NOT NULL, bank_name TEXT, country TEXT NOT NULL, verified INTEGER NOT NULL DEFAULT 1,
  bank_bic TEXT);
CREATE TABLE tfs.contract (contract_id TEXT PRIMARY KEY, credit_ref TEXT NOT NULL, contract_type TEXT NOT NULL DEFAULT 'murabaha', customer_name TEXT NOT NULL, currency TEXT NOT NULL,
  cost_price TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open');
CREATE TABLE tfs.contract_term (contract_id TEXT NOT NULL, term_key TEXT NOT NULL, term_value TEXT NOT NULL, PRIMARY KEY (contract_id, term_key));
CREATE TABLE tfs.murabaha_event (event_id INTEGER PRIMARY KEY AUTOINCREMENT, contract_id TEXT NOT NULL, event_type TEXT NOT NULL, occurred_at TEXT NOT NULL, actor_label TEXT, detail_json TEXT);
CREATE TABLE tfs.fee_rule (fee_rule_id TEXT PRIMARY KEY, fee_type TEXT NOT NULL, currency TEXT, rate_pct TEXT, flat_amount TEXT, min_amount TEXT, max_amount TEXT, sharia_basis TEXT,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE tfs.fee_quote (fee_quote_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, fee_rule_id TEXT, amount TEXT NOT NULL, currency TEXT NOT NULL, quoted_at TEXT NOT NULL,
  expires_at TEXT NOT NULL, quote_sha256 TEXT NOT NULL, items_json TEXT, fee_service_version TEXT);
CREATE TABLE tfs.refusal_package (package_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL UNIQUE, body_sha256 TEXT NOT NULL, g1_token_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'received', received_at TEXT NOT NULL);
CREATE TABLE tfs.refusal_ack (ack_id TEXT PRIMARY KEY, package_id TEXT NOT NULL, ack_sha256 TEXT NOT NULL, issued_at TEXT, bank_ref TEXT, cannot_issue INTEGER NOT NULL DEFAULT 0, recorded_at TEXT);
CREATE TABLE tfs.approved_case (presentation_ref TEXT PRIMARY KEY, credit_ref TEXT NOT NULL, beneficiary_id TEXT NOT NULL, amount TEXT NOT NULL, currency TEXT NOT NULL, amount_usd TEXT NOT NULL,
  g4_required INTEGER NOT NULL, approved_at TEXT, settlement_ref TEXT, untrusted_instructions_credit TEXT, untrusted_instructions_presentation TEXT);
CREATE TABLE tfs.used_nonce (nonce TEXT PRIMARY KEY, token_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, used_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE tfs.sim_fault_state (fault_key TEXT PRIMARY KEY, calls_served INTEGER NOT NULL DEFAULT 0, updated_at TEXT);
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

    def seed_case(self, ref: str = "PRS-1", credit: str = "LC-1", *, product: str = "conventional", amount: str = "50000.0000", currency: str = "USD", charges: str | None = None) -> None:
        if not self.execute("SELECT 1 FROM tfs.lc_master WHERE credit_ref = ?", (credit,)):
            self.insert("tfs.lc_master", credit_ref=credit, applicant_name="Atlas Imports LLC", beneficiary_id="BEN-1", currency=currency, amount=amount, tolerance_plus_pct="5", tolerance_minus_pct="5",
                        expiry_date="2027-03-31", expiry_place="Dubai", latest_shipment_date="2027-02-28", presentation_days=21, product=product, sharia_clause_flag=1 if product == "murabaha" else 0,
                        field_46a_text="1. Commercial invoice in 3 copies\n2. Full set of clean on board bills of lading", field_47a_text="+ All documents in English\n+ Interest at 6% p.a. on late payment",
                        field_71d_text=charges, version_no=2, status="active")
            self.insert("tfs.beneficiary_record", beneficiary_id="BEN-1", name="Harbour Foods FZE", account_ref="ACC-001", bank_name="Gulf Merchant Bank", country="AE", verified=1, bank_bic="GMBKAEAA")
        self.insert("tfs.approved_case", presentation_ref=ref, credit_ref=credit, beneficiary_id="BEN-1", amount=amount, currency=currency, amount_usd="0", g4_required=0,
                    approved_at="2027-01-14 10:00:00.000000", settlement_ref=None, untrusted_instructions_credit="Pay at maturity", untrusted_instructions_presentation="Pay on arrival")
