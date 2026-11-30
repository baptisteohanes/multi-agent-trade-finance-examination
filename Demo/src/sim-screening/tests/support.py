"""Test doubles and fixtures for sim-screening. Fakes live here only: no production code path contains one.

* ``Sqlite``: an in-memory SQLite database whose ATTACHed databases carry the schema names (``scr``, ``dir``), so the repository's schema-qualified portable SQL runs unchanged.
* Tokens: Entra-shaped RS256 tokens signed with a key generated at run time (no tenant, client or user identifier is a real one).
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from decimal import Decimal
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

sqlite3.register_adapter(Decimal, str)

NOW = 1_800_000_000.0                       # 2027-01-15 08:00:00 UTC (a Friday)
TENANT = str(uuid.uuid4())
PLATFORM_CLIENT = str(uuid.uuid4())
PLATFORM_URI = "api://tf-platform-demo"
WORKBENCH_CLIENT = str(uuid.uuid4())
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def app_token(role: str = "Svc.Adapters", **extra: Any) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": PLATFORM_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "idtyp": "app", "azp": str(uuid.uuid4())}
    claims.update(extra)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def user_token(role: str = "Compliance.Officer", *, aud: str | None = None, auth_time_ago: int | None = 10, oid: str | None = None, app: bool = False) -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": aud or WORKBENCH_CLIENT, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "iat": int(NOW - 5), "oid": oid or str(uuid.uuid4()),
              "roles": [role], "ver": "2.0", "scp": "access_as_user", "preferred_username": "u@example.test"}
    if auth_time_ago is not None:
        claims["auth_time"] = int(NOW - auth_time_ago)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def with_user(app: str, user: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {app}", "X-TF-User-Assertion": user}


DDL = """
ATTACH DATABASE ':memory:' AS scr;
ATTACH DATABASE ':memory:' AS dir;
CREATE TABLE dir.app_setting (setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL, description TEXT, updated_at TEXT, updated_by TEXT);
CREATE TABLE scr.list_version (publisher TEXT NOT NULL, version_no TEXT NOT NULL, retrieved_at TEXT NOT NULL, sha256 TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, label TEXT,
  PRIMARY KEY (publisher, version_no));
CREATE TABLE scr.sanctions_list_entry (publisher TEXT NOT NULL, version_no TEXT NOT NULL, entry_ref TEXT NOT NULL, entry_type TEXT NOT NULL, name TEXT NOT NULL, aliases_json TEXT,
  script TEXT, country TEXT, identifiers_json TEXT, PRIMARY KEY (publisher, version_no, entry_ref));
CREATE TABLE scr.screening_config (settings_id TEXT PRIMARY KEY, thresholds_id TEXT NOT NULL, match_threshold TEXT NOT NULL, review_threshold TEXT NOT NULL,
  engine_available INTEGER NOT NULL DEFAULT 1, config_json TEXT);
CREATE TABLE scr.tbml_rule (rule_id TEXT NOT NULL, version_no INTEGER NOT NULL, name TEXT NOT NULL, predicate_json TEXT NOT NULL, severity TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (rule_id, version_no));
CREATE TABLE scr.vessel_registry (imo TEXT PRIMARY KEY, name TEXT NOT NULL, former_names_json TEXT, flag TEXT, owner_name TEXT, manager_name TEXT);
CREATE TABLE scr.port_code (locode TEXT PRIMARY KEY, name TEXT NOT NULL, country TEXT NOT NULL);
CREATE TABLE scr.country_risk (iso2 TEXT PRIMARY KEY, tier INTEGER NOT NULL, route_to_edd INTEGER NOT NULL DEFAULT 0, label TEXT);
CREATE TABLE scr.commodity_price (hs_code TEXT NOT NULL, unit TEXT NOT NULL, currency TEXT NOT NULL DEFAULT 'USD', reference_price TEXT NOT NULL, band_pct TEXT NOT NULL,
  PRIMARY KEY (hs_code, unit));
CREATE TABLE scr.goods_classification_rule (rule_id TEXT PRIMARY KEY, hs_prefix TEXT, keyword TEXT, classification TEXT NOT NULL, control_list_ref TEXT, needs_human INTEGER NOT NULL DEFAULT 0,
  priority_no INTEGER NOT NULL DEFAULT 100);
CREATE TABLE scr.goods_classification_result (result_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, goods_sha256 TEXT NOT NULL, hs_code TEXT, classification TEXT, rule_id TEXT,
  needs_human INTEGER NOT NULL DEFAULT 0, run_id TEXT, classified_at TEXT, goods_ref TEXT, description_excerpt TEXT, classes_json TEXT, control_list_refs_json TEXT,
  classification_version TEXT, UNIQUE (presentation_ref, goods_sha256));
CREATE TABLE scr.screening_run (run_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, moment TEXT NOT NULL, requested_by TEXT NOT NULL, settings_id TEXT NOT NULL,
  list_versions_json TEXT, status TEXT NOT NULL DEFAULT 'completed', overall_outcome TEXT, started_at TEXT, completed_at TEXT, value_amount TEXT, value_currency TEXT);
CREATE TABLE scr.screening_result (result_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, subject_role TEXT NOT NULL, subject_name TEXT, publisher TEXT, list_version TEXT,
  matched_entry_ref TEXT, score TEXT, outcome TEXT NOT NULL, tbml_flags_json TEXT, entity_ref TEXT, entity_type TEXT, explain_json TEXT);
CREATE TABLE scr.run_input (run_id TEXT PRIMARY KEY, presentation_ref TEXT NOT NULL, input_json TEXT NOT NULL, stored_at TEXT);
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
        self.lock = threading.Lock()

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


def seed(db: Sqlite, *, match: str = "0.9000", review: str = "0.8000", engine: int = 1) -> None:
    """A small synthetic reference estate: one list, thresholds, TBML rules, a vessel, ports, countries, prices and goods rules. No real data."""
    db.insert("scr.screening_config", settings_id="SET-1", thresholds_id="THR-1", match_threshold=match, review_threshold=review, engine_available=engine)
    db.insert("scr.list_version", publisher="SYN-LIST", version_no="v1", retrieved_at="2027-01-01 00:00:00.000000", sha256="a" * 64, is_active=1, label="synthetic list")

    def entry(ref: str, etype: str, name: str, aliases: list[str], country: str, identifiers: list[str] | None = None) -> None:
        db.insert("scr.sanctions_list_entry", publisher="SYN-LIST", version_no="v1", entry_ref=ref, entry_type=etype, name=name, aliases_json=json.dumps(aliases),
                  script="latin", country=country, identifiers_json=json.dumps(identifiers or []))

    entry("SYN-E1", "entity", "Qasr Al Noor Trading LLC", ["Qasr Alnoor Commercial"], "AE", ["REG:AE-998877"])
    entry("SYN-I1", "individual", "Mohammed Hassan Al-Zahrani", ["Abu Hassan"], "SA")
    entry("SYN-V1", "vessel", "Sea Falcon", [], "PA", ["IMO:9123456"])
    entry("SYN-E2", "entity", "Orion Meridian Holdings", [], "CY")

    db.insert("scr.vessel_registry", imo="9123456", name="Sea Falcon", former_names_json=json.dumps(["Blue Heron"]), flag="PA", owner_name="Harbour Point Shipping", manager_name="Harbour Point Management")
    db.insert("scr.vessel_registry", imo="9222222", name="Ocean Lark", former_names_json="[]", flag="MT", owner_name="Orion Meridian Holdings", manager_name="Lark Management")
    db.insert("scr.vessel_registry", imo="9333333", name="Cape Wren", former_names_json="[]", flag="LR", owner_name="Wren Lines", manager_name="Wren Lines")
    for code, name, country in (("AEJEA", "Jebel Ali", "AE"), ("SGSIN", "Singapore", "SG"), ("XXFTZ", "Freeport Zone", "XX"), ("OMSLL", "Salalah", "OM")):
        db.insert("scr.port_code", locode=code, name=name, country=country)
    db.insert("scr.country_risk", iso2="AE", tier=1, route_to_edd=0, label="low")
    db.insert("scr.country_risk", iso2="SG", tier=1, route_to_edd=0, label="low")
    db.insert("scr.country_risk", iso2="XX", tier=4, route_to_edd=1, label="synthetic high-risk corridor")
    db.insert("scr.country_risk", iso2="OM", tier=2, route_to_edd=0, label="medium")
    db.insert("scr.commodity_price", hs_code="1006", unit="kg", currency="USD", reference_price="0.80", band_pct="15.00")
    db.insert("scr.commodity_price", hs_code="8413", unit="pcs", currency="USD", reference_price="1200.00", band_pct="20.00")
    for rid, ver, name, pred, sev in (
        ("TBML-PRICE", 1, "Unit price outside the reference band", {"kind": "unit_price_band"}, "medium"),
        ("TBML-TRANSHIP", 1, "Transhipment through a high-risk country", {"kind": "transshipment_risk", "min_tier": 3}, "high"),
        ("TBML-VAGUE", 1, "Goods description too vague", {"kind": "vague_description", "min_words": 3, "generic_terms": ["general goods", "merchandise"]}, "low"),
        ("TBML-VESSEL", 1, "Vessel identity", {"kind": "vessel_identity", "result": "alert_recommended"}, "high"),
        ("TBML-OWNER", 1, "Vessel owner on a list", {"kind": "vessel_owner_listed", "result": "alert_recommended"}, "high"),
        ("TBML-EDD", 1, "High-risk corridor", {"kind": "high_risk_corridor", "result": "edd"}, "medium"),
        ("TBML-DUAL", 1, "Dual-use goods", {"kind": "dual_use_goods"}, "high"),
    ):
        db.insert("scr.tbml_rule", rule_id=rid, version_no=ver, name=name, predicate_json=json.dumps(pred), severity=sev, active=1)
    db.insert("scr.goods_classification_rule", rule_id="GR-PUMP", hs_prefix="8413", keyword=None, classification="dual_use", control_list_ref="SYN-CL-2B", needs_human=0, priority_no=10)
    db.insert("scr.goods_classification_rule", rule_id="GR-WINE", hs_prefix="2204", keyword=None, classification="sharia_prohibited", control_list_ref=None, needs_human=0, priority_no=5)
    db.insert("scr.goods_classification_rule", rule_id="GR-WINE-KW", hs_prefix=None, keyword="wine", classification="sharia_prohibited", control_list_ref=None, needs_human=0, priority_no=6)
    db.insert("scr.goods_classification_rule", rule_id="GR-VALVE-KW", hs_prefix=None, keyword="pressure valve", classification="controlled", control_list_ref="SYN-CL-2C", needs_human=0, priority_no=20)


def party(ref: str, name: str, country: str = "AE", *, role: str = "applicant", variants: list[str] | None = None, identifiers: list[str] | None = None) -> dict[str, Any]:
    return {"party_ref": ref, "role": role, "original_name": name, "script": "latin", "normalised_name": "", "legal_form": "", "variants": variants or [], "country": country,
            "identifiers": identifiers or []}


def screening_body(ref: str = "PRS-1", *, parties: list | None = None, vessels: list | None = None, ports: list | None = None, goods: list | None = None, moment: str = "presentation",
                   run_id: str = "") -> dict[str, Any]:
    return {"presentation_ref": ref, "run_id": run_id, "screening_moment": moment, "parties": parties or [], "vessels": vessels or [], "ports": ports or [], "goods": goods or []}
