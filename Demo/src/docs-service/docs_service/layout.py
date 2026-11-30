"""Document Intelligence ``prebuilt-layout`` through the Foundry AIServices endpoint, managed identity only (no other extraction path exists).

PR-03 proved the exact call: ``POST {endpoint}/documentintelligence/documentModels/prebuilt-layout:analyze?api-version=2024-11-30`` with a bearer
token for ``https://cognitiveservices.azure.com/.default``, the file bytes as the body, then polling the ``operation-location`` URL.

:func:`normalise_layout` turns the service JSON into the per-page shape of the ``get_layout_result`` tool (lines with a bounding box and the
lowest word confidence, tables as cells, selection marks). All text there is third-party data: the tool names the fields ``untrusted_*``.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable

TOKEN_SCOPE = "https://cognitiveservices.azure.com/.default"
MAX_PAGES_PER_CALL = 5


class LayoutError(RuntimeError):
    """Document Intelligence failed or returned something unusable (never retried silently; the document is marked failed)."""


def bbox_from_polygon(polygon: list[float] | None) -> list[float]:
    """``[x1,y1,x2,y2,...]`` polygon -> ``[min_x, min_y, max_x, max_y]``; empty when absent."""
    if not polygon or len(polygon) < 4:
        return []
    xs, ys = polygon[0::2], polygon[1::2]
    return [round(float(min(xs)), 4), round(float(min(ys)), 4), round(float(max(xs)), 4), round(float(max(ys)), 4)]


def _line_min_confidence(line: dict[str, Any], words: list[dict[str, Any]]) -> float:
    """Lowest confidence of the words inside the line's span. Unknown confidence is treated as the lowest (0.0), never as certain."""
    spans = line.get("spans") or []
    if not spans or not words:
        return 0.0
    start = int(spans[0].get("offset", 0))
    end = start + int(spans[0].get("length", 0))
    found = [float(w["confidence"]) for w in words if "confidence" in w and w.get("span") and start <= int(w["span"].get("offset", -1)) < end]
    return round(min(found), 4) if found else 0.0


def normalise_layout(analyze_result: dict[str, Any]) -> list[dict[str, Any]]:
    """Pages in the tool shape. Raises :class:`LayoutError` when the result carries no pages."""
    pages = analyze_result.get("pages") or []
    if not pages:
        raise LayoutError("Document Intelligence returned no pages")
    tables_by_page: dict[int, list[dict[str, Any]]] = {}
    for t_index, table in enumerate(analyze_result.get("tables") or []):
        regions = table.get("boundingRegions") or []
        page_no = int(regions[0]["pageNumber"]) if regions else 1
        cells = []
        for cell in table.get("cells") or []:
            c_regions = cell.get("boundingRegions") or []
            cells.append({
                "row": int(cell.get("rowIndex", 0)),
                "column": int(cell.get("columnIndex", 0)),
                "untrusted_text": str(cell.get("content", "")),
                "bbox": bbox_from_polygon(c_regions[0].get("polygon")) if c_regions else [],
            })
        tables_by_page.setdefault(page_no, []).append({"table_id": f"p{page_no}-t{t_index + 1}", "untrusted_cells": cells})
    out = []
    for page in pages:
        number = int(page["pageNumber"])
        words = page.get("words") or []
        out.append({
            "page": number,
            "width": float(page.get("width", 0)),
            "height": float(page.get("height", 0)),
            "unit": str(page.get("unit", "")),
            "lines": [
                {"untrusted_text": str(line.get("content", "")), "bbox": bbox_from_polygon(line.get("polygon")), "min_word_confidence": _line_min_confidence(line, words)}
                for line in page.get("lines") or []
            ],
            "tables": tables_by_page.get(number, []),
            "selection_marks": [{"state": str(m.get("state", "")), "bbox": bbox_from_polygon(m.get("polygon"))} for m in page.get("selectionMarks") or []],
        })
    return out


def page_text(page: dict[str, Any]) -> str:
    """Plain text of one normalised page (lines then table cells), the input of the Prompt Shields check."""
    parts = [ln["untrusted_text"] for ln in page.get("lines", [])]
    for table in page.get("tables", []):
        parts.extend(c["untrusted_text"] for c in table.get("untrusted_cells", []))
    return "\n".join(parts)


class DocumentIntelligenceClient:
    def __init__(
        self,
        endpoint: str,
        *,
        token_provider: Callable[[], str],
        api_version: str,
        session: Any = None,
        poll_seconds: float = 2.0,
        timeout_seconds: float = 240.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._token = token_provider
        self._api = api_version
        self._session = session
        self._poll = poll_seconds
        self._timeout = timeout_seconds
        self._sleep = sleep
        self._clock = clock

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def analyse_layout(self, data: bytes, content_type: str) -> dict[str, Any]:
        """Submit ``data`` and wait for the result. Returns the service's ``analyzeResult``. Raises :class:`LayoutError` on any failure."""
        http = self._http()
        url = f"{self._endpoint}/documentintelligence/documentModels/prebuilt-layout:analyze?api-version={self._api}"
        deadline = self._clock() + self._timeout
        response = None
        for attempt in range(4):
            response = http.post(url, headers={"Authorization": f"Bearer {self._token()}", "Content-Type": content_type}, data=data, timeout=60)
            if response.status_code == 202:
                break
            if response.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                self._sleep(min(2 ** attempt * 2.0, float(response.headers.get("Retry-After", 8) or 8)))
                continue
            raise LayoutError(f"Document Intelligence refused the file (HTTP {response.status_code})")
        operation = response.headers.get("operation-location") if response is not None else None
        if not operation or not operation.startswith(self._endpoint):
            raise LayoutError("Document Intelligence returned no usable operation-location")
        while True:
            poll = http.get(operation, headers={"Authorization": f"Bearer {self._token()}"}, timeout=30)
            if poll.status_code != 200:
                raise LayoutError(f"Document Intelligence poll failed (HTTP {poll.status_code})")
            body = poll.json()
            status = body.get("status")
            if status == "succeeded":
                result = body.get("analyzeResult")
                if not isinstance(result, dict):
                    raise LayoutError("Document Intelligence returned no analyzeResult")
                return result
            if status in ("failed", "canceled"):
                code = (body.get("error") or {}).get("code", "unknown")
                raise LayoutError(f"Document Intelligence analysis {status} ({code})")
            if self._clock() > deadline:
                raise LayoutError("Document Intelligence analysis timed out")
            self._sleep(self._poll)


def dumps_cache(analyze_result: dict[str, Any]) -> bytes:
    """Cache blob content: the service's ``analyzeResult`` exactly (compact JSON)."""
    return json.dumps(analyze_result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
