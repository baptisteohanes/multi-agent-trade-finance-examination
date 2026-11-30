from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from mcp_adapters.app import Deps, create_app
from mcp_adapters.backends import BackendRefused, DocsClient, ServiceClient
from mcp_adapters.contract import Contract
from mcp_adapters.data import SqlReader
from mcp_adapters.lease import Lease
from mcp_adapters.routes import build_registry
from mcp_adapters.servers import build_modules
from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider

OUT = Path(__file__).resolve().parents[2] / "agents" / "build" / "out"
DATASET = Path(__file__).resolve().parents[3] / "data" / "dataset"
NOW = 1_800_000_000.0
TENANT = str(uuid.uuid4())
PLATFORM = str(uuid.uuid4())
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
REF = "PRS-1"
CREDIT = "DLC-26-0031"
DOC = "6b0f1c1e-0000-4000-8000-000000000001"
SNAPSHOT = "rb-demo-2026-11"
CLOCK = datetime(2026, 11, 23, 6, 30, tzinfo=timezone.utc)          # Monday 10:30 in Dubai: banking day 3 of a presentation made on Wednesday 2026-11-18
AGENTS = {"mcp-tf-extraction": "tf-extraction", "mcp-tf-examination": "tf-examination", "mcp-tf-sharia": "tf-sharia", "mcp-tf-screening": "tf-screening",
          "mcp-tf-screening-actions": "tf-screening", "mcp-tf-release": "tf-release", "mcp-tf-release-actions": "tf-release", "mcp-tf-supervisor": "tf-supervisor"}


def token(role: str = "Svc.Apim") -> str:
    claims = {"iss": ISSUER, "tid": TENANT, "aud": PLATFORM, "exp": int(NOW + 3600), "nbf": int(NOW - 10), "oid": str(uuid.uuid4()), "roles": [role], "ver": "2.0", "idtyp": "app", "azp": str(uuid.uuid4())}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "k1"})


def headers(agent: str | None = "tf-extraction", role: str = "Svc.Apim") -> dict[str, str]:
    h = {"Authorization": f"Bearer {token(role)}"}
    if agent:
        h["x-tf-agent"] = agent
        h["x-tf-agent-oid"] = str(uuid.uuid4())
    return h


class FakeLeases:
    def __init__(self) -> None:
        self.leases: dict[tuple[str, str], Lease] = {(REF, agent): Lease(REF, f"STEP-{agent[3:6].upper()}-01", agent, "3", "live", SNAPSHOT if agent in ("tf-examination", "tf-sharia") else None)
                                                     for agent in set(AGENTS.values())}
        self.leases[(REF, "tf-extraction")] = Lease(REF, "STEP-EXT-01", "tf-extraction", "3", "live")
        self.calls: list[tuple[str, str]] = []
        self.delay = 0.0

    def active(self, presentation_ref: str, agent_name: str) -> Lease | None:
        self.calls.append((presentation_ref, agent_name))
        time.sleep(self.delay)
        return self.leases.get((presentation_ref, agent_name))


class FakeDocs:
    """Stands in for docs-service behind DocsClient. Records the calls and answers in the shape docs-service returns."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.refuse: BackendRefused | None = None
        self.delay = 0.0
        self.save_result: dict[str, Any] = {"saved": True, "extraction_result_id": "e1", "validation_errors": []}
        self.lines = ["INVOICE"]                      # the layout text of page 1 of DOC
        self.fields_result: dict[str, Any] = {"documents": [{"document_id": DOC, "document_type": "commercial_invoice", "fields": [
            {"field_id": "invoice_number", "present": True, "untrusted_value": "INV-2026-77", "untrusted_original_text": "INV-2026-77", "translation": "", "page": 1, "confidence": 0.97, "review_status": "confirmed"}]}],
            "blocked_by_pending_fields": []}
        self.pending_fields = 0

    def _do(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        time.sleep(self.delay)
        if self.refuse:
            raise self.refuse

    def documents(self, ref: str) -> dict[str, Any]:
        self._do("documents", ref)
        return {"presentation_ref": ref, "documents": [{"document_id": DOC, "declared_type": "commercial_invoice", "language_hint": "en", "page_count": 2, "sha256": "a" * 64, "malware_scan": "clean", "prompt_shields": "clean"}]}

    def layout(self, ref: str, doc: str, a: int, b: int) -> dict[str, Any]:
        self._do("layout", ref, doc, a, b)
        return {"document_id": doc, "pages": [{"page": 1, "width": 8.5, "height": 11.0, "unit": "inch", "lines": [{"untrusted_text": t, "bbox": [1.0, 1.0, 2.0, 2.0], "min_word_confidence": 0.9} for t in self.lines], "tables": [], "selection_marks": []}]}

    def save_extraction(self, ref: str, body: dict[str, Any]) -> dict[str, Any]:
        self._do("save", ref, body)
        return self.save_result

    def fields(self, ref: str, document_id: str) -> dict[str, Any]:
        self._do("fields", ref, document_id)
        return self.fields_result

    def review_status(self, ref: str) -> dict[str, Any]:
        self._do("review_status", ref)
        return {"presentation_ref": ref, "complete": self.pending_fields == 0, "fields_pending": self.pending_fields, "fields_total": 5, "awaiting_extraction": [], "not_processed": []}


class Recorder:
    """Base of the fake simulators: records each call (name, arguments) and can refuse."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple]] = []
        self.refuse: BackendRefused | None = None

    def _do(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        if self.refuse:
            raise self.refuse


def _event(event_id: int, kind: str, day: str, role: str) -> dict[str, Any]:
    return {"event_id": str(event_id), "type": kind, "date": f"{day}T06:00:00Z", "recorded_by_role": role, "evidence": []}


BASE_EVENTS = [_event(1, "PROMISE", "2026-10-23", "Customer"), _event(2, "PURCHASE", "2026-10-30", "Bank trade desk"), _event(3, "POSSESSION", "2026-11-11", "Bank trade operations"),
               _event(4, "SALE", "2026-11-17", "Bank trade desk")]


class FakeTf(Recorder):
    """``sim-trade-finance`` as its README describes it, including keys beyond the tool contract (which the adapters must drop) and the dataset's own term keys."""

    def __init__(self) -> None:
        super().__init__()
        self.events_list = [dict(e) for e in BASE_EVENTS]
        self.contract_rows: list[dict[str, Any]] = [{
            "contract_id": "MUR-26-0031", "murabaha_ref": "MUR-26-0031", "contract_type": "murabaha", "customer_name": "Al Noor Foods LLC", "currency": "USD", "cost_price": "40000.00", "status": "open",
            "sale_figures": {"cost": "40000.00", "profit": "USD 2,400.00", "sale_price": "USD 42,400.00"},       # what sim-trade-finance returns: figures from the dataset term keys
            "terms": [{"clause": k, "untrusted_text": v} for k, v in (
                ("cost_price", "USD 40,000.00"), ("profit_amount", "USD 2,400.00"), ("selling_price", "USD 42,400.00"), ("profit_basis", "fixed lump sum agreed at the time of sale"),
                ("payment_terms", "single payment 180 days after the sale date"), ("late_payment_clause", "Late payment: the customer undertakes to donate to charity an amount equal to the delay."),
                ("agency", "none"), ("supplier_relationship", "independent"))]}]
        self.qualifying = True

    def credit(self, credit_ref: str) -> dict[str, Any]:
        self._do("credit", credit_ref)
        return {"credit_ref": credit_ref, "rules": "UCP 600", "applicant_name": "Al Noor Foods LLC", "beneficiary_id": "BEN-001", "amount": "46000.00", "currency": "USD", "tolerance_plus_percent": 5.0,
                "tolerance_minus_percent": 5.0, "expiry_date": "2026-12-15", "expiry_place": None, "latest_shipment_date": "2026-11-10", "presentation_days": 21, "product": "murabaha", "sharia_clause_flag": True,
                "version_no": 1, "status": "active", "untrusted_fields": [{"tag": "46A", "item": 1, "untrusted_text": "SIGNED COMMERCIAL INVOICE IN 3 COPIES"}], "amendments": []}

    def contracts(self, credit_ref: str) -> dict[str, Any]:
        self._do("contracts", credit_ref)
        return {"credit_ref": credit_ref, "qualifying_clause_present": self.qualifying, "contracts": [dict(c) for c in self.contract_rows]}

    def events(self, contract_id: str) -> dict[str, Any]:
        self._do("events", contract_id)
        return {"murabaha_ref": contract_id, "events": [dict(e) for e in self.events_list]}

    def approved_case(self, ref: str) -> dict[str, Any]:
        self._do("approved_case", ref)
        return {"state": "cleared", "settlement_ref": f"STL-{ref}", "credit_ref": "LC-001", "approved_amount": "46000.00", "currency": "USD", "value_date_from": "2026-11-23", "value_date_to": "2026-11-25",
                "gates": [{"gate": "G1", "applicable": True, "approved": True, "token_id": "t1", "approver_role": "Examiner", "signed_at": "2026-11-20T10:00:00Z"}], "hold_status": "none",
                "beneficiary_record_ref": "BEN-001", "beneficiary_bank_bic": "SYNBAEXXXXX", "untrusted_credit_charges": "ALL CHARGES ARE FOR THE APPLICANT'S ACCOUNT",
                "untrusted_instructions_credit": "", "untrusted_instructions_presentation": "", "above_second_approval_limit": False,
                "internal_note": "not part of the contract"}

    def fee_quote(self, ref: str, settlement_ref: str) -> dict[str, Any]:
        self._do("fee_quote", ref, settlement_ref)
        return {"fee_quote_id": "FQ-1", "fee_service_version": "fees-ab12cd34", "items": [{"code": "ISSUANCE", "description": "actual cost", "amount": "50.00", "currency": "USD"}], "total": "50.00",
                "currency": "USD", "expires_at": "2026-11-23T11:30:00Z"}


class FakeScr(Recorder):
    def reference(self, dataset: str, key: str) -> dict[str, Any]:
        self._do("reference", dataset, key)
        return {"dataset": dataset, "dataset_version": "v1", "retrieved_at": "2026-11-23T06:30:00Z", "records": [{"record_id": "R1", "attributes": [{"name": "iso2", "value": "XQ"}]}]}

    def classify(self, body: dict[str, Any]) -> dict[str, Any]:
        self._do("classify", body)
        return {"classification_version": "goods-v1", "goods": [{"goods_ref": g["goods_ref"], "classes": ["none"], "control_list_refs": [], "sharia_prohibited": False, "needs_human": False} for g in body["goods"]]}

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        self._do("submit", body)
        return {"run_id": body["run_id"] or "RUN-1", "status": "complete", "lists": [], "matching_settings_id": "m1", "thresholds_id": "t1", "results": [], "tbml": {"rule_set_version": "tbml-v1", "flags": []},
                "country_risk": {"route_to_edd": False, "reasons": []}, "overall_outcome": "clear", "moment": "presentation"}

    def goods(self, ref: str) -> dict[str, Any]:
        self._do("goods", ref)
        return {"status": "complete", "classification_version": "goods-v1", "goods": [{"goods_ref": "G1", "untrusted_description_excerpt": "pumps", "classes": ["none"], "sharia_prohibited": False, "needs_human": False}]}


class FakeCbs(Recorder):
    def place_hold(self, body: dict[str, Any]) -> dict[str, Any]:
        self._do("place_hold", body)
        return {"hold_ref": "hold-1", "placed_at": "2026-11-23T06:30:00Z", "clocks_started": True}

    def raise_alert(self, body: dict[str, Any]) -> dict[str, Any]:
        self._do("raise_alert", body)
        return {"alert_ref": "alert-1", "raised_at": "2026-11-23T06:30:00Z"}


class FakePay(Recorder):
    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        self._do("submit", body)
        return {"submission_ref": "pay-1", "status": "accepted", "refusal_reason_code": "", "refusal_detail": ""}


# ---------------------------------------------------------------------------------------------------------------- SQLite world with the reference data
WORLD_DDL = """
CREATE TABLE v_case_state (presentation_ref TEXT, credit_ref TEXT, presentation_date TEXT, place TEXT, state TEXT, hold_overlay INTEGER, stopped_overlay INTEGER, manual_queue_overlay INTEGER,
  supervisor_risk TEXT, state_since TEXT, issue_by TEXT, handoff_target_by TEXT);
CREATE TABLE v_gate_status (gate_id TEXT, presentation_ref TEXT, gate TEXT, status TEXT, required_role TEXT, opened_at TEXT, deadline TEXT, closed_at TEXT, decision TEXT, token_audience TEXT, signed_at TEXT);
CREATE TABLE rulebook_passage (passage_key INTEGER PRIMARY KEY AUTOINCREMENT, snapshot_id TEXT, passage_id TEXT, corpus TEXT, source TEXT, clause TEXT, title TEXT, passage_text TEXT, version_no TEXT, licence_ref TEXT);
CREATE TABLE murabaha_rule (rule_id TEXT, version_no INTEGER, description TEXT, rule_json TEXT, active INTEGER);
CREATE TABLE calendar_place (place TEXT, time_zone TEXT, weekend_days TEXT, coverage_from TEXT, coverage_to TEXT, label TEXT);
CREATE TABLE holiday_calendar (place TEXT, calendar_date TEXT, name TEXT, is_banking_day INTEGER);
CREATE TABLE app_setting (setting_key TEXT, setting_value TEXT);
CREATE TABLE step_lease (presentation_ref TEXT, step_id TEXT, agent_name TEXT, agent_version TEXT, mode TEXT, corpus_snapshot TEXT, opened_at TEXT, expires_at TEXT, closed_at TEXT);
CREATE TABLE v_case_findings (presentation_ref TEXT, finding_id TEXT, category TEXT, severity TEXT, decision TEXT, decided_at TEXT);
"""
_SCHEMA_PREFIX = re.compile(r"\b(wf|apr|tfs|tf|dir)\.")


class _Cur:
    def __init__(self, cur: sqlite3.Cursor) -> None:
        self._cur = cur

    def execute(self, sql: str, params: Any = ()) -> "_Cur":
        self._cur.execute(_SCHEMA_PREFIX.sub("", sql), tuple(params))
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


class _Conn:
    def __init__(self, world: "World") -> None:
        self._world = world

    def cursor(self) -> _Cur:
        return _Cur(self._world.raw.cursor())

    def close(self) -> None:
        pass


class World:
    """The tables the adapters read, in SQLite, filled from the dataset files (rulebook paraphrase, Murabaha rules, holiday calendar) and a seeded presentation."""

    def __init__(self) -> None:
        self.raw = sqlite3.connect(":memory:", check_same_thread=False)
        self.raw.executescript(WORLD_DDL)
        self.lock = threading.Lock()
        self.queries: list[str] = []
        self._load_dataset()
        self.seed_presentation()

    def connect(self, **_: Any) -> _Conn:
        return _Conn(self)

    def reader(self) -> SqlReader:
        return SqlReader(self.connect)

    def _load_dataset(self) -> None:
        rb = json.loads((DATASET / "rulebook" / "passages.json").read_text(encoding="utf-8"))
        for p in rb["passages"]:
            self.raw.execute("INSERT INTO rulebook_passage (snapshot_id, passage_id, corpus, source, clause, title, passage_text, version_no, licence_ref) VALUES (?,?,?,?,?,?,?,?,?)",
                             (rb["snapshot_id"], p["passage_id"], p["corpus"], p["source"], p["clause"], p["title"], p["passage_text"], rb["version_no"], rb["licence_ref"]))
        for r in json.loads((DATASET / "reference" / "murabaha_rules.json").read_text(encoding="utf-8"))["rows"]:
            self.raw.execute("INSERT INTO murabaha_rule VALUES (?,?,?,?,?)", (r["rule_id"], r["version_no"], r["description"], json.dumps(r["rule_json"]), 1 if r["active"] else 0))
        cal = json.loads((DATASET / "reference" / "holiday_calendar.json").read_text(encoding="utf-8"))
        pl = cal["place"]
        self.raw.execute("INSERT INTO calendar_place VALUES (?,?,?,?,?,?)", (pl["place"], pl["time_zone"], pl["weekend_days"], pl["coverage_from"], pl["coverage_to"], pl["label"]))
        for h in cal["holidays"]:
            self.raw.execute("INSERT INTO holiday_calendar VALUES (?,?,?,?)", (pl["place"], h["date"], h["name"], 0))
        for k, v in (("ESCALATION_BANKING_DAYS", "2,3,4"), ("ESCALATION_LOCAL_TIME", "09:00"), ("ISSUE_BY_BANKING_DAY", "5"), ("ISSUE_BY_LOCAL_TIME", "17:00")):
            self.raw.execute("INSERT INTO app_setting VALUES (?,?)", (k, v))

    def seed_presentation(self) -> None:
        self.raw.execute("INSERT INTO v_case_state VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (REF, CREDIT, "2026-11-18", "Dubai", "UNDER_EXAMINATION", 0, 0, 0, "normal", "2026-11-19 08:00:00.000", "2026-11-25 13:00:00.000", "2026-11-25 09:00:00.000"))

    def execute(self, sql: str, params: Any = ()) -> None:
        self.raw.execute(sql, params)


@pytest.fixture(scope="session")
def contract() -> Contract:
    return Contract.load(OUT)


class Env:
    def __init__(self, contract: Contract) -> None:
        self.contract = contract
        self.leases = FakeLeases()
        self.docs = FakeDocs()
        self.tf, self.scr, self.cbs, self.pay = FakeTf(), FakeScr(), FakeCbs(), FakePay()
        self.world = World()
        self.modules = build_modules(docs=self.docs, tf=self.tf, scr=self.scr, cbs=self.cbs, pay=self.pay, reader=self.world.reader(), fulltext=False, clock=lambda: CLOCK)     # type: ignore[arg-type]
        self.authenticator = Authenticator(AuthConfig(TENANT, frozenset({PLATFORM})), build_registry(contract), StaticSigningKeyProvider({"k1": KEY.public_key()}), clock=lambda: NOW)
        self.deadline = 5.0

    def client(self) -> TestClient:
        return TestClient(create_app(Deps(self.contract, self.authenticator, self.leases, self.modules, self.deadline)))      # type: ignore[arg-type]


@pytest.fixture
def env(contract: Contract) -> Env:
    return Env(contract)
