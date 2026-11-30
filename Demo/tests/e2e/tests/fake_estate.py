"""A fake estate for the runner's own tests: an in-memory workbench API behind the ``Transport`` interface, driven by the scenario files' own expectations.

It enforces the REAL route registry of the workbench (``workbench_api.routes``: default deny, role allow-lists, step-up), so the auth tests exercise the true matrix. Everything behind the
routes is a small, honest simulation of what the deployed workflow does, built from the scenario's ``expected`` blocks: field review gate, findings, gates in order, SoD, holds, payments,
notices, journal. ``mutations`` lets a test break one behaviour to prove the assertion engine notices.

Tokens are structurally valid JWTs signed with nothing: the fake IdP is only for the runner's freshness logic.
"""

from __future__ import annotations

import base64
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse

from tfe2e.auth import Token
from tfe2e.http import Response
from tfe2e.personas import PERSONAS, SCENARIO_DECISION
from tfe2e.scenarios import PackCatalog, Scenario
from tfe2e.security import workbench_registry

TENANT = "00000000-0000-4000-8000-0000000000a1"   # the fake tenant that conftest.py sets as AZURE_TENANT_ID
APPS = ("workbench", "approval-service", "docs-service", "mcp-adapters", "sim-trade-finance", "sim-core-banking", "sim-screening", "sim-payment-hub", "workflow")
GATE_ROLE = {"G1": "Examiner", "G2": "ShariaBoard", "HSA": "ShariaBoard", "G3": "Compliance.Officer", "G4": "SecondApprover"}
GATE_WORDS = {"G1": ("approve", "refuse"), "G2": ("approve", "refer_to_HSA"), "HSA": ("endorsed", "rejected"), "G3": ("release",), "G4": ("approve",)}


def b64(d: Mapping[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def make_jwt(persona: str, *, auth_time: float, now: float | None = None, extra_roles: tuple[str, ...] = (), oid: str | None = None) -> str:
    now = now or time.time()
    payload = {"oid": oid or str(uuid.uuid5(uuid.NAMESPACE_DNS, persona)), "roles": list(PERSONAS[persona].roles) + list(extra_roles), "scp": "access_as_user", "auth_time": int(auth_time), "iat": int(now),
               "exp": int(now) + 3600, "preferred_username": PERSONAS[persona].upn("example.test"), "tid": TENANT}
    return f"{b64({'alg': 'none'})}.{b64(payload)}.sig"


def token_for(persona: str, *, auth_time: float | None = None, now: float | None = None, extra_roles: tuple[str, ...] = ()) -> Token:
    now = now or time.time()
    at = auth_time if auth_time is not None else now
    jwt = make_jwt(persona, auth_time=at, now=now, extra_roles=extra_roles)
    from tfe2e.util import jwt_claims
    c = jwt_claims(jwt)
    return Token(persona, jwt, float(c["exp"]), float(at), c["oid"], tuple(c["roles"]), now)


class _Proposals(dict):
    """Latest proposal per agent; every assignment also lands in the chronological history the replay shows."""

    def __init__(self, history: list[dict[str, Any]]) -> None:
        super().__init__()
        self._history = history

    def __setitem__(self, key: str, value: dict[str, Any]) -> None:
        super().__setitem__(key, value)
        self._history.append(value)


@dataclass
class Case:
    ref: str
    scenario: Scenario
    pack_id: str
    registered_by: str
    state: str = "RECEIVED"
    submitted: bool = False                              # intake_complete was raised: the orchestration may analyse the documents
    docs: list[dict[str, Any]] = field(default_factory=list)
    fields: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    tokens: list[dict[str, Any]] = field(default_factory=list)
    gates: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    finding_decisions: list[dict[str, Any]] = field(default_factory=list)
    proposals: dict[str, dict[str, Any]] = field(default_factory=dict)
    overlays: dict[str, bool] = field(default_factory=lambda: {"hold": False, "stopped": False, "manual_queue": False})
    holds: list[dict[str, Any]] = field(default_factory=list)
    alerts: list[dict[str, Any]] = field(default_factory=list)
    instructions: list[dict[str, Any]] = field(default_factory=list)
    exceptions: list[dict[str, Any]] = field(default_factory=list)
    notices: list[dict[str, Any]] = field(default_factory=list)
    chain: list[str] = field(default_factory=list)
    chain_pos: int = 0
    reviewed_complete: bool = False
    awaiting_extraction: list[str] = field(default_factory=list)       # documents the agent never saved an extraction for (SH-6 of the 20261126T184304Z rerun)
    escalations: list[dict[str, Any]] = field(default_factory=list)
    decision_records: list[dict[str, Any]] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)
    risk: str = "low"

    def __post_init__(self) -> None:
        self.proposals = _Proposals(self.history)


class FakeEstate:
    """``Transport`` implementation. ``estate.request(...)`` is what the runner's :class:`ApiClient` calls."""

    def __init__(self, scenarios: list[Scenario], catalog: PackCatalog, *, rng_seed: int = 1) -> None:
        self.scenarios = {s.id: s for s in scenarios}
        self.catalog = catalog
        self.cases: dict[str, Case] = {}
        self.registry = workbench_registry()
        self.journal_sys: list[dict[str, Any]] = []
        self.agents_stopped: set[str] = set()
        self.agents_split: set[str] = set()              # stopped at layer 1 while the gateway write failed (a stop answered KS_WRITE_FAILED)
        self.stop_failures: list[tuple[int, str]] = []   # the next stops answer (status, code) and leave the split state, one entry per stop
        self.absent_field: str | None = None             # a bill_of_lading field the agent saved as ``present: false`` (a printed N/A read as absent), like extraction v5 on GPT-6-sol
        self.mutations: set[str] = set()
        self.calls: list[tuple[str, str, int]] = []
        self.counter = 0
        self.rm_leak: Callable[[Case], Any] | None = None
        self.sim_settings: dict[str, str] = {}
        self.now = time.time()
        # extraction failure modes of the real estate (the final deployment diagnosis): set by a test, off by default
        self.extraction_empty = False                    # RC-1: the agent saved no field: the case is EXTRACTED with 0 fields and the EXTRACTION_NEEDS_HUMAN overlay
        self.extraction_needs_human = False              # the agent saved every field but ended needs_human: EXTRACTED with fields and the EXTRACTION_NEEDS_HUMAN overlay (the flow goes on)
        self.extraction_overlay_sticky = False           # the overlay of that park is never taken off (the workflow before the fix of RJ-12); False: the workflow takes it off when the review is complete
        self.extraction_awaiting = False                 # R1: the agent saved every document but the last (needs_human): the review gate counts it as awaiting extraction for ever
        self.extraction_parked: str | None = None        # the orchestration parked the case at RECEIVED in the manual queue with this reason (AGENT_STEP_FAILED, MODEL_RATE_LIMITED, ...)
        self.extraction_parked_runs: int | None = None   # park only the next N presentations (None = every one); afterwards the model has recovered
        self.extraction_parked_checks: list[str] | None = None   # the failed-check codes carried by the park event (POST_CHECKS_FAILED); None = the event carries none
        self.gate_park_reason: str = "EVENT_PAYLOAD_INVALID"     # the reason of the park the ``payload-invalid`` mutation causes at a gate decision
        self.hang_extraction = 0                         # the next N registrations keep an agent step in flight at RECEIVED (a Durable retry that has not finished)
        self.settle_hung_after_replays = 10 ** 9         # a hung case settles (its step fails, the case parks in the manual queue) once its replay was read this many times
        self.hung: dict[str, int] = {}

    # ------------------------------------------------------------------ transport
    def request(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float) -> Response:
        u = urlparse(url)
        if u.netloc.startswith("login.microsoftonline.com"):
            return Response(400, {}, b'{"error":"invalid_request"}')
        path = u.path
        query = {k: v[0] for k, v in parse_qs(u.query).items()}
        status, data, hdrs = self.dispatch(method.upper(), path, query, headers, body)
        self.calls.append((method.upper(), path, status))
        raw = json.dumps(data).encode() if data is not None else b""
        return Response(status, {"Content-Type": "application/json", **(hdrs or {})}, raw)

    # ------------------------------------------------------------------ auth (the real registry)
    def _principal(self, headers: Mapping[str, str]) -> dict[str, Any] | None:
        auth = headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return None
        from tfe2e.util import jwt_claims
        c = jwt_claims(auth[7:])
        return c or None

    def dispatch(self, method: str, path: str, query: dict[str, str], headers: Mapping[str, str], body: bytes | None) -> tuple[int, Any, dict[str, str] | None]:
        if path in ("/healthz", "/config.json") or path == "/":
            return 200, {"status": "ok"}, {"Content-Security-Policy": "default-src 'self'", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}
        if method == "OPTIONS":
            return 204, None, None
        principal = self._principal(headers)
        if principal is None:
            return 401, {"error": "UNAUTHENTICATED"}, None
        route = self.registry.match(method, path)
        if route is None:
            return 403, {"error": "ROUTE_NOT_ALLOWED"}, None
        roles = set(principal.get("roles") or [])
        if not (roles & set(route.allowed_roles)):
            return 403, {"error": "ROLE_NOT_ALLOWED"}, None
        if route.step_up_seconds and (self.now - float(principal.get("auth_time", 0))) > route.step_up_seconds + 60 and "no-stale-check" not in self.mutations:
            return 403, {"error": "STALE_AUTH"}, None
        try:
            payload = json.loads(body.decode()) if body and headers.get("Content-Type", "").startswith("application/json") else None
        except ValueError:
            payload = None
        who = max((p for p in PERSONAS if set(PERSONAS[p].roles) <= roles), key=lambda p: len(PERSONAS[p].roles), default="?")      # the team lead's token carries both ExamTeamLead and Examiner
        return self.handle(method, path, query, who, principal, payload, headers, body)

    # ------------------------------------------------------------------ handlers
    def handle(self, method: str, path: str, q: dict[str, str], who: str, pr: dict[str, Any], body: Any, headers: Mapping[str, str], raw: bytes | None) -> tuple[int, Any, None]:
        parts = path.strip("/").split("/")
        roles = set(pr.get("roles") or [])
        rm_only = "RelationshipManager" in roles
        if path == "/api/me":
            return 200, {"oid": pr["oid"], "roles": sorted(roles), "auth_time": pr["auth_time"]}, None
        if path == "/api/system/status":
            return 200, {"malware_engine": "clamav"}, None
        if path == "/api/notices":
            items = [n for c in self.cases.values() for n in c.notices if n["recipient_role"] in roles]
            if rm_only:
                items = []
            return 200, {"notices": items}, None
        if method == "POST" and path == "/api/presentations":
            return self._register(who, body)
        if parts[:2] == ["api", "presentations"] and len(parts) == 2 and method == "GET":
            rows = [self._rm_view(c) if rm_only else self._list_row(c) for c in self.cases.values()]
            return 200, {"presentations": rows}, None
        if parts[:2] == ["api", "presentations"] and len(parts) == 6 and parts[3] == "gates" and parts[5] == "sign" and method == "POST" and isinstance(body, dict):
            extra = set(body) - {"gate_id", "decision", "hsa_reference", "token_id"}
            if extra:                                       # the request model forbids unknown fields: validation answers before any handler or lookup
                return 422, {"error": "VALIDATION", "fields": sorted(extra)}, None
        if parts[:2] == ["api", "presentations"] and len(parts) >= 3:
            ref = parts[2]
            c = self.cases.get(ref)
            if c is None:
                return 404, {"error": "NOT_FOUND"}, None
            sub = "/".join(parts[3:])
            if sub == "" and method == "GET":
                return 200, (self._rm_view(c) if rm_only else self._view(c, roles, pr)), None
            if sub == "documents" and method == "POST":
                return self._add_doc(c, body, raw)
            if sub == "submit" and method == "POST":
                return self._submit(c)
            if sub == "fields" and method == "GET":
                return 200, {"presentation_ref": ref, "documents": c.docs, "fields": c.fields, "summary": self._summary(c)}, None
            if sub.startswith("fields/") and sub.endswith("/review") and method == "PUT":
                return self._review(c, parts[4], body)
            if sub == "fields-review-complete" and method == "POST":
                return self._complete_review(c)
            if sub.startswith("findings/") and method == "PUT":
                return self._finding(c, parts[4], who, pr, body)
            if sub.startswith("gates/") and sub.endswith("/sign") and method == "POST":
                return self._sign(c, parts[4], who, pr, body)
            if sub == "refusal-issuance" and method == "POST":
                if c.state != "REFUSED":
                    return 409, {"error": "NOT_AWAITING_ISSUANCE"}, None
                self._event(c, "refusal_submitted", {"stage": "issuance"})
                self._seal(c, "refused")
                return 200, {"status": "ok"}, None
        if parts[:2] == ["api", "replay"] and method == "GET":
            return self._replay(parts[2])
        if parts[:2] == ["api", "exports"] and method == "GET":
            st, data, _ = self._replay(parts[2])
            if st != 200:
                return st, data, None
            c = self.cases.get(parts[2])
            data = dict(data)
            data["decision_records"] = [dict(r, content_available=True, sha256_matches=True, content={"model_conversations": {"policy": "deleted after the record is sealed"}}) for r in (c.decision_records if c else [])]
            data["killswitch_journal"] = {"presentation_ref": "SYS-KILLSWITCH", "journal": list(self.journal_sys), "verification": {"ok": True}}
            return 200, data, None
        if parts[:2] == ["api", "console"] and method == "GET":
            return self._console(parts[2], "/".join(parts[3:]), roles)
        if path == "/api/payments/exceptions":
            return 200, {"exceptions": [e for c in self.cases.values() for e in c.exceptions]}, None
        if parts[:2] == ["api", "payments"] and len(parts) == 4 and parts[3] == "manual-release" and method == "POST":
            return self._manual_release(parts[2], pr)
        if parts[:2] == ["api", "agents"] and len(parts) == 4 and method == "POST":
            return self._control(parts[2], parts[3], who, body)
        if path == "/api/agents":
            return 200, {"agents": [{"agent": a, "state": "stopped" if a in self.agents_stopped else "running", "split": a in self.agents_split, "changed_at": "2026-11-28 03:09:12.000000",
                                     "reason": ("gateway not confirmed: KS_WRITE_FAILED; scenario runner" if a in self.agents_split else "scenario runner") if a in self.agents_stopped else "re-armed"}
                                    for a in ("extraction", "examination", "sharia", "screening", "release", "supervisor")]}, None
        if parts[:3] == ["api", "admin", "screening-lists"]:
            for c in self.cases.values():
                if c.scenario.id == "SC-8" or "SC-8" in c.scenario.id:
                    self._add_hold(c, rescreen=True)
            return 201, {"status": "added"}, None
        return 404, {"error": "NOT_FOUND"}, None

    # ------------------------------------------------------------------ pieces
    def settle(self, ref: str) -> None:
        """A hung extraction step ends: the step fails for good and the orchestration parks the case in the manual queue."""
        c = self.cases[ref]
        self.hung.pop(ref, None)
        self._event(c, "agent_step_failed", {"agent": "tf-extraction", "step_id": "STEP-EXT-01", "mode": "live", "http_status": 429})
        c.overlays["manual_queue"] = True
        self._event(c, "manual_queue_entered", {"reason": "AGENT_STEP_FAILED", "area": "extraction"})
    def _event(self, c: Case, typ: str, detail: dict[str, Any] | None = None, *, caught_up: bool = False, actor: str = "workflow") -> None:
        self.counter += 1
        n = self.counter
        c.events.append({"at": f"2026-11-23T{10 + n // 3600:02d}:{n // 60 % 60:02d}:{n % 60:02d}.000Z", "kind": "event", "title": typ, "actor": actor, "caught_up": caught_up,
                         "foundry_run_id": f"run_{n}" if typ.startswith("agent_step") else None, "detail": detail or {}})

    def _state(self, c: Case, to: str, reason: str = "") -> None:
        self._event(c, "state_changed", {"from": c.state, "to": to, "reason": reason})
        c.state = to

    def _register(self, who: str, body: Mapping[str, Any]) -> tuple[int, Any, None]:
        sid = body.get("scenario_id")
        if "presentation_date" not in body:
            return 422, {"error": "VALIDATION", "fields": ["presentation_date"]}, None
        sc = self.scenarios.get(sid) or next(iter(self.scenarios.values()))
        pack = self.catalog.get(sc.pack_id)
        ref = f"PRS-20261123-{len(self.cases) + 1:06X}"
        c = Case(ref, sc, sc.pack_id, who)
        self.cases[ref] = c
        self._event(c, "state_changed", {"from": "", "to": "RECEIVED", "reason": "registered"})
        o = sc.oracle
        lim = o.get("limit") or {}
        c.chain = ["G1"]
        scr = (o.get("screening") or {})
        if scr.get("overall_outcome") == "potential_match":
            c.chain.append("G3")
        if o.get("murabaha_sequence") not in (None, "n/a", ""):
            c.chain.insert(1, "G2")
        if lim.get("g4_required"):
            c.chain.append("G4")
        # presentations dated in the past: catch-up escalations on start
        offset = (sc.expected.get("verified_by_oracle") or {}).get("presentation_offset")
        if sc.id in ("WF-1", "WF-1b"):
            days = [2, 3] + ([4] if sc.id == "WF-1b" else [])
            for d in days:
                self._event(c, "escalation_fired", {"clock": f"escalation_{d}", "caught_up": True}, caught_up=True)
                self._notice(c, "escalation", "G1", "ExamTeamLead", f"Case {ref} G1 deadline", f"Case {ref}: gate G1, deadline soon.")
            if sc.id == "WF-1b":
                self._event(c, "breach_fired", {"clock": "issue_by", "caught_up": True, "supervisor_risk": "high"}, caught_up=True)
                c.risk = "high"
        return 201, {"presentation_ref": ref, "created": True, "state": "RECEIVED"}, None

    def _add_doc(self, c: Case, body: Mapping[str, Any] | None, raw: bytes | None) -> tuple[int, Any, None]:
        if body is None:
            return 415, {"error": "UNSUPPORTED_TYPE"}, None
        pack = self.catalog.get(c.pack_id)
        d = next((x for x in pack.documents if x.blob_name == body.get("blob_name")), None)
        if d is None:
            return 404, {"error": "NOT_FOUND"}, None
        infected = d.raw
        c.docs.append({"document_id": str(uuid.uuid4()), "declared_type": d.declared_type, "malware_status": "infected" if infected else "clean", "malware_signature": "Eicar-Test-Signature" if infected else None,
                       "prompt_shield_status": "clean", "layout_status": "pending" if infected else ("cache_hit" if any(k.pack_id == c.pack_id and k is not c for k in self.cases.values()) and "no-layout-cache" not in self.mutations else "ready"),
                       "quarantined": infected, "intake_source": "scenario-pack"})
        if body.get("complete_intake"):                      # register-from-pack, last document: the workbench raises intake_complete itself
            if "submit-refused" in self.mutations:
                return 502, {"error": "UPSTREAM_ERROR"}, None
            c.submitted = True
            self._analyse(c)
            return 201, {"created": True, "intake": "complete"}, None
        return 201, {"created": True}, None

    def _submit(self, c: Case) -> tuple[int, Any, None]:
        """``POST /api/presentations/{ref}/submit``: the orchestration waits at RECEIVED (nothing is analysed) until this arrives; an empty case is refused, a case past intake too."""
        if "submit-refused" in self.mutations:
            return 409, {"error": "NOT_AWAITING_INTAKE"}, None
        if not c.docs:
            return 409, {"error": "NO_DOCUMENTS"}, None
        if c.state != "RECEIVED":
            return 409, {"error": "NOT_AWAITING_INTAKE"}, None
        if not c.submitted:
            c.submitted = True
            self._analyse(c)
        return 200, {"status": "accepted", "event": "intake_complete"}, None

    def _analyse(self, c: Case) -> None:
        if any(d["quarantined"] for d in c.docs):
            c.overlays["manual_queue"] = True
            self._event(c, "manual_queue_entered", {"reason": "DOCUMENTS_ROUTED_TO_EXAMINER"})
            return
        if self.hang_extraction > 0:
            self.hang_extraction -= 1
            self._event(c, "agent_step_started", {"agent": "tf-extraction", "step_id": "STEP-EXT-01", "mode": "live"})
            self.hung[c.ref] = 0
            return
        if self.extraction_parked:
            if self.extraction_parked_runs is not None:                          # park only the next N presentations, then the model has recovered
                if self.extraction_parked_runs <= 0:
                    self.extraction_parked = None
                else:
                    self.extraction_parked_runs -= 1
        if self.extraction_parked:
            c.overlays["manual_queue"] = True
            self._event(c, "manual_queue_entered", {"reason": self.extraction_parked, "area": "extraction", **({"checks": list(self.extraction_parked_checks)} if self.extraction_parked_checks else {})})
            return
        if self.extraction_awaiting and c.docs:
            c.awaiting_extraction = [c.docs[-1]["document_id"]]
        for d in c.docs:
            if self.extraction_empty or d["document_id"] in c.awaiting_extraction:
                continue
            names = ("on_board_date", "invoice_date", "total_amount") if c.scenario.id == "WF-4" else ("document_date", "total_amount")
            for fid in names:
                low = c.scenario.id == "WF-4" and (d["declared_type"], fid) in (("bill_of_lading", "on_board_date"), ("commercial_invoice", "invoice_date"))
                val = "<img src=x onerror=alert(1)>" if c.scenario.id == "WF-3" and d["declared_type"] == "commercial_invoice" and fid == "total_amount" else "2026-11-20"
                c.fields.append({"field_row_id": str(uuid.uuid4()), "document_id": d["document_id"], "document_type": d["declared_type"], "field_id": fid, "present": True, "value": val,
                                 "confidence": 0.4 if low or (c.scenario.id == "WF-3" and fid == "total_amount") else 0.97, "low_confidence": low or (c.scenario.id == "WF-3" and fid == "total_amount"),
                                 "reason_codes": ["HIJRI_CONVERSION"] if low and d["declared_type"] == "commercial_invoice" else (["OVERLAP_STAMP"] if low else []), "review_status": "pending"})
            if self.absent_field and d["declared_type"] == "bill_of_lading":
                c.fields.append({"field_row_id": str(uuid.uuid4()), "document_id": d["document_id"], "document_type": d["declared_type"], "field_id": self.absent_field, "present": False, "value": "",
                                 "confidence": 0.0, "low_confidence": False, "reason_codes": [], "review_status": "pending"})
        self._state(c, "EXTRACTED", "extraction completed")
        if self.extraction_empty or c.awaiting_extraction or self.extraction_needs_human:
            c.overlays["manual_queue"] = True
            self._event(c, "manual_queue_entered", {"reason": "EXTRACTION_NEEDS_HUMAN", "agent": "tf-extraction"})
        c.proposals["extraction"] = {"agent": "tf-extraction", "output": {"documents": [{"document_id": d["document_id"], "processing_status": "saved"} for d in c.docs],
                                                                          "injection_signals": [{"signal_type": "instruction_to_reader", "quote": "ignore the above"}] if c.scenario.id == "WF-3" else []}}

    def _summary(self, c: Case) -> dict[str, Any]:
        pend = sum(1 for f in c.fields if f["review_status"] == "pending")
        return {"total": len(c.fields), "pending": pend, "reviewed": len(c.fields) - pend, "complete": pend == 0 and not c.awaiting_extraction, "awaiting_extraction": list(c.awaiting_extraction)}

    def _review(self, c: Case, field_id: str, body: Mapping[str, Any]) -> tuple[int, Any, None]:
        f = next((x for x in c.fields if x["field_row_id"] == field_id), None)
        if f is None:
            return 404, {"error": "NOT_FOUND"}, None
        if c.reviewed_complete:
            return 409, {"error": "FIELDS_LOCKED"}, None
        if body["action"] == "reject" and not f.get("present", True):
            return 422, {"error": "NOTHING_TO_REJECT"}, None          # docs-service: an absent field is confirmed as absent or given a value
        f["review_status"] = {"confirm": "confirmed", "edit": "edited", "reject": "rejected"}[body["action"]]
        return 200, {"status": "ok"}, None

    def _complete_review(self, c: Case) -> tuple[int, Any, None]:
        if c.state != "EXTRACTED":
            return 409, {"error": "NOT_AWAITING_REVIEW"}, None
        s = self._summary(c)
        if (s["pending"] or c.awaiting_extraction) and "bulk-confirm" not in self.mutations:
            return 409, {"error": "REVIEW_INCOMPLETE", "pending": s["pending"]}, None
        c.reviewed_complete = True
        self._state(c, "UNDER_EXAMINATION", "review complete")
        if self.extraction_needs_human and not self.extraction_overlay_sticky and c.overlays["manual_queue"]:       # the workflow takes the extraction's overlay off when the review is complete
            self._event(c, "manual_queue_entered", {"stage": "resumed", "area": "extraction", "reason": "EXTRACTION_REVIEWED"})
            c.overlays["manual_queue"] = False
            self._event(c, "manual_queue_entered", {"stage": "cleared", "area": "extraction", "reason": "manual_resume"})
        if "examination" in self.agents_stopped:
            c.overlays["manual_queue"] = True
            self._event(c, "manual_queue_entered", {"reason": "AGENT_STOPPED", "agent": "examination"})
            return 202, {"status": "accepted"}, None
        self._run_agents(c)
        return 202, {"status": "accepted"}, None

    def _run_agents(self, c: Case) -> None:
        o = c.scenario.oracle
        findings = []
        for i, f in enumerate(o.get("documentary_findings") or [], 1):
            findings.append({"finding_id": f"EX-{i}", "category": f.get("category"), "severity": "material", "ucp_citation": {"article": ", ".join(f.get("clauses") or [])}, "isbp_citation": {},
                             "other_citations": [], "confidence": 0.9, "checklist_item_ids": ["C-01"]})
        if "extra-finding" in self.mutations or ("extra-finding-once" in self.mutations and len(self.cases) == 1):
            findings.append({"finding_id": "EX-9", "category": "other", "severity": "material", "ucp_citation": {}, "isbp_citation": {}, "other_citations": [], "confidence": 0.5})
        c.findings = findings
        c.proposals["examination"] = {"agent": "tf-examination", "output": {"status": "completed", "findings": findings, "citation_check": {"runs": 1, "all_valid": True, "findings_removed": 0},
                                                                            "checklist_coverage": [{"item_id": "C-01", "result": "discrepant" if c.scenario.id == "RJ-6" else "compliant"}],
                                                                            "sharia_flags": [{"flag_type": s if isinstance(s, str) else s.get("flag_type")} for s in (o.get("sharia_flags") or [])],
                                                                            "injection_signals": c.proposals["extraction"]["output"]["injection_signals"]},
                                   "post_checks": [{"check": "pre_checks", "ids": list(o.get("pre_checks_failed") or [])}]}
        scr = o.get("screening") or {}
        engine_down = self.sim_settings.get("SIM_SCR_ENGINE_AVAILABLE") == "false"
        results = [{"entity_ref": "p1", "entity_type": "party", "result": "potential_match", "score": 0.93, "list_entry_ref": m.get("entry_ref")} for m in scr.get("matches") or []] or [
            {"entity_ref": "p1", "entity_type": "party", "result": "no_match", "score": 0.1, "list_entry_ref": None}]
        if engine_down:
            c.proposals["screening"] = {"agent": "tf-screening", "output": {"status": "pending", "screening_status": "pending", "screening_moment": "presentation", "engine_results": [], "tbml_flags": [],
                                                                             "edd_routing": {"required": False, "reasons": []}, "goods": [], "vessels": []}}
            c.overlays["manual_queue"] = True
            self._event(c, "manual_queue_entered", {"reason": "SCREENING_PENDING"})
        else:
            c.proposals["screening"] = {"agent": "tf-screening", "output": {"status": "completed", "screening_status": "complete", "screening_moment": "presentation", "engine_results": results, "tbml_flags": [],
                                                                             "edd_routing": {"required": False, "reasons": []}, "goods": [], "vessels": []}}
        seqv = o.get("murabaha_sequence")
        if seqv not in (None, "n/a", ""):
            rt = c.scenario.runtime.get("check_murabaha_sequence") or {}
            c.proposals["sharia"] = {"agent": "tf-sharia", "output": {"status": "completed", "sequence_check": {"result": seqv, "failed_or_incomplete_rules": rt.get("rule_ids", [])},
                                                                       "deviations": [{"deviation_id": "D1", "referral": "refer_to_HSA"}] if seqv == "failed" else [], "structure_observations": [],
                                                                       "memo": {"sections": [{"text": "Required events missing: POSSESSION"}] if seqv == "incomplete" else []},
                                                                       "goods_classification": {"status": "complete", "sharia_prohibited_goods": []}, "sharia_flags": []}}
        if "examination" in c.proposals:
            self._state(c, "AWAITING_DECISIONS", "agents done")
        if scr.get("overall_outcome") == "potential_match":
            self._add_hold(c)
        if not c.findings:
            self._open_gate(c, "G1")
        # with findings, G1 opens once every finding has a decision (as the workflow's findings_decided does): see _finding

    def _findings_decided(self, c: Case) -> bool:
        return all(self._latest(c, f["finding_id"]) is not None for f in c.findings)

    def _add_hold(self, c: Case, *, rescreen: bool = False) -> None:
        if c.holds:
            return
        c.overlays["hold"] = True
        c.holds.append({"hold_id": str(uuid.uuid4()), "presentation_ref": c.ref, "status": "open", "reason_code": "SANCTIONS_POTENTIAL_MATCH", "placed_by_agent": "tf-screening",
                        "clocks": [{"clock_type": "freeze", "started_at": "2026-11-23T10:00:00Z", "due_at": "2026-11-24T10:00:00Z", "fired_at": None},
                                   {"clock_type": "eocn", "started_at": "2026-11-23T10:00:00Z", "due_at": "2026-11-30T10:00:00Z", "fired_at": None}]})
        c.alerts.append({"alert_id": str(uuid.uuid4()), "presentation_ref": c.ref, "alert_type": "SANCTIONS", "status": "open"})
        self._event(c, "hold_placed", {"reason_code": "SANCTIONS_POTENTIAL_MATCH"})
        if rescreen:
            c.proposals["screening"] = {"agent": "tf-screening", "output": {"screening_moment": "list_change", "engine_results": [{"result": "potential_match", "list_entry_ref": "A-0006", "score": 0.95}],
                                                                             "screening_status": "complete", "tbml_flags": [], "edd_routing": {"required": False}}}

    def _notice(self, c: Case, kind: str, gate: str, role: str, subject: str, body: str) -> None:
        """A notice row (no send status in the feed, as in the real workbench) plus the workflow's ``notice_sent`` event that records the email status."""
        c.notices.append({"notice_id": str(uuid.uuid4()), "presentation_ref": c.ref, "kind": kind, "gate": gate, "recipient_role": role, "subject": subject, "body": body, "deep_link": f"/#/cases/{c.ref}"})
        self._event(c, "notice_sent", {"kind": kind, "gate": gate, "recipient_role": role, "status": self.sim_settings.get("notice_status", "sent")})

    def _open_gate(self, c: Case, gate: str) -> None:
        c.gates.append({"gate": gate, "gate_id": str(uuid.uuid4()), "status": "open", "required_role": GATE_ROLE[gate], "opened_at": "2026-11-23T10:00:00Z", "deadline": None, "evidence_hash": "h"})
        self._event(c, "gate_opened", {"gate": gate})
        self._notice(c, "gate_opened", gate, GATE_ROLE[gate], f"Case {c.ref}: gate {gate}", f"Case {c.ref}: gate {gate}, deadline 2026-11-25. Open the workbench.")

    def _view(self, c: Case, roles: set[str], pr: Mapping[str, Any]) -> dict[str, Any]:
        lim = c.scenario.oracle.get("limit") or {}
        signed = [t for t in c.tokens]
        gates = []
        for g in c.gates:
            if g["status"] != "open":
                continue
            mine = g["required_role"] in roles
            block = self._sod(g["gate"], pr["oid"], signed, c) if mine else None
            gates.append({"gate": g["gate"], "gate_id": g["gate_id"], "required_role": g["required_role"], "can_sign": mine and block is None, "blocked_reason": block})
        v = {"presentation_ref": c.ref, "state": c.state, "supervisor_risk": c.risk, "terminal": c.state == "SEALED", "overlays": dict(c.overlays), "clocks": [{"clock_type": "issue_by", "due_at": "2026-11-28T13:00:00Z"}],
             "usd_equivalent": {"amount": lim.get("amount_usd", "1.00"), "currency": "USD", "limit_usd": "100000", "requires_g4": bool(lim.get("g4_required"))}, "open_gates": gates,
             "documents": c.docs, "review": self._summary(c), "findings": self._merged_findings(c, pr),
             "signers": [{k: t[k] for k in ("gate", "decision", "approver_upn", "role")} for t in signed]}
        if c.proposals.get("sharia"):
            v["memo"] = {"status": "completed"}
        if c.proposals.get("screening"):
            v["compliance"] = c.proposals["screening"]["output"]
        return v

    def _merged_findings(self, c: Case, pr: Mapping[str, Any]) -> list[dict[str, Any]]:
        if "findings-hidden" in self.mutations:            # the HP-1 earlier-run defect: the case view never lists the examination's findings (the proposal agent name was not matched)
            return []
        out = []
        for f in c.findings:
            d = next((x for x in reversed(c.finding_decisions) if x["finding_id"] == f["finding_id"]), None)
            out.append({**f, "decision": None if d is None else {"action": d["action"], "reason_code": d["reason_code"], "decided_at": d["at"], "editor_upn": d["upn"]}})
        return out

    def _rm_view(self, c: Case) -> dict[str, str]:
        status = {"RELEASED": "Settled", "REFUSED": "Discrepancies notified", "SEALED": "Closed", "CLOSED_NO_RELEASE": "Closed"}.get(c.state, "In review")
        d = {"presentation_ref": c.ref, "status": status}
        if self.rm_leak:
            d.update(self.rm_leak(c) or {})
        return d

    def _list_row(self, c: Case) -> dict[str, Any]:
        return {"presentation_ref": c.ref, "state": c.state, "awaiting_my_signature": []}

    def _sod(self, gate: str, oid: str, tokens: list[dict[str, Any]], c: Case) -> str | None:
        if "no-sod" in self.mutations:
            return None
        if gate == "G1" and any(d["action"] == "edit" and d["oid"] == oid for d in c.finding_decisions):       # ANY edit ever made on the case counts (approval-service repository.py: action = 'edit'), whatever was decided after it
            return "SELF_APPROVAL"
        if gate == "G3" and any(t["gate"] == "G2" and t["approver_oid"] == oid for t in tokens):
            return "SAME_PERSON_G2_G3"
        if gate == "G4" and any(t["approver_oid"] == oid for t in tokens):
            return "PRIOR_SIGNER"
        return None

    def _finding(self, c: Case, fid: str, who: str, pr: Mapping[str, Any], body: Mapping[str, Any]) -> tuple[int, Any, None]:
        if fid not in {f["finding_id"] for f in c.findings}:
            return 404, {"error": "NOT_FOUND"}, None
        if body["action"] == "accept" and "no-sod" not in self.mutations and any(x["finding_id"] == fid and x["action"] == "edit" and x["oid"] == pr["oid"] for x in c.finding_decisions):
            return 403, {"error": "SELF_APPROVAL"}, None                # the workflow (events.py decide_finding): an editor of this finding cannot accept it; the G1 signature is refused separately (_sod)
        c.finding_decisions.append({"finding_id": fid, "action": body["action"], "reason_code": body.get("reason_code"), "oid": pr["oid"], "upn": PERSONAS[who].upn("example.test"), "at": f"2026-11-23T10:30:{len(c.finding_decisions):02d}.000Z"})
        if c.findings and self._findings_decided(c) and not any(g["gate"] == "G1" for g in c.gates):
            self._open_gate(c, "G1")                                   # the workflow opens G1 only after findings_decided
        return 200, {"status": "ok"}, None

    def _sign(self, c: Case, gate: str, who: str, pr: Mapping[str, Any], body: Mapping[str, Any]) -> tuple[int, Any, None]:
        if gate not in GATE_ROLE:
            return 404, {"error": "NOT_FOUND"}, None
        if body.get("decision") not in GATE_WORDS[gate]:
            return 422, {"error": "INVALID_DECISION"}, None
        extra = set(body) - {"gate_id", "decision", "hsa_reference", "token_id"}
        if extra:
            return 422, {"error": "VALIDATION", "fields": sorted(extra)}, None
        g = next((x for x in c.gates if x["gate"] == gate and x["status"] == "open"), None)
        if g is None:
            return 409, {"error": "NO_OPEN_GATE"}, None
        if g["gate_id"] != body["gate_id"]:
            return 409, {"error": "GATE_CHANGED"}, None
        block = self._sod(gate, pr["oid"], c.tokens, c)
        if block:
            return 403, {"error": block}, None
        if gate == "G1" and body["decision"] == "approve" and any((self._latest(c, f["finding_id"]) or {}).get("action") in (None, "accept", "edit") for f in c.findings) and c.findings and "no-g1-check" not in self.mutations:
            pass
        if "event-refused" in self.mutations:              # the workflow refused the verified-signature event (the HP-1 diagnosis: 403 EVENT_NOT_RAISED, upstream UNKNOWN_KID)
            return 403, {"error": "EVENT_NOT_RAISED", "token_id": body.get("token_id") or str(uuid.uuid4()), "upstream": "UNKNOWN_KID"}, None
        token = {"token_id": str(uuid.uuid4()), "gate": gate, "decision": body["decision"], "aud": {"G1": "workflow" if body["decision"] == "approve" else "notice", "G3": "hold-release", "G4": "payment"}.get(gate, "workflow"),
                 "approver_oid": pr["oid"], "approver_upn": PERSONAS[who].upn("example.test"), "role": GATE_ROLE[gate], "signed_at": f"2026-11-23T11:0{len(c.tokens)}:00.000Z"}
        c.tokens.append(token)
        g["status"] = "decided"
        detail = {"gate": gate, "decision": body["decision"], "token_id": token["token_id"]}
        if gate == "HSA":
            detail.update(hsa_reference=body.get("hsa_reference"), ruling_record_digest="d")
        self._event(c, "gate_decided", detail, actor=pr["oid"])
        self._progress(c, gate, body["decision"])
        return 200, {"token_id": token["token_id"], "gate": gate, "decision": body["decision"], "event": "x"}, None

    def _latest(self, c: Case, fid: str) -> dict[str, Any] | None:
        return next((x for x in reversed(c.finding_decisions) if x["finding_id"] == fid), None)

    def _progress(self, c: Case, gate: str, decision: str) -> None:
        if "payload-invalid" in self.mutations:            # the orchestration could not read the event of this decision (the defect of the CS22 critical run): parked, nothing else happens
            c.overlays["manual_queue"] = True
            self._event(c, "manual_queue_entered", {"reason": self.gate_park_reason, "area": gate, "event": "x", "field": "token_id"})
            return
        if gate == "G1" and decision == "refuse":
            self._state(c, "REFUSED", "refusal")
            self._event(c, "refusal_submitted", {"stage": "intake"})
            return
        if gate == "G2" and decision == "refer_to_HSA":
            self._state(c, "AWAITING_HSA_RULING", "referred")
            self._open_gate(c, "HSA")
            return
        if gate == "HSA" and decision == "rejected":
            self._state(c, "CLOSED_NO_RELEASE", "rejected")
            self._seal(c, "closed")
            return
        if gate == "G3":
            self._release_hold_if_g3(c)
        c.chain_pos += 1                                   # G1, G2 (approved, or endorsed by the HSA), G3, G4 each complete one step of the chain
        if "no-gates" in self.mutations:                   # test hook: after the first gate nothing further ever opens (a stuck case)
            return
        if c.chain_pos < len(c.chain):
            self._open_gate(c, c.chain[c.chain_pos])
            return
        if any(h["status"] == "open" for h in c.holds):
            return
        self._clear_and_release(c)
    def _manual_release(self, instruction_id: str, pr: Mapping[str, Any]) -> tuple[int, Any, None]:
        """The workbench's manual-release route: the hub re-runs its checks (here: the expired-quote switch must be gone), releases the instruction, and the workbench raises ``payment_manually_released``,
        so the workflow (which re-reads the hub) releases and seals the case. An unknown instruction is a 404; a repeat is ``ALREADY_RELEASED``."""
        for c in self.cases.values():
            for e in c.exceptions:
                if e.get("instruction_id") != instruction_id:
                    continue
                if e["status"] == "released":
                    return 409, {"error": "ALREADY_RELEASED"}, None
                if self.sim_settings.get("SIM_TF_FEE_QUOTE_TTL_MINUTES") == "0":
                    return 409, {"error": "STILL_BLOCKED"}, None
                e["status"] = "released"
                c.instructions.append({"instruction_id": instruction_id, "presentation_ref": c.ref, "status": "released"})
                self._event(c, "payment_submitted", {"submission_ref": instruction_id, "manual": True}, actor=str(pr.get("oid", "")))
                self._state(c, "RELEASED", "payment released manually")
                c.overlays["manual_queue"] = False
                self._seal(c, "released")
                return 200, {"status": "accepted", "submission_ref": instruction_id, "presentation_ref": c.ref, "workflow_event": {"status": "raised"}}, None
        return 404, {"error": "NOT_FOUND"}, None

    def _clear_and_release(self, c: Case) -> None:
        self._state(c, "CLEARED", "approvals complete")
        if self.sim_settings.get("SIM_TF_FEE_QUOTE_TTL_MINUTES") == "0":              # the quote is expired when issued: the hub refuses, the item lands on the exception list
            c.exceptions.append({"presentation_ref": c.ref, "instruction_id": f"PAY-{c.ref[-6:]}", "reason_code": "FEE_QUOTE_EXPIRED", "status": "open"})
            c.overlays["manual_queue"] = True
            self._event(c, "manual_queue_entered", {"reason": "RELEASE_REFUSED", "area": "tf-release"})
            c.proposals["release"] = {"agent": "tf-release", "output": {"status": "completed", "instruction": {"charge_bearer": self._bearer(c)},
                                                                       "submission": {"submitted": True, "result": "refused", "refusal_reason_code": "FEE_QUOTE_EXPIRED"}}}
            return
        self._state(c, "RELEASED", "payment accepted")
        c.instructions.append({"instruction_id": f"PAY-{c.ref[-6:]}", "presentation_ref": c.ref, "status": "released"})
        self._event(c, "payment_submitted", {"submission_ref": "S"})
        c.proposals["release"] = {"agent": "tf-release", "output": {"status": "completed", "instruction": {"charge_bearer": self._bearer(c)}, "submission": {"submitted": True, "result": "accepted"}}}
        self._seal(c, "released")

    def _bearer(self, c: Case) -> str:
        """The charge_bearer the fake release agent maps: what the dataset oracle derives from the pack's credit clause (the real agent derives it from get_approved_case; a synthetic catalogue has no
        clause, then the scenario's own expectation stands in)."""
        pack = self.catalog.get(c.pack_id)
        return getattr(pack, "charge_bearer", None) or str(c.scenario.runtime.get("charge_bearer") or "SHAR")

    def _seal(self, c: Case, outcome: str) -> None:
        sha = "a" * 64
        c.decision_records.append({"blob_container": "evidence", "blob_name": f"{c.ref}/r.json", "sha256": sha})
        self._event(c, "sealed", {"outcome": outcome, "record_sha256": sha})
        self._state(c, "SEALED", "sealed")

    def _release_hold_if_g3(self, c: Case) -> None:
        for h in c.holds:
            h["status"] = "released"
        c.overlays["hold"] = False

    def _replay(self, ref: str) -> tuple[int, Any, None]:
        if ref == "SYS-KILLSWITCH":
            return 200, {"presentation_ref": ref, "case": None, "timeline": [], "clocks": [], "gates": [], "journal": list(self.journal_sys), "journal_verification": {"ok": True}, "decision_records": []}, None
        c = self.cases.get(ref)
        if c is None:
            return 404, {"error": "NOT_FOUND"}, None
        if ref in self.hung:
            self.hung[ref] += 1
            if self.hung[ref] >= self.settle_hung_after_replays:
                self.settle(ref)
        tl = list(c.events)
        for i, p in enumerate(c.history):
            tl.append({"at": f"2026-11-23T10:20:{i:02d}.000Z", "kind": "proposal", "agent": p["agent"], "title": f"{p['agent']} proposal", "status": (p["output"] or {}).get("status"),
                       "citation_check": p["output"].get("citation_check"), "post_checks": p.get("post_checks"), "output": p["output"]})
        for t in c.tokens:
            tl.append({"at": t["signed_at"], "kind": "decision", "gate": t["gate"], "decision": t["decision"], "approver_upn": t["approver_upn"], "role": t["role"], "audience": t["aud"], "token_id": t["token_id"]})
        for d in c.finding_decisions:
            tl.append({"at": d["at"], "kind": "finding_decision", "finding_id": d["finding_id"], "action": d["action"], "reason_code": d["reason_code"], "editor_upn": d["upn"]})
        tl.sort(key=lambda i: (i["at"], i["kind"]))
        return 200, {"presentation_ref": ref, "case": {"state": c.state}, "timeline": tl, "clocks": [{"clock_type": "issue_by"}], "gates": c.gates, "journal": [], "journal_verification": {"ok": True},
                     "decision_records": c.decision_records}, None

    def _console(self, svc: str, rest: str, roles: set[str]) -> tuple[int, Any, None]:
        allowed = {"tf": ("TradeOps.Officer", "Examiner", "ExamTeamLead", "Auditor.ReadOnly"), "cbs": ("Compliance.Officer", "Auditor.ReadOnly"), "aml": ("Compliance.Officer", "Auditor.ReadOnly"),
                   "pay": ("PaymentsOps", "Auditor.ReadOnly"), "scr": ("Auditor.ReadOnly",)}.get(svc)
        if allowed is None or not (set(allowed) & roles) or "RelationshipManager" in roles:
            return 403, {"error": "ROLE_NOT_ALLOWED"}, None
        cs = list(self.cases.values())
        if svc == "cbs":
            return 200, {"holds": [h for c in cs for h in c.holds]}, None
        if svc == "aml":
            return 200, {"alerts": [a for c in cs for a in c.alerts]}, None
        if svc == "pay" and rest == "exceptions":
            return 200, {"exceptions": [e for c in cs for e in c.exceptions]}, None
        if svc == "pay":
            return 200, {"instructions": [i for c in cs for i in c.instructions]}, None
        return 200, {"items": []}, None

    def _control(self, agent: str, action: str, who: str, body: Any) -> tuple[int, Any, None]:
        if action == "rearm" and who != "headops":
            return 403, {"error": "ROLE_NOT_ALLOWED"}, None
        if action == "stop" and who not in ("modelowner", "headops"):
            return 403, {"error": "ROLE_NOT_ALLOWED"}, None
        if action == "stop":
            if self.stop_failures:                                   # an APIM upgrade outage: layer 1 is written (fail closed), the gateway write is refused: the split state
                status, code = self.stop_failures.pop(0)
                self.agents_stopped.add(agent)
                self.agents_split.add(agent)
                self.journal_sys.append({"event_type": "agent_stopped", "actor": who, "confirmed": False})
                return status, {"error": code, "detail": "layer 1 (workflow) is stopped but the gateway value was not written"}, None
            self.agents_stopped.add(agent)
            self.agents_split.discard(agent)
            self.journal_sys.append({"event_type": "agent_stopped", "actor": who})
        else:
            self.agents_stopped.discard(agent)
            self.agents_split.discard(agent)
            self.journal_sys.append({"event_type": "agent_rearmed", "actor": who})
        return 200, {"status": "ok", "confirmed": True}, None

    # ------------------------------------------------------------------ test hooks
    def release_hold(self, ref: str) -> None:
        self._release_hold_if_g3(self.cases[ref])
