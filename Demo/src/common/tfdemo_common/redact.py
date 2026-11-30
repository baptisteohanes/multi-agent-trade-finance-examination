"""Redacting structured logger.

Guarantees (each is covered by ``tests/test_redaction.py``):

* ``Authorization`` values, bearer tokens, JWTs (so also approval JWS), passwords, secrets, SAS signatures and connection-string
  secrets never reach a log record's message, arguments, extras or exception text.
* No request or response body is logged: values under body-like keys (``body``, ``payload``, ...) and document-text keys
  (``text``, ``content``, ``layout_json``, ...) are replaced, and :class:`DocText` objects print as a placeholder.
* Structured logs carry case references only. Callers pass identifiers (``presentation_ref``, ``oid`` or app id), never names,
  addresses or document content.
* Any single logged string is capped at :data:`MAX_TEXT_CHARS`, so a stray document excerpt cannot flood a log.

``configure_logging`` installs a JSON formatter and a record factory that sanitises every record at creation, so third-party
handlers (for example an OpenTelemetry exporter) see the redacted text too.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any, Mapping

REDACTED = "[REDACTED]"
MAX_TEXT_CHARS = 2000
_MAX_DEPTH = 8

# Keys whose value is never logged (compared lower-case with "-" folded to "_").
SENSITIVE_KEYS = frozenset(
    {
        "authorization", "proxy_authorization", "x_tf_user_assertion", "cookie", "set_cookie",
        "password", "passwd", "pwd", "secret", "client_secret", "api_key", "apikey", "account_key",
        "connection_string", "access_token", "refresh_token", "id_token", "token", "bearer", "assertion",
        "jws", "approval_jws", "token_jws", "signature", "sas_token", "sig",
        # request/response bodies
        "body", "request_body", "response_body", "payload", "raw_body",
        # document text (untrusted, may be personal data)
        "text", "content", "document_text", "doc_text", "extracted_text", "layout", "layout_json",
        "passage_text", "value_text", "original_text", "translation_text", "field_46a_text", "field_47a_text",
        "goods_description", "new_value",
    }
)

_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{8,}")
_KV = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?P<key>authorization|proxy-authorization|x-tf-user-assertion|password|passwd|pwd|"
    r"client[_-]?secret|secret|api[_-]?key|account[_-]?key|shared[_-]?access[_-]?signature|sas[_-]?token|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|assertion|token[_-]?jws|approval[_-]?jws|jws|sig)"
    r"(?![A-Za-z0-9])(?P<sep>[\"']?\s*[:=]\s*)(?!\[REDACTED)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s\"',;&}]+)"
)

_STANDARD_ATTRS = frozenset(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName"}


class DocText:
    """Wrapper for document text. It prints as a placeholder, so passing it to a logger cannot leak the text.

    It is deliberately not a ``str`` subclass: concatenating it raises ``TypeError`` instead of leaking. The owner calls
    :meth:`reveal` where the text is genuinely needed.
    """

    __slots__ = ("_text",)

    def __init__(self, text: str) -> None:
        self._text = text

    def reveal(self) -> str:
        return self._text

    def __len__(self) -> int:
        return len(self._text)

    def __str__(self) -> str:
        return f"[document-text:{len(self._text)} chars]"

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        return str(self)


def _key_is_sensitive(key: object) -> bool:
    return str(key).lower().replace("-", "_") in SENSITIVE_KEYS


def redact_text(text: str) -> str:
    """Redact JWTs, bearer values and ``key=value`` secrets inside a string, then cap its length."""
    text = _JWT.sub(f"{REDACTED}", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {REDACTED}", text)
    text = _KV.sub(lambda m: f"{m.group('key')}{m.group('sep')}{REDACTED}", text)
    if len(text) > MAX_TEXT_CHARS:
        text = f"{text[:MAX_TEXT_CHARS]}...[truncated {len(text) - MAX_TEXT_CHARS} chars]"
    return text


def redact_value(value: Any, key: object = None, _depth: int = 0) -> Any:
    """Recursively redact a structure. Sensitive keys lose their value; strings are scrubbed; ``DocText`` is a placeholder."""
    if key is not None and _key_is_sensitive(key):
        return REDACTED
    if _depth > _MAX_DEPTH:
        return "[max-depth]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, DocText):
        return str(value)
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, (bytes, bytearray)):
        return f"[bytes:{len(value)}]"
    if isinstance(value, Mapping):
        return {str(k): redact_value(v, k, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_value(v, None, _depth + 1) for v in value]
    if isinstance(value, BaseException):
        return redact_text(f"{type(value).__name__}: {value}")
    return redact_text(str(value))


def safe_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Header map safe to log: credential-bearing header values are replaced."""
    return {k: (REDACTED if _key_is_sensitive(k) else redact_text(str(v))) for k, v in headers.items()}


class RedactingFilter(logging.Filter):
    """Sanitises a record in place (message, arguments and extras). Idempotent."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            args = record.args
            if args:
                if isinstance(args, Mapping):
                    safe_args: Any = {k: redact_value(v, k) for k, v in args.items()}
                else:
                    safe_args = tuple(redact_value(a) for a in (args if isinstance(args, tuple) else (args,)))
                try:
                    message = str(record.msg) % safe_args
                except (TypeError, ValueError):
                    message = f"{record.msg} {safe_args!r}"
            else:
                message = str(record.msg)
            record.msg = redact_text(message)
            record.args = ()
            for name in list(record.__dict__):
                if name not in _STANDARD_ATTRS:
                    record.__dict__[name] = redact_value(record.__dict__[name], name)
        except Exception:  # a logging failure must never break the request path or leak the original text
            record.msg = "[log record could not be sanitised]"
            record.args = ()
        return True


_FILTER = RedactingFilter()


class RedactingFormatter(logging.Formatter):
    """Plain-text formatter whose output (including exception text) is redacted."""

    def format(self, record: logging.LogRecord) -> str:
        _FILTER.filter(record)
        return redact_text(super().format(record))

    def formatException(self, ei: Any) -> str:  # noqa: N802 (logging API)
        return redact_text(super().formatException(ei))


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ``ts``, ``level``, ``logger``, ``message`` and the redacted extras (``fields`` is flattened)."""

    def format(self, record: logging.LogRecord) -> str:
        _FILTER.filter(record)
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name, value in record.__dict__.items():
            if name in _STANDARD_ATTRS or name.startswith("_"):
                continue
            if name == "fields" and isinstance(value, dict):
                for fk, fv in value.items():
                    payload.setdefault(fk, fv)
            else:
                payload.setdefault(name, value)
        if record.exc_info:
            payload["exc"] = redact_text(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack"] = redact_text(str(record.stack_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


_factory_installed = False


def install_record_factory() -> None:
    """Sanitise every ``LogRecord`` at creation so handlers added by other libraries also see redacted text."""
    global _factory_installed
    if _factory_installed:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        _FILTER.filter(record)
        return record

    logging.setLogRecordFactory(factory)
    _factory_installed = True


def configure_logging(level: int | str = "INFO", stream: Any = None, json_format: bool = True) -> logging.Logger:
    """Install the redacting handler on the root logger (replacing existing handlers) and return it."""
    install_record_factory()
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter() if json_format else RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    handler.addFilter(_FILTER)
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    return root


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    """Structured event with redacted fields. Pass identifiers (case reference, oid), never bodies or document text."""
    logger.log(level, event, extra={"fields": fields})


def log_auth_decision(logger: logging.Logger, *, route: str, status: int, caller: str | None, reason: str | None = None) -> None:
    """The decision record of the auth middleware (interfaces section 4.1 rule 6): route, status, caller id, never the bearer value."""
    level = logging.INFO if status < 400 else logging.WARNING
    log_event(logger, level, "auth_decision", route=route, status=status, caller=caller, reason=reason)
