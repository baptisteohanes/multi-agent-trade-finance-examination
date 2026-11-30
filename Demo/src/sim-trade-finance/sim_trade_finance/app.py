"""FastAPI app of sim-trade-finance. ``create_app`` takes its collaborators, so tests wire a SQLite database and a local key, and ``main.py`` wires SQL and Key Vault.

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

from tfdemo_common.asgi import AuthMiddleware
from tfdemo_common.auth import Authenticator

from . import models
from .config import TradeFinanceConfig
from .service import TradeFinanceError, TradeFinanceService


@dataclass
class Deps:
    config: TradeFinanceConfig
    authenticator: Authenticator
    service: TradeFinanceService


def _json(payload: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="sim-trade-finance", openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AuthMiddleware, authenticator=deps.authenticator)
    svc = deps.service

    @app.exception_handler(TradeFinanceError)
    async def _error(_: Request, exc: TradeFinanceError) -> JSONResponse:
        return _json({"error": exc.code}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return _json({"error": "INVALID_ARGUMENTS"}, 422)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    # ---------------------------------------------------------------- tool routes
    @app.get("/tf/credits/{credit_ref}")
    def credit_terms(credit_ref: str) -> JSONResponse:
        return _json(svc.credit_terms(credit_ref))

    @app.get("/tf/credits/{credit_ref}/contracts")
    def contracts(credit_ref: str) -> JSONResponse:
        return _json(svc.contracts(credit_ref))

    @app.get("/tf/contracts/{contract_id}/events")
    def events(contract_id: str) -> JSONResponse:
        return _json(svc.contract_events(contract_id))

    @app.get("/tf/approved-cases/{ref}")
    def approved_case(ref: str) -> JSONResponse:
        return _json(svc.approved_case(ref))

    @app.post("/tf/fee-quotes")
    def fee_quote(body: models.FeeQuoteRequest) -> JSONResponse:
        return _json(svc.fee_quote(body.presentation_ref, body.settlement_ref))

    # ---------------------------------------------------------------- approved case (workflow)
    @app.post("/tf/approved-cases")
    def create_approved_case(body: models.ApprovedCaseRequest) -> JSONResponse:
        status, payload = svc.create_approved_case(body.model_dump())
        return _json(payload, status)

    # ---------------------------------------------------------------- refusal intake
    @app.post("/tf/refusal-packages")
    def refusal_intake(body: models.RefusalIntake) -> JSONResponse:
        status, payload = svc.refusal_intake(body.model_dump())
        return _json(payload, status)

    @app.get("/tf/refusal-packages/{package_id}")
    def refusal_status(package_id: str) -> JSONResponse:
        return _json(svc.refusal_status(package_id))

    @app.post("/tf/refusal-packages/{package_id}/issuance")
    def issuance(package_id: str, body: models.IssuanceRecord) -> JSONResponse:
        return _json(svc.record_issuance(package_id, body.model_dump()))

    # ---------------------------------------------------------------- console (read only)
    @app.get("/tf/console/credits")
    def console_credits() -> JSONResponse:
        return _json(svc.console("credits"))

    @app.get("/tf/console/credits/{credit_ref}")
    def console_credit(credit_ref: str) -> JSONResponse:
        return _json(svc.credit_terms(credit_ref))

    @app.get("/tf/console/credits/{credit_ref}/contracts")
    def console_contracts(credit_ref: str) -> JSONResponse:
        return _json(svc.console("contracts", credit_ref=credit_ref))

    @app.get("/tf/console/approved-cases")
    def console_approved() -> JSONResponse:
        return _json(svc.console("approved"))

    @app.get("/tf/console/refusals")
    def console_refusals() -> JSONResponse:
        return _json(svc.console("refusals"))

    @app.get("/tf/console/fee-quotes")
    def console_fee_quotes() -> JSONResponse:
        return _json(svc.console("fee_quotes"))

    @app.get("/tf/console/settings")
    def console_settings() -> JSONResponse:
        return _json(svc.console("settings"))

    return app
