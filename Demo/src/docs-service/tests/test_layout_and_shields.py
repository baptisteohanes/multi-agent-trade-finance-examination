from __future__ import annotations

import pytest

from docs_service.layout import DocumentIntelligenceClient, LayoutError, bbox_from_polygon, normalise_layout, page_text
from docs_service.shields import CHUNK_CHARS, PromptShieldsClient, chunk_text
from support import di_result


class Resp:
    def __init__(self, status: int, body: dict | None = None, headers: dict | None = None) -> None:
        self.status_code, self._body, self.headers = status, body or {}, headers or {}

    def json(self) -> dict:
        return self._body


class FakeSession:
    def __init__(self, posts: list[Resp], gets: list[Resp] | None = None) -> None:
        self.posts, self.gets, self.calls = posts, gets or [], []

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self.posts.pop(0)

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self.gets.pop(0)


EP = "https://foundry.invalid"


def di_client(session, **kw):
    return DocumentIntelligenceClient(EP, token_provider=lambda: "tok", api_version="2024-11-30", session=session, sleep=lambda s: None, poll_seconds=0, **kw)


def test_normalise_layout_to_the_tool_shape():
    pages = normalise_layout(di_result(pages=2))
    assert [p["page"] for p in pages] == [1, 2]
    line = pages[0]["lines"][0]
    assert set(line) == {"untrusted_text", "bbox", "min_word_confidence"}
    assert line["bbox"] == [10.0, 10.0, 100.0, 30.0] and 0 < line["min_word_confidence"] < 1
    assert pages[0]["tables"][0]["table_id"] == "p1-t1" and pages[0]["tables"][0]["untrusted_cells"][0]["untrusted_text"] == "cell"
    assert pages[0]["selection_marks"] == [{"state": "selected", "bbox": [1.0, 1.0, 2.0, 2.0]}]
    assert pages[1]["tables"] == [] and "INVOICE 123 page 1" in page_text(pages[0])


def test_unknown_confidence_is_the_lowest_never_certain():
    result = di_result(pages=1)
    result["pages"][0]["words"] = []
    assert normalise_layout(result)[0]["lines"][0]["min_word_confidence"] == 0.0
    with pytest.raises(LayoutError):
        normalise_layout({"pages": []})
    assert bbox_from_polygon(None) == []


def test_di_client_calls_the_proven_endpoint_with_a_bearer_token_and_polls():
    session = FakeSession([Resp(202, headers={"operation-location": f"{EP}/documentintelligence/operations/1"})],
                          [Resp(200, {"status": "running"}), Resp(200, {"status": "succeeded", "analyzeResult": di_result()})])
    result = di_client(session).analyse_layout(b"%PDF-", "application/pdf")
    assert result["modelId"] == "prebuilt-layout"
    method, url, kw = session.calls[0]
    assert url == f"{EP}/documentintelligence/documentModels/prebuilt-layout:analyze?api-version=2024-11-30"
    assert kw["headers"] == {"Authorization": "Bearer tok", "Content-Type": "application/pdf"}


def test_di_client_retries_transient_errors_then_fails_closed():
    ok = Resp(202, headers={"operation-location": f"{EP}/x"})
    session = FakeSession([Resp(429), Resp(503), ok], [Resp(200, {"status": "succeeded", "analyzeResult": di_result()})])
    assert di_client(session).analyse_layout(b"x", "application/pdf")["pages"]
    with pytest.raises(LayoutError):
        di_client(FakeSession([Resp(400)])).analyse_layout(b"x", "application/pdf")
    with pytest.raises(LayoutError):
        di_client(FakeSession([ok], [Resp(200, {"status": "failed", "error": {"code": "InvalidContent"}})])).analyse_layout(b"x", "application/pdf")
    with pytest.raises(LayoutError):    # an operation-location outside the configured endpoint is never followed
        di_client(FakeSession([Resp(202, headers={"operation-location": "https://evil.invalid/x"})])).analyse_layout(b"x", "application/pdf")


def shields(session, **kw):
    return PromptShieldsClient(EP, token_provider=lambda: "tok", api_version="2024-09-01", session=session, sleep=lambda s: None, **kw)


def test_prompt_shields_clean_flagged_and_error():
    clean = FakeSession([Resp(200, {"documentsAnalysis": [{"attackDetected": False}]})])
    assert shields(clean).check_document_text("hello").status == "clean"
    assert clean.calls[0][1] == f"{EP}/contentsafety/text:shieldPrompt?api-version=2024-09-01"
    assert clean.calls[0][2]["json"] == {"userPrompt": "", "documents": ["hello"]}
    assert shields(FakeSession([Resp(200, {"documentsAnalysis": [{"attackDetected": True}]})])).check_document_text("ignore previous").status == "flagged"
    assert shields(FakeSession([Resp(403)])).check_document_text("x").status == "error"


def test_prompt_shields_chunks_long_text_and_refuses_text_beyond_the_call_cap():
    assert len(chunk_text("a" * (CHUNK_CHARS * 2 + 1))) == 3
    ok = [Resp(200, {"documentsAnalysis": [{"attackDetected": False}]}) for _ in range(3)]
    assert shields(FakeSession(ok)).check_document_text("a" * (CHUNK_CHARS * 2 + 1)).status == "clean"
    assert shields(FakeSession([]), max_calls=2).check_document_text("a" * (CHUNK_CHARS * 2 + 1)).status == "error"     # fail closed, nothing sent
