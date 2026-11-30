"""HTTP clients of the workflow for the bank systems, ACS Email and Blob storage. Every call carries the Function app's own identity (``id-workflow``: platform token for the sim-* apps, the
ACS and Storage data-plane tokens for those); nothing here holds a secret.

A client returns the HTTP status and the JSON body and lets the caller decide what a 4xx means (a refusal is data, not an exception); a network failure raises
:class:`ServiceError` (status 0) and so does a 5xx where the caller asks for it, so Durable's retry policy applies to transient faults and not to business refusals.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .docs_client import ServiceError

__all__ = ["Reply", "ServiceError", "ServiceHttp", "BankClient", "ApprovalClient", "EmailSender", "BlobStore"]


@dataclass
class Reply:
    status: int
    body: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def code(self) -> str:
        return str(self.body.get("error") or self.body.get("reason_code") or "")[:64]


class ServiceHttp:
    def __init__(self, base_url: str, token_provider: Callable[[], str], *, session: Any = None, timeout: float = 60.0) -> None:
        self._base, self._token, self._session, self._timeout = base_url.rstrip("/"), token_provider, session, timeout

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def request(self, method: str, path: str, *, json: Any = None, params: Mapping[str, Any] | None = None, timeout: float | None = None) -> Reply:
        try:
            response = self._http().request(method, f"{self._base}{path}", json=json, params=params, headers={"Authorization": f"Bearer {self._token()}"}, timeout=timeout or self._timeout)
        except Exception as exc:
            raise ServiceError(0, type(exc).__name__) from None
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {}
        return Reply(response.status_code, body if isinstance(body, dict) else {"value": body})


class BankClient:
    """sim-core-banking (holds), sim-trade-finance (refusal intake and issuance) and sim-payment-hub (payment intent): the routes the workflow may call (interfaces 4.3)."""

    def __init__(self, cbs: ServiceHttp, tfs: ServiceHttp, pay: ServiceHttp) -> None:
        self._cbs, self._tfs, self._pay = cbs, tfs, pay

    # -- core banking
    def holds(self, ref: str) -> list[dict[str, Any]]:
        reply = self._cbs.request("GET", "/cbs/holds", params={"presentation_ref": ref})
        if not reply.ok:
            raise ServiceError(reply.status, reply.code or "ERROR")
        return list(reply.body.get("holds", []))

    def place_hold(self, ref: str, run_id: str, entity_refs: list[str], reason_code: str) -> Reply:
        return self._cbs.request("POST", "/cbs/holds", json={"presentation_ref": ref, "run_id": run_id, "entity_refs": entity_refs, "reason_code": reason_code})

    def release_hold(self, hold_id: str, token: str) -> Reply:
        """The hold-release API verifies the G3 token itself (signature, audience, evidence, ledger, SoD, nonce). Answers 200 released, 4xx a refusal (data), 5xx raises."""
        reply = self._cbs.request("POST", f"/cbs/holds/{hold_id}/release", json={"token": token})
        if reply.status >= 500:
            raise ServiceError(reply.status, reply.code or "ERROR")
        return reply

    # -- trade finance
    def submit_refusal(self, package: Mapping[str, Any], g1_token: str, editor_oids: list[str]) -> Reply:
        """Refusal intake: ``201 accepted``, ``200 duplicate``, ``422 rejected`` (reason code), ``409 BODY_CONFLICT``, ``503`` (simulated fault: raises, so the retry policy applies)."""
        reply = self._tfs.request("POST", "/tf/refusal-packages", json={"package": dict(package), "g1_token": g1_token, "finding_editor_oids": editor_oids})
        if reply.status >= 500:
            raise ServiceError(reply.status, reply.code or "ERROR")
        return reply

    def record_issuance(self, package_id: str, record: Mapping[str, Any]) -> Reply:
        reply = self._tfs.request("POST", f"/tf/refusal-packages/{package_id}/issuance", json=dict(record))
        if reply.status >= 500:
            raise ServiceError(reply.status, reply.code or "ERROR")
        return reply

    # -- trade finance: the approved-case record (written once, when every applicable approval is in)
    def create_approved_case(self, body: Mapping[str, Any]) -> Reply:
        """``POST /tf/approved-cases`` (``Svc.Workflow``; contract addition, see the change record): ``201`` created, ``200`` identical duplicate, ``409`` a different record exists,
        ``422`` the case is not approvable (the service verifies the cleared gate tokens in the ledger itself), ``404`` unknown credit. ``5xx`` raises (retry policy)."""
        reply = self._tfs.request("POST", "/tf/approved-cases", json=dict(body))
        if reply.status >= 500:
            raise ServiceError(reply.status, reply.code or "ERROR")
        return reply

    # -- payment hub
    def fee_quote(self, ref: str, settlement_ref: str) -> Reply:
        """The Sharia fee quote of the settlement: the unexpired one is reused, a fresh one is issued after expiry (a re-opened G4 needs that). ``POST /tf/fee-quotes`` lists ``Svc.Workflow``."""
        return self._tfs.request("POST", "/tf/fee-quotes", json={"presentation_ref": ref, "settlement_ref": settlement_ref})

    def payment_intent(self, ref: str, fee_quote_id: str) -> Reply:
        return self._pay.request("GET", f"/pay/presentations/{ref}/intent", params={"fee_quote_id": fee_quote_id})

    def payment_state(self, ref: str) -> list[dict[str, Any]]:
        reply = self._pay.request("GET", f"/pay/presentations/{ref}")
        if not reply.ok:
            raise ServiceError(reply.status, reply.code or "ERROR")
        return list(reply.body.get("instructions", []))


class ApprovalClient:
    """approval-service: the workflow opens gates (``Svc.Workflow``). It never signs and never reads the ledger through this client (it reads ``apr.approval_token`` itself, interfaces 10.3)."""

    def __init__(self, http: ServiceHttp) -> None:
        self._http = http

    def open_gate(self, ref: str, gate: str, evidence_hash: str, *, deadline: str | None, allowed: list[str]) -> Reply:
        body: dict[str, Any] = {"presentation_ref": ref, "gate": gate, "evidence_hash": evidence_hash, "allowed_decisions": allowed}
        if deadline:
            body["deadline"] = deadline
        reply = self._http.request("POST", "/approvals/gates", json=body)
        if reply.status >= 500:
            raise ServiceError(reply.status, reply.code or "ERROR")
        return reply


class EmailSender:
    """ACS Email with the managed identity (PR-07: accepted and delivered). Subject and body come from ``tfdemo_common.tipping_off.build_notice`` only."""

    API = "2023-03-31"

    def __init__(self, endpoint: str, sender: str, token_provider: Callable[[], str], *, session: Any = None) -> None:
        self._endpoint, self._sender, self._token, self._session = endpoint.rstrip("/"), sender, token_provider, session

    def send(self, to: str, subject: str, plain_text: str) -> tuple[bool, str]:
        """``(accepted, detail)``; never raises (a failed send is recorded on the notice, it does not stop the case)."""
        try:
            if self._session is None:
                import requests

                self._session = requests.Session()
            response = self._session.post(f"{self._endpoint}/emails:send?api-version={self.API}", headers={"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"},
                                          json={"senderAddress": self._sender, "content": {"subject": subject, "plainText": plain_text}, "recipients": {"to": [{"address": to}]}}, timeout=30)
        except Exception as exc:
            return False, type(exc).__name__[:60]
        return (response.status_code in (200, 202)), f"http {response.status_code}"


class BlobStore:
    """Blob writes to the private account over the private endpoint: ``evidence`` (decision records) and ``exports`` (manual-queue exports). Data-plane token of ``id-workflow``."""

    VERSION = "2021-08-06"

    def __init__(self, account: str, token_provider: Callable[[], str], *, session: Any = None) -> None:
        self._base, self._token, self._session = f"https://{account}.blob.core.windows.net", token_provider, session

    def put(self, container: str, name: str, data: bytes, content_type: str = "application/json") -> str:
        """Create the blob (never overwrite: ``If-None-Match: *``; the evidence container is immutable) and return its SHA-256."""
        if self._session is None:
            import requests

            self._session = requests.Session()
        try:
            response = self._session.put(f"{self._base}/{container}/{name}", data=data, timeout=60,
                                         headers={"Authorization": f"Bearer {self._token()}", "x-ms-version": self.VERSION, "x-ms-blob-type": "BlockBlob", "Content-Type": content_type, "If-None-Match": "*"})
        except Exception as exc:
            raise ServiceError(0, type(exc).__name__) from None
        if response.status_code == 409 or response.status_code == 412:      # the blob exists (a retried seal): its name carries the content hash, so it IS this content
            return hashlib.sha256(data).hexdigest()
        if response.status_code >= 300:
            raise ServiceError(response.status_code, "BLOB_WRITE_FAILED")
        return hashlib.sha256(data).hexdigest()
