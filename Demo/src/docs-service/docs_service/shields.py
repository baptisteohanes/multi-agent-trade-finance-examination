"""Prompt Shields on extracted layout text (Content Safety ``text:shieldPrompt``; PR-06 proved it with the production caller).

The layout text of a document is sent as a *document* (indirect attack check). Text longer than one call allows is split into chunks of at most
9,000 characters; more than ``max_calls`` chunks is an ``error`` (fail closed: the examiner reviews the document, it is not auto-processed).
A detected attack marks the document ``flagged``: it is routed to the examiner and not auto-processed. The service is only given text the
document already contained; the text is never logged.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

TOKEN_SCOPE = "https://cognitiveservices.azure.com/.default"
CHUNK_CHARS = 9000
CLEAN, FLAGGED, ERROR = "clean", "flagged", "error"


@dataclass(frozen=True)
class ShieldResult:
    status: str                 # clean | flagged | error
    detail: str = ""            # short reason, never document text


def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[str]:
    return [text[i: i + size] for i in range(0, len(text), size)] or [""]


class PromptShieldsClient:
    def __init__(self, endpoint: str, *, token_provider: Callable[[], str], api_version: str, max_calls: int = 20, session: Any = None, sleep: Callable[[float], None] = time.sleep) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._token = token_provider
        self._api = api_version
        self._max_calls = max_calls
        self._session = session
        self._sleep = sleep

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def check_document_text(self, text: str) -> ShieldResult:
        if not text.strip():
            return ShieldResult(CLEAN, "no text")
        chunks = chunk_text(text)
        if len(chunks) > self._max_calls:
            return ShieldResult(ERROR, "TEXT_TOO_LONG")
        url = f"{self._endpoint}/contentsafety/text:shieldPrompt?api-version={self._api}"
        for chunk in chunks:
            body = {"userPrompt": "", "documents": [chunk]}
            response = None
            for attempt in range(3):
                response = self._http().post(url, headers={"Authorization": f"Bearer {self._token()}"}, json=body, timeout=30)
                if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                    self._sleep(2 ** attempt * 2.0)
                    continue
                break
            if response is None or response.status_code != 200:
                return ShieldResult(ERROR, f"HTTP {getattr(response, 'status_code', 'n/a')}")
            analysis = response.json().get("documentsAnalysis") or []
            if any(bool(a.get("attackDetected")) for a in analysis):
                return ShieldResult(FLAGGED, "attack detected in document text")
        return ShieldResult(CLEAN)
