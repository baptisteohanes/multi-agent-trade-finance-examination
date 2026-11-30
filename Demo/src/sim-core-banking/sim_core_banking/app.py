"""FastAPI app of sim-core-banking. ``create_app`` takes its collaborators, so tests wire a SQLite database and a local key, and ``main.py`` wires SQL and Key Vault.

* ``GET /healthz`` answers ``{"status": "ok"}`` from memory: no SQL and no Key Vault call. It is the only anonymous route.
* Every other route is authenticated by ``tfdemo_common.asgi.AuthMiddleware`` against the route registry in ``routes.py`` (fail closed).
* Error bodies are ``{"error": "<CODE>"}`` and never echo the request or a token.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from tfdemo_common.asgi import AuthMiddleware, get_auth
from tfdemo_common.auth import AuthContext, Authenticator

from . import models
from .config import CoreBankingConfig
from .routes import ADAPTERS, WORKFLOW
from .service import BankingError, CoreBankingService


@dataclass
class Deps:
    config: CoreBankingConfig
    authenticator: Authenticator
    service: CoreBankingService


def agent_of(ctx: AuthContext) -> str:
    """Who acted, from the caller's own app role: the screening agent's tools run through the adapters, the fail-safe hold through the workflow."""
    return "screening" if ADAPTERS in ctx.roles else ("workflow" if WORKFLOW in ctx.roles else "workbench")


def _json(payload: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="sim-core-banking", openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AuthMiddleware, authenticator=deps.authenticator)
    svc = deps.service

    @app.exception_handler(BankingError)
    async def _error(_: Request, exc: BankingError) -> JSONResponse:
        return _json({"error": exc.code}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return _json({"error": "INVALID_ARGUMENTS"}, 422)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/cbs/holds")
    def place_hold(body: models.PlaceHold, request: Request) -> JSONResponse:
        return _json(svc.place_hold(body.model_dump(), agent=agent_of(get_auth(request.scope))))

    @app.get("/cbs/holds")
    def holds(presentation_ref: str | None = None, status: str | None = None) -> JSONResponse:
        if status not in (None, "open", "released"):
            raise BankingError(422, "INVALID_ARGUMENTS")
        return _json(svc.holds(presentation_ref, status))

    @app.get("/cbs/holds/{hold_id}")
    def hold(hold_id: str) -> JSONResponse:
        return _json(svc.hold(hold_id))

    @app.post("/cbs/holds/{hold_id}/release")
    def release(hold_id: str, body: models.ReleaseHold) -> JSONResponse:
        return _json(svc.release(hold_id, body.token))

    @app.post("/aml/alerts")
    def raise_alert(body: models.RaiseAmlAlert, request: Request) -> JSONResponse:
        return _json(svc.raise_alert(body.model_dump(), agent=agent_of(get_auth(request.scope))))

    # ---------------------------------------------------------------- console (read only)
    @app.get("/cbs/console/holds")
    def console_holds(presentation_ref: str | None = None, status: str | None = None) -> JSONResponse:
        return _json(svc.console("holds", presentation_ref=presentation_ref, status=status))

    @app.get("/cbs/console/holds/{hold_id}")
    def console_hold(hold_id: str) -> JSONResponse:
        return _json(svc.console("hold", hold_id=hold_id))

    @app.get("/aml/console/alerts")
    def console_alerts(presentation_ref: str | None = None) -> JSONResponse:
        return _json(svc.console("alerts", presentation_ref=presentation_ref))

    @app.get("/aml/console/cases")
    def console_cases() -> JSONResponse:
        return _json(svc.console("cases"))

    @app.get("/aml/console/cases/{case_id}")
    def console_case(case_id: str) -> JSONResponse:
        return _json(svc.console("case", case_id=case_id))

    return app
