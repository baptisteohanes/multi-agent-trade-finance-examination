"""Test doubles and fixtures for approval-service. Fakes live here only: no production code path contains one.

* ``Sqlite``: in-memory SQLite whose ATTACHed databases carry the schema names (``apr``, ``wf``, ``dir``), so the schema-qualified portable SQL runs unchanged.
* Keys and tokens are generated at run time: an RSA key for Entra-shaped tokens and an EC P-256 key for approval tokens (ES256). No tenant, client or user identifier is a real one.
* ``LocalSigner`` stands in for Key Vault: it signs with a local EC key and returns the raw ``R || S`` signature, like Key Vault does.
"""

from __future__ import annotations

import sqlite3
import uuid
from decimal import Decimal
from typing import Any

import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

sqlite3.register_adapter(Decimal, str)

NOW = 1_800_000_000.0                       # 2027-01-15 08:00:00 UTC
TENANT = str(uuid.uuid4())
PLATFORM_CLIENT = str(uuid.uuid4())
WORKBENCH_CLIENT = str(uuid.uuid4())
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
APPROVAL_KEY = ec.generate_private_key(ec.SECP256R1())
KID = "https://kv.invalid/keys/tf-approval-signing/" + "0123456789abcdef0123456789abcdef"
ROLE_FOR_GATE = {"G1": "Examiner", "G2": "ShariaBoard", "G3": "Compliance.Officer", "G4": "SecondApprover", "HSA": "ShariaBoard"}
EVIDENCE = "a" * 64


def app_token(role: str = "Svc.Workbench", **extra: Any) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": PLATFORM_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "idtyp": "app", "azp": str(uuid.uuid4())}
    claims.update(extra)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def user_token(role: str = "Examiner", *, oid: str | None = None, auth_age: int | None = 10, upn: str | None = "demo.user@example.test", app_only: bool = False, aud: str | None = None) -> str:
    claims: dict[str, Any] = {"iss": ISSUER, "tid": TENANT, "aud": aud or WORKBENCH_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": oid or str(uuid.uuid4()),
                              "roles": [role], "ver": "2.0"}
    if app_only:
        claims.update(idtyp="app", azp=str(uuid.uuid4()))
    else:
        claims["scp"] = "access_as_user"
        if upn:
            claims["preferred_username"] = upn
        if auth_age is not None:
            claims["auth_time"] = int(NOW - auth_age)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def with_user(app: str, user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {app}", "X-TF-User-Assertion": user}


class LocalSigner:
    """Signs like Key Vault: SHA-256 digest, ECDSA P-256, raw 64-byte ``R || S``."""

    def __init__(self, key: Any = APPROVAL_KEY, kid: str = KID) -> None:
        self._key, self._kid = key, kid
        self.fail = False
        self.signed: list[bytes] = []

    def key_id(self) -> str:
        return self._kid

    def sign(self, signing_input: bytes) -> bytes:
        from approval_service.signing import SigningUnavailable

        if self.fail:
            raise SigningUnavailable("KeyVaultDown")
        self.signed.append(signing_input)
        r, s = decode_dss_signature(self._key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")


DDL = """
ATTACH DATABASE ':memory:' AS apr;
ATTACH DATABASE ':memory:' AS wf;
ATTACH DATABASE ':memory:' AS dir;
CREATE TABLE dir.app_setting (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL);
CREATE TABLE dir.fx_rate (currency TEXT PRIMARY KEY, units_per_usd TEXT NOT NULL);
CREATE TABLE wf.presentation (presentation_ref TEXT PRIMARY KEY, amount TEXT NOT NULL, currency TEXT NOT NULL);
CREATE TABLE wf.finding_decision (decision_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, finding_id TEXT NOT NULL, action TEXT NOT NULL, editor_oid TEXT NOT NULL, editor_upn TEXT, decided_at TEXT);
CREATE TABLE apr.approval_gate (gate_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, opened_at TEXT NOT NULL, evidence_hash TEXT NOT NULL, required_role TEXT NOT NULL,
  deadline TEXT, status TEXT NOT NULL DEFAULT 'open', closed_at TEXT, allowed_decisions TEXT);
CREATE UNIQUE INDEX apr.uq_open ON approval_gate (presentation_ref, gate) WHERE status = 'open';
CREATE TABLE apr.approval_token (token_id TEXT PRIMARY KEY, gate_id TEXT NOT NULL, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, aud TEXT NOT NULL, decision TEXT NOT NULL,
  evidence_hash TEXT NOT NULL, approver_oid TEXT NOT NULL, approver_upn TEXT NOT NULL, role TEXT NOT NULL, nonce TEXT NOT NULL UNIQUE, kid TEXT NOT NULL, iat_utc TEXT, exp_utc TEXT,
  auth_time_utc TEXT, token_jws TEXT NOT NULL, signed_at TEXT NOT NULL);
CREATE TABLE apr.signer_history (token_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, gate TEXT NOT NULL, approver_oid TEXT NOT NULL, role TEXT NOT NULL, signed_at TEXT);
"""


class _Conn:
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
        for k, v in (("G4_LIMIT_USD", "100000"),):
            raw.execute("INSERT INTO dir.app_setting VALUES (?, ?)", (k, v))
        for c, r in (("USD", "1"), ("AED", "3.6725"), ("EUR", "0.92")):
            raw.execute("INSERT INTO dir.fx_rate VALUES (?, ?)", (c, r))
        raw.commit()
        self.raw = raw

    def connect(self) -> _Conn:
        return _Conn(self.raw)

    def q(self, sql: str, params: tuple = ()) -> list[tuple]:
        return self.raw.execute(sql, params).fetchall()

    def presentation(self, ref: str, amount: str = "50000", currency: str = "USD") -> None:
        self.raw.execute("INSERT OR REPLACE INTO wf.presentation VALUES (?, ?, ?)", (ref, amount, currency))
        self.raw.commit()
