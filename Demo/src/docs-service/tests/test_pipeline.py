from __future__ import annotations

import pytest

from docs_service.layout import LayoutError
from docs_service.pipeline import PipelineError
from support import EICAR, PDF, FakeClam, FakeDI, FakeShields, eicar_in_pdf


def register(env, ref="PRS-1", data=PDF, declared="commercial_invoice", ctype="application/pdf"):
    return env.pipeline.register(presentation_ref=ref, data=data, content_type=ctype, declared_type=declared, language_hint="en", created_by_oid=None)


# ---------------------------------------------------------------------------------------------- order: validate, store, hash, scan, only then layout
def test_clean_file_is_stored_by_sha256_scanned_and_only_then_analysed(env):
    doc = register(env)
    assert doc["malware_scan"] == "clean" and doc["created"] is True
    sha = doc["sha256"]
    assert env.blobs.exists("docs", sha) and env.clam.scans == [len(PDF)]
    assert env.di.calls == []                                                   # registering never calls Document Intelligence
    out = env.pipeline.analyse("PRS-1")
    assert out.complete and env.di.calls == [(len(PDF), "application/pdf")]
    assert out.documents[0].layout == "ready" and out.documents[0].page_count == 2 and env.blobs.exists("layout", sha)
    assert env.shields.texts and "INVOICE 123" in env.shields.texts[0]


def test_infected_file_is_quarantined_and_never_parsed_or_sent_to_an_agent(env):
    """INT-1: the EICAR string is flagged by the scan, never read by Document Intelligence, and no tool serves it."""
    doc = register(env, data=eicar_in_pdf())
    assert doc["malware_scan"] == "infected" and doc["quarantined"] is True
    assert env.blobs.metadata[("docs", doc["sha256"])]["quarantined"] == "true"
    out = env.pipeline.analyse("PRS-1")
    assert env.di.calls == [] and env.shields.texts == []
    assert out.documents[0].malware == "infected" and out.to_examiner == [doc["document_id"]] and not out.complete
    with pytest.raises(PipelineError) as e:
        env.pipeline.layout_for_tool("PRS-1", doc["document_id"], 1, 1)
    assert e.value.status == 409 and e.value.code == "DOCUMENT_QUARANTINED"
    tool = env.pipeline.documents_for_tool("PRS-1")[0]
    assert tool["malware_scan"] == "infected"                                  # the agent sees the status only


def test_unavailable_scanner_fails_closed(env):
    env.pipeline._clam = FakeClam(unavailable=True)
    with pytest.raises(PipelineError) as e:
        register(env)
    assert e.value.status == 503 and e.value.code == "SCAN_UNAVAILABLE"
    out = env.pipeline.analyse("PRS-1")
    assert env.di.calls == [] and out.documents[0].malware == "error" and not out.complete       # never parsed
    env.pipeline._clam = FakeClam()                                           # the daemon is back: re-registering the same file scans it again
    assert register(env)["malware_scan"] == "clean"


def test_refusals_happen_before_storage_and_scan(env):
    for kwargs, code in (({"ctype": "text/html"}, "UNSUPPORTED_TYPE"), ({"data": b"MZ not a pdf"}, "TYPE_MISMATCH"), ({"data": b""}, "EMPTY_FILE"), ({"declared": "Bad Type!"}, "BAD_DECLARED_TYPE")):
        with pytest.raises(PipelineError) as e:
            register(env, **kwargs)
        assert e.value.code == code
    with pytest.raises(PipelineError) as e:
        register(env, data=PDF + b"0" * (env.config.max_upload_bytes + 1))
    assert e.value.status == 413
    assert env.clam.scans == [] and env.blobs.data == {}


def test_registering_the_same_file_twice_is_idempotent(env):
    a, b = register(env), register(env)
    assert a["document_id"] == b["document_id"] and b["created"] is False and len(env.clam.scans) == 1


# ---------------------------------------------------------------------------------------------- layout cache by SHA-256 (T12)
def test_identical_file_in_another_presentation_reads_the_cache_and_does_not_call_layout_again(env):
    register(env, "PRS-1")
    env.pipeline.analyse("PRS-1")
    assert len(env.di.calls) == 1
    register(env, "PRS-2")                                                      # same bytes, new presentation (a re-seed of an identical file)
    out = env.pipeline.analyse("PRS-2")
    assert len(env.di.calls) == 1                                               # Layout is not billed again
    assert out.documents[0].cache_hit and out.documents[0].layout == "cache_hit" and out.complete
    assert env.repo.layout_page_count(out.documents[0].document_id) == 2


def test_reanalysing_an_analysed_presentation_does_no_second_call(env):
    register(env)
    env.pipeline.analyse("PRS-1")
    env.pipeline.analyse("PRS-1")
    assert len(env.di.calls) == 1 and len(env.shields.texts) == 1


def test_a_corrupt_cache_entry_is_recomputed_and_overwritten(env):
    doc = register(env)
    env.blobs.put("layout", doc["sha256"], b"not json", content_type="application/json")
    out = env.pipeline.analyse("PRS-1")
    assert out.documents[0].layout == "ready" and len(env.di.calls) == 1 and env.blobs.get("layout", doc["sha256"]).startswith(b"{")


def test_layout_failure_is_reported_and_routes_to_the_examiner(env):
    env.pipeline._di = FakeDI(fail=LayoutError("Document Intelligence analysis failed (InvalidContent)"))
    register(env)
    out = env.pipeline.analyse("PRS-1")
    assert out.documents[0].layout == "failed" and out.to_examiner and not out.complete and env.shields.texts == []


def test_prompt_shields_flag_routes_to_the_examiner_and_is_visible_in_the_tool_view(env):
    env.pipeline._shields = FakeShields("flagged")
    doc = register(env)
    out = env.pipeline.analyse("PRS-1")
    assert out.documents[0].prompt_shields == "flagged" and out.to_examiner == [doc["document_id"]] and not out.complete
    assert env.pipeline.documents_for_tool("PRS-1")[0]["prompt_shields"] == "attack_detected"


# ---------------------------------------------------------------------------------------------- tool-facing reads
def test_layout_for_tool_serves_at_most_five_pages_of_a_clean_document_of_the_presentation(env):
    env.di.result = __import__("support").di_result(pages=7)
    doc = register(env)
    env.pipeline.analyse("PRS-1")
    ok = env.pipeline.layout_for_tool("PRS-1", doc["document_id"], 1, 5)
    assert [p["page"] for p in ok["pages"]] == [1, 2, 3, 4, 5] and ok["document_id"] == doc["document_id"]
    assert [p["page"] for p in env.pipeline.layout_for_tool("PRS-1", doc["document_id"], 6, 10)["pages"]] == [6, 7]
    for a, b in ((1, 6), (0, 1), (3, 2)):
        with pytest.raises(PipelineError) as e:
            env.pipeline.layout_for_tool("PRS-1", doc["document_id"], a, b)
        assert e.value.status == 422
    with pytest.raises(PipelineError) as e:
        env.pipeline.layout_for_tool("PRS-OTHER", doc["document_id"], 1, 1)       # another presentation's id never reads this document
    assert e.value.status == 404


def test_layout_is_not_served_before_analysis(env):
    doc = register(env)
    with pytest.raises(PipelineError) as e:
        env.pipeline.layout_for_tool("PRS-1", doc["document_id"], 1, 1)
    assert e.value.code == "LAYOUT_NOT_READY"


def test_documents_for_tool_lists_intake_results_without_text(env):
    doc = register(env)
    before = env.pipeline.documents_for_tool("PRS-1")[0]
    assert before["prompt_shields"] == "pending" and before["page_count"] == 0 and before["malware_scan"] == "clean"
    env.pipeline.analyse("PRS-1")
    after = env.pipeline.documents_for_tool("PRS-1")[0]
    assert after == {"document_id": doc["document_id"], "declared_type": "commercial_invoice", "language_hint": "en", "page_count": 2, "sha256": doc["sha256"],
                     "malware_scan": "clean", "prompt_shields": "clean"}


# ---------------------------------------------------------------------------------------------- register-from-pack (interfaces 10.2, Q9)
def test_register_from_pack_reads_scenario_packs_and_runs_the_same_pipeline(env):
    env.blobs.put("scenario-packs", "HP-1/invoice.pdf", PDF, content_type="application/pdf")
    doc = env.pipeline.register_from_pack(presentation_ref="PRS-9", blob_name="HP-1/invoice.pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    assert doc["malware_scan"] == "clean" and env.clam.scans                          # scanned like an upload
    assert env.repo.list_documents("PRS-9")[0].intake_source == "scenario-pack"
    for bad, code in (("../x.pdf", "BAD_BLOB_NAME"), ("HP-1/invoice.exe", "UNSUPPORTED_TYPE"), ("HP-1/missing.pdf", "PACK_FILE_NOT_FOUND")):
        with pytest.raises(PipelineError) as e:
            env.pipeline.register_from_pack(presentation_ref="PRS-9", blob_name=bad, declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
        assert e.value.code == code
    env.blobs.put("scenario-packs", "big.pdf", PDF + b"0" * (env.config.max_upload_bytes + 1), content_type="application/pdf")
    with pytest.raises(PipelineError) as e:
        env.pipeline.register_from_pack(presentation_ref="PRS-9", blob_name="big.pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    assert e.value.status == 413


def test_analysing_a_presentation_without_documents_reports_nothing_complete(env):
    out = env.pipeline.analyse("PRS-NONE")
    assert out.documents == [] and out.complete is False
