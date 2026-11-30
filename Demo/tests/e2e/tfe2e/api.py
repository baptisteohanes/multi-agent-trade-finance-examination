"""The workbench API as the personas use it. Every call takes a persona name; the token comes from the :class:`TokenProvider` (step-up routes ask for a fresh one)."""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping

from .auth import Token, TokenProvider
from .http import ApiClient, Response


@dataclass
class ApiResult:
    status: int
    data: Any
    code: str | None
    headers: dict[str, str]
    elapsed_ms: int = 0
    error: str | None = None

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default) if isinstance(self.data, dict) else default

    @property
    def upstream(self) -> str | None:
        """The upstream refusal code the workbench passes through (``data.upstream``, e.g. ``UNKNOWN_KID`` under ``EVENT_NOT_RAISED``), or ``None``."""
        value = self.data.get("upstream") if isinstance(self.data, dict) else None
        return value if isinstance(value, str) and value else None

    def summary(self) -> dict[str, Any]:
        return {"status": self.status, "code": self.code}


def _wrap(r: Response) -> ApiResult:
    data = r.json()
    if data is None and r.body and r.status != 204:
        data = {"_text": r.text()[:200]}
    return ApiResult(r.status, data, r.code, r.headers, r.elapsed_ms, r.error)


class WorkbenchApi:
    def __init__(self, base_url: str, http: ApiClient, tokens: TokenProvider) -> None:
        self.base = base_url.rstrip("/")
        self._http = http
        self._tokens = tokens

    # ------------------------------------------------------------------ plumbing
    def token(self, persona: str, *, step_up: bool = False) -> Token:
        return self._tokens.get(persona, step_up=step_up)

    def call(self, persona: str | None, method: str, path: str, *, json_body: Any = None, raw: bytes | None = None, content_type: str | None = None,
             step_up: bool = False, params: Mapping[str, str] | None = None, retry_5xx: bool | None = None, token: str | None = None) -> ApiResult:
        tok = token if token is not None else (self.token(persona, step_up=step_up).access_token if persona else None)
        url = self.base + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        return _wrap(self._http.request(method, url, token=tok, json_body=json_body, raw=raw, content_type=content_type, retry_5xx=retry_5xx))

    def anonymous(self, method: str, path: str, **kw: Any) -> ApiResult:
        return self.call(None, method, path, **kw)

    # ------------------------------------------------------------------ identity, reads
    def me(self, persona: str) -> ApiResult:
        return self.call(persona, "GET", "/api/me")

    def case(self, persona: str, ref: str) -> ApiResult:
        return self.call(persona, "GET", f"/api/presentations/{ref}")

    def cases(self, persona: str, *, awaiting_me: bool = False) -> ApiResult:
        return self.call(persona, "GET", "/api/presentations", params={"awaiting": "me"} if awaiting_me else None)

    def notices(self, persona: str) -> ApiResult:
        return self.call(persona, "GET", "/api/notices")

    def system_status(self, persona: str) -> ApiResult:
        return self.call(persona, "GET", "/api/system/status")

    def replay(self, ref: str, persona: str = "auditor") -> ApiResult:
        return self.call(persona, "GET", f"/api/replay/{ref}")

    def export(self, ref: str, persona: str = "auditor") -> ApiResult:
        return self.call(persona, "GET", f"/api/exports/{ref}")

    def console(self, persona: str, service: str, rest: str, params: Mapping[str, str] | None = None) -> ApiResult:
        return self.call(persona, "GET", f"/api/console/{service}/{rest}", params=params)

    # ------------------------------------------------------------------ trade operations
    def register(self, persona: str, body: Mapping[str, Any]) -> ApiResult:
        return self.call(persona, "POST", "/api/presentations", json_body=dict(body), retry_5xx=False)

    def register_pack_document(self, persona: str, ref: str, *, blob_name: str, declared_type: str, language_hint: str | None, complete_intake: bool = False) -> ApiResult:
        body: dict[str, Any] = {"blob_name": blob_name, "declared_type": declared_type}
        if language_hint:
            body["language_hint"] = language_hint
        if complete_intake:                                          # the workbench raises ``intake_complete`` itself once this (last) document is stored
            body["complete_intake"] = True
        return self.call(persona, "POST", f"/api/presentations/{ref}/documents", json_body=body, retry_5xx=True)       # register-from-pack is idempotent by SHA-256 (200 on a repeat)

    def submit_for_examination(self, persona: str, ref: str) -> ApiResult:
        """"Submit for examination" (``POST /api/presentations/{ref}/submit``): the uploads are done, the workflow may analyse the documents. Until it arrives the case waits at RECEIVED."""
        return self.call(persona, "POST", f"/api/presentations/{ref}/submit", json_body={}, retry_5xx=False)

    def refusal_issuance(self, persona: str, ref: str, body: Mapping[str, Any]) -> ApiResult:
        return self.call(persona, "POST", f"/api/presentations/{ref}/refusal-issuance", json_body=dict(body), retry_5xx=False)

    def manual_handoff(self, persona: str, ref: str, note: str | None = None) -> ApiResult:
        return self.call(persona, "POST", f"/api/presentations/{ref}/manual-handoff", json_body={"note": note} if note else {}, retry_5xx=False)

    # ------------------------------------------------------------------ examination
    def fields(self, persona: str, ref: str) -> ApiResult:
        return self.call(persona, "GET", f"/api/presentations/{ref}/fields")

    def review_field(self, persona: str, ref: str, field_row_id: str, body: Mapping[str, Any]) -> ApiResult:
        return self.call(persona, "PUT", f"/api/presentations/{ref}/fields/{field_row_id}/review", json_body=dict(body))

    def complete_review(self, persona: str, ref: str) -> ApiResult:
        return self.call(persona, "POST", f"/api/presentations/{ref}/fields-review-complete", json_body={}, retry_5xx=False)

    def finding(self, persona: str, ref: str, finding_id: str, body: Mapping[str, Any]) -> ApiResult:
        return self.call(persona, "PUT", f"/api/presentations/{ref}/findings/{finding_id}", json_body=dict(body))

    # ------------------------------------------------------------------ gates and controls (step-up routes)
    def sign(self, persona: str, ref: str, gate: str, body: Mapping[str, Any], *, token: str | None = None) -> ApiResult:
        return self.call(persona, "POST", f"/api/presentations/{ref}/gates/{gate}/sign", json_body=dict(body), step_up=True, retry_5xx=False, token=token)

    def stop_agent(self, persona: str, agent: str, reason: str | None = None) -> ApiResult:
        return self.call(persona, "POST", f"/api/agents/{agent}/stop", json_body={"reason": reason} if reason else {}, step_up=True, retry_5xx=False)

    def rearm_agent(self, persona: str, agent: str, reason: str | None = None) -> ApiResult:
        return self.call(persona, "POST", f"/api/agents/{agent}/rearm", json_body={"reason": reason} if reason else {}, step_up=True, retry_5xx=False)

    def agents(self, persona: str) -> ApiResult:
        return self.call(persona, "GET", "/api/agents")

    def add_list_entry(self, persona: str, list_name: str, entry: Mapping[str, Any]) -> ApiResult:
        return self.call(persona, "POST", f"/api/admin/screening-lists/{list_name}/entries", json_body={"entry": dict(entry)}, step_up=True, retry_5xx=False)

    # ------------------------------------------------------------------ payments operations
    def payment_exceptions(self, persona: str = "payments") -> ApiResult:
        return self.call(persona, "GET", "/api/payments/exceptions")

    def manual_release(self, persona: str, instruction_id: str) -> ApiResult:
        return self.call(persona, "POST", f"/api/payments/{instruction_id}/manual-release", json_body={}, retry_5xx=False)
