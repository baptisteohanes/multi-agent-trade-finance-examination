"""Small shared helpers: redaction, unverified JWT claim reads (for freshness only), backoff, time."""

from __future__ import annotations

import base64
import json
import random
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

# ---------------------------------------------------------------------------------------------------------------- redaction (S10)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_SECRETISH = re.compile(r"(?i)\b(password|passwd|pwd|client_secret|access_token|refresh_token|id_token|code_verifier)(\"?\s*[:=]\s*\"?)([^\s\"&,;}]{3,})")
_URL_SECRET = re.compile(r"(?i)([?&](?:code|access_token|id_token|refresh_token|password|client_secret|sig|code_verifier)=)[^&\s#]+")

MASK = "[redacted]"

_REGISTERED_SECRETS: set[str] = set()
_SECRETS_LOCK = threading.Lock()


def register_secret(value: str) -> None:
    """Make :func:`redact` replace this exact value (a Temporary Access Pass the runner types into the sign-in page) wherever it would appear: a log line, a result file or an
    exception message (Playwright's call log repeats the text it was asked to fill). Values shorter than 6 characters are not registered (they would mask ordinary words)."""
    if isinstance(value, str) and len(value) >= 6:
        with _SECRETS_LOCK:
            _REGISTERED_SECRETS.add(value)


def forget_secret(value: str) -> None:
    with _SECRETS_LOCK:
        _REGISTERED_SECRETS.discard(value)


def clear_registered_secrets() -> None:
    with _SECRETS_LOCK:
        _REGISTERED_SECRETS.clear()


def redact(text: Any) -> str:
    """Remove anything token-, password- or secret-shaped from ``text``. Applied to every string that reaches a log, a result or an exception message."""
    s = text if isinstance(text, str) else str(text)
    if _REGISTERED_SECRETS:
        with _SECRETS_LOCK:
            known = sorted(_REGISTERED_SECRETS, key=len, reverse=True)
        for secret in known:
            if secret in s:
                s = s.replace(secret, MASK)
    s = _JWT.sub(MASK, s)
    s = _BEARER.sub(lambda m: f"{m.group(1)} {MASK}", s)
    s = _SECRETISH.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", s)
    s = _URL_SECRET.sub(lambda m: f"{m.group(1)}{MASK}", s)
    return s


def redact_obj(value: Any, *, max_len: int = 400) -> Any:
    """Redact every string inside a JSON-like value and cap long strings (document text and long model prose must not land in result files)."""
    if isinstance(value, str):
        out = redact(value)
        return out if len(out) <= max_len else out[:max_len] + "...[truncated]"
    if isinstance(value, dict):
        return {str(k): redact_obj(v, max_len=max_len) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_obj(v, max_len=max_len) for v in value]
    return value


# ---------------------------------------------------------------------------------------------------------------- JWT (freshness only, never trust)
def jwt_claims(token: str) -> dict[str, Any]:
    """The claims of a JWT WITHOUT verifying it. The runner uses this only to read ``auth_time``, ``exp``, ``oid`` and ``roles`` of a token it just obtained from Entra,
    to decide whether a cached token is fresh enough; every service validates the token itself."""
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part.encode("ascii")))
    except (IndexError, ValueError, UnicodeError):
        return {}


# ---------------------------------------------------------------------------------------------------------------- time
class Clock:
    """Injectable time source so waits and backoff are testable without sleeping."""

    def now(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


def utc_iso(epoch: float | None = None) -> str:
    dt = datetime.fromtimestamp(time.time() if epoch is None else epoch, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def utc_stamp(epoch: float | None = None) -> str:
    """Filesystem-safe invariant-culture UTC stamp (fr-FR machines must not influence names or parsing)."""
    return datetime.fromtimestamp(time.time() if epoch is None else epoch, tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def parse_iso(value: str | None) -> datetime | None:
    """ISO 8601 with the invariant culture (``datetime.fromisoformat`` has no locale); ``Z`` accepted."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------------------------------------------- backoff
def backoff_delays(attempts: int, *, base: float = 1.0, cap: float = 30.0, rng: random.Random | None = None) -> list[float]:
    """Exponential backoff with jitter: attempt ``n`` waits a random time in ``[top/2, top]`` where ``top = min(cap, base*2**n)``."""
    rng = rng or random.Random()
    out = []
    for n in range(attempts):
        top = min(cap, base * (2 ** n))
        out.append(rng.uniform(top / 2, top))
    return out


def poll(predicate: Callable[[], Any], *, timeout: float, interval: float, clock: Clock | None = None) -> tuple[Any, bool]:
    """Call ``predicate`` until it returns something truthy or ``timeout`` seconds pass. Returns ``(last_value, satisfied)``."""
    clock = clock or Clock()
    deadline = clock.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value, True
        if clock.monotonic() >= deadline:
            return value, False
        clock.sleep(interval)


def first(items: Iterable[Any], default: Any = None) -> Any:
    for i in items:
        return i
    return default
