"""HTTP clients of the backends, authenticated with the adapters' OWN managed identity (``Svc.Adapters``; never the agent's or the caller's token)."""

from __future__ import annotations

import logging
import random
import re
import time
from typing import Any, Callable
from urllib.parse import quote

from tfdemo_common.redact import log_event


class BackendRefused(Exception):
    """A backend answered a 4xx. ``status`` and ``code`` are passed to the tool caller; the detail stays out of the model's view unless the backend marked it safe.

    ``path`` and ``rule`` are the one exception: a 422 ``INVALID_ARGUMENTS`` whose body names the refused field (``path``, for example ``goods/0/origin_country``) and the rule
    it broke (``rule``, for example ``string_too_long``) passes both on, so the agent sees which argument to correct (HP-1 G1: the simulator refused ``UNKNOWN`` and the agent
    could not tell which field). Both are re-checked here against a strict character set, so no backend text other than a field location reaches the model. Never a value."""

    def __init__(self, status: int, code: str, *, path: str | None = None, rule: str | None = None) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code
        self.path = path
        self.rule = rule


_PATH = re.compile(r"^[A-Za-z0-9_?]{1,64}(/[A-Za-z0-9_?]{1,64}){0,7}$")
_RULE = re.compile(r"^[A-Za-z0-9_]{1,48}$")


def _field_location(value: Any, *, is_rule: bool = False) -> str | None:
    """A backend's ``path`` or ``rule`` of a refused argument if it is a plain field location (identifiers and indexes joined by ``/``) or rule name, else ``None``."""
    if isinstance(value, str) and (_RULE if is_rule else _PATH).match(value):
        return value
    return None


class BackendUnavailable(Exception):
    """The backend did not answer usefully (5xx, network error): the tool answers 502. ``retryable`` marks a connection-level failure or a 502/503/504 (``ServiceClient`` retries those once)."""

    retryable = False


_LOG = logging.getLogger("tfdemo.adapters")

# One transport retry (CS22 rerun diagnosis, SH-6: a keep-alive reset of an idle pooled connection answered BACKEND_UNAVAILABLE and the agent gave up on a document).
RETRY_DELAY_SECONDS = (0.3, 1.0)               # jittered pause before the one retry
RETRY_WINDOW_SECONDS = 20.0                    # a failure that took longer than this (a slow 504) is not retried: the tool deadline is 80 s
RETRY_STATUSES = frozenset({502, 503, 504})
# Connection-level failures only: the request did not complete. By class name so that `requests` and `httpx` (and the builtin `ConnectionError` family) are all covered; a read
# timeout is deliberately not in the list (the backend may still be working on a long call).
_CONNECTION_ERRORS = frozenset({"ConnectionError", "ConnectionResetError", "ConnectionAbortedError", "BrokenPipeError", "ConnectionRefusedError", "ConnectError", "ReadError",
                                "WriteError", "RemoteProtocolError", "RemoteDisconnected", "ProtocolError", "ChunkedEncodingError", "ConnectTimeout"})


def is_connection_error(exc: BaseException) -> bool:
    return bool({c.__name__ for c in type(exc).__mro__} & _CONNECTION_ERRORS)


class ServiceClient:
    def __init__(self, base_url: str, token_provider: Callable[[], str], *, session: Any = None, timeout_seconds: float = 80.0,
                 sleep: Callable[[float], None] = time.sleep, jitter: Callable[[float, float], float] = random.uniform) -> None:
        self._base = base_url.rstrip("/")
        self._token = token_provider
        self._session = session
        self._timeout = timeout_seconds
        self._sleep = sleep
        self._jitter = jitter

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None, retry: bool | None = None) -> dict[str, Any]:
        """One call; with ``retry`` the call is repeated ONCE after a short jittered pause when it failed at the connection level or the backend answered 502/503/504.

        ``retry`` must be true only for an idempotent operation (a read, a replace by key, or a write the backend de-duplicates by a key in the request). ``None`` means the HTTP
        method decides: GET, HEAD and PUT retry, everything else (POST) does not. The error mapping after the retry is the one of a single attempt."""
        if retry is None:
            retry = method.upper() in ("GET", "HEAD", "PUT")
        started = time.monotonic()
        try:
            return self._once(method, path, params, json)
        except BackendUnavailable as exc:
            if not (retry and getattr(exc, "retryable", False)) or time.monotonic() - started > RETRY_WINDOW_SECONDS:
                raise
            log_event(_LOG, logging.INFO, "backend_retry", method=method.upper(), reason=str(exc))
        self._sleep(self._jitter(*RETRY_DELAY_SECONDS))
        return self._once(method, path, params, json)

    def _once(self, method: str, path: str, params: dict[str, Any] | None, json: Any) -> dict[str, Any]:
        try:
            response = self._http().request(method, f"{self._base}{path}", params=params, json=json, headers={"Authorization": f"Bearer {self._token()}"}, timeout=self._timeout)
        except Exception as exc:  # requests.RequestException and friends
            error = BackendUnavailable(type(exc).__name__)
            error.retryable = is_connection_error(exc)
            raise error from None
        if 400 <= response.status_code < 500:
            path = rule = None
            try:
                body = response.json()
                code = str(body.get("error", "REFUSED"))[:64]
                if response.status_code == 422 and code == "INVALID_ARGUMENTS":
                    path, rule = _field_location(body.get("path")), _field_location(body.get("rule"), is_rule=True)
            except Exception:
                code = "REFUSED"
            raise BackendRefused(response.status_code if response.status_code in (404, 409, 422) else 403, code, path=path, rule=rule)
        if response.status_code >= 500:
            error = BackendUnavailable(f"HTTP {response.status_code}")
            error.retryable = response.status_code in RETRY_STATUSES
            raise error
        try:
            return response.json()
        except ValueError:
            raise BackendUnavailable("not JSON") from None


class DocsClient:
    """The routes of docs-service the adapters use (interfaces 4.3, caller ``Svc.Adapters``)."""

    def __init__(self, client: ServiceClient) -> None:
        self._c = client

    def documents(self, presentation_ref: str) -> dict[str, Any]:
        return self._c.request("GET", f"/docs/presentations/{_p(presentation_ref)}/documents")

    def layout(self, presentation_ref: str, document_id: str, page_from: int, page_to: int) -> dict[str, Any]:
        return self._c.request("GET", f"/docs/documents/{_p(document_id)}/layout", params={"presentation_ref": presentation_ref, "page_from": page_from, "page_to": page_to})

    def save_extraction(self, presentation_ref: str, body: dict[str, Any]) -> dict[str, Any]:
        # PUT: replaces the extraction of the document (same slot), so a repeat is safe and retried
        return self._c.request("PUT", f"/docs/presentations/{_p(presentation_ref)}/extraction", json=body, retry=True)

    def fields(self, presentation_ref: str, document_id: str) -> dict[str, Any]:
        """Reviewed fields only (``get_extracted_fields``); an empty ``document_id`` is every document."""
        return self._c.request("GET", f"/docs/presentations/{_p(presentation_ref)}/fields", params={"document_id": document_id})

    def review_status(self, presentation_ref: str) -> dict[str, Any]:
        return self._c.request("GET", f"/docs/presentations/{_p(presentation_ref)}/review-status")


def _p(segment: str) -> str:
    """One URL path segment: nothing the model or a table supplied can add a segment or a query."""
    return quote(str(segment), safe="")


class TradeFinanceClient:
    """``sim-trade-finance`` tool routes (README of the simulator): keyed by credit or contract, so the adapter resolves the presentation first."""

    def __init__(self, client: ServiceClient) -> None:
        self._c = client

    def credit(self, credit_ref: str) -> dict[str, Any]:
        return self._c.request("GET", f"/tf/credits/{_p(credit_ref)}")

    def contracts(self, credit_ref: str) -> dict[str, Any]:
        return self._c.request("GET", f"/tf/credits/{_p(credit_ref)}/contracts")

    def events(self, contract_id: str) -> dict[str, Any]:
        return self._c.request("GET", f"/tf/contracts/{_p(contract_id)}/events")

    def approved_case(self, presentation_ref: str) -> dict[str, Any]:
        return self._c.request("GET", f"/tf/approved-cases/{_p(presentation_ref)}")

    def fee_quote(self, presentation_ref: str, settlement_ref: str) -> dict[str, Any]:
        # retried: the simulator answers the same unexpired quote for the presentation again, it does not issue a second one
        return self._c.request("POST", "/tf/fee-quotes", json={"presentation_ref": presentation_ref, "settlement_ref": settlement_ref}, retry=True)


class ScreeningClient:
    """``sim-screening``: the bodies and answers of ``/scr/runs``, ``/scr/goods/classify`` and ``/scr/goods/{ref}`` are the generated tool contracts."""

    def __init__(self, client: ServiceClient) -> None:
        self._c = client

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        # retried only with a ``run_id``: the simulator answers the stored run (idempotent on ``run_id``); an empty ``run_id`` starts a NEW run, so a repeat could create a second one
        return self._c.request("POST", "/scr/runs", json=body, retry=bool(body.get("run_id")))

    def reference(self, dataset: str, key: str) -> dict[str, Any]:
        return self._c.request("GET", f"/scr/reference/{_p(dataset)}", params={"key": key})

    def classify(self, body: dict[str, Any]) -> dict[str, Any]:
        # retried: a pure classification; the stored result is replaced by the goods digest, so a repeat writes the same row
        return self._c.request("POST", "/scr/goods/classify", json=body, retry=True)

    def goods(self, presentation_ref: str) -> dict[str, Any]:
        return self._c.request("GET", f"/scr/goods/{_p(presentation_ref)}")


class CoreBankingClient:
    """``sim-core-banking``: ``POST /cbs/holds`` and ``POST /aml/alerts`` (the screening agent's action tools; the workflow approves them before the call)."""

    def __init__(self, client: ServiceClient) -> None:
        self._c = client

    def place_hold(self, body: dict[str, Any]) -> dict[str, Any]:
        # retried with a ``run_id`` (required by the simulator): one hold per run, and one open hold per presentation, so a repeat returns the existing hold
        return self._c.request("POST", "/cbs/holds", json=body, retry=bool(body.get("run_id")))

    def raise_alert(self, body: dict[str, Any]) -> dict[str, Any]:
        # retried with a ``run_id`` (required): the alert is keyed by presentation, run and type, a repeat returns the same alert
        return self._c.request("POST", "/aml/alerts", json=body, retry=bool(body.get("run_id")))


class PaymentClient:
    """``sim-payment-hub``: ``POST /pay/instructions`` (the release agent's action tool). Amount, currency, beneficiary and value date are filled by the hub, never by the caller."""

    def __init__(self, client: ServiceClient) -> None:
        self._c = client

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        # never retried: a payment instruction is money movement and carries no caller-side idempotency key. The hub de-duplicates only an already RELEASED instruction (by digest);
        # an attempt that was refused is recorded as one more attempt row and a release records a one-time approval nonce, so a blind repeat of an unknown outcome is not
        # known to be safe. The workflow resubmits under its own gate.
        return self._c.request("POST", "/pay/instructions", json=body, retry=False)
