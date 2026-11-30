"""HTTP client of the workflow for docs-service (platform token of ``id-workflow``, role ``Svc.Workflow``; interfaces section 4.3)."""

from __future__ import annotations

from typing import Any, Callable


class ServiceError(RuntimeError):
    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code, self.detail = status, code, detail


class ServiceRefused(ServiceError):
    """The service refused the request as invalid (HTTP 422): the same request is refused again, so a retry cannot help. ``code`` and ``detail`` are the service's own (``error`` and ``detail``
    of its error body; never a submitted value)."""


def _problem(response: Any) -> tuple[str, str]:
    """``(code, detail)`` of an error body in the services' shape ``{"error": CODE, "detail": text}``; a body in any other shape gives ``("ERROR", "")``."""
    try:
        body = response.json()
        code, detail = str(body.get("error", "ERROR"))[:64], body.get("detail", "")
    except Exception:
        return "ERROR", ""
    return code, detail[:200] if isinstance(detail, str) else ""


class DocsClient:
    def __init__(self, base_url: str, token_provider: Callable[[], str], *, session: Any = None, analyse_timeout_seconds: float = 280.0) -> None:
        self._base = base_url.rstrip("/")
        self._token = token_provider
        self._session = session
        self._analyse_timeout = analyse_timeout_seconds

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, timeout: float = 60.0) -> dict[str, Any]:
        try:
            response = self._http().request(method, f"{self._base}{path}", params=params, headers={"Authorization": f"Bearer {self._token()}"}, timeout=timeout)
        except Exception as exc:
            raise ServiceError(0, type(exc).__name__) from None
        if response.status_code >= 400:
            code, detail = _problem(response)
            raise (ServiceRefused if response.status_code == 422 else ServiceError)(response.status_code, code, detail)
        return response.json()

    def analyse(self, presentation_ref: str) -> dict[str, Any]:
        """Layout (cached by SHA-256), Prompt Shields and per-document status for every registered document. Synchronous: it can take a few minutes on a cold cache."""
        return self._request("POST", f"/docs/presentations/{presentation_ref}/analyse", timeout=self._analyse_timeout)

    def field_rules(self, presentation_ref: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/docs/presentations/{presentation_ref}/field-rules")["findings"]

    def review_status(self, presentation_ref: str) -> dict[str, Any]:
        """``GET /docs/presentations/{ref}/review-status`` (``Svc.Workflow``): ``{complete: bool, total: n, reviewed: n}``. ``complete`` is true only when EVERY extracted field of every document has a review row."""
        return self._request("GET", f"/docs/presentations/{presentation_ref}/review-status")

    def extraction_saved(self, presentation_ref: str, document_id: str, extraction_result_id: str) -> bool:
        """``True`` when docs-service holds that accepted extraction. A malformed identifier raises :class:`ServiceRefused` (422 ``BAD_ID``) with the service's detail."""
        return bool(self._request("GET", f"/docs/presentations/{presentation_ref}/extraction-saved", params={"document_id": document_id, "extraction_result_id": extraction_result_id})["saved"])
