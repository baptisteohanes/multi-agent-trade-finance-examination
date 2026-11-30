"""FastAPI app of approval-service. ``create_app`` takes its collaborators, so tests wire SQLite and a local ES256 key and ``main.py`` wires SQL and Key Vault.

* ``GET /healthz`` answers ``{"status": "ok"}`` from memory: no SQL and no Key Vault call. It is the only anonymous route.
* Every other route is authenticated by ``tfdemo_common.asgi.AuthMiddleware`` against the registry in ``routes.py`` (fail closed); the forwarded user token of ``POST /approvals/sign``
  is validated by the same middleware (step-up 300 s) and re-checked by the service.
* Error bodies are ``{"error": "<CODE>"}`` and never echo the request or a token. The compact JWS is never returned: the caller gets the ``token_id``; acting systems read the
  stored token themselves (interfaces section 10.3).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from tfdemo_common.asgi import AuthMiddleware, get_auth
from tfdemo_common.auth import Authenticator

from . import models
from .config import ApprovalConfig
from .service import ApprovalService, Refused


@dataclass
class Deps:
    config: ApprovalConfig
    authenticator: Authenticator
    service: ApprovalService
    signer: Any = None


def _json(payload: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="approval-service", openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AuthMiddleware, authenticator=deps.authenticator)
    svc = deps.service

    @app.exception_handler(Refused)
    async def _refused(_: Request, exc: Refused) -> JSONResponse:
        return _json({"error": exc.code}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, __: RequestValidationError) -> JSONResponse:
        return _json({"error": "INVALID_ARGUMENTS"}, 422)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/approvals/gates")
    def open_gate(body: models.OpenGate) -> JSONResponse:
        status, view = svc.open_gate(body.model_dump())
        return _json(view, status)

    @app.post("/approvals/sign")
    def sign(body: models.Sign, request: Request) -> JSONResponse:
        ctx = get_auth(request.scope)
        return _json(svc.sign(body.model_dump(), ctx.approver), 201)

    @app.get("/approvals/presentations/{ref}/gates")
    def gates(ref: str) -> JSONResponse:
        return _json({"presentation_ref": ref, "gates": svc.gates(ref)})

    if deps.config.jwks_enabled:
        @app.get("/approvals/jwks")
        def jwks() -> JSONResponse:
            public = getattr(deps.signer, "public_jwk", None)
            if public is None:
                raise Refused(404, "NOT_AVAILABLE")
            return _json({"keys": [public()]})

    return app
