"""HTTP API logic of the workflow, independent of the Functions host: ``handle`` takes a method, path, headers and body and returns the status, the JSON body and, for a start,
the orchestration input the adapter must start. Authentication is done here, in code, with ``tfdemo_common`` (Easy Auth is layer 1; no function, system or master key is ever a
credential). The caller identity comes from the validated token: for stop and re-arm the forwarded user token (``oid``, roles, ``auth_time``), never the body.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Mapping

from tfdemo_common.auth import AuthContext, AuthError, Authenticator
from tfdemo_common.redact import log_auth_decision, log_event

from ..services.killswitch import ControlRefused, KillSwitchService
from ..services.presentations import PresentationRepo, StartRefused
from .events import EventRefused, EventService, Outcome
from .routes import HEALTH

_LOG = logging.getLogger("tfdemo.api")
MAX_BODY = 64 * 1024


@dataclass
class ApiResult:
    status: int
    body: dict[str, Any]
    start_input: dict[str, Any] | None = None       # set by a successful start: the adapter makes sure the orchestration runs
    raise_events: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)     # (instance id, event name, payload): the adapter raises them after the answer is decided


class WorkflowApi:
    def __init__(self, authenticator: Authenticator, presentations: PresentationRepo, killswitch: KillSwitchService, *, agent_versions: Mapping[str, str] | None = None,
                 events: EventService | None = None) -> None:
        self._auth = authenticator
        self._presentations = presentations
        self._ks = killswitch
        self._versions = dict(agent_versions or {})
        self._events = events

    def handle(self, method: str, path: str, headers: Mapping[str, str], body: bytes) -> ApiResult:
        if method.upper() == "GET" and path.rstrip("/") == HEALTH:
            return ApiResult(200, {"status": "ok"})                      # anonymous, from memory: no SQL, no downstream
        try:
            ctx = self._auth.authenticate(method, path, headers)
        except AuthError as exc:
            route = self._auth.registry.match(method, path)
            log_auth_decision(_LOG, route=route.path if route else "(unregistered)", status=exc.status, caller=None, reason=exc.code)
            return ApiResult(exc.status, {"error": exc.code})
        except Exception:
            _LOG.exception("auth_internal_error")
            return ApiResult(401, {"error": "INVALID_TOKEN"})
        log_auth_decision(_LOG, route=ctx.route.path if ctx.route else "(public)", status=200, caller=ctx.caller_id)
        route = ctx.route
        assert route is not None
        params = _params(route.path, path)
        try:
            return self._dispatch(method.upper(), route.path, params, ctx, body)
        except StartRefused as exc:
            return ApiResult(exc.status, {"error": exc.code, **({"detail": exc.detail} if exc.detail else {})})
        except ControlRefused as exc:
            return ApiResult(exc.status, {"error": exc.code, **({"detail": exc.detail} if exc.detail else {})})
        except EventRefused as exc:
            # every refused event is logged with its code (never the token or the body): a gate refusal such as UNKNOWN_KID must be one query away
            log_event(_LOG, logging.WARNING, "event_refused", route=route.path, presentation_ref=params.get("ref", ""), event_name=params.get("event", ""), status=exc.status, code=exc.code)
            return ApiResult(exc.status, {"error": exc.code, **({"detail": exc.detail} if exc.detail else {})})

    # ------------------------------------------------------------------ routes
    def _dispatch(self, method: str, template: str, params: Mapping[str, str], ctx: AuthContext, body: bytes) -> ApiResult:
        if (method, template) == ("POST", "/api/presentations"):
            return self.start(_json(body))
        if (method, template) == ("GET", "/api/presentations/{ref}/status"):
            return self.status(params["ref"])
        if (method, template) == ("POST", "/api/presentations/{ref}/events/{event}"):
            return self._outcome(self._need_events().handle(params["ref"], params["event"], _json(body, optional=True)))
        if (method, template) == ("POST", "/api/presentations/{ref}/findings/{findingId}/decision"):
            return self._outcome(self._need_events().decide_finding(params["ref"], params["findingId"], ctx.approver, _json(body)))
        if (method, template) == ("POST", "/api/screening/list-changed"):
            return self._outcome(self._need_events().list_changed(_json(body)))
        if (method, template) == ("POST", "/api/presentations/{ref}/manual-resume"):
            return self._outcome(self._need_events().manual_resume(params["ref"], ctx.approver, _json(body, optional=True)))
        if (method, template) == ("GET", "/api/agents"):
            return ApiResult(200, {"agents": self._ks.list_agents()})
        if (method, template) == ("POST", "/api/agents/{agent}/stop"):
            return self.stop(params["agent"], ctx, _json(body, optional=True))
        if (method, template) == ("POST", "/api/agents/{agent}/rearm"):
            return self.rearm(params["agent"], ctx, _json(body, optional=True))
        return ApiResult(403, {"error": "ROUTE_NOT_REGISTERED"})               # registered but not dispatched: never reached while the two tables agree (a test asserts it)

    def _need_events(self) -> EventService:
        if self._events is None:
            raise EventRefused(503, "NOT_CONFIGURED")
        return self._events

    @staticmethod
    def _outcome(outcome: Outcome) -> ApiResult:
        return ApiResult(outcome.status, outcome.body, None, list(outcome.raises))

    def start(self, body: Mapping[str, Any]) -> ApiResult:
        """``POST /api/presentations``: calendar coverage, registration and the first event; the adapter then starts the orchestration."""
        result = self._presentations.start(body)
        log_event(_LOG, logging.INFO, "presentation_registered", presentation_ref=result["presentation_ref"], created=result["created"])
        start_input = {"presentation_ref": result["presentation_ref"], "clocks": result["clocks"], "agent_versions": self._versions}
        return ApiResult(201 if result["created"] else 200, {"presentation_ref": result["presentation_ref"], "created": result["created"], "state": "RECEIVED" if result["created"] else None}, start_input)

    def status(self, ref: str) -> ApiResult:
        found = self._presentations.status(ref)
        return ApiResult(200, found) if found else ApiResult(404, {"error": "NOT_FOUND"})

    def stop(self, agent: str, ctx: AuthContext, body: Mapping[str, Any]) -> ApiResult:
        user = ctx.approver                                                      # the validated forwarded user token: role, auth_time and oid were checked by the authenticator
        if user is None:
            return ApiResult(401, {"error": "MISSING_USER_ASSERTION"})
        result = self._ks.stop(agent, actor_oid=user.oid, actor_upn=user.upn, reason=_reason(body))
        return ApiResult(200, result)

    def rearm(self, agent: str, ctx: AuthContext, body: Mapping[str, Any]) -> ApiResult:
        user = ctx.approver
        if user is None:
            return ApiResult(401, {"error": "MISSING_USER_ASSERTION"})
        result = self._ks.rearm(agent, actor_oid=user.oid, actor_upn=user.upn, reason=_reason(body))
        return ApiResult(200, result)


def _params(template: str, path: str) -> dict[str, str]:
    t, p = template.strip("/").split("/"), path.strip("/").split("/")
    return {seg[1:-1]: val for seg, val in zip(t, p) if seg.startswith("{") and seg.endswith("}")}


def _json(body: bytes, *, optional: bool = False) -> dict[str, Any]:
    if len(body) > MAX_BODY:
        raise StartRefused(413, "TOO_LARGE")
    if not body.strip():
        if optional:
            return {}
        raise StartRefused(422, "VALIDATION", "a JSON body is required")
    try:
        value = json.loads(body)
    except ValueError:
        raise StartRefused(422, "BAD_JSON") from None
    if not isinstance(value, dict):
        raise StartRefused(422, "BAD_JSON")
    return value


def _reason(body: Mapping[str, Any]) -> str:
    reason = body.get("reason", "")
    return reason[:200] if isinstance(reason, str) else ""
