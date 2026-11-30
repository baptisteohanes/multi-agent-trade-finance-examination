"""Downstream calls: the app token plus the forwarded user token, the error mapping, the request shapes."""

from __future__ import annotations

import json
from typing import Any

import pytest
import requests

import support
from tfdemo_common.config import Settings
from tfdemo_common.platform_token import PlatformTokenProvider
from workbench_api.backends import HttpBackends, UpstreamError

URLS = {"approval": "https://approval.test", "docs": "https://docs.test", "workflow": "https://wf.test", "tf": "https://tf.test", "cbs": "https://cbs.test", "scr": "https://scr.test", "pay": "https://pay.test"}


class Resp:
    def __init__(self, status: int = 200, body: Any = None, content: bytes | None = None, headers: dict[str, str] | None = None) -> None:
        self.status_code = status
        self._body = body
        self.content = content if content is not None else (json.dumps(body).encode() if body is not None else b"")
        self.headers = headers or {}

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body


class Session:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.next: Any = Resp(200, {"ok": True})

    def request(self, method: str, url: str, **kw: Any) -> Any:
        self.requests.append({"method": method, "url": url, **kw})
        if isinstance(self.next, Exception):
            raise self.next
        return self.next


class Cred:
    def get_token(self, scope: str) -> Any:
        class T:
            token = "APP-TOKEN"
            expires_on = 4_000_000_000
        assert scope == "api://tf-platform-demo/.default"
        return T()


@pytest.fixture()
def be():
    session = Session()
    settings = Settings(tenant_id=support.TENANT, service_urls=URLS, platform_scope="api://tf-platform-demo/.default")
    return HttpBackends(settings, PlatformTokenProvider("api://tf-platform-demo/.default", credential=Cred()), session=session), session


def test_signing_sends_the_app_token_and_the_users_token_in_the_assertion_header(be):
    backends, session = be
    session.next = Resp(200, {"token_id": "t"})
    backends.approval_sign({"presentation_ref": "PRS-1", "gate": "G2", "decision": "approve", "gate_id": "g"}, user_token="USER-TOKEN")
    r = session.requests[0]
    assert r["url"] == "https://approval.test/approvals/sign" and r["method"] == "POST"
    assert r["headers"]["Authorization"] == "Bearer APP-TOKEN" and r["headers"]["X-TF-User-Assertion"] == "USER-TOKEN"
    assert r["json"] == {"presentation_ref": "PRS-1", "gate": "G2", "decision": "approve", "gate_id": "g"}
    assert "USER-TOKEN" not in json.dumps(r["json"])


def test_calls_without_a_human_do_not_carry_the_assertion(be):
    backends, session = be
    backends.workflow_agents()
    backends.workflow_start({"presentation_ref": "PRS-1"})
    backends.workflow_event("PRS-1", "g1_decision", {"token_id": "t"})
    backends.docs_scan_status()
    assert all("X-TF-User-Assertion" not in r["headers"] and r["headers"]["Authorization"] == "Bearer APP-TOKEN" for r in session.requests)
    assert [r["url"] for r in session.requests] == ["https://wf.test/api/agents", "https://wf.test/api/presentations", "https://wf.test/api/presentations/PRS-1/events/g1_decision", "https://docs.test/docs/scan/status"]


def test_forwarded_user_calls(be):
    backends, session = be
    backends.docs_review("F-1", {"action": "confirm"}, user_token="U")
    backends.workflow_finding_decision("PRS-1", "F1", {"action": "accept"}, user_token="U")
    backends.workflow_control("release", "stop", {"reason": "x"}, user_token="U")
    backends.workflow_control("release", "rearm", {}, user_token="U")
    backends.workflow_manual_resume("PRS-1", {"area": "tf-examination"}, user_token="U")
    backends.pay_manual_release("PAY-1", user_token="U")
    backends.screening_add_entry({"publisher": "P", "entry": {}}, user_token="U")
    assert all(r["headers"]["X-TF-User-Assertion"] == "U" for r in session.requests)
    assert [(r["method"], r["url"]) for r in session.requests] == [
        ("PUT", "https://docs.test/docs/fields/F-1/review"), ("POST", "https://wf.test/api/presentations/PRS-1/findings/F1/decision"), ("POST", "https://wf.test/api/agents/release/stop"),
        ("POST", "https://wf.test/api/agents/release/rearm"), ("POST", "https://wf.test/api/presentations/PRS-1/manual-resume"), ("POST", "https://pay.test/pay/instructions/PAY-1/manual-release"),
        ("POST", "https://scr.test/scr/admin/list-entries")]
    assert session.requests[4]["json"] == {"area": "tf-examination"}
    assert session.requests[2]["timeout"] > 90                                                  # stop polls the gateway for up to 90 s (interfaces section 8)
    with pytest.raises(ValueError):
        backends.workflow_control("release", "delete", {}, user_token="U")


def test_console_urls_follow_the_system_that_owns_the_route(be):
    backends, session = be
    for service, rest in (("tf", "credits"), ("cbs", "holds"), ("aml", "cases"), ("pay", "instructions"), ("scr", "lists")):
        backends.sim_console(service, rest, {"status": "open"})
    assert [r["url"] for r in session.requests] == ["https://tf.test/tf/console/credits", "https://cbs.test/cbs/console/holds", "https://cbs.test/aml/console/cases", "https://pay.test/pay/console/instructions", "https://scr.test/scr/console/lists"]
    assert all(r["method"] == "GET" and r["params"] == {"status": "open"} and "X-TF-User-Assertion" not in r["headers"] for r in session.requests)


def test_upload_request_shape(be):
    backends, session = be
    backends.docs_upload("PRS-1", b"%PDF-1", "application/pdf", declared_type="invoice", language_hint="en", registered_by_oid="oid-1")
    r = session.requests[0]
    assert r["url"] == "https://docs.test/docs/presentations/PRS-1/files" and r["data"] == b"%PDF-1" and r["headers"]["Content-Type"] == "application/pdf"
    assert r["params"] == {"declared_type": "invoice", "registered_by_oid": "oid-1", "language_hint": "en"}
    backends.docs_register_pack("PRS-1", {"blob_name": "b", "declared_type": "invoice"}, registered_by_oid="oid-1")
    assert session.requests[1]["json"] == {"blob_name": "b", "declared_type": "invoice", "source": "scenario-pack", "registered_by_oid": "oid-1"}


def test_page_image_returns_bytes_and_content_type(be):
    backends, session = be
    session.next = Resp(200, None, content=b"\x89PNG", headers={"Content-Type": "image/png"})
    image = backends.docs_page_image("D-1", 2)
    assert (image.content, image.content_type) == (b"\x89PNG", "image/png") and session.requests[0]["url"] == "https://docs.test/docs/documents/D-1/pages/2/image"


@pytest.mark.parametrize("status,body,expected", [
    (403, {"error": "SELF_APPROVAL"}, (403, "SELF_APPROVAL")),
    (403, {"error": "STALE_AUTH"}, (403, "STALE_AUTH")),
    (409, {"error": "GATE_NOT_OPEN", "detail": "short"}, (409, "GATE_NOT_OPEN")),
    (422, {"error": "VALIDATION"}, (422, "VALIDATION")),
    (401, {"error": "INVALID_TOKEN"}, (502, "UPSTREAM_AUTH")),          # our own app token was refused: not the user's sign-in
    (500, {"error": "BOOM", "detail": "Traceback with secrets"}, (502, "UPSTREAM_ERROR")),
    (503, None, (502, "UPSTREAM_ERROR")),
    (504, {"error": "KS_UNCONFIRMED"}, (504, "KS_UNCONFIRMED")),
    (502, {"error": "KS_WRITE_FAILED", "detail": "layer 1 (workflow) is stopped but the gateway value was not written"}, (502, "KS_WRITE_FAILED")),   # APIM upgrade outage: the code is not flattened
    (502, {"error": "KS_READ_FAILED"}, (502, "KS_READ_FAILED")),
    (503, {"error": "KS_NOT_CONFIGURED"}, (503, "KS_NOT_CONFIGURED")),
    (502, {"error": "BAD_GATEWAY"}, (502, "UPSTREAM_ERROR")),                    # only the KS_ codes pass through a 5xx
    (418, {"error": "TEAPOT"}, (502, "TEAPOT")),
    (403, {"error": "lower case <script>"}, (403, "UPSTREAM_REFUSED")),    # an unexpected shape never reaches the browser as a code
    (404, None, (404, "UPSTREAM_REFUSED")),
])
def test_upstream_errors_are_mapped_to_stable_codes(be, status, body, expected):
    backends, session = be
    session.next = Resp(status, body)
    with pytest.raises(UpstreamError) as caught:
        backends.workflow_agents()
    assert (caught.value.status, caught.value.code) == expected
    assert "Traceback" not in caught.value.detail and "secrets" not in caught.value.detail


def test_network_failures_are_bad_gateway_or_timeout(be):
    backends, session = be
    session.next = requests.ConnectionError("dns")
    with pytest.raises(UpstreamError) as down:
        backends.workflow_agents()
    assert (down.value.status, down.value.code) == (502, "UPSTREAM_UNAVAILABLE")
    session.next = requests.Timeout("slow")
    with pytest.raises(UpstreamError) as slow:
        backends.workflow_agents()
    assert (slow.value.status, slow.value.code) == (504, "UPSTREAM_TIMEOUT")
    session.next = Resp(200, None, content=b"<html>")
    with pytest.raises(UpstreamError) as bad:
        backends.workflow_agents()
    assert bad.value.code == "UPSTREAM_BAD_RESPONSE"


def test_the_workbench_sends_no_identity_header_of_its_own(be):
    backends, session = be
    backends.workflow_start({"presentation_ref": "PRS-1"})
    assert not any(h.lower() in ("x-tf-agent", "x-tf-agent-oid", "x-ms-client-principal") for r in session.requests for h in r["headers"])


def test_review_screen_calls_use_the_document_service_routes_with_the_app_token_only(be):
    backends, session = be
    session.next = Resp(200, {"documents": []})
    backends.docs_review_fields("PRS-1")
    backends.docs_review_status("PRS-1")
    backends.docs_page_boxes("D-1", 3)
    assert [(r["method"], r["url"]) for r in session.requests] == [
        ("GET", "https://docs.test/docs/presentations/PRS-1/review-fields"), ("GET", "https://docs.test/docs/presentations/PRS-1/review-status"),
        ("GET", "https://docs.test/docs/documents/D-1/pages/3/boxes")]
    assert all("X-TF-User-Assertion" not in r["headers"] and r["headers"]["Authorization"] == "Bearer APP-TOKEN" for r in session.requests)