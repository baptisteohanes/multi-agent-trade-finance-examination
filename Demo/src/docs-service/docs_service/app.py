"""FastAPI app of docs-service. ``create_app`` takes its collaborators, so tests wire fakes and ``main.py`` wires the real clients.

* ``GET /healthz`` answers ``{"status": "ok"}`` from memory: no SQL, Blob, ClamAV or Document Intelligence call. It is the only anonymous route.
* Every other route is authenticated by ``tfdemo_common.asgi.AuthMiddleware`` against the route registry in ``routes.py`` (fail closed).
* Uploads are raw bodies (``Content-Type`` = the file type): the type allow-list and the declared size are checked from the headers before a byte is read, and the
  stream is cut off at the size cap. A ``application/json`` body registers a file of the ``scenario-packs`` container instead (register-from-pack intake).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from tfdemo_common.asgi import AuthMiddleware, get_auth
from tfdemo_common.auth import Authenticator
from tfdemo_common.redact import log_event

from . import limits
from .clamav import ClamdClient, ScanUnavailable
from .config import DocsConfig
from .limits import IntakeRefused
from .models import ExtractionIn, FieldReviewIn, PackIntake
from .pages import PageService
from .pipeline import IntakePipeline, PipelineError
from .review import ReviewService
from .service import ExtractionService

_LOG = logging.getLogger("tfdemo.docs")
MAX_JSON_BYTES = 8 * 1024
MAX_EXTRACTION_BYTES = 2 * 1024 * 1024


@dataclass
class Deps:
    config: DocsConfig
    authenticator: Authenticator
    pipeline: IntakePipeline
    extraction: ExtractionService
    clam: ClamdClient
    review: ReviewService | None = None
    pages: PageService | None = None


def _error(status: int, code: str, detail: str = "") -> JSONResponse:
    body: dict[str, Any] = {"error": code}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


async def _read_capped(request: Request, cap: int) -> bytes:
    """The request body, cut off at ``cap`` bytes (413) so an oversized upload never sits in memory."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > cap:
            raise IntakeRefused(413, "TOO_LARGE", f"limit {cap} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="docs-service", openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AuthMiddleware, authenticator=deps.authenticator)

    @app.exception_handler(PipelineError)
    async def _pipeline_error(_: Request, exc: PipelineError) -> JSONResponse:
        return _error(exc.status, exc.code, exc.detail)

    @app.exception_handler(IntakeRefused)
    async def _intake_refused(_: Request, exc: IntakeRefused) -> JSONResponse:
        return _error(exc.status, exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def _bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        """A missing or malformed parameter answers in the service's own error shape, ``{"error": "BAD_REQUEST", "detail": "query.<name>: <reason>"}``, not FastAPI's default list
        (which has no ``error`` key, so a caller could only report "422 ERROR"). Names and reasons only: the submitted value is never echoed."""
        parts = [f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', 'invalid')}" for e in exc.errors()]
        return _error(422, "BAD_REQUEST", "; ".join(parts)[:200])

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/docs/presentations/{ref}/files")
    async def register_file(ref: str, request: Request) -> JSONResponse:
        content_type = request.headers.get("content-type")
        if (content_type or "").split(";", 1)[0].strip().lower() == "application/json":
            raw = await _read_capped(request, MAX_JSON_BYTES)
            try:
                body = PackIntake.model_validate(json.loads(raw))
            except (ValueError, ValidationError):
                return _error(422, "BAD_REQUEST")
            result = await run_in_threadpool(
                deps.pipeline.register_from_pack, presentation_ref=ref, blob_name=body.blob_name, declared_type=body.declared_type, language_hint=body.language_hint,
                created_by_oid=body.registered_by_oid,
            )
            return JSONResponse(result, status_code=201 if result["created"] else 200)
        cap = deps.config.max_upload_bytes
        declared = limits.check_declared(content_type, _int_or_none(request.headers.get("content-length")), cap)
        data = await _read_capped(request, cap)
        declared_type = request.query_params.get("declared_type", "")
        language_hint = request.query_params.get("language_hint") or None
        oid = request.query_params.get("registered_by_oid") or None
        result = await run_in_threadpool(
            deps.pipeline.register, presentation_ref=ref, data=data, content_type=declared, declared_type=declared_type, language_hint=language_hint, created_by_oid=oid,
        )
        return JSONResponse(result, status_code=201 if result["created"] else 200)

    @app.post("/docs/presentations/{ref}/analyse")
    def analyse(ref: str) -> JSONResponse:
        result = deps.pipeline.analyse(ref)
        log_event(_LOG, logging.INFO, "presentation_analysed", presentation_ref=ref, documents=len(result.documents), complete=result.complete, to_examiner=len(result.to_examiner))
        return JSONResponse(result.as_dict())

    @app.get("/docs/presentations/{ref}/documents")
    def documents(ref: str) -> JSONResponse:
        return JSONResponse({"presentation_ref": ref, "documents": deps.pipeline.documents_for_tool(ref)})

    @app.get("/docs/documents/{document_id}/layout")
    def layout(document_id: str, presentation_ref: str, page_from: int, page_to: int) -> JSONResponse:
        return JSONResponse(deps.pipeline.layout_for_tool(presentation_ref, document_id, page_from, page_to))

    @app.put("/docs/presentations/{ref}/extraction")
    async def save_extraction(ref: str, request: Request) -> JSONResponse:
        raw = await _read_capped(request, MAX_EXTRACTION_BYTES)
        try:
            body = ExtractionIn.model_validate(json.loads(raw))
        except (ValueError, ValidationError):
            return _error(422, "BAD_REQUEST")
        result = await run_in_threadpool(deps.extraction.save, ref, body)
        return JSONResponse(result)

    @app.get("/docs/presentations/{ref}/field-rules")
    def field_rules(ref: str) -> JSONResponse:
        return JSONResponse({"presentation_ref": ref, "findings": deps.extraction.rules(ref)})

    @app.get("/docs/presentations/{ref}/extraction-saved")
    def extraction_saved(ref: str, document_id: str, extraction_result_id: str) -> JSONResponse:
        return JSONResponse({"saved": deps.extraction.extraction_saved(ref, document_id, extraction_result_id)})

    @app.get("/docs/scan/status")
    def scan_status(request: Request) -> JSONResponse:
        get_auth(request.scope)
        try:
            info = deps.clam.info()
        except ScanUnavailable:
            return _error(503, "SCAN_UNAVAILABLE")
        return JSONResponse({"engine": info.version, "signature_date": info.signature_date,
                             "freshness_note": "signatures are baked into the image at build time; freshness equals the image build date"})

    # ------------------------------------------------------------------ review, gate, examination read
    def _review() -> ReviewService:
        if deps.review is None:
            raise PipelineError(503, "NOT_CONFIGURED")
        return deps.review

    def _pages() -> PageService:
        if deps.pages is None:
            raise PipelineError(503, "NOT_CONFIGURED")
        return deps.pages

    @app.put("/docs/fields/{field_id}/review")
    async def review_field(field_id: str, request: Request) -> JSONResponse:
        raw = await _read_capped(request, MAX_JSON_BYTES)
        try:
            body = FieldReviewIn.model_validate(json.loads(raw))
        except (ValueError, ValidationError):
            return _error(422, "BAD_REQUEST")
        reviewer = get_auth(request.scope).approver              # the validated forwarded user token (role Examiner): never a property of the body
        result = await run_in_threadpool(_review().review, field_id, body, reviewer)
        return JSONResponse(result)

    @app.get("/docs/presentations/{ref}/review-status")
    def review_status(ref: str) -> JSONResponse:
        return JSONResponse(_review().review_status(ref))

    @app.get("/docs/presentations/{ref}/fields")
    def examination_fields(ref: str, document_id: str = "") -> JSONResponse:
        return JSONResponse(_review().examination_fields(ref, document_id or None))

    @app.get("/docs/presentations/{ref}/review-fields")
    def review_fields(ref: str, document_id: str | None = None) -> JSONResponse:
        return JSONResponse(_review().review_fields(ref, document_id))

    @app.get("/docs/documents/{document_id}/pages/{page}/image")
    def page_image(document_id: str, page: int, dpi: int | None = None, draw: str = "none", highlight: list[str] = Query(default=[])) -> Response:
        rendered, meta = _pages().image(document_id, page, dpi=dpi, draw=draw, highlight=highlight)
        headers = {
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline",
            "X-Page-Unit": meta["unit"], "X-Page-Width": str(meta["width"]), "X-Page-Height": str(meta["height"]), "X-Image-Dpi": str(meta["dpi"]),
            "X-Image-Width-Px": str(rendered.width_px), "X-Image-Height-Px": str(rendered.height_px),
        }
        return Response(content=rendered.png, media_type="image/png", headers=headers)

    @app.get("/docs/documents/{document_id}/pages/{page}/boxes")
    def page_boxes(document_id: str, page: int, dpi: int | None = None) -> JSONResponse:
        return JSONResponse(_pages().boxes(document_id, page, dpi))

    return app


def _int_or_none(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None
