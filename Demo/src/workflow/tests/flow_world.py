"""The scenario harness of the state machine: the REAL orchestrator, activities, case operations, event service, approval service (signing, SoD, limit) and gate verification,
running on SQLite under the simulated Durable context, with the outside world replaced by fakes: the bank systems (``FakeBank``), Foundry (``ScriptedRunner``: scripted model outputs that go through
the REAL post-checks and the REAL approval policies), email and blob storage. Fakes live here only: no production code path contains one.

A ``Driver`` is the scripted human: whenever the orchestrator waits for a person it acts (reviews the fields, decides findings, signs gates through the real approval service, raises the events
through the real event API), so a scenario is a ``Plan`` and the assertions are on structured outcomes: states, events, tokens, rows.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

import support
from approval_service.db import Db as ApprovalDb
from approval_service.service import ApprovalService, Refused
from conftest import NOW, World
from durable_sim import Deadlock, SimContext
from runtime.approval_policies import decide_approval
from runtime.post_checks import run_post_checks
from tf_workflow.activities import names
from tf_workflow.activities.handlers import WorkflowActivities
from tf_workflow.api.events import EventRefused, EventService, Outcome
from tf_workflow.orchestration.presentation import presentation_orchestrator
from tf_workflow.services.casedata import CaseData
from tf_workflow.services.caseops import CaseOps
from tf_workflow.services.clients import Reply, ServiceError
from tf_workflow.services.facts import CaseFacts
from tf_workflow.services.gates import GateStore
from tf_workflow.services.notices import NoticeService
from tfdemo_common.approval import ApprovalTokenVerifier, StaticPublicKeyProvider
from tfdemo_common.auth import UserIdentity
from tfdemo_common.calendar import eocn_deadline
from tfdemo_common.hashing import evidence_hash

UTC = timezone.utc
REF = "PRS-1"
D1, D2 = "11111111-0000-4000-8000-000000000001", "22222222-0000-4000-8000-000000000002"
APPROVAL_KEY = ec.generate_private_key(ec.SECP256R1())
KID = "https://kv.invalid/keys/tf-approval-signing/" + "0123456789abcdef0123456789abcdef"


# ------------------------------------------------------------------------------------------------ persona and key doubles
PERSONAS = {
    "examiner": ("Examiner",), "examiner2": ("Examiner",), "examlead": ("Examiner", "ExamTeamLead"), "sharia": ("ShariaBoard",), "sharia2": ("ShariaBoard",),
    "compliance": ("Compliance.Officer",), "compliance2": ("Compliance.Officer",), "second": ("SecondApprover",), "second2": ("SecondApprover",), "tradeops": ("TradeOps.Officer",),
    "head": ("HeadTradeOps",), "rm": ("RelationshipManager",), "auditor": ("Auditor.ReadOnly",), "dual": ("ShariaBoard", "Compliance.Officer"), "everything": ("Examiner", "SecondApprover"),
}
USERS = {name: {"oid": str(uuid.uuid5(uuid.NAMESPACE_DNS, name)), "upn": f"{name}@example.test", "roles": roles} for name, roles in PERSONAS.items()}


class LocalSigner:
    def key_id(self) -> str:
        return KID

    def sign(self, signing_input: bytes) -> bytes:
        r, s = decode_dss_signature(APPROVAL_KEY.sign(signing_input, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")


class ApprovalAdapter:
    """The workflow's ``ApprovalClient`` surface over the REAL approval service (its rules, its ledger writes, its SoD checks)."""

    def __init__(self, service: ApprovalService) -> None:
        self.service = service
        self.calls: list[tuple[str, str, str]] = []
        self.refuse: dict[str, tuple[int, str]] = {}

    def open_gate(self, ref: str, gate: str, evidence_hash: str, *, deadline: str | None, allowed: list[str]) -> Reply:
        self.calls.append((ref, gate, evidence_hash))
        if gate in self.refuse:
            return Reply(*self.refuse[gate][:1], {"error": self.refuse[gate][1]})
        body: dict[str, Any] = {"presentation_ref": ref, "gate": gate, "evidence_hash": evidence_hash, "allowed_decisions": allowed}
        if deadline:
            body["deadline"] = deadline
        try:
            status, view = self.service.open_gate(body)
        except Refused as exc:
            return Reply(exc.status, {"error": exc.code})
        return Reply(status, view)


class FakeEmail:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.ok = True

    def send(self, to: str, subject: str, plain_text: str) -> tuple[bool, str]:
        if not self.ok:
            return False, "http 500"
        self.sent.append((to, subject, plain_text))
        return True, "http 202"


class FakeBlobs:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.fail = False

    def put(self, container: str, name: str, data: bytes, content_type: str = "application/json") -> str:
        if self.fail:
            raise ServiceError(0, "ConnectionError")
        self.objects[(container, name)] = data
        return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------------------------------------ the bank systems
class FakeBank:
    """What the workflow may call at core banking, trade finance and the payment hub. Fault switches are plain attributes."""

    def __init__(self, world: "FlowWorld") -> None:
        self.w = world
        self.hold_list: list[dict[str, Any]] = []
        self.refusal_mode = "ok"            # ok | rejected | conflict
        self.refusal_5xx_first = 0          # the first n intake calls answer 503
        self.refusal_calls = 0
        self.refusals: dict[str, dict[str, Any]] = {}
        self.issuance: dict[str, dict[str, Any]] = {}
        self.issuance_errors: dict[str, str] = {}   # bank_ref -> the error code the intake answers (422) for a record with that bank_ref
        self.issuance_calls = 0
        self.release_error: str | None = None
        self.fee_quote_forbidden = False
        self.hub_refusal: str | None = None
        self.payments: list[dict[str, Any]] = []
        self.hub_down = False
        self.approved_calls: list[dict[str, Any]] = []
        self.approved_case_mode = "ok"      # ok | 5xx | an HTTP status (403, 404, 409, 422)

    # -- core banking
    def holds(self, ref: str) -> list[dict[str, Any]]:
        return [json.loads(json.dumps(h)) for h in self.hold_list if h["presentation_ref"] == ref]

    def add_hold(self, ref: str, run_id: str, *, reason: str = "SANCTIONS_POTENTIAL_MATCH", amount: str = "95000.0000", currency: str = "USD") -> dict[str, Any]:
        now = self.w.now
        calendar = self.w.data.calendar("Dubai")
        hold = {"hold_id": str(uuid.uuid4()), "presentation_ref": ref, "screening_run_id": run_id, "amount": amount, "currency": currency, "reason_code": reason, "placed_by_agent": "screening",
                "placed_at": now.isoformat(), "status": "open", "released_at": None, "release_token_id": None,
                "clocks": [{"clock_type": "freeze", "started_at": now.isoformat(), "due_at": (now + timedelta(hours=24)).isoformat(), "fired_at": None},
                           {"clock_type": "eocn", "started_at": now.isoformat(), "due_at": eocn_deadline(calendar, now).isoformat(), "fired_at": None}]}
        hold["evidence_hash"] = evidence_hash({"hold_id": hold["hold_id"], "presentation_ref": ref, "screening_run_id": run_id, "reason_code": reason, "currency": currency, "amount": amount})
        self.hold_list.append(hold)
        return hold

    def place_hold(self, ref: str, run_id: str, entity_refs: list[str], reason_code: str) -> Reply:
        if any(h["presentation_ref"] == ref and h["status"] == "open" for h in self.hold_list):
            return Reply(200, {"hold_ref": "existing"})
        self.add_hold(ref, run_id, reason=reason_code)
        return Reply(201, {"hold_ref": "new"})

    def release_hold(self, hold_id: str, token: str) -> Reply:
        if self.release_error:
            return Reply(403, {"error": self.release_error})
        hold = next(h for h in self.hold_list if h["hold_id"] == hold_id)
        hold["status"], hold["released_at"] = "released", self.w.now.isoformat()
        return Reply(200, {"hold_id": hold_id, "status": "released"})

    def create_approved_case(self, body: dict[str, Any]) -> Reply:
        """``POST /tf/approved-cases``: the owner derives the rest (beneficiary, USD amount, the G4 requirement) and is idempotent; a different body for the same presentation is a 409."""
        self.approved_calls.append(dict(body))
        if self.approved_case_mode == "5xx":
            return Reply(503, {"error": "SIM_FAULT"})
        if self.approved_case_mode != "ok":
            return Reply(int(self.approved_case_mode), {"error": "APPROVED_CASE_REFUSED"})
        ref = body["presentation_ref"]
        existing = self.w.sql.q("SELECT credit_ref, amount, currency FROM v_approved_case WHERE presentation_ref = ?", (ref,))
        if existing:
            return Reply(200, {"presentation_ref": ref}) if existing[0] == (body["credit_ref"], body["amount"], body["currency"]) else Reply(409, {"error": "APPROVED_CASE_CONFLICT"})
        params = self.w.approved_params[ref]
        self.w.sql.raw.execute("INSERT INTO v_approved_case VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'BANKAEXX')", (ref, body["credit_ref"], params["beneficiary"], body["amount"], body["currency"], body["amount"],
                                                                                                         None if params["g4_required"] is None else int(params["g4_required"]), body["settlement_ref"]))
        self.w.sql.raw.commit()
        return Reply(201, {"presentation_ref": ref})

    # -- trade finance: refusal intake (RJ-11) and fee quotes
    def submit_refusal(self, package: dict[str, Any], g1_token: str, editor_oids: list[str]) -> Reply:
        self.refusal_calls += 1
        if self.refusal_5xx_first and self.refusal_calls <= self.refusal_5xx_first or self.refusal_mode == "5xx":
            raise ServiceError(503, "SIMULATED_FAULT")
        if self.refusal_mode == "rejected":
            return Reply(422, {"status": "rejected", "reason_code": "SIMULATED_REJECTION"})
        if self.refusal_mode == "conflict":
            return Reply(409, {"error": "BODY_CONFLICT"})
        known = self.refusals.get(package["presentation_ref"])
        self.refusals[package["presentation_ref"]] = {"package": package, "g1_token": g1_token, "editors": editor_oids}
        return Reply(200 if known else 201, {"status": "duplicate" if known else "accepted"})

    def record_issuance(self, package_id: str, record: dict[str, Any]) -> Reply:
        self.issuance_calls += 1
        if self.issuance_calls > 40:
            raise RuntimeError("the issuance record is being sent in a loop")                    # a flow that loops fails the test instead of hanging it
        code = self.issuance_errors.get(str(record.get("bank_ref")))
        if code:                                                                                 # a record the intake refuses (a bad payload): ``{"error": code}``, like the real 422
            return Reply(422, {"error": code})
        self.issuance[package_id] = record
        return Reply(200, {"status": "recorded"})

    def fee_quote(self, ref: str, settlement_ref: str) -> Reply:
        if self.fee_quote_forbidden:
            return Reply(403, {"error": "ROLE_NOT_ALLOWED"})
        existing = self.w.data.latest_fee_quote(ref)
        if existing is not None and existing["expires_at"] > self.w.now:
            return Reply(200, {"fee_quote_id": existing["fee_quote_id"], "expires_at": existing["expires_at"].isoformat()})
        quote_id = "FQ-" + uuid.uuid4().hex[:10].upper()
        expires = self.w.now + timedelta(minutes=60)
        self.w.sql.raw.execute("INSERT INTO v_fee_quote VALUES (?, ?, '350.00', 'USD', ?, ?)", (quote_id, ref, self.w.now.isoformat(), expires.isoformat()))
        self.w.sql.raw.commit()
        return Reply(201, {"fee_quote_id": quote_id, "expires_at": expires.isoformat()})

    # -- payment hub
    def payment_intent(self, ref: str, fee_quote_id: str) -> Reply:
        quote = self.w.data.fee_quote_row(fee_quote_id)
        if quote is None:
            return Reply(409, {"error": "NO_FEE_QUOTE"})
        sha = hashlib.sha256(f"{ref}|{fee_quote_id}".encode()).hexdigest()
        return Reply(200, {"presentation_ref": ref, "fee_quote_id": fee_quote_id, "g4_evidence_hash": evidence_hash({"instruction_sha256": sha, "fee_quote_id": fee_quote_id}),
                           "fee_quote_expires_at": quote["expires_at"].isoformat(), "instruction_sha256": sha})

    def payment_state(self, ref: str) -> list[dict[str, Any]]:
        if self.hub_down:
            raise ServiceError(0, "ConnectionError")
        return [dict(p) for p in self.payments if p["presentation_ref"] == ref]

    def submit_payment(self, ref: str, args: dict[str, Any]) -> dict[str, Any]:
        """The hub's decision (its own checks are tested in sim-payment-hub); here: a configured refusal or accept and record. Instruction ids are GUIDs like the hub's."""
        if self.hub_refusal:
            row = {"presentation_ref": ref, "instruction_id": str(uuid.uuid4()), "status": "held", "reason_code": self.hub_refusal}
            self.payments.append(row)
            return {"submission_ref": row["instruction_id"], "status": "refused", "refusal_reason_code": self.hub_refusal, "refusal_detail": ""}
        row = {"presentation_ref": ref, "instruction_id": str(uuid.uuid4()), "status": "released"}
        self.payments.append(row)
        return {"submission_ref": row["instruction_id"], "status": "accepted", "refusal_reason_code": "", "refusal_detail": ""}

    def manual_release(self, ref: str) -> str:
        """What payments operations do at the hub (RL-3, the hub's ``manual-release``): the refused instruction of the presentation is released once its blocker is gone. Returns its id."""
        row = next(p for p in reversed(self.payments) if p["presentation_ref"] == ref and p["status"] != "released")
        row["status"] = "released"
        row.pop("reason_code", None)
        return str(row["instruction_id"])


# ------------------------------------------------------------------------------------------------ Foundry: scripted outputs through the real post-checks and approval policies
def sample(schema: dict[str, Any]) -> Any:
    """A minimal instance of a strict JSON schema (first enum value, empty arrays, zero, empty strings)."""
    t = schema.get("type")
    t = t[0] if isinstance(t, list) else t
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        return {k: sample(v) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        return []
    if t == "integer":
        return 0
    if t == "number":
        return 0.0
    if t == "boolean":
        return False
    return ""


@dataclass
class Step:
    """One scripted agent step: ``output(env, tools)`` builds the model output; ``tools(env)`` lists the tool calls the agent attempts (each goes through the workflow's approval policy)."""

    output: Callable[[dict[str, Any], list[dict[str, Any]]], dict[str, Any]] | Exception
    tools: Callable[[dict[str, Any]], list[tuple[str, dict[str, Any]]]] | None = None


class ScriptedRunner:
    def __init__(self, world: "FlowWorld") -> None:
        self.w = world
        self.script: dict[str, list[Step]] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.deleted: list[str] = []
        self.errors: list[str] = []
        self.n = 0

    def delete_conversations(self, ref: str) -> int:
        self.deleted.append(ref)
        return 1

    def run(self, req: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._run(req)
        except Exception as exc:
            self.errors.append(f"{type(exc).__name__}: {exc}")
            raise

    def _run(self, req: dict[str, Any]) -> dict[str, Any]:
        agent, env = req["agent_name"], req["envelope"]
        self.calls.append((agent, env))
        store, ref, step_id = self.w.store, env["presentation_ref"], env["step_id"]
        if not store.agent_enabled(agent):
            return {"outcome": "manual_queue", "reason": "agent stopped"}
        queue = self.script.get(agent)
        if not queue:
            raise AssertionError(f"no scripted step left for {agent} ({step_id})")
        step = queue.pop(0)
        if isinstance(step.output, Exception):
            raise step.output
        self.n += 1
        tools: list[dict[str, Any]] = []
        for tool, args in (step.tools(env) if step.tools else []):
            decision = decide_approval(store, "live", agent, ref, tool, args)
            store.log_approval(f"req-{self.n}-{tool}", ref, step_id, agent, tool, hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest(), decision)
            result: dict[str, Any] = {"tool": tool, "approved": decision.approve, "reason": decision.reason}
            if decision.approve:
                result["effect"] = self.w.effect(tool, ref, args)
            tools.append(result)
        output = step.output(env, tools)
        output.update(presentation_ref=ref, step_id=step_id)
        checks = run_post_checks(agent, env, output, store, "live")
        store.save_proposal(ref, step_id, agent, "1", self.w.registry.get(agent).instructions_sha256, output, checks, None)
        return {"outcome": "proposal", "status": output.get("status"), "checks_passed": bool(checks.passed), "failed_checks": [f["code"] for f in checks.failures],
                "correction_needed": list(checks.correction_items), "run_id": f"resp_{self.n}", "output_cap_reached": False, "rate_limit_retries": 0}


# ------------------------------------------------------------------------------------------------ the world
class FlowWorld(World):
    def __init__(self, *, now: datetime = NOW, g4_ttl_minutes: int = 60, keys: Any = None) -> None:
        self.sim: SimContext | None = None
        self._base_now = now
        super().__init__(now=now)
        self.email, self.blobs = FakeEmail(), FakeBlobs()
        self.data = CaseData(self.db, clock=self.clock)
        self.gates = GateStore(self.db, self.events, clock=self.clock)
        self.bank = FakeBank(self)
        self.approved_params: dict[str, dict[str, Any]] = {}
        self.approval_service = ApprovalService(ApprovalDb(self.sql.connect), LocalSigner(), ttl_seconds=1800, clock=self.clock)
        self.approvals = ApprovalAdapter(self.approval_service)
        self.keys = keys or StaticPublicKeyProvider({KID: APPROVAL_KEY.public_key()})
        self.verifier = ApprovalTokenVerifier(self.keys, audience="workflow", clock=lambda: self.now.timestamp(), skew_seconds=60)
        self.facts = CaseFacts(self.data, self.gates, self.bank, self.verifier, clock=self.clock)
        self.store = type(self.store)(self.db, self.docs, self.registry, clock=self.clock, facts=self.facts)
        self.notices = NoticeService(self.db, self.events, self.email, link_base="", clock=self.clock)
        self.ops = CaseOps(db=self.db, data=self.data, gates=self.gates, presentations=self.repo, events=self.events, bank=self.bank, approvals=self.approvals, notices=self.notices, blobs=self.blobs,
                           clock=self.clock)
        self.runner = ScriptedRunner(self)
        self.activities = WorkflowActivities(self.runner, self.docs, self.repo, self.ops, sleep=lambda s: None)
        self.event_service = EventService(self.db, self.data, self.gates, self.events, self.docs, self.bank, self.keys, clock=self.clock, epoch=lambda: self.now.timestamp())
        self.docs.review_complete = True
        self.docs.review_status = lambda ref: {"complete": self.docs.review_complete, "total": 2, "reviewed": 2 if self.docs.review_complete else 1}   # type: ignore[method-assign]
        self.seed_reference_data()

    # ---- time follows the simulated orchestration
    @property
    def now(self) -> datetime:                                                          # type: ignore[override]
        return self.sim.now if self.sim is not None else self._base_now

    @now.setter
    def now(self, value: datetime) -> None:
        self._base_now = value

    # ---- seeding
    def seed_reference_data(self) -> None:
        r = self.sql.raw
        for name, u in USERS.items():
            r.execute("INSERT INTO user_directory VALUES (?, ?, ?, ?, ?, 1, NULL)", (u["upn"], u["oid"], name, json.dumps(list(u["roles"])), f"{name}.mail@example.test"))
        for snapshot, corpus, passages in (("rb-demo-2026-11", "rulebook", (("UCP600-14c", "UCP 600", "Art. 14(c)"), ("UCP600-30", "UCP 600", "Art. 30"), ("UCP600-14d", "UCP 600", "Art. 14(d)"))),
                                           ("rb-demo-2026-11", "sharia", (("AAOIFI8-311", "AAOIFI SS 8", "3/1/1"),))):
            for pid, source, clause in passages:
                r.execute("INSERT INTO v_rulebook_passage VALUES (?, ?, ?, ?, ?)", (snapshot, pid, corpus, source, clause))
        for rid, spec in (("MR-REQUIRED-EVENTS", {"type": "required", "events": ["PROMISE", "PURCHASE", "POSSESSION", "SALE"]}),
                          ("MR-PURCHASE-BEFORE-SALE", {"type": "before", "first": "PURCHASE", "then": "SALE"}), ("MR-POSSESSION-BEFORE-SALE", {"type": "before", "first": "POSSESSION", "then": "SALE"}),
                          ("MR-PROMISE-FIRST", {"type": "before", "first": "PROMISE", "then": "PURCHASE"})):
            r.execute("INSERT INTO v_murabaha_rule VALUES (?, 1, ?, 1)", (rid, json.dumps(spec)))
        r.commit()

    def seed_case(self, ref: str = REF, *, credit_ref: str = "LC-1", amount: str = "90000.00", currency: str = "USD", product: str = "conventional", presentation_date: str = "2026-11-20",
                  on_board: str = "2026-11-12", invoice_total: str = "USD 126,000.00", credit_amount: str = "130000.00", beneficiary: str = "BEN-1", murabaha_order: tuple[str, ...] | None = None,
                  g4_required: bool | None = None, now: datetime | None = None, credit_currency: str = "USD", charges: str | None = None) -> dict[str, Any]:
        if now is not None:
            self._base_now = now
        r = self.sql.raw
        r.execute("INSERT OR REPLACE INTO v_credit_terms VALUES (?, ?, ?, '5', '5', '2026-12-15', '2026-11-30', 21, ?, 0, 'Full set of transport documents', 'Partial shipments allowed', 'active', ?)",
                  (credit_ref, credit_currency, credit_amount, product, charges))
        rows = {
            D1: ("commercial_invoice", {"invoice_number": "INV-77", "issuer_name": "Al Noor Trading LLC", "addressee_name": "Gulf Importers FZE", "goods_description": "Industrial hydraulic pumps, model HP-450",
                                         "hs_codes_declared": "841360", "quantity": "40 PCS", "unit_price": "3150.00", "total_amount": invoice_total, "issuer_address": "Industrial Area 4, Sharjah"}),
            D2: ("bill_of_lading", {"bl_number": "BL-9", "shipper_name": "Anadolu Makine Sanayi", "consignee": "To order", "notify_party": "Al Rashid Logistics FZE", "vessel_name": "MV SYNTHETIC STAR",
                                    "imo_number": "9000001", "port_of_loading": "Mersin, Turkey", "port_of_discharge": "Jebel Ali, UAE", "on_board_date": on_board,
                                    "carrier_name": "Synthetic Lines"}),
        }
        for doc, (declared, fields) in rows.items():
            for field_id, value in fields.items():
                r.execute("INSERT INTO v_extracted_field VALUES (?, ?, ?, ?, 1, ?, ?, NULL, 0.97, 'confirmed', '2026-11-20 06:00:00.000000', 'accepted')", (ref, doc, declared, field_id, value, value))
        for doc, text in ((D1, "Industrial hydraulic pumps, model HP-450 invoice total USD 126,000.00"), (D2, f"Shipped on board {on_board} clean on board bill of lading discharge Jebel Ali")):
            r.execute("INSERT INTO v_layout_page VALUES (?, ?, 1, ?)", (ref, doc, json.dumps({"lines": [{"content": text}]})))
        if product == "murabaha":
            order = murabaha_order or ("PROMISE", "PURCHASE", "POSSESSION", "SALE")
            for i, event in enumerate(order):
                r.execute("INSERT INTO v_murabaha_event VALUES (?, 'CT-1', ?, ?)", (credit_ref, event, f"2026-11-{1 + i:02d} 08:00:00.000000"))
        self.approved_params[ref] = {"credit_ref": credit_ref, "beneficiary": beneficiary, "g4_required": g4_required}       # sim-trade-finance resolves these itself when the workflow records the approved case
        r.commit()
        self.docs.analyse_result = {"presentation_ref": ref, "complete": True, "route_to_examiner": [], "documents": [support.doc(D1), support.doc(D2)]}
        self.start_result = self.repo.start({"presentation_ref": ref, "credit_ref": credit_ref, "presentation_date": presentation_date, "amount": amount, "currency": currency})
        return self.start_result

    # ---- agent tool effects
    def effect(self, tool: str, ref: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool == "place_hold":
            return {"hold": self.bank.place_hold(ref, args["run_id"], args["entity_refs"], args["reason_code"]).body}
        if tool == "raise_aml_alert":
            self.sql.raw.execute("INSERT INTO v_aml_alert VALUES (?, ?, ?, 'open')", (ref, args["run_id"], args["alert_type"]))
            self.sql.raw.commit()
            return {"alert": True}
        if tool == "submit_payment_instruction":
            return self.bank.submit_payment(ref, args)
        raise AssertionError(tool)

    def seed_screening_run(self, ref: str, run_id: str, *, hits: tuple[str, ...] = (), status: str = "completed") -> None:
        r = self.sql.raw
        entities = (("P-01", "beneficiary"), ("P-02", "shipper"), ("P-03", "notify_party"), ("V-01", "vessel"))
        r.execute("INSERT INTO v_screening_result VALUES (?, ?, 'initial', ?, ?, NULL, NULL, NULL, 'tbml', NULL, NULL, NULL, '[]', '{}')",
                  (run_id, ref, status, "potential_match" if hits else "clear"))
        for entity, kind in entities:
            hit = entity in hits
            r.execute("INSERT INTO v_screening_result VALUES (?, ?, 'initial', ?, ?, NULL, ?, ?, ?, ?, ?, ?, NULL, '{}')",
                      (run_id, ref, status, "potential_match" if hits else "clear", entity, kind, kind, "potential_match" if hit else "clear", "LIST-1" if hit else None, "0.9100" if hit else "0.1000"))
        r.commit()

    # ---- humans
    def user(self, persona: str, *, auth_age: int = 10) -> UserIdentity:
        u = USERS[persona]
        return UserIdentity(oid=u["oid"], upn=u["upn"], roles=frozenset(u["roles"]), auth_time=int(self.now.timestamp()) - auth_age)

    def open_gate_id(self, ref: str, gate: str) -> str:
        found = self.sql.q("SELECT gate_id FROM approval_gate WHERE presentation_ref = ? AND gate = ? AND status = 'open'", (ref, gate))
        assert found, f"no open {gate} gate"
        return found[0][0]

    def sign(self, ref: str, gate: str, decision: str, persona: str, *, hsa_reference: str | None = None, auth_age: int = 10) -> str:
        body: dict[str, Any] = {"presentation_ref": ref, "gate": gate, "gate_id": self.open_gate_id(ref, gate), "decision": decision}
        body["hsa_reference"] = hsa_reference
        return self.approval_service.sign(body, self.user(persona, auth_age=auth_age))["token_id"]

    def event(self, ref: str, name: str, body: dict[str, Any]) -> Outcome:
        return self.event_service.handle(ref, name, body)

    def state(self, ref: str = REF) -> str:
        return self.sql.q("SELECT state FROM workflow_state WHERE presentation_ref = ?", (ref,))[0][0]

    def overlays(self, ref: str = REF) -> dict[str, bool]:
        row = self.sql.q("SELECT hold_overlay, stopped_overlay, manual_queue_overlay FROM workflow_state WHERE presentation_ref = ?", (ref,))[0]
        return {"hold": bool(row[0]), "stopped": bool(row[1]), "manual_queue": bool(row[2])}

    def event_types(self, ref: str = REF) -> list[str]:
        return [r[0] for r in self.sql.q("SELECT event_type FROM workflow_event WHERE presentation_ref = ? ORDER BY event_id", (ref,))]

    def details(self, event_type: str, ref: str = REF) -> list[dict[str, Any]]:
        return [json.loads(r[0]) if r[0] else {} for r in self.sql.q("SELECT detail_json FROM workflow_event WHERE presentation_ref = ? AND event_type = ? ORDER BY event_id", (ref, event_type))]

    def manual_reasons(self, ref: str = REF) -> list[str]:
        return [d.get("reason") for d in self.details("manual_queue_entered", ref)]


# ------------------------------------------------------------------------------------------------ the scripted human
@dataclass
class Plan:
    """What the people do, per gate. ``(decision, persona)``; ``delay`` is how long after the gate opens the person acts. ``first_try`` lists (persona, expected refusal code) attempts that must fail first."""

    review: bool = True
    intake: bool = True                                                      # TradeOps submits for examination (``intake_complete``) as soon as the case is RECEIVED
    findings: dict[str, tuple[str, str]] = field(default_factory=dict)       # finding_id -> (action, persona); edited text/ reason are fixed below
    g1: tuple[str, str] | None = None
    g2: tuple[str, str] | None = None
    hsa: tuple[str, str, str] | None = None                                  # (ruling, persona, reference)
    g3: tuple[str, str] | None = None
    g4: tuple[str, str] | None = None
    issuance: dict[str, Any] | None = None
    delay: dict[str, timedelta] = field(default_factory=dict)
    first_try: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    at_state: dict[str, list[tuple[timedelta, str, dict[str, Any]]]] = field(default_factory=dict)
    mangle: dict[str, tuple[Any, timedelta | None]] = field(default_factory=dict)    # event name -> (what the orchestrator gets INSTEAD of the first delivery (a ``RawEvent``), resend the real one after this long or None)
    default_delay: timedelta = timedelta(hours=1)


class Driver:
    def __init__(self, world: FlowWorld, plan: Plan, ref: str = REF) -> None:
        self.w, self.plan, self.ref = world, plan, ref
        self.handled: set[str] = set()
        self.refusals: list[tuple[str, str, str]] = []           # (gate, persona, code) of the attempts that were refused
        self.errors: list[tuple[str, str]] = []
        self.states_seen: set[str] = set()

    def inject(self, sim: SimContext, outcome: Outcome, gate: str | None) -> None:
        delay = self.plan.delay.get(gate or "", self.plan.default_delay)
        for _, name, payload in outcome.raises:
            bad = self.plan.mangle.pop(name, None)                           # the first delivery of this event reaches the orchestrator damaged (a lost payload), and optionally the real one again later
            if bad is None:
                sim.events.append((sim.now + delay, name, payload))
                continue
            sim.events.append((sim.now + delay, name, bad[0]))
            if bad[1] is not None:
                sim.events.append((sim.now + delay + bad[1], name, payload))

    def respond(self, sim: SimContext) -> bool:
        w, plan, ref = self.w, self.plan, self.ref
        state = w.state(ref)
        did = False
        if state not in self.states_seen:
            self.states_seen.add(state)
            for delay, name, payload in plan.at_state.get(state, []):
                sim.events.append((sim.now + delay, name, payload))
                did = True
        if state == "RECEIVED" and plan.intake and "intake" not in self.handled:
            self.handled.add("intake")
            for _, name, payload in w.event(ref, "intake_complete", {}).raises:           # TradeOps submits for examination right after the uploads
                sim.events.append((sim.now + plan.delay.get("intake", timedelta(0)), name, payload))
            did = True
        if state == "EXTRACTED" and plan.review and "review" not in self.handled:
            self.handled.add("review")
            self.inject(sim, w.event(ref, "fields_review_complete", {}), "review")
            did = True
        proposal = w.data.proposal(ref, "tf-examination")
        if proposal and plan.findings and "findings" not in self.handled and not w.gates.gates(ref):
            self.handled.add("findings")
            for finding_id, (action, persona) in plan.findings.items():
                body = {"action": action}
                if action == "edit":
                    body["edited_text"] = "The presentation was made after the period allowed by the credit."
                if action == "reject":
                    body["reason_code"] = "MINOR_TYPO"
                out = w.event_service.decide_finding(ref, finding_id, w.user(persona), body)
                self.inject(sim, out, "findings")
            did = True
        for g in w.gates.gates(ref):
            if g["status"] != "open" or g["gate_id"] in self.handled:
                continue
            action = {"G1": plan.g1, "G2": plan.g2, "G3": plan.g3, "G4": plan.g4}.get(g["gate"])
            if g["gate"] == "HSA":
                action = None if plan.hsa is None else (plan.hsa[0], plan.hsa[1])
            if action is None:
                continue
            self.handled.add(g["gate_id"])
            decision, persona = action
            for who, code in plan.first_try.get(g["gate"], []):
                try:
                    w.sign(ref, g["gate"], decision, who)
                    self.errors.append((g["gate"], f"{who} was allowed to sign"))
                except Refused as exc:
                    self.refusals.append((g["gate"], who, exc.code))
            reference = plan.hsa[2] if g["gate"] == "HSA" and plan.hsa else None
            token = w.sign(ref, g["gate"], decision, persona, hsa_reference=reference)
            event, body = {"G1": ("g1_decision", {}), "G2": ("g2_decision", {"outcome": decision}), "G3": ("g3_release", {}), "G4": ("g4_decision", {}),
                           "HSA": ("hsa_ruling", {"ruling": decision, "hsa_reference": reference})}[g["gate"]]
            try:
                self.inject(sim, w.event(ref, event, {"token_id": token, **body}), g["gate"])
            except EventRefused as exc:
                self.errors.append((g["gate"], exc.code))
            did = True
        refusal = w.gates.refusal(ref)
        if plan.issuance is not None and refusal is not None and refusal["status"] in ("accepted", "manual") and "issuance" not in self.handled:
            self.handled.add("issuance")
            self.inject(sim, w.event(ref, "refusal_issuance_recorded", plan.issuance), "issuance")
            did = True
        return did


def run_case(world: FlowWorld, plan: Plan, *, ref: str = REF, clocks: list[dict[str, Any]] | None = None, agent_versions: dict[str, str] | None = None) -> tuple[SimContext, Any, Driver]:
    """Run the orchestration of a seeded case until it ends or parks (the simulator says ``Deadlock`` when nothing can happen any more: the case is parked). Time is the simulation's."""
    start_input = {"presentation_ref": ref, "clocks": clocks if clocks is not None else world.start_result["clocks"], "agent_versions": agent_versions or {}}
    driver = Driver(world, plan, ref)
    table = {n: (lambda method: (lambda payload: getattr(world.activities, method)(payload)))(m) for n, m in names.ACTIVITIES}
    sim = SimContext(start_input, world.now, table, instance_id=ref, responder=driver.respond)
    world.sim = sim
    try:
        result = sim.run(presentation_orchestrator)
    except Deadlock:
        result = None
    finally:
        world.sim = None
        world._base_now = sim.now
    return sim, result, driver


# ------------------------------------------------------------------------------------------------ scripted model outputs (schema-valid; the post-checks and policies are the real ones)
def item_schema(world: FlowWorld, agent: str, prop: str) -> dict[str, Any]:
    return world.registry.get(agent).output_schema()["schema"]["properties"][prop]["items"]


def extraction_output(world: FlowWorld) -> Step:
    def build(env: dict[str, Any], tools: list[dict[str, Any]]) -> dict[str, Any]:
        out = sample(world.registry.get("tf-extraction").output_schema()["schema"])
        docs = []
        for d in env["documents"]:
            item = sample(item_schema(world, "tf-extraction", "documents"))
            item.update(document_id=d["document_id"], declared_type=d["declared_type"], processing_status="saved", extraction_result_id=f"ext-{d['document_id'][:4]}")
            docs.append(item)
            world.docs.saved.add((env["presentation_ref"], d["document_id"], item["extraction_result_id"]))
        out.update(status="completed", documents=docs)
        return out
    return Step(build)


def finding(world: FlowWorld, finding_id: str = "F-01", *, category: str = "dates_and_periods", doc: str = D2, quote: str = "Shipped on board 2026-10-22", passage: str = "UCP600-14c",
            source: str = "UCP600", clause: str = "Art. 14(c)", notice: str = "The presentation was made after the period allowed by the credit.") -> dict[str, Any]:
    schema = item_schema(world, "tf-examination", "findings")
    f = sample(schema)
    ev = sample(schema["properties"]["evidence"]["items"])
    ev.update(document_id=doc, page=1, field_id=None, quote=quote, quote_language="en", translation=None)
    f.update(finding_id=finding_id, checklist_item_ids=["C-03"], document_ids=[doc], category=category, severity="material", requirement="Presentation within 21 days of shipment", observed="Presented late",
             reasoning="The on-board date is more than 21 days before presentation.", evidence=[ev], ucp_citation={"source": source, "clause": clause, "passage_id": passage},
             isbp_citation={"source": "ISBP821", "clause": "", "passage_id": ""}, other_citations=[], confidence=0.9, notice_text=notice, examiner_hint="")
    return f


def examination_output(world: FlowWorld, findings: list[dict[str, Any]] | None = None) -> Step:
    findings = findings or []

    def build(env: dict[str, Any], tools: list[dict[str, Any]]) -> dict[str, Any]:
        out = sample(world.registry.get("tf-examination").output_schema()["schema"])
        cov = []
        for item in env["checklist"]["items"]:
            c = sample(item_schema(world, "tf-examination", "checklist_coverage"))
            ids = [f["finding_id"] for f in findings if item["item_id"] in f["checklist_item_ids"]]
            c.update(item_id=item["item_id"], result="discrepant" if ids else "compliant", finding_ids=ids, evidence=[], note="")
            cov.append(c)
        out.update(status="completed", corpus_snapshot_id=env["corpus_snapshot_id"], checklist_version=env["checklist"]["version"], checklist_coverage=cov, findings=[dict(f) for f in findings],
                   citation_check={"runs": 1, "all_valid": True, "findings_removed": 0})
        return out
    return Step(build)


def sharia_output(world: FlowWorld, *, sequence: str = "passed", deviations: list[str] | None = None, memo_body: str = "The sale followed purchase and possession.") -> Step:
    def build(env: dict[str, Any], tools: list[dict[str, Any]]) -> dict[str, Any]:
        out = sample(world.registry.get("tf-sharia").output_schema()["schema"])
        devs = []
        for d in deviations or []:
            item = sample(item_schema(world, "tf-sharia", "deviations"))
            item.update(deviation_id=d, description="The sale was concluded before possession.", evidence=[], citations=[{"source": "AAOIFI_SS8", "clause": "3/1/1", "passage_id": "AAOIFI8-311"}], referral="refer_to_HSA")
            devs.append(item)
        out.update(status="completed", corpus_snapshot_id=env["corpus_snapshot_id"], deviations=devs)
        out["sequence_check"] = {"result": sequence, "rule_set_version": "rules-v1", "failed_or_incomplete_rules": []}
        out["goods_classification"] = {"status": "complete", "sharia_prohibited_goods": []}
        out["memo"] = {"template_version": env["memo_template_version"], "title": "Board memo", "sections": [{"heading": "Sequence of events", "body_markdown": memo_body}]}
        return out
    return Step(build)


def screening_output(world: FlowWorld, run_id: str = "RUN-1", *, hits: tuple[str, ...] = (), place_hold: bool = False, status: str = "completed", screening_status: str = "complete",
                     moment: str = "presentation", seed: bool = True) -> Step:
    def tools(env: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        if seed and screening_status == "complete":
            world.seed_screening_run(env["presentation_ref"], run_id, hits=hits)
        if place_hold and hits:
            return [("place_hold", {"presentation_ref": env["presentation_ref"], "run_id": run_id, "entity_refs": list(hits), "reason_code": "SANCTIONS_POTENTIAL_MATCH"})]
        return []

    def build(env: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any]:
        out = sample(world.registry.get("tf-screening").output_schema()["schema"])
        out.update(status=status, screening_moment=moment if moment != "presentation" else "presentation", screening_status=screening_status)
        if screening_status == "complete":
            engine = []
            for entity in ("P-01", "P-02", "P-03", "V-01"):
                e = sample(item_schema(world, "tf-screening", "engine_results"))
                e.update(entity_ref=entity, entity_type="party" if entity.startswith("P") else "vessel", result="potential_match" if entity in hits else "no_match", score=0.91 if entity in hits else 0.1,
                         list_entry_ref="LIST-1" if entity in hits else None)
                engine.append(e)
            out["engine_results"] = engine
            run = sample(world.registry.get("tf-screening").output_schema()["schema"]["properties"]["run"])
            out["run"] = {**run, "run_id": run_id}
        else:
            out["run"] = None
        return out
    return Step(build, tools)


def release_output(world: FlowWorld, *, submit: bool = True, status: str = "completed", charge_bearer: str | None = None) -> Step:
    """The scripted release agent. ``charge_bearer`` None = it maps the bearer the credit's clause gives (what the real agent does from ``untrusted_credit_charges``); a value forces another one."""
    from tfdemo_common import charges as charge_rule

    def bearer_for(case: dict[str, Any]) -> str:
        return charge_bearer or str(charge_rule.charge_bearer_for_clause(case.get("charges_clause")).bearer)

    def tools(env: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
        if not submit:
            return []
        case = world.facts.approved_case(env["presentation_ref"])
        quote_id = world.bank.fee_quote(env["presentation_ref"], case["settlement_ref"]).body["fee_quote_id"]            # the agent's get_sharia_fees tool: the unexpired quote is reused
        return [("submit_payment_instruction", {"presentation_ref": env["presentation_ref"], "settlement_ref": case["settlement_ref"], "fee_quote_id": quote_id,
                                                 "creditor_record_ref": case["beneficiary_record_ref"], "creditor_agent_bic": case["beneficiary_bank_bic"], "charge_bearer": bearer_for(case)})]

    def build(env: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any]:
        out = sample(world.registry.get("tf-release").output_schema()["schema"])
        effect = (results[0].get("effect") if results and results[0]["approved"] else None) or {}
        sub = {"submitted": bool(effect), "submission_ref": effect.get("submission_ref") or None, "result": effect.get("status", "not_submitted") if effect else "not_submitted",
               "refusal_reason_code": effect.get("refusal_reason_code") or None}
        instruction = None
        if submit:                                                                      # what the agent reports it mapped (the sample of the schema is replaced by the real fields)
            case = world.facts.approved_case(env["presentation_ref"])
            instruction = {**sample(world.registry.get("tf-release").output_schema()["schema"]["properties"]["instruction"]), "charge_bearer": bearer_for(case),
                           "creditor_record_ref": case["beneficiary_record_ref"], "creditor_agent_bic": case["beneficiary_bank_bic"]}
        out.update(status=status if not results or results[0]["approved"] else "blocked", submission=sub, instruction=instruction, fee_quote_id=None)
        return out
    return Step(build, tools)


def supervisor_output(world: FlowWorld, headline: str = "Waiting for the first examination decision") -> Step:
    def build(env: dict[str, Any], tools: list[dict[str, Any]]) -> dict[str, Any]:
        out = sample(world.registry.get("tf-supervisor").output_schema()["schema"])
        out.update(status="completed", headline=headline, summary_markdown="The case is within its deadlines.")
        return out
    return Step(build)
