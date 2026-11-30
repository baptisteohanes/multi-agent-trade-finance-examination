"""FastAPI app of mcp-adapters. The request path is generic; the tool logic lives in ``servers/``.

For every ``POST /mcp-tf-<server>/{operationId}``:

1. ``AuthMiddleware``: platform token with role ``Svc.Apim`` (Easy Auth already admitted only the APIM managed identity); anything else 401 or 403.
2. The agent: ``x-tf-agent`` (set by APIM from the verified token, trusted only from ``Svc.Apim``) must be the agent that owns the server (403 ``AGENT_MISMATCH``).
3. The arguments are validated against the generated input schema (422); unknown properties are refused (the schemas are strict).
4. The step lease: the workflow must hold an active lease for this presentation and this agent (403 ``NO_LEASE``).
5. The handler runs under a deadline. A call that does not finish in time answers ``{"status": "pending"}`` (the MCP non-streaming limit is 100 s).
6. The answer is validated against the generated output schema before it is returned (500 ``OUTPUT_CONTRACT`` otherwise): a backend change cannot leak a shape the agent was not built for.

A tool whose server module is not built answers 501 after steps 1 to 3 (it never fabricates a result); all eight server modules (21 tools) are built, so the answer is a safeguard for
a catalogue that grows ahead of the code. Document text in answers is third-party data and travels in the
fields the schema names ``untrusted_*``; this layer adds no instruction text and logs no argument or result content.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from jsonschema import Draft202012Validator

from tfdemo_common.asgi import AuthMiddleware, get_auth
from tfdemo_common.auth import Authenticator
from tfdemo_common.redact import log_event

from .backends import BackendRefused, BackendUnavailable
from .contract import Contract, ToolContract
from .lease import LeaseStore
from .servers.base import ServerModule, ToolArgumentError, ToolCall

_LOG = logging.getLogger("tfdemo.adapters")
MAX_BODY_BYTES = 1024 * 1024
PENDING = {"status": "pending"}


@dataclass
class Deps:
    contract: Contract
    authenticator: Authenticator
    leases: LeaseStore
    modules: dict[str, ServerModule]
    deadline_seconds: float = 80.0


class Validators:
    """Input and output validators per tool, built once (and the schemas themselves checked at start-up)."""

    def __init__(self, contract: Contract) -> None:
        self.inputs: dict[str, Draft202012Validator] = {}
        self.outputs: dict[str, Draft202012Validator] = {}
        for key, tool in contract.tools.items():
            Draft202012Validator.check_schema(tool.input_schema)
            Draft202012Validator.check_schema(tool.output_schema)
            self.inputs[key] = Draft202012Validator(tool.input_schema)
            self.outputs[key] = Draft202012Validator(tool.output_schema)


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers={"Cache-Control": "no-store"})


def create_app(deps: Deps) -> FastAPI:
    app = FastAPI(title="mcp-adapters", openapi_url=None, docs_url=None, redoc_url=None)
    app.add_middleware(AuthMiddleware, authenticator=deps.authenticator)
    validators = Validators(deps.contract)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    async def handle(request: Request, tool: ToolContract) -> JSONResponse:
        key = f"{tool.server}/{tool.name}"
        ctx = get_auth(request.scope)
        # 2. the verified agent identity header (None unless the caller holds Svc.Apim, which the registry already requires)
        if ctx.agent != tool.agent:
            log_event(_LOG, logging.WARNING, "agent_mismatch", tool=tool.name, server=tool.server)
            return _error(403, "AGENT_MISMATCH")
        # 3. arguments
        total = 0
        chunks: list[bytes] = []
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_BODY_BYTES:
                return _error(413, "TOO_LARGE")
            chunks.append(chunk)
        try:
            args = json.loads(b"".join(chunks) or b"null")
        except ValueError:
            return _error(422, "BAD_JSON")
        problems = sorted(validators.inputs[key].iter_errors(args), key=lambda e: [(0, p, "") if isinstance(p, int) else (1, 0, str(p)) for p in e.path])
        if problems:
            first = problems[0]
            return JSONResponse({"error": "INVALID_ARGUMENTS", "path": "/".join(str(p) for p in first.path), "rule": first.validator}, status_code=422)
        # server module present?
        module = deps.modules.get(tool.server)
        handler = module.handlers.get(tool.name) if module else None
        if handler is None:
            return _error(501, "TOOL_NOT_IMPLEMENTED")
        # 4. lease (SQL; a serverless resume that outlasts the deadline answers pending)
        try:
            lease = await asyncio.wait_for(run_in_threadpool(deps.leases.active, args["presentation_ref"], tool.agent), deps.deadline_seconds)
        except asyncio.TimeoutError:
            return JSONResponse(PENDING)
        except Exception:
            _LOG.exception("lease_lookup_failed")
            return _error(502, "BACKEND_UNAVAILABLE")
        if lease is None:
            log_event(_LOG, logging.WARNING, "no_lease", tool=tool.name, agent=tool.agent)
            return _error(403, "NO_LEASE")
        # 5. handler under the deadline
        try:
            result = await asyncio.wait_for(run_in_threadpool(handler, ToolCall(tool, args, lease)), deps.deadline_seconds)
        except asyncio.TimeoutError:
            log_event(_LOG, logging.WARNING, "tool_pending", tool=tool.name)
            return JSONResponse(PENDING)
        except BackendRefused as exc:
            if exc.path is not None:                    # a backend that named the refused argument (422 INVALID_ARGUMENTS): the same body as the adapter's own schema refusal
                log_event(_LOG, logging.INFO, "backend_argument_refused", tool=tool.name, path=exc.path, rule=exc.rule)
                return JSONResponse({"error": exc.code, "path": exc.path, "rule": exc.rule or ""}, status_code=exc.status, headers={"Cache-Control": "no-store"})
            return _error(exc.status, exc.code)
        except ToolArgumentError as exc:
            log_event(_LOG, logging.INFO, "tool_argument_refused", tool=tool.name, path=exc.path, rule=exc.rule)
            return JSONResponse({"error": "INVALID_ARGUMENTS", "path": exc.path, "rule": exc.rule}, status_code=422, headers={"Cache-Control": "no-store"})
        except BackendUnavailable:
            return _error(502, "BACKEND_UNAVAILABLE")
        except Exception:
            # a defect in a handler never leaks a stack trace or backend text to the caller (the traceback goes to the redacting log only)
            _LOG.exception("handler_failed")
            return _error(500, "INTERNAL")
        # 6. the answer must match the contract the agent was built against
        if next(iter(validators.outputs[key].iter_errors(result)), None) is not None:
            log_event(_LOG, logging.ERROR, "output_contract_violation", tool=tool.name)
            return _error(500, "OUTPUT_CONTRACT")
        log_event(_LOG, logging.INFO, "tool_answered", tool=tool.name, server=tool.server)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    # one concrete route per tool (the registry lists the same paths)
    for tool in deps.contract.tools.values():
        def make(t: ToolContract):
            async def endpoint(request: Request) -> JSONResponse:
                return await handle(request, t)
            return endpoint

        app.add_api_route(tool.path, make(tool), methods=["POST"], name=f"{tool.server}.{tool.name}")
    return app
