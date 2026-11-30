"""Redacting logger: no bearer token, JWT, approval JWS, password or document text in any log output."""

from __future__ import annotations

import io
import json
import logging

import jwt
import pytest

import tfdemo_common.redact as redact
from tfdemo_common.redact import REDACTED, DocText, configure_logging, log_event, redact_text, redact_value, safe_headers

DOC_TEXT = "Invoice 4471 from Example Trading LLC, 200 cartons of olive oil, total AED 367,250.00, consignee Mr Test Person"


@pytest.fixture
def capture():
    """Install the redacting configuration on the root logger against a buffer; restore everything afterwards."""
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    saved_factory, saved_flag = logging.getLogRecordFactory(), redact._factory_installed
    redact._factory_installed = False
    buffer = io.StringIO()
    configure_logging("DEBUG", stream=buffer)
    yield buffer
    for h in list(root.handlers):
        root.removeHandler(h)
    for h in saved_handlers:
        root.addHandler(h)
    root.setLevel(saved_level)
    logging.setLogRecordFactory(saved_factory)
    redact._factory_installed = saved_flag


def lines(buffer):
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]


def make_jwt(ec_key, **claims):
    return jwt.encode({"sub": "someone", **claims}, ec_key, algorithm="ES256", headers={"kid": "k", "typ": "JWT"})


# ------------------------------------------------------------------ tokens and credentials
def test_bearer_and_jwt_never_appear(capture, entra):
    token = entra.make(roles=("Examiner",))
    log = logging.getLogger("t")
    log.info("calling downstream with Authorization: Bearer %s", token)
    log.info("raw token %s in the middle of a sentence", token)
    log.info("headers: %s", {"Authorization": f"Bearer {token}", "x-request-id": "r-1"})
    log.warning("auth failed", extra={"authorization": f"Bearer {token}", "case": "TF-1"})
    out = capture.getvalue()
    assert token not in out and token.split(".")[1] not in out and token.split(".")[2] not in out
    assert "TF-1" in out and "x-request-id" in out


def test_approval_jws_never_appears(capture, ec_key):
    jws = make_jwt(ec_key, gate="G4", presentation_ref="TF-1", approver_oid="oid", evidence_hash="a" * 64)
    log = logging.getLogger("t")
    log.info("stored token %s for case TF-1", jws)
    log_event(log, logging.INFO, "token_recorded", presentation_ref="TF-1", token_jws=jws, approval_jws=jws, token_id="t-1")
    log.error("verification failed: %s", ValueError(f"cannot parse {jws}"))
    out = capture.getvalue()
    assert jws not in out and jws.split(".")[1] not in out
    entry = [e for e in lines(capture) if e["message"] == "token_recorded"][0]
    assert entry["presentation_ref"] == "TF-1" and entry["token_id"] == "t-1"
    assert entry["token_jws"] == REDACTED and entry["approval_jws"] == REDACTED


@pytest.mark.parametrize(
    "message",
    [
        "login with password=Sup3r-Secret-Value now", "password: 'a phrase with spaces'", 'payload {"password": "Sup3r-Secret-Value"}',
        "Server=tcp:x,1433;Database=d;User Id=u;Password=Sup3r-Secret-Value;Encrypt=yes", "client_secret=Sup3r-Secret-Value", "PWD=Sup3r-Secret-Value;",
        "AccountKey=Sup3r-Secret-Value==", "https://st.blob.core.windows.net/c/b?sv=1&sig=Sup3r-Secret-Value&se=2", "api_key: Sup3r-Secret-Value",
        "access_token=Sup3r-Secret-Value", "X-TF-User-Assertion: Sup3r-Secret-Value", "my_password = Sup3r-Secret-Value",
    ],
)
def test_passwords_and_secrets_never_appear(capture, message):
    logging.getLogger("t").info(message)
    out = capture.getvalue()
    assert "Sup3r-Secret-Value" not in out and "a phrase with spaces" not in out
    assert REDACTED in out


def test_password_in_args_extras_and_exceptions(capture):
    log = logging.getLogger("t")
    log.info("connecting with %s", {"user": "svc", "password": "Sup3r-Secret-Value"})
    log.info("connecting with %(cfg)s", {"cfg": {"pwd": "Sup3r-Secret-Value"}})
    log.info("ctx", extra={"fields": {"client_secret": "Sup3r-Secret-Value", "case": "TF-1"}})
    try:
        raise RuntimeError("bad request: password=Sup3r-Secret-Value")
    except RuntimeError:
        log.exception("failed")
    assert "Sup3r-Secret-Value" not in capture.getvalue()


# ------------------------------------------------------------------ document text and bodies
def test_document_text_never_appears_under_text_keys(capture):
    log = logging.getLogger("t")
    for key in ("text", "content", "document_text", "extracted_text", "layout_json", "value_text", "original_text", "translation_text", "passage_text", "field_47a_text"):
        log_event(log, logging.INFO, "field_saved", presentation_ref="TF-1", **{key: DOC_TEXT})
    log.info("page %s", {"text": DOC_TEXT, "page": 1})
    out = capture.getvalue()
    assert DOC_TEXT not in out and "olive oil" not in out and "Test Person" not in out
    assert "TF-1" in out


def test_doctext_wrapper_prints_a_placeholder(capture):
    wrapped = DocText(DOC_TEXT)
    log = logging.getLogger("t")
    log.info("extracted %s", wrapped)
    log.info("extracted %r and %s", wrapped, wrapped)
    log.info(f"extracted {wrapped}")
    log_event(log, logging.INFO, "extracted", doc=wrapped)
    out = capture.getvalue()
    assert "olive oil" not in out and "document-text:" in out
    assert wrapped.reveal() == DOC_TEXT and len(wrapped) == len(DOC_TEXT)
    with pytest.raises(TypeError):
        _ = "prefix " + wrapped                                                   # cannot be concatenated by accident


def test_request_and_response_bodies_are_not_logged(capture):
    log = logging.getLogger("t")
    log_event(log, logging.INFO, "http", method="POST", route="/docs/x", status=200, request_body={"goods": DOC_TEXT}, response_body=DOC_TEXT, body=DOC_TEXT, payload={"a": DOC_TEXT})
    out = capture.getvalue()
    assert "olive oil" not in out
    entry = lines(capture)[0]
    assert entry["route"] == "/docs/x" and entry["status"] == 200 and entry["body"] == REDACTED


def test_a_stray_long_string_is_capped(capture):
    logging.getLogger("t").info("dump " + DOC_TEXT * 200)
    out = capture.getvalue()
    assert len(out) < 4000 and "truncated" in out


def test_structured_logs_carry_case_references_and_ids_only(capture):
    log_event(logging.getLogger("t"), logging.INFO, "gate_opened", presentation_ref="TF-2026-0042", actor="0b3c-oid", gate="G1")
    entry = lines(capture)[0]
    assert entry["presentation_ref"] == "TF-2026-0042" and entry["actor"] == "0b3c-oid" and entry["message"] == "gate_opened"
    assert set(entry) == {"ts", "level", "logger", "message", "presentation_ref", "actor", "gate"}


# ------------------------------------------------------------------ helpers
def test_redact_helpers_directly(entra):
    token = entra.make(roles=("Examiner",))
    assert token not in redact_text(f"Bearer {token}") and "Bearer [REDACTED]" in redact_text(f"Bearer {token}")
    assert redact_value({"a": [{"password": "x"}, "ok"], "case": "TF-1"}) == {"a": [{"password": REDACTED}, "ok"], "case": "TF-1"}
    assert safe_headers({"Authorization": "Bearer abcdefgh1234", "X-TF-User-Assertion": "t", "Content-Type": "application/json"}) == {
        "Authorization": REDACTED, "X-TF-User-Assertion": REDACTED, "Content-Type": "application/json",
    }
    assert redact_value(b"\x00\x01") == "[bytes:2]"
    deep = current = {}
    for _ in range(20):
        current["n"] = {}
        current = current["n"]
    assert "max-depth" in json.dumps(redact_value(deep))


def test_third_party_handlers_get_sanitised_records(capture, entra):
    """The record factory sanitises at creation, so a handler installed by another library sees redacted text too."""
    seen = []

    class Collector(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    handler = Collector()
    logging.getLogger("third.party").addHandler(handler)
    token = entra.make(roles=("Examiner",))
    logging.getLogger("third.party").warning("token=%s", token)
    logging.getLogger("third.party").removeHandler(handler)
    assert seen and token not in seen[0]
