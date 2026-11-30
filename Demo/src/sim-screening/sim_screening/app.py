"""FastAPI app of sim-screening. ``create_app`` takes its collaborators, so tests wire a SQLite database and ``main.py`` wires the real clients.

* ``GET /healthz`` answers ``{"status": "ok"}`` from memory: no SQL call. It is the only anonymous route.
* Every other route is authenticated by ``tfdemo_common.asgi.AuthMiddleware`` against the route registry in ``routes.py`` (fail closed).
* Error bodies are ``{"error": "<CODE>"}`` and never echo the request. A 422 ``INVALID_ARGUMENTS`` adds ``path`` and ``rule`` of the first refused field (never its value).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from tfdemo_common.asgi import AuthMiddleware, get_auth
from tfdemo_common.auth import AuthContext, Authenticator

from . import models
from .config import ScreeningConfig
from .routes import ADAPTERS, BANK_SYSTEMS, WORKFLOW
from .service import ScreeningError, ScreeningService

_LOG = logging.getLogger("tfdemo.screening.app")


@dataclass
class Deps:
    config: ScreeningConfig
    authenticator: Authenticator
    service: ScreeningService


def requester(ctx: AuthContext) -> str:
    """Who asked, from the caller's own app role (never from a header or the body)."""
    if ADAPTERS in ctx.roles:
        return "screening"
    if WORKFLOW in ctx.roles:
        return "workflow"
    if BANK_SYSTEMS in ctx.roles:
        return "payment-hub"
    return "workbench"


def _json(payload: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9_]{1,64}$")


def invalid_arguments_body(exc: RequestValidationError) -> dict[str, str]:
    """``{"error": "INVALID_ARGUMENTS", "path": "goods/0/origin_country", "rule": "string_too_long"}`` for the FIRST refused field (the order Pydantic reports them).

    ``path`` is the location of the refused field (the same shape the adapters' own schema check answers) and ``rule`` is Pydantic's error type (``string_too_long``,
    ``missing``, ``literal_error``, ``extra_forbidden`` ...). Never the value, never Pydantic's message (it echoes the input). A path segment that is not a plain identifier or an
    index (a name the caller invented for an ``extra_forbidden`` error) is replaced by ``?``, so nothing a caller chose reaches the answer unchecked. Before the HP-1 fix this
    was a bare ``INVALID_ARGUMENTS`` and the agent could not tell which of 40 fields broke a limit."""
    body: dict[str, str] = {"error": "INVALID_ARGUMENTS"}
    try:
        first = exc.errors()[0]
        loc = list(first.get("loc", ()))
        if loc and loc[0] in ("body", "query", "path"):
            loc = loc[1:]
        segments = [str(p) if isinstance(p, int) or _SAFE_SEGMENT.match(str(p)) else "?" for p in loc]
        rule = str(first.get("type", ""))
        body["path"] = "/".join(segments)[:200]
        body["rule"] = rule if _SAFE_SEGMENT.match(rule.replace(".", "_")) else ""
    except Exception:                                             # the detail is a courtesy: the refusal itself never depends on it
        body.pop("path", None); body.pop("rule", None)
    return body


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="sim-screening", openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AuthMiddleware, authenticator=deps.authenticator)
    svc = deps.service

    @app.exception_handler(ScreeningError)
    async def _error(_: Request, exc: ScreeningError) -> JSONResponse:
        return _json({"error": exc.code}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _json(invalid_arguments_body(exc), 422)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/scr/runs")
    def submit(body: models.SubmitScreening, request: Request) -> JSONResponse:
        return _json(svc.submit(body.model_dump(), requested_by=requester(get_auth(request.scope))))

    @app.get("/scr/reference/{dataset}")
    def reference(dataset: str, key: str = "") -> JSONResponse:
        return _json(svc.reference(dataset, key))

    @app.post("/scr/goods/classify")
    def classify_goods(body: models.ClassifyGoods) -> JSONResponse:
        return _json(svc.classify_goods(body.model_dump()))

    @app.get("/scr/goods/{ref}")
    def goods(ref: str) -> JSONResponse:
        return _json(svc.goods_classification(ref))

    @app.post("/scr/rescreen")
    def rescreen(body: models.Rescreen, request: Request) -> JSONResponse:
        return _json(svc.rescreen(body.model_dump(), requested_by=requester(get_auth(request.scope))))

    @app.post("/scr/admin/list-entries")
    def add_entry(body: models.AddListEntry, request: Request) -> JSONResponse:
        actor = get_auth(request.scope).approver                  # the forwarded user token, validated by the middleware
        if actor is None:
            raise ScreeningError(403, "ROLE_NOT_ALLOWED")
        return _json(svc.add_list_entry(body.model_dump(), actor_oid=actor.oid), 201)

    # ---------------------------------------------------------------- console (read only)
    @app.get("/scr/console/lists")
    def console_lists() -> JSONResponse:
        return _json(svc.console("lists"))

    @app.get("/scr/console/lists/{publisher}/{version_no}/entries")
    def console_entries(publisher: str, version_no: str) -> JSONResponse:
        return _json(svc.console("entries", publisher=publisher, version_no=version_no))

    @app.get("/scr/console/runs")
    def console_runs(presentation_ref: str | None = None) -> JSONResponse:
        return _json(svc.console("runs", presentation_ref=presentation_ref))

    @app.get("/scr/console/runs/{run_id}")
    def console_run(run_id: str) -> JSONResponse:
        return _json(svc.console("run", run_id=run_id))

    @app.get("/scr/console/config")
    def console_config() -> JSONResponse:
        return _json(svc.console("config"))

    @app.get("/scr/console/reference/{dataset}")
    def console_reference(dataset: str) -> JSONResponse:
        if dataset not in ("vessel_registry", "port_codes", "country_risk", "commodity_prices"):
            raise ScreeningError(404, "NOT_FOUND")
        return _json(svc.console("reference", dataset=dataset))

    @app.get("/scr/console/goods")
    def console_goods(presentation_ref: str) -> JSONResponse:
        return _json(svc.console("goods", presentation_ref=presentation_ref))

    return app
