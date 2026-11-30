"""Calls from the workbench to the other apps (interfaces sections 1, 4.2, 7.2, 8).

Every call carries the workbench's own app token (``Svc.Workbench`` from its user-assigned identity). Where an action needs the human's identity behind the call (signing, finding
decisions, field review, stop, re-arm, manual release, screening-list administration) the user's own access token travels unchanged in ``X-TF-User-Assertion``; the callee validates it
itself and takes ``oid``, roles and ``auth_time`` only from it. No body or other header ever carries an approver identity. The one attribution field that exists, the
``registered_by_oid`` of a presentation and of an uploaded file, is the ``oid`` of the validated token of the same request and is an audit value, not an authorisation.

An upstream error is mapped to a stable code: the upstream ``error`` code (``[A-Z0-9_]``) is passed through for 4xx, so the SPA can show ``SELF_APPROVAL`` or ``STALE_AUTH``; an upstream 401 (our own
app token refused) becomes 502 ``UPSTREAM_AUTH`` because it is not the user's sign-in; 5xx becomes 502 ``UPSTREAM_ERROR``, except the kill-switch ``KS_*`` codes (``KS_UNCONFIRMED`` 504, ``KS_WRITE_FAILED`` and ``KS_READ_FAILED`` 502, ``KS_NOT_CONFIGURED`` 503), which pass through with their status.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from tfdemo_common.config import Settings
from tfdemo_common.platform_token import PlatformTokenProvider

_CODE = re.compile(r"^[A-Z0-9_]{2,48}$")
DEFAULT_TIMEOUT = 30
CONTROL_TIMEOUT = 125          # stop and re-arm poll the gateway for up to 90 s (interfaces section 8)
CONSOLE_SERVICES = {"tf": "tf", "cbs": "cbs", "aml": "cbs", "pay": "pay", "scr": "scr"}   # /aml/console lives in the core-banking app


class UpstreamError(Exception):
    """A downstream call failed. ``status`` is what the workbench answers, ``code`` a stable reason, ``detail`` a short inert text (never a token, never document text)."""

    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code, self.detail = status, code, detail


@dataclass(frozen=True)
class Binary:
    content: bytes
    content_type: str


class Backends(Protocol):
    """What the handlers need from the rest of the estate. ``HttpBackends`` is the real implementation; the tests use a fake."""

    def docs_upload(self, ref: str, data: bytes, content_type: str, *, declared_type: str, language_hint: str | None, registered_by_oid: str) -> dict[str, Any]: ...
    def docs_register_pack(self, ref: str, body: Mapping[str, Any], *, registered_by_oid: str) -> dict[str, Any]: ...
    def docs_review(self, field_id: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]: ...
    def docs_page_image(self, document_id: str, page: int) -> Binary: ...
    def docs_scan_status(self) -> dict[str, Any]: ...
    def docs_review_fields(self, ref: str) -> dict[str, Any]: ...
    def docs_review_status(self, ref: str) -> dict[str, Any]: ...
    def docs_page_boxes(self, document_id: str, page: int) -> dict[str, Any]: ...
    def workflow_start(self, body: Mapping[str, Any]) -> dict[str, Any]: ...
    def workflow_event(self, ref: str, event: str, body: Mapping[str, Any]) -> dict[str, Any]: ...
    def workflow_finding_decision(self, ref: str, finding_id: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]: ...
    def workflow_agents(self) -> dict[str, Any]: ...
    def workflow_control(self, agent: str, action: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]: ...
    def workflow_manual_resume(self, ref: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]: ...
    def approval_sign(self, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]: ...
    def sim_console(self, service: str, rest: str, params: Mapping[str, str]) -> dict[str, Any]: ...
    def sim_get(self, service: str, path: str, params: Mapping[str, str]) -> dict[str, Any]: ...
    def pay_manual_release(self, instruction_id: str, *, user_token: str) -> dict[str, Any]: ...
    def screening_add_entry(self, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]: ...


class HttpBackends:
    def __init__(self, settings: Settings, tokens: PlatformTokenProvider, *, session: Any = None) -> None:
        self._s = settings
        self._tokens = tokens
        self._session = session

    # ------------------------------------------------------------------ plumbing
    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _headers(self, user_token: str | None) -> dict[str, str]:
        return self._tokens.headers(user_token)

    def _request(self, method: str, url: str, *, user_token: str | None = None, json: Any = None, data: bytes | None = None, params: Mapping[str, str] | None = None,
                 content_type: str | None = None, timeout: int = DEFAULT_TIMEOUT) -> Any:
        import requests

        headers = self._headers(user_token)
        if content_type:
            headers["Content-Type"] = content_type
        try:
            response = self._http().request(method, url, headers=headers, json=json, data=data, params=dict(params or {}), timeout=timeout)
        except requests.Timeout:
            raise UpstreamError(504, "UPSTREAM_TIMEOUT") from None
        except requests.RequestException:
            raise UpstreamError(502, "UPSTREAM_UNAVAILABLE") from None
        if 200 <= response.status_code < 300:
            return response
        raise _map_error(response)

    def _json(self, method: str, service: str, path: str, **kw: Any) -> dict[str, Any]:
        response = self._request(method, f"{self._s.url(service)}{path}", **kw)
        if not response.content:
            return {}
        try:
            value = response.json()
        except ValueError:
            raise UpstreamError(502, "UPSTREAM_BAD_RESPONSE") from None
        return value if isinstance(value, dict) else {"value": value}

    # ------------------------------------------------------------------ docs-service
    def docs_upload(self, ref: str, data: bytes, content_type: str, *, declared_type: str, language_hint: str | None, registered_by_oid: str) -> dict[str, Any]:
        params = {"declared_type": declared_type, "registered_by_oid": registered_by_oid}
        if language_hint:
            params["language_hint"] = language_hint
        return self._json("POST", "docs", f"/docs/presentations/{ref}/files", data=data, content_type=content_type, params=params, timeout=90)

    def docs_register_pack(self, ref: str, body: Mapping[str, Any], *, registered_by_oid: str) -> dict[str, Any]:
        return self._json("POST", "docs", f"/docs/presentations/{ref}/files", json={**body, "source": "scenario-pack", "registered_by_oid": registered_by_oid}, timeout=90)

    def docs_review(self, field_id: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]:
        return self._json("PUT", "docs", f"/docs/fields/{field_id}/review", json=dict(body), user_token=user_token)

    def docs_page_image(self, document_id: str, page: int) -> Binary:
        response = self._request("GET", f"{self._s.url('docs')}/docs/documents/{document_id}/pages/{page}/image", timeout=60)
        return Binary(response.content, str(response.headers.get("Content-Type", "application/octet-stream")))

    def docs_scan_status(self) -> dict[str, Any]:
        return self._json("GET", "docs", "/docs/scan/status")

    def docs_review_fields(self, ref: str) -> dict[str, Any]:
        """Every stored field of the presentation with page, box (layout unit), confidence and review state: the review screen (one review request per field, no bulk)."""
        return self._json("GET", "docs", f"/docs/presentations/{ref}/review-fields")

    def docs_review_status(self, ref: str) -> dict[str, Any]:
        """The review gate: complete only when every stored field has its own review row."""
        return self._json("GET", "docs", f"/docs/presentations/{ref}/review-status")

    def docs_page_boxes(self, document_id: str, page: int) -> dict[str, Any]:
        return self._json("GET", "docs", f"/docs/documents/{document_id}/pages/{page}/boxes")

    # ------------------------------------------------------------------ workflow
    def workflow_start(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._json("POST", "workflow", "/api/presentations", json=dict(body))

    def workflow_event(self, ref: str, event: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._json("POST", "workflow", f"/api/presentations/{ref}/events/{event}", json=dict(body))

    def workflow_finding_decision(self, ref: str, finding_id: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]:
        return self._json("POST", "workflow", f"/api/presentations/{ref}/findings/{finding_id}/decision", json=dict(body), user_token=user_token)

    def workflow_agents(self) -> dict[str, Any]:
        return self._json("GET", "workflow", "/api/agents")

    def workflow_control(self, agent: str, action: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]:
        if action not in ("stop", "rearm"):
            raise ValueError("unknown control action")
        return self._json("POST", "workflow", f"/api/agents/{agent}/{action}", json=dict(body), user_token=user_token, timeout=CONTROL_TIMEOUT)

    def workflow_manual_resume(self, ref: str, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]:
        """The person's own token travels in ``X-TF-User-Assertion``: the workflow checks HeadTradeOps or ExamTeamLead and the step-up itself and journals the person's ``oid``."""
        return self._json("POST", "workflow", f"/api/presentations/{ref}/manual-resume", json=dict(body), user_token=user_token)

    # ------------------------------------------------------------------ approval-service
    def approval_sign(self, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]:
        return self._json("POST", "approval", "/approvals/sign", json=dict(body), user_token=user_token)

    # ------------------------------------------------------------------ simulated bank systems
    def sim_console(self, service: str, rest: str, params: Mapping[str, str]) -> dict[str, Any]:
        app = CONSOLE_SERVICES[service]
        return self._json("GET", app, f"/{service}/console/{rest}", params=params)

    def sim_get(self, service: str, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        return self._json("GET", service, path, params=params)

    def pay_manual_release(self, instruction_id: str, *, user_token: str) -> dict[str, Any]:
        return self._json("POST", "pay", f"/pay/instructions/{instruction_id}/manual-release", user_token=user_token)

    def screening_add_entry(self, body: Mapping[str, Any], *, user_token: str) -> dict[str, Any]:
        return self._json("POST", "scr", "/scr/admin/list-entries", json=dict(body), user_token=user_token)


def _map_error(response: Any) -> UpstreamError:
    status = int(response.status_code)
    code, detail = "", ""
    try:
        body = response.json()
        if isinstance(body, dict):
            raw = body.get("error") or body.get("code")
            code = raw if isinstance(raw, str) and _CODE.match(raw) else ""
            d = body.get("detail")
            detail = d[:200] if isinstance(d, str) else ""
    except ValueError:
        pass
    if status == 401:
        return UpstreamError(502, "UPSTREAM_AUTH")
    if status >= 500 and code.startswith("KS_"):       # the kill-switch codes (KS_UNCONFIRMED, KS_WRITE_FAILED, KS_READ_FAILED, KS_NOT_CONFIGURED) keep their status: the operator must know which layer failed
        return UpstreamError(status, code, detail)
    if status >= 500:
        return UpstreamError(502, "UPSTREAM_ERROR")
    return UpstreamError(status if status in (400, 403, 404, 409, 413, 415, 422, 429) else 502, code or "UPSTREAM_REFUSED", detail)
