"""FastAPI app of sim-payment-hub. ``create_app`` takes its collaborators, so tests wire a SQLite database, a local key and a fake screening engine, and ``main.py`` wires the real ones.

* ``GET /healthz`` answers ``{"status": "ok"}`` from memory: no SQL, no Key Vault and no screening call. It is the only anonymous route.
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
from .config import PaymentHubConfig
from .routes import ADAPTERS, WORKFLOW
from .service import HubError, PaymentHubService


@dataclass
class Deps:
    config: PaymentHubConfig
    authenticator: Authenticator
    service: PaymentHubService


def agent_of(ctx: AuthContext) -> str:
    """Who instructed, from the caller's own app role: the release agent's tool runs through the adapters."""
    return "release" if ADAPTERS in ctx.roles else ("workflow" if WORKFLOW in ctx.roles else "workbench")


def _json(payload: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="sim-payment-hub", openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AuthMiddleware, authenticator=deps.authenticator)
    svc = deps.service

    @app.exception_handler(HubError)
    async def _error(_: Request, exc: HubError) -> JSONResponse:
        body: dict[str, Any] = {"error": exc.code}
        if exc.reason:
            body["reason_code"] = exc.reason
        return _json(body, exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return _json({"error": "INVALID_ARGUMENTS"}, 422)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/pay/instructions")
    def submit(body: models.SubmitPaymentInstruction, request: Request) -> JSONResponse:
        return _json(svc.submit(body.model_dump(), agent=agent_of(get_auth(request.scope))))

    @app.get("/pay/instructions/{instruction_id}")
    def instruction(instruction_id: str) -> JSONResponse:
        return _json(svc.instruction(instruction_id))

    @app.get("/pay/presentations/{ref}")
    def presentation(ref: str) -> JSONResponse:
        return _json(svc.presentation(ref))

    @app.get("/pay/presentations/{ref}/intent")
    def intent(ref: str, fee_quote_id: str | None = None) -> JSONResponse:
        return _json(svc.intent(ref, fee_quote_id))

    @app.get("/pay/exceptions")
    def exceptions(status: str | None = None) -> JSONResponse:
        if status not in (None, "open", "released", "closed"):
            raise HubError(422, "INVALID_ARGUMENTS")
        return _json(svc.exceptions(status))

    @app.post("/pay/instructions/{instruction_id}/manual-release")
    def manual_release(instruction_id: str, request: Request) -> JSONResponse:
        actor = get_auth(request.scope).approver                  # the forwarded user token, validated by the middleware
        if actor is None:
            raise HubError(403, "ROLE_NOT_ALLOWED")
        return _json(svc.manual_release(instruction_id, resolver_oid=actor.oid))

    # ---------------------------------------------------------------- console (read only)
    @app.get("/pay/console/instructions")
    def console_instructions() -> JSONResponse:
        return _json(svc.console("instructions"))

    @app.get("/pay/console/instructions/{instruction_id}")
    def console_instruction(instruction_id: str) -> JSONResponse:
        return _json(svc.console("instruction", instruction_id=instruction_id))

    @app.get("/pay/console/exceptions")
    def console_exceptions(status: str | None = None) -> JSONResponse:
        return _json(svc.console("exceptions", status=status))

    @app.get("/pay/console/rules")
    def console_rules() -> JSONResponse:
        return _json(svc.console("rules"))

    return app
