"""The workbench API (interfaces section 4.3, rows ``workbench``). ``create_app`` takes its collaborators, so the tests wire fakes and ``main.py`` wires the real clients.

Every route is registered in ``routes.py`` (default deny, enforced before a handler runs) and implemented here; a test asserts the two tables agree. Handlers re-check the role they depend on, so a
registry slip would still not hand a persona somebody else's data. The identity of a signer, reviewer, controller or uploader comes from the verified user token of the same request, never from a body.
The raw user token is forwarded to ``approval-service``, ``workflow``, ``docs-service`` and the simulated systems only where the contract says so (``backends.py``).
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from tfdemo_common.asgi import AuthMiddleware, get_auth
from tfdemo_common.auth import AuthContext, Authenticator
from tfdemo_common.redact import log_event

from . import cases, models, ops
from . import roles as R
from .backends import Backends, UpstreamError
from .config import WorkbenchConfig
from .errors import ApiError, check_content, check_declared, normalise_content_type, read_capped
from .gateway import Gateway, SecurityHeaders, StaticSpa
from .models import GUID, REF, SEGMENT
from .repository import CaseRepository
from .routes import build_registry

_LOG = logging.getLogger("tfdemo.workbench")
MAX_JSON_BYTES = 64 * 1024
NOTICE_LIMIT = 50
LIST_LIMIT = 200
LOW_CONFIDENCE_DEFAULT = 0.80
STATUS_TTL_SECONDS = 300
IMAGE_TYPES = ("image/png", "image/jpeg")
CONSOLE_PARAMS = ("presentation_ref", "status")
CONSOLE_DEPTH = 6


@dataclass
class Deps:
    config: WorkbenchConfig
    authenticator: Authenticator
    repo: CaseRepository
    backends: Backends
    evidence: ops.EvidenceStore | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)


def _json(data: Any, status: int = 200, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store", **(headers or {})})


def _user_token(request: Request) -> str:
    """The user's own access token, as validated by the middleware, to forward unchanged (interfaces section 4.2)."""
    parts = request.headers.get("authorization", "").split(None, 1)
    if len(parts) != 2:
        raise ApiError(401, "MISSING_TOKEN")
    return parts[1].strip()


def _need(ctx: AuthContext, *wanted: str) -> str:
    """A second, in-handler role check: the caller's oid when one of ``wanted`` is held, else 403 (the registry already refused the others)."""
    if not (set(wanted) & ctx.roles) or not ctx.oid:
        raise ApiError(403, "ROLE_NOT_ALLOWED")
    return ctx.oid


def _ref(value: str) -> str:
    if not REF.match(value):
        raise ApiError(404, "NOT_FOUND")
    return value


def _guid(value: str) -> str:
    if not GUID.match(value):
        raise ApiError(404, "NOT_FOUND")
    return value.lower()


def create_app(deps: Deps) -> Gateway:
    api = FastAPI(title="workbench", openapi_url=None, docs_url=None, redoc_url=None)
    api.add_middleware(AuthMiddleware, authenticator=deps.authenticator)       # no CORS middleware: same-origin only
    cfg = deps.config
    status_cache: dict[str, Any] = {"at": None, "value": None}

    # ------------------------------------------------------------------ errors (fixed codes; no input echo, no document text)
    @api.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        body: dict[str, Any] = {"error": exc.code, **exc.extra}
        if exc.detail:
            body["detail"] = exc.detail
        return _json(body, exc.status)

    @api.exception_handler(UpstreamError)
    async def _upstream_error(_: Request, exc: UpstreamError) -> JSONResponse:
        body: dict[str, Any] = {"error": exc.code}
        if exc.detail:
            body["detail"] = exc.detail
        return _json(body, exc.status)

    @api.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")})[:10]
        return _json({"error": "VALIDATION", "fields": fields}, 422)

    @api.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _json({"error": "NOT_FOUND" if exc.status_code == 404 else "REFUSED"}, exc.status_code if exc.status_code in (404, 405) else 400)

    @api.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        log_event(_LOG, logging.ERROR, "unhandled_error", error_type=type(exc).__name__)
        return _json({"error": "INTERNAL"}, 500)

    @api.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}                              # anonymous, from memory: no SQL and no downstream call

    # ------------------------------------------------------------------ identity
    @api.get("/api/me")
    def me(request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        personas = sorted(r for r in ctx.roles if r in R.ALL_PERSONAS)
        caps: list[str] = []
        for role in personas:
            caps.extend(c for c in R.CAPABILITIES[role] if c not in caps)
        if R.RM in personas:                                 # the restricted audience: nothing but the neutral list
            personas, caps = [R.RM], list(R.CAPABILITIES[R.RM])
        return _json({"oid": ctx.oid, "upn": ctx.upn, "roles": personas, "capabilities": caps, "auth_time": ctx.auth_time, "step_up_seconds": 300})

    @api.get("/api/system/status")
    def system_status() -> JSONResponse:
        now = deps.clock()
        cached = status_cache["at"]
        if cached is None or (now - cached).total_seconds() > STATUS_TTL_SECONDS:
            try:
                info = deps.backends.docs_scan_status()
                value = {"malware_signatures_as_of": info.get("signature_date"), "malware_engine": info.get("engine")}
            except UpstreamError:
                value = {"malware_signatures_as_of": None, "malware_engine": None}
            status_cache.update(at=now, value=value)
        return _json(status_cache["value"])

    @api.get("/api/notices")
    def notice_feed(request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        with deps.repo.session() as db:
            limit = _int(db.settings().get("NOTICE_FEED_LIMIT"), NOTICE_LIMIT)
            items = ops.notices(db, ctx.oid or "", set(ctx.roles), limit)
        return _json({"notices": items})

    # ------------------------------------------------------------------ trade operations officer
    @api.post("/api/presentations")
    def start_presentation(body: models.PresentationIn, request: Request) -> JSONResponse:
        oid = _need(get_auth(request.scope), R.TRADEOPS)
        now = deps.clock()
        ref = f"PRS-{now:%Y%m%d}-{secrets.token_hex(3).upper()}"
        payload: dict[str, Any] = {"presentation_ref": ref, "credit_ref": body.credit_ref, "presentation_date": body.presentation_date.isoformat(), "amount": str(body.amount),
                                   "currency": body.currency, "registered_by_oid": oid}
        if body.place:
            payload["place"] = body.place
        if body.scenario_id:
            payload["scenario_id"] = body.scenario_id
        result = deps.backends.workflow_start(payload)
        log_event(_LOG, logging.INFO, "presentation_registered", presentation_ref=ref, caller=oid)
        return _json({"presentation_ref": result.get("presentation_ref", ref), "created": result.get("created", True), "state": result.get("state")}, 201)

    @api.post("/api/presentations/{ref}/documents")
    async def upload_document(ref: str, request: Request) -> JSONResponse:
        oid = _need(get_auth(request.scope), R.TRADEOPS)
        _ref(ref)
        await run_in_threadpool(_require_case, deps, ref)
        content_type = request.headers.get("content-type")
        if normalise_content_type(content_type) == "application/json":
            raw = await read_capped(request, 8 * 1024)
            try:
                pack = models.PackIntakeIn.model_validate_json(raw)
            except ValueError:
                raise ApiError(422, "VALIDATION") from None
            body = pack.model_dump(exclude_none=True, exclude={"complete_intake"})              # the flag is for the workbench; docs-service never sees it
            result = await run_in_threadpool(deps.backends.docs_register_pack, ref, body, registered_by_oid=oid)
            if pack.complete_intake:
                await run_in_threadpool(deps.backends.workflow_event, ref, "intake_complete", {})     # a failure here is surfaced: the documents are stored, and a repeat of the call (idempotent by SHA-256) raises the event again
                result = {**result, "intake": "complete"}
            return _json(result, 201 if result.get("created", True) else 200)
        declared = check_declared(content_type, _int_or_none(request.headers.get("content-length")), cfg.max_upload_bytes)
        declared_type = request.query_params.get("declared_type", "")
        language_hint = request.query_params.get("language_hint") or None
        if not re.match(r"^[a-z][a-z_]{1,31}$", declared_type):
            raise ApiError(422, "VALIDATION", "declared_type")
        if language_hint is not None and not re.match(r"^[A-Za-z-]{2,16}$", language_hint):
            raise ApiError(422, "VALIDATION", "language_hint")
        data = await read_capped(request, cfg.max_upload_bytes)
        check_content(data, declared)
        result = await run_in_threadpool(deps.backends.docs_upload, ref, data, declared, declared_type=declared_type, language_hint=language_hint, registered_by_oid=oid)
        return _json(result, 201 if result.get("created", True) else 200)

    @api.post("/api/presentations/{ref}/submit")
    def submit_for_examination(ref: str, request: Request) -> JSONResponse:
        """TradeOps "Submit for examination": the uploads are done, the workflow may analyse the documents. The orchestration waits (state RECEIVED) for this event while the clocks run; at least one
        document must be registered (an empty submission is refused here, not sent to the manual queue)."""
        oid = _need(get_auth(request.scope), R.TRADEOPS)
        _ref(ref)
        with deps.repo.session() as db:
            if db.case(ref) is None:
                raise ApiError(404, "NOT_FOUND")
            if not db.documents(ref):
                raise ApiError(409, "NO_DOCUMENTS", "register at least one document before submitting")
        result = deps.backends.workflow_event(ref, "intake_complete", {})
        log_event(_LOG, logging.INFO, "intake_submitted", presentation_ref=ref, caller=oid)
        return _json(result)

    @api.post("/api/presentations/{ref}/refusal-issuance")
    def refusal_issuance(ref: str, body: models.RefusalIssuanceIn, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.TRADEOPS)
        _ref(ref)
        _require_case(deps, ref)
        payload = {"cannot_issue": True} if body.cannot_issue else {"issued_at": body.issued_at, "bank_ref": body.bank_ref}
        return _json(deps.backends.workflow_event(ref, "refusal_issuance_recorded", payload))

    @api.post("/api/presentations/{ref}/manual-handoff")
    def manual_handoff(ref: str, body: models.HandoffIn, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.TRADEOPS)
        _ref(ref)
        _require_case(deps, ref)
        return _json(deps.backends.workflow_event(ref, "manual_handoff_attested", {"note": body.note} if body.note else {}))

    # ------------------------------------------------------------------ case reads (role projection)
    @api.get("/api/presentations")
    def list_presentations(request: Request, awaiting: str | None = None) -> JSONResponse:
        ctx = get_auth(request.scope)
        with deps.repo.session() as db:
            limit = _int(db.settings().get("WORKBENCH_LIST_LIMIT"), LIST_LIMIT)
            rows = db.cases(limit)
            if cases.is_rm_only(ctx.roles):
                return _json({"presentations": [cases.rm_view(c) for c in rows]})
            open_gates: dict[str, list[dict[str, Any]]] = {}
            for g in db.gates(open_only=True):
                open_gates.setdefault(g["presentation_ref"], []).append(g)
            items = []
            for c in rows:
                mine = sorted(g["gate"] for g in open_gates.get(c["presentation_ref"], []) if R.GATE_ROLE.get(g["gate"]) in ctx.roles)
                if awaiting == "me" and not mine:
                    continue
                item = {k: c[k] for k in ("presentation_ref", "credit_ref", "presentation_date", "place", "amount", "currency", "state", "supervisor_risk", "issue_by", "received_at")}
                item["awaiting_my_signature"] = mine
                if cases.can_see("overlays", ctx.roles):
                    item["overlays"] = {"hold": c["hold"], "stopped": c["stopped"], "manual_queue": c["manual_queue"]}
                items.append(item)
        return _json({"presentations": items})

    @api.get("/api/presentations/{ref}")
    def get_presentation(ref: str, request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        _ref(ref)
        with deps.repo.session() as db:
            case = db.case(ref)
            if case is None:
                raise ApiError(404, "NOT_FOUND")
            if cases.is_rm_only(ctx.roles):
                return _json(cases.rm_view(case))
            return _json(cases.case_view(db, ctx.roles, ctx.oid or "", case, deps.clock().date()))

    # ------------------------------------------------------------------ field review and examination
    @api.get("/api/presentations/{ref}/fields")
    def review_fields(ref: str, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.EXAMINER)
        _ref(ref)
        with deps.repo.session() as db:
            if db.case(ref) is None:
                raise ApiError(404, "NOT_FOUND")
            docs, labels = db.documents(ref), db.field_labels()
        # the document service is the authority for the review screen (one request per field, no bulk) and for the review gate
        listing = deps.backends.docs_review_fields(ref)
        status = deps.backends.docs_review_status(ref)
        fields = cases.review_fields_from_docs(listing, labels)
        total = int(status.get("fields_total", len(fields)))
        pending = int(status.get("fields_pending", sum(1 for f in fields if f["review_status"] == "pending")))
        summary = {"total": total, "pending": pending, "reviewed": total - pending, "complete": bool(status.get("complete")),
                   "locked": bool(status.get("fields_locked") or listing.get("fields_locked")),
                   "awaiting_extraction": list(status.get("awaiting_extraction") or []), "not_processed": list(status.get("not_processed") or [])}
        return _json({"presentation_ref": ref, "documents": docs, "fields": fields, "summary": summary, "low_confidence_threshold": listing.get("low_confidence_threshold")})

    @api.get("/api/presentations/{ref}/documents/{document_id}/pages/{page}/boxes")
    def page_boxes(ref: str, document_id: str, page: int, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.EXAMINER)
        document_id = _check_page(deps, ref, document_id, page)
        raw = deps.backends.docs_page_boxes(document_id, page)
        keep = ("unit", "width", "height", "image_width_px", "image_height_px")
        return _json({**{k: raw.get(k) for k in keep},
                      "fields": [{"field_row_id": str(f.get("extracted_field_id", "")).lower(), "bbox": f.get("bbox"), "bbox_px": f.get("bbox_px")} for f in raw.get("fields") or []]})

    @api.get("/api/presentations/{ref}/documents/{document_id}/pages/{page}/image")
    def page_image(ref: str, document_id: str, page: int, request: Request) -> Response:
        _need(get_auth(request.scope), R.EXAMINER)
        document_id = _check_page(deps, ref, document_id, page)
        image = deps.backends.docs_page_image(document_id, page)
        content_type = image.content_type.split(";", 1)[0].strip().lower()
        if content_type not in IMAGE_TYPES:
            raise ApiError(502, "UPSTREAM_BAD_RESPONSE")
        return Response(image.content, media_type=content_type, headers={"Cache-Control": "private, no-store", "Content-Disposition": "inline"})

    @api.put("/api/presentations/{ref}/fields/{field_id}/review")
    def review_field(ref: str, field_id: str, body: models.FieldReviewIn, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.EXAMINER)
        _ref(ref)
        field_id = _guid(field_id)
        with deps.repo.session() as db:
            if not any(f["field_row_id"] == field_id for f in db.fields(ref)):
                raise ApiError(404, "NOT_FOUND")
        payload = body.model_dump(exclude_none=True)         # {action, new_value?, note?}: no identity; the document service takes the reviewer from the forwarded token
        return _json(deps.backends.docs_review(field_id, payload, user_token=_user_token(request)))

    @api.post("/api/presentations/{ref}/fields-review-complete")
    def fields_review_complete(ref: str, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.EXAMINER)
        _ref(ref)
        status = deps.backends.docs_review_status(ref)       # the review gate of the document service: every field has its own review row
        if not status.get("complete"):
            pending = int(status.get("fields_pending", 0))
            raise ApiError(409, "REVIEW_INCOMPLETE", f"{pending} field(s) still need an explicit confirm, edit or reject", pending=pending)     # no bulk confirm: the workflow checks again
        return _json(deps.backends.workflow_event(ref, "fields_review_complete", {}))

    @api.put("/api/presentations/{ref}/findings/{finding_id}")
    def decide_finding(ref: str, finding_id: str, body: models.FindingIn, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.EXAMINER)
        _ref(ref)
        if not models.SEGMENT.match(finding_id):
            raise ApiError(404, "NOT_FOUND")
        with deps.repo.session() as db:
            known = {f["finding_id"] for f in cases.merged_findings(db.proposals(ref), [], "")}
        if finding_id not in known:
            raise ApiError(404, "NOT_FOUND")
        return _json(deps.backends.workflow_finding_decision(ref, finding_id, body.model_dump(exclude_none=True), user_token=_user_token(request)))

    # ------------------------------------------------------------------ gate signing (step-up is enforced by the middleware before this runs)
    @api.post("/api/presentations/{ref}/gates/{gate}/sign")
    def sign_gate(ref: str, gate: str, body: models.SignIn, request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        if gate not in R.GATE_ROLE:
            raise ApiError(404, "NOT_FOUND")
        oid = _need(ctx, R.GATE_ROLE[gate])
        _ref(ref)
        if body.decision not in R.GATE_DECISIONS[gate]:
            raise ApiError(422, "INVALID_DECISION")
        if gate == "HSA" and not body.hsa_reference:
            raise ApiError(422, "HSA_REFERENCE_REQUIRED")
        if gate != "HSA" and body.hsa_reference:
            raise ApiError(422, "VALIDATION", "hsa_reference")
        with deps.repo.session() as db:
            if db.case(ref) is None:
                raise ApiError(404, "NOT_FOUND")
            tokens, decisions = db.tokens(ref), db.finding_decisions(ref)
            open_gate = next((g for g in db.gates(ref, open_only=True) if g["gate"] == gate), None)
        if body.token_id:                                   # raise the workflow event again for a token this user signed (the signature is already stored)
            signed = next((t for t in tokens if t["token_id"] == body.token_id.lower()), None)
            if signed is None or signed["approver_oid"] != oid.lower() or signed["gate"] != gate or signed["decision"] != body.decision:
                raise ApiError(403, "TOKEN_NOT_YOURS")
            return _raise_event(deps, ref, gate, body, signed["token_id"])
        if open_gate is None:
            raise ApiError(409, "NO_OPEN_GATE")
        if open_gate["gate_id"] != body.gate_id.lower():
            raise ApiError(409, "GATE_CHANGED")             # the gate the person looked at is not the open one any more
        blocked = cases.sod_block(gate, oid, tokens, decisions)
        if blocked:
            log_event(_LOG, logging.WARNING, "signing_refused", presentation_ref=ref, gate=gate, reason=blocked, caller=oid)
            raise ApiError(403, blocked)
        signed_result = deps.backends.approval_sign({"presentation_ref": ref, "gate": gate, "decision": body.decision, "gate_id": open_gate["gate_id"]}, user_token=_user_token(request))
        token_id = signed_result.get("token_id")
        if not isinstance(token_id, str) or not GUID.match(token_id):
            raise ApiError(502, "UPSTREAM_BAD_RESPONSE")
        log_event(_LOG, logging.INFO, "gate_signed", presentation_ref=ref, gate=gate, decision=body.decision, token_id=token_id, caller=oid)
        return _raise_event(deps, ref, gate, body, token_id)

    # ------------------------------------------------------------------ operations views
    @api.get("/api/queue")
    def queue_view(request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.TEAM_LEAD, R.HEAD)
        with deps.repo.session() as db:
            return _json(ops.queue(db, deps.clock()))

    @api.get("/api/kpi")
    def kpi_view(request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.TEAM_LEAD, R.HEAD)
        with deps.repo.session() as db:
            return _json(ops.kpi(db, deps.clock()))

    @api.post("/api/presentations/{ref}/manual-resume")
    def manual_resume(ref: str, body: models.ResumeIn, request: Request) -> JSONResponse:
        """Run what failed in the manual queue again. The workbench only checks that the case is in the manual queue (a fast refusal); the workflow decides everything else from the forwarded
        user token: role (HeadTradeOps or ExamTeamLead), step-up, the bound per presentation, the kill switch, and what can be retried. Never a bulk action: one case per request."""
        ctx = get_auth(request.scope)
        oid = _need(ctx, R.TEAM_LEAD, R.HEAD)
        _ref(ref)
        with deps.repo.session() as db:
            case = db.case(ref)
        if case is None:
            raise ApiError(404, "NOT_FOUND")
        if not case["manual_queue"]:
            raise ApiError(409, "NOT_IN_MANUAL_QUEUE")
        result = deps.backends.workflow_manual_resume(ref, body.model_dump(exclude_none=True), user_token=_user_token(request))
        log_event(_LOG, logging.INFO, "manual_resume_requested", presentation_ref=ref, caller=oid, area=body.area or "")
        return _json(result)

    @api.get("/api/escalations")
    def escalation_view(request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.TEAM_LEAD, R.HEAD)
        with deps.repo.session() as db:
            return _json(ops.escalations(db, deps.clock()))

    # ------------------------------------------------------------------ agent switches (the workflow is the single kill-switch writer)
    @api.get("/api/agents")
    def agents(request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.MODEL_OWNER, R.HEAD)
        return _json(deps.backends.workflow_agents())

    @api.post("/api/agents/{agent}/stop")
    def stop_agent(agent: str, body: models.ControlIn, request: Request) -> JSONResponse:
        return _control(deps, request, agent, "stop", body, (R.MODEL_OWNER, R.HEAD))

    @api.post("/api/agents/{agent}/rearm")
    def rearm_agent(agent: str, body: models.ControlIn, request: Request) -> JSONResponse:
        return _control(deps, request, agent, "rearm", body, (R.HEAD,))

    # ------------------------------------------------------------------ auditor: read only
    @api.get("/api/replay/{ref}")
    def replay_view(ref: str, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.AUDITOR)
        _ref(ref)
        with deps.repo.session() as db:
            result = ops.replay(db, ref)
        if result is None:
            raise ApiError(404, "NOT_FOUND")
        return _json(result)

    @api.get("/api/exports/{ref}")
    def export_view(ref: str, request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        oid = _need(ctx, R.AUDITOR)
        _ref(ref)
        with deps.repo.session() as db:
            result = ops.export_bundle(db, ref, deps.evidence, exported_by=oid, now=deps.clock())
        if result is None:
            raise ApiError(404, "NOT_FOUND")
        return _json(result, headers={"Content-Disposition": f'attachment; filename="evidence-{ref}.json"'})

    # ------------------------------------------------------------------ bank-systems console (read only, role-scoped)
    @api.get("/api/console/{service}/{rest:path}")
    def console(service: str, rest: str, request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        allowed = R.CONSOLE_ROLES.get(service)
        if allowed is None or not (set(allowed) & ctx.roles):
            raise ApiError(403, "ROLE_NOT_ALLOWED")
        segments = rest.split("/")
        if len(segments) > CONSOLE_DEPTH or any(s in ("", ".", "..") or not SEGMENT.match(s) for s in segments):
            raise ApiError(404, "NOT_FOUND")
        params = {k: v for k, v in request.query_params.items() if k in CONSOLE_PARAMS}
        if "presentation_ref" in params and not REF.match(params["presentation_ref"]):
            raise ApiError(422, "VALIDATION", "presentation_ref")
        if "status" in params and not SEGMENT.match(params["status"]):
            raise ApiError(422, "VALIDATION", "status")
        return _json(deps.backends.sim_console(service, "/".join(segments), params))

    # ------------------------------------------------------------------ payments operations
    @api.get("/api/payments/exceptions")
    def payment_exceptions(request: Request, status: str | None = None) -> JSONResponse:
        _need(get_auth(request.scope), R.PAYMENTS)
        if status not in (None, "open", "released", "closed"):
            raise ApiError(422, "VALIDATION", "status")
        return _json(deps.backends.sim_get("pay", "/pay/exceptions", {"status": status} if status else {}))

    @api.get("/api/payments/approved-cases")
    def approved_cases(request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.PAYMENTS)
        return _json(deps.backends.sim_console("tf", "approved-cases", {}))

    @api.post("/api/payments/{instruction_id}/manual-release")
    def manual_release(instruction_id: str, request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        oid = _need(ctx, R.PAYMENTS)
        if not SEGMENT.match(instruction_id):
            raise ApiError(404, "NOT_FOUND")
        user_token = _user_token(request)
        try:
            result = deps.backends.pay_manual_release(instruction_id, user_token=user_token)      # the hub applies the same checks and takes the resolver from the token
        except UpstreamError as exc:
            if exc.code != "ALREADY_RELEASED":
                raise
            ref = _released_presentation(deps, instruction_id)                                    # a repeat after a release whose event did not arrive: raise the event again (the workflow re-reads the hub)
            if ref is None:
                raise
            result = {"status": "already_released", "submission_ref": instruction_id, "presentation_ref": ref}
        ref = result.get("presentation_ref")
        if isinstance(ref, str) and REF.match(ref):
            result = {**result, "workflow_event": _raise_manual_release(deps, ref, str(result.get("submission_ref") or instruction_id), oid)}
        return _json(result)

    # ------------------------------------------------------------------ screening list administration (SC-8)
    @api.post("/api/admin/screening-lists/{list_name}/entries")
    def add_list_entry(list_name: str, body: models.ListEntryIn, request: Request) -> JSONResponse:
        _need(get_auth(request.scope), R.COMPLIANCE)
        if not SEGMENT.match(list_name):
            raise ApiError(404, "NOT_FOUND")
        payload = {"publisher": list_name, "entry": body.entry.model_dump()}
        return _json(deps.backends.screening_add_entry(payload, user_token=_user_token(request)), 201)

    return SecurityHeaders(Gateway(api, StaticSpa(cfg.static_dir, cfg.spa_config())))


# ---------------------------------------------------------------------- helpers
def _check_page(deps: Deps, ref: str, document_id: str, page: int) -> str:
    """A page image or box answer is only for a document of this presentation that the malware scan did not quarantine."""
    _ref(ref)
    document_id = _guid(document_id)
    if not 1 <= page <= 500:
        raise ApiError(404, "NOT_FOUND")
    with deps.repo.session() as db:
        doc = next((d for d in db.documents(ref) if d["document_id"] == document_id), None)
    if doc is None:
        raise ApiError(404, "NOT_FOUND")
    if doc["quarantined"]:
        raise ApiError(409, "QUARANTINED")                # a quarantined file is never rendered
    return document_id


def _require_case(deps: Deps, ref: str) -> None:
    with deps.repo.session() as db:
        if db.case(ref) is None:
            raise ApiError(404, "NOT_FOUND")


def _raise_event(deps: Deps, ref: str, gate: str, body: models.SignIn, token_id: str) -> JSONResponse:
    """Raise the workflow event that carries a signed decision (interfaces section 6.2). The workflow verifies the token itself; the signature is already stored when this runs."""
    event = R.GATE_EVENT[gate]
    payload: dict[str, Any] = {"token_id": token_id}
    if gate == "G2":
        payload["outcome"] = body.decision
    elif gate == "HSA":
        payload.update(ruling=body.decision, hsa_reference=body.hsa_reference)
    try:
        result = deps.backends.workflow_event(ref, event, payload)
    except UpstreamError as exc:
        # the decision is signed and stored; only the event did not arrive. The SPA offers to raise it again for this token (no new signature).
        log_event(_LOG, logging.WARNING, "gate_event_not_raised", presentation_ref=ref, gate=gate, event_name=event, token_id=token_id, upstream_status=exc.status, upstream=exc.code)
        raise ApiError(exc.status if exc.status != 401 else 502, "EVENT_NOT_RAISED", exc.code, token_id=token_id, upstream=exc.code) from None
    return _json({"token_id": token_id, "gate": gate, "decision": body.decision, "event": event, "workflow": result}, 200)


def _released_presentation(deps: Deps, instruction_id: str) -> str | None:
    """The presentation of an instruction the hub already released after a manual release (read from the hub's own exception list), or None."""
    try:
        listing = deps.backends.sim_get("pay", "/pay/exceptions", {"status": "released"})
    except UpstreamError:
        return None
    for item in listing.get("exceptions", []) if isinstance(listing, dict) else []:
        if isinstance(item, dict) and str(item.get("instruction_id", "")).lower() == instruction_id.lower() and isinstance(item.get("presentation_ref"), str) and REF.match(item["presentation_ref"]):
            return item["presentation_ref"]
    return None


def _raise_manual_release(deps: Deps, ref: str, instruction_id: str, caller: str) -> dict[str, Any]:
    """After the hub released the instruction, raise ``payment_manually_released`` so the case completes (interfaces 6.2). The workflow does not trust this call: it re-reads the hub, and it accepts the
    event only when the hub shows a released instruction for the presentation (and the named instruction, when one is sent). A refusal or a failure is reported to the caller, never hidden: the hub has
    released, so the officer repeats the same action (the hub answers ALREADY_RELEASED and the event is raised again; the workflow consumes it once)."""
    try:
        answer = deps.backends.workflow_event(ref, "payment_manually_released", {"instruction_id": instruction_id})
    except UpstreamError as exc:
        log_event(_LOG, logging.WARNING, "manual_release_event_not_raised", presentation_ref=ref, caller=caller, upstream=exc.code)
        return {"status": "not_raised", "code": exc.code}
    log_event(_LOG, logging.INFO, "manual_release_event_raised", presentation_ref=ref, caller=caller)
    return {"status": "raised", "workflow": answer}


def _control(deps: Deps, request: Request, agent: str, action: str, body: models.ControlIn, wanted: tuple[str, ...]) -> JSONResponse:
    ctx = get_auth(request.scope)
    _need(ctx, *wanted)
    if agent not in R.AGENTS:
        raise ApiError(404, "UNKNOWN_AGENT")
    payload = {"reason": body.reason} if body.reason else {}
    result = deps.backends.workflow_control(agent, action, payload, user_token=_user_token(request))
    log_event(_LOG, logging.INFO, "agent_control", agent=agent, action=action, caller=ctx.oid)
    return _json(result)


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _int_or_none(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None
