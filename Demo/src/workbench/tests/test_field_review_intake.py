"""Field review (every field reviewed, no bulk confirm), the examination decisions, the page images and the intake routes (upload allow-list and size cap, past dates, quarantine)."""

from __future__ import annotations

import io
import json
import uuid

import pytest

import support
from workbench_api import roles as R
from workbench_api.backends import Binary, UpstreamError
from workbench_api.routes import ROUTES

DOC = str(uuid.uuid4())
QDOC = str(uuid.uuid4())
FINDING_OUTPUT = {"status": "completed", "findings": [{"finding_id": "F1", "category": "amount", "severity": "major", "requirement": "r", "observed": "o", "reasoning": "x", "ucp_citation": None,
                                                       "isbp_citation": None, "other_citations": [], "confidence": 0.9, "notice_text": "n", "examiner_hint": "h", "document_ids": [DOC]}]}


def auth(env, *roles, **kw):
    return support.bearer(env.tokens.user(*roles, **kw))


def seed_fields(env):
    env.db.case("PRS-1", "EXTRACTED")
    env.db.document("PRS-1", DOC)
    env.db.document("PRS-1", QDOC, malware="infected")
    rows = {
        "ok": env.db.field("PRS-1", DOC, "invoice_number", value="INV-1", confidence=0.97),
        "low": env.db.field("PRS-1", DOC, "amount", value="USD 10", confidence=0.42),
        "absent": env.db.field("PRS-1", DOC, "incoterm", value=None, confidence=None, present=0),
    }
    return rows


def docs_listing(rows, *, status=None):
    """What docs-service review-fields and review-status answer for the seeded fields (the fake of those two routes)."""
    def fld(rid, fid, value, conf, present=True, st="pending", low=False):
        return {"extracted_field_id": rid, "field_id": fid, "present": present, "value": value or "", "original_text": value or "", "translation": "", "transliteration": "", "page": 1, "bbox": [1.0, 2.0, 5.5, 2.4],
                "confidence": conf or 0.0, "low_confidence": low, "reason_codes": "LOW_OCR,BLUR" if low else "", "value_type": "text", "currency": "", "unit": "", "calendar": "none", "review_status": st,
                "reviewed_by_oid": None, "reviewed_at": None, "review_count": 0 if st == "pending" else 1}
    listing = {"presentation_ref": "PRS-1", "low_confidence_threshold": 0.85, "documents": [{"document_id": DOC, "document_type": "invoice", "fields": [
        fld(rows["ok"], "invoice_number", "INV-1", 0.97), fld(rows["low"], "amount", "USD 10", 0.42, low=True), fld(rows["absent"], "incoterm", None, None, present=False)]}]}
    return listing, (status or {"complete": False, "fields_total": 3, "fields_reviewed": 0, "fields_pending": 3, "awaiting_extraction": [], "not_processed": [QDOC]})


def test_fields_list_comes_from_the_document_service_and_marks_low_confidence_absent_fields_and_quarantined_files(env):
    rows = seed_fields(env)
    listing, status = docs_listing(rows)
    env.backends.responses["docs_review_fields"], env.backends.responses["docs_review_status"] = listing, status
    body = env.client.get("/api/presentations/PRS-1/fields", headers=auth(env, R.EXAMINER)).json()
    assert [c[0] for c in env.backends.calls] == ["docs_review_fields", "docs_review_status"] and env.backends.named("docs_review_fields")[0][0] == ("PRS-1",)
    by = {f["field_row_id"]: f for f in body["fields"]}
    assert len(by) == 3 and by[rows["low"]]["low_confidence"] is True and by[rows["ok"]]["low_confidence"] is False
    assert by[rows["absent"]]["absent"] is True and by[rows["absent"]]["value"] is None            # an absent field is still reviewed
    assert by[rows["low"]]["reason_codes"] == ["LOW_OCR", "BLUR"] and by[rows["ok"]]["bbox"] == [1.0, 2.0, 5.5, 2.4]
    assert body["summary"] == {"total": 3, "pending": 3, "reviewed": 0, "complete": False, "locked": False, "awaiting_extraction": [], "not_processed": [QDOC]} and body["low_confidence_threshold"] == 0.85
    docs = {d["document_id"]: d for d in body["documents"]}
    assert docs[QDOC]["quarantined"] is True and docs[DOC]["quarantined"] is False
    assert by[rows["ok"]]["label"] == "Label invoice_number" and by[rows["ok"]]["document_type"] == "invoice"
    assert "pages" not in body


def test_fields_for_an_unknown_case_never_reach_the_document_service(env):
    assert env.client.get("/api/presentations/PRS-404/fields", headers=auth(env, R.EXAMINER)).status_code == 404
    assert env.backends.calls == []


def test_page_boxes_are_proxied_with_the_field_boxes_and_the_quarantine_rule(env):
    seed_fields(env)
    env.backends.responses["docs_page_boxes"] = {"document_id": DOC, "page": 1, "unit": "inch", "width": 8.5, "height": 11.0, "dpi": 110, "image_width_px": 935, "image_height_px": 1210,
                                                 "fields": [{"extracted_field_id": "ABC", "field_id": "x", "bbox": [1, 2, 3, 4], "bbox_px": [110, 220, 330, 440]}]}
    body = env.client.get(f"/api/presentations/PRS-1/documents/{DOC}/pages/1/boxes", headers=auth(env, R.EXAMINER)).json()
    assert body == {"unit": "inch", "width": 8.5, "height": 11.0, "image_width_px": 935, "image_height_px": 1210, "fields": [{"field_row_id": "abc", "bbox": [1, 2, 3, 4], "bbox_px": [110, 220, 330, 440]}]}
    assert env.backends.named("docs_page_boxes")[0][0] == (DOC, 1)
    assert env.client.get(f"/api/presentations/PRS-1/documents/{QDOC}/pages/1/boxes", headers=auth(env, R.EXAMINER)).json() == {"error": "QUARANTINED"}
    assert env.client.get(f"/api/presentations/PRS-1/documents/{uuid.uuid4()}/pages/1/boxes", headers=auth(env, R.EXAMINER)).status_code == 404
    assert len(env.backends.named("docs_page_boxes")) == 1

def test_review_forwards_the_users_token_and_never_an_identity(env):
    rows = seed_fields(env)
    token = env.tokens.user(R.EXAMINER, who="examiner-a")
    response = env.client.put(f"/api/presentations/PRS-1/fields/{rows['ok']}/review", headers=support.bearer(token), json={"action": "confirm"})
    assert response.status_code == 200
    (args, kwargs), = env.backends.named("docs_review")
    assert args == (rows["ok"], {"action": "confirm"}) and kwargs == {"user_token": token}
    edit = env.client.put(f"/api/presentations/PRS-1/fields/{rows['low']}/review", headers=support.bearer(token), json={"action": "edit", "value": "USD 100.00", "note": "typo"})
    assert edit.status_code == 200 and env.backends.named("docs_review")[1][0][1] == {"action": "edit", "value": "USD 100.00", "note": "typo"}


@pytest.mark.parametrize("body", [{}, {"action": "edit"}, {"action": "edit", "value": "x", "currency": "usd"}, {"action": "edit", "value": "  "}, {"action": "confirm", "value": "x"}, {"action": "reject", "currency": "USD"}, {"action": "edit", "value": "1", "calendar": "lunar"}, {"action": "approve_all"}, {"action": "confirm", "reviewer_oid": "x"},
                                  [{"action": "confirm"}], {"action": "confirm", "all": True}])
def test_review_validation_has_no_bulk_and_no_identity_fields(env, body):
    rows = seed_fields(env)
    response = env.client.put(f"/api/presentations/PRS-1/fields/{rows['ok']}/review", headers=auth(env, R.EXAMINER), json=body)
    assert response.status_code == 422 and env.backends.named("docs_review") == []


def test_there_is_no_bulk_confirm_route():
    """Every field needs its own confirm, edit or reject: no registered route takes many fields, 'all' or 'bulk'."""
    for spec in ROUTES:
        assert not any(w in spec.path.lower() for w in ("bulk", "all", "confirm-all", "approve-all")), spec.path
    review_routes = [s for s in ROUTES if "review" in s.path]
    assert sorted((s.method, s.path) for s in review_routes) == [("POST", "/api/presentations/{ref}/fields-review-complete"), ("PUT", "/api/presentations/{ref}/fields/{field_id}/review")]


def test_review_of_an_unknown_field_or_case_is_404(env):
    seed_fields(env)
    assert env.client.put(f"/api/presentations/PRS-1/fields/{uuid.uuid4()}/review", headers=auth(env, R.EXAMINER), json={"action": "confirm"}).status_code == 404
    assert env.client.put("/api/presentations/PRS-1/fields/nonsense/review", headers=auth(env, R.EXAMINER), json={"action": "confirm"}).status_code == 404
    assert env.backends.calls == []


def test_review_complete_follows_the_review_gate_of_the_document_service(env):
    seed_fields(env)
    env.backends.responses["docs_review_status"] = {"complete": False, "fields_total": 3, "fields_pending": 3}
    refused = env.client.post("/api/presentations/PRS-1/fields-review-complete", headers=auth(env, R.EXAMINER))
    assert refused.status_code == 409 and refused.json()["error"] == "REVIEW_INCOMPLETE" and refused.json()["pending"] == 3 and env.backends.named("workflow_event") == []
    env.backends.responses["docs_review_status"] = {"complete": False, "fields_total": 3, "fields_pending": 1}
    assert env.client.post("/api/presentations/PRS-1/fields-review-complete", headers=auth(env, R.EXAMINER)).json()["pending"] == 1
    env.backends.responses["docs_review_status"] = {"complete": True, "fields_total": 3, "fields_pending": 0}
    done = env.client.post("/api/presentations/PRS-1/fields-review-complete", headers=auth(env, R.EXAMINER))
    assert done.status_code == 200 and env.backends.named("workflow_event")[0][0] == ("PRS-1", "fields_review_complete", {})


def test_review_complete_with_no_fields_is_refused(env):
    env.db.case("PRS-1", "RECEIVED")
    env.backends.responses["docs_review_status"] = {"complete": False, "fields_total": 0, "fields_pending": 0}
    assert env.client.post("/api/presentations/PRS-1/fields-review-complete", headers=auth(env, R.EXAMINER)).status_code == 409

# ---------------------------------------------------------------------- findings (G1 maker-checker starts here)
def test_finding_decisions_forward_the_users_token_and_the_reason(env):
    env.db.case("PRS-1", "UNDER_EXAMINATION")
    env.db.proposal("PRS-1", "tf-examination", FINDING_OUTPUT)
    token = env.tokens.user(R.EXAMINER, who="examiner-a")
    ok = env.client.put("/api/presentations/PRS-1/findings/F1", headers=support.bearer(token), json={"action": "edit", "reason_code": "DISC_AMOUNT", "edited_text": "Amount differs by USD 5"})
    assert ok.status_code == 200
    (args, kwargs), = env.backends.named("workflow_finding_decision")
    assert args == ("PRS-1", "F1", {"action": "edit", "reason_code": "DISC_AMOUNT", "edited_text": "Amount differs by USD 5"}) and kwargs == {"user_token": token}


@pytest.mark.parametrize("body", [{"action": "reject"}, {"action": "edit", "reason_code": "X"}, {"action": "edit", "edited_text": "t"}, {"action": "accept", "edited_text": "t"}, {"action": "maybe"},
                                  {"action": "accept", "editor_oid": str(uuid.uuid4())}, {"action": "reject", "reason_code": "bad code!"}])
def test_finding_validation(env, body):
    env.db.case("PRS-1")
    env.db.proposal("PRS-1", "tf-examination", FINDING_OUTPUT)
    assert env.client.put("/api/presentations/PRS-1/findings/F1", headers=auth(env, R.EXAMINER), json=body).status_code == 422
    assert env.backends.named("workflow_finding_decision") == []


def test_an_unknown_finding_is_404_and_accept_needs_no_reason(env):
    env.db.case("PRS-1")
    env.db.proposal("PRS-1", "tf-examination", FINDING_OUTPUT)
    assert env.client.put("/api/presentations/PRS-1/findings/NOPE", headers=auth(env, R.EXAMINER), json={"action": "accept"}).status_code == 404
    assert env.client.put("/api/presentations/PRS-1/findings/F1", headers=auth(env, R.EXAMINER), json={"action": "accept"}).status_code == 200


# ---------------------------------------------------------------------- page images
def test_page_image_is_fetched_through_the_document_service_and_must_be_an_image(env):
    seed_fields(env)
    ok = env.client.get(f"/api/presentations/PRS-1/documents/{DOC}/pages/1/image", headers=auth(env, R.EXAMINER))
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/png" and ok.headers["cache-control"] == "private, no-store" and ok.headers["x-content-type-options"] == "nosniff"
    env.backends.responses["docs_page_image"] = Binary(b"<html><script>alert(1)</script>", "text/html")
    assert env.client.get(f"/api/presentations/PRS-1/documents/{DOC}/pages/1/image", headers=auth(env, R.EXAMINER)).status_code == 502


def test_quarantined_documents_are_never_rendered(env):
    seed_fields(env)
    response = env.client.get(f"/api/presentations/PRS-1/documents/{QDOC}/pages/1/image", headers=auth(env, R.EXAMINER))
    assert response.status_code == 409 and response.json() == {"error": "QUARANTINED"} and env.backends.named("docs_page_image") == []


def test_page_image_rejects_foreign_documents_and_bad_pages(env):
    seed_fields(env)
    for path in (f"/api/presentations/PRS-1/documents/{uuid.uuid4()}/pages/1/image", f"/api/presentations/PRS-1/documents/{DOC}/pages/0/image", f"/api/presentations/PRS-1/documents/{DOC}/pages/501/image",
                 "/api/presentations/PRS-1/documents/not-a-guid/pages/1/image"):
        assert env.client.get(path, headers=auth(env, R.EXAMINER)).status_code == 404
    assert env.backends.named("docs_page_image") == []


# ---------------------------------------------------------------------- intake
def test_registration_accepts_past_dates_and_sends_the_verified_oid(env):
    response = env.client.post("/api/presentations", headers=auth(env, R.TRADEOPS, who="tradeops-a"),
                               json={"credit_ref": "LC-2026/0042", "presentation_date": "2026-10-01", "amount": "125000.50", "currency": "USD"})
    assert response.status_code == 201
    (args, _), = env.backends.named("workflow_start")
    payload = args[0]
    assert payload["presentation_date"] == "2026-10-01" and payload["amount"] == "125000.50" and payload["registered_by_oid"] == support.oid_for("tradeops-a")
    assert payload["presentation_ref"].startswith("PRS-") and len(payload["presentation_ref"]) <= 32 and response.json()["presentation_ref"] == payload["presentation_ref"]


@pytest.mark.parametrize("body", [{}, {"credit_ref": "LC", "presentation_date": "not-a-date", "amount": "1", "currency": "USD"}, {"credit_ref": "LC", "presentation_date": "2026-10-01", "amount": "-1", "currency": "USD"},
                                  {"credit_ref": "LC", "presentation_date": "2026-10-01", "amount": "1", "currency": "usd"}, {"credit_ref": "LC", "presentation_date": "2026-10-01", "amount": "1", "currency": "USD", "registered_by_oid": "x"}])
def test_registration_validation(env, body):
    assert env.client.post("/api/presentations", headers=auth(env, R.TRADEOPS), json=body).status_code == 422
    assert env.backends.named("workflow_start") == []


def test_registration_from_a_prepared_pack_carries_the_scenario_id_of_the_pack_index_to_the_workflow(env):
    """The scenario runner takes `scenario_id`, `credit_ref` and `presentation_date` from a row of scenario-packs/_index/scenario-index.json; the workflow stores it in wf.presentation.scenario_id."""
    row = {"scenario_id": "HP-1", "credit_ref": "DLC-26-0001", "presentation_date": "2026-11-18"}
    response = env.client.post("/api/presentations", headers=auth(env, R.TRADEOPS), json={**{k: row[k] for k in ("credit_ref", "presentation_date")}, "amount": "46000", "currency": "USD", "scenario_id": row["scenario_id"]})
    assert response.status_code == 201
    (args, _), = env.backends.named("workflow_start")
    assert args[0]["scenario_id"] == "HP-1" and args[0]["credit_ref"] == "DLC-26-0001"


def test_registration_without_a_scenario_id_sends_none(env):
    env.client.post("/api/presentations", headers=auth(env, R.TRADEOPS), json={"credit_ref": "LC", "presentation_date": "2026-10-01", "amount": "1", "currency": "USD"})
    (args, _), = env.backends.named("workflow_start")
    assert "scenario_id" not in args[0]


@pytest.mark.parametrize("scenario_id", ["hp-1", "HP-100", "'; DROP", "X" * 33, ""])
def test_a_scenario_id_that_is_not_a_catalogue_id_is_refused(env, scenario_id):
    body = {"credit_ref": "LC", "presentation_date": "2026-10-01", "amount": "1", "currency": "USD", "scenario_id": scenario_id}
    assert env.client.post("/api/presentations", headers=auth(env, R.TRADEOPS), json=body).status_code == 422
    assert env.backends.named("workflow_start") == []


PDF = b"%PDF-1.7\n" + b"0" * 100


def upload(env, data: bytes, content_type: str, *, query: str = "declared_type=invoice", roles=(R.TRADEOPS,), ref="PRS-1"):
    return env.client.post(f"/api/presentations/{ref}/documents?{query}", headers={**auth(env, *roles), "Content-Type": content_type}, content=data)


def test_upload_passes_a_pdf_with_attribution_from_the_token(env):
    env.db.case("PRS-1", "RECEIVED")
    response = upload(env, PDF, "application/pdf", query="declared_type=bill_of_lading&language_hint=ar")
    assert response.status_code == 201
    (args, kwargs), = env.backends.named("docs_upload")
    assert args == ("PRS-1", PDF, "application/pdf") and kwargs == {"declared_type": "bill_of_lading", "language_hint": "ar", "registered_by_oid": support.oid_for(R.TRADEOPS)}


@pytest.mark.parametrize("data,ctype,status,code", [
    (PDF, "text/html", 415, "UNSUPPORTED_TYPE"), (PDF, "application/x-msdownload", 415, "UNSUPPORTED_TYPE"), (PDF, "image/gif", 415, "UNSUPPORTED_TYPE"),
    (b"MZ" + b"0" * 50, "application/pdf", 415, "TYPE_MISMATCH"), (b"", "application/pdf", 400, "EMPTY_FILE"), (b"%PDF-" + b"0" * 5000, "application/pdf", 413, "TOO_LARGE"),
])
def test_upload_allow_list_and_size_cap_are_enforced_again_on_the_server(env, data, ctype, status, code):
    env.db.case("PRS-1", "RECEIVED")
    response = upload(env, data, ctype)
    assert response.status_code == status and response.json()["error"] == code and env.backends.named("docs_upload") == []


@pytest.mark.parametrize("ctype,data", [("image/png", b"\x89PNG\r\n\x1a\n0000"), ("image/jpeg", b"\xff\xd8\xff0000"), ("image/tiff", b"II*\x000000"), ("image/tiff", b"MM\x00*0000"), ("image/jpg", b"\xff\xd8\xff0000")])
def test_upload_allow_list_accepts_png_jpeg_tiff(env, ctype, data):
    env.db.case("PRS-1", "RECEIVED")
    assert upload(env, data, ctype).status_code == 201


def test_upload_declared_type_must_be_a_plain_token_and_the_case_must_exist(env):
    env.db.case("PRS-1", "RECEIVED")
    assert upload(env, PDF, "application/pdf", query="declared_type=Invoice;DROP").status_code == 422
    assert upload(env, PDF, "application/pdf", query="").status_code == 422
    assert upload(env, PDF, "application/pdf", ref="PRS-404").status_code == 404


def test_upload_from_a_scenario_pack_goes_through_the_same_intake(env):
    env.db.case("PRS-1", "RECEIVED")
    response = env.client.post("/api/presentations/PRS-1/documents", headers=auth(env, R.TRADEOPS), json={"blob_name": "packs/s1/invoice.pdf", "declared_type": "invoice"})
    assert response.status_code == 201
    (args, kwargs), = env.backends.named("docs_register_pack")
    assert args == ("PRS-1", {"blob_name": "packs/s1/invoice.pdf", "declared_type": "invoice"}) and kwargs == {"registered_by_oid": support.oid_for(R.TRADEOPS)}
    assert env.client.post("/api/presentations/PRS-1/documents", headers=auth(env, R.TRADEOPS), json={"blob_name": "x", "declared_type": "invoice", "registered_by_oid": "x"}).status_code == 422


def test_submit_for_examination_raises_intake_complete_once_a_document_is_registered(env):
    """The intake race fix: the workflow waits at RECEIVED for ``intake_complete``; TradeOps raises it with "Submit for examination" after the uploads."""
    env.db.case("PRS-1", "RECEIVED")
    refused = env.client.post("/api/presentations/PRS-1/submit", headers=auth(env, R.TRADEOPS))
    assert refused.status_code == 409 and refused.json()["error"] == "NO_DOCUMENTS" and env.backends.named("workflow_event") == []        # nothing to examine: never sent to the manual queue
    env.db.document("PRS-1", str(uuid.uuid4()))
    done = env.client.post("/api/presentations/PRS-1/submit", headers=auth(env, R.TRADEOPS))
    assert done.status_code == 200 and [a for a, _ in env.backends.named("workflow_event")] == [("PRS-1", "intake_complete", {})]
    assert env.client.post("/api/presentations/PRS-404/submit", headers=auth(env, R.TRADEOPS)).status_code == 404


def test_submit_for_examination_passes_the_workflow_refusal_through_and_is_for_trade_operations_only(env):
    env.db.case("PRS-1", "EXTRACTED")
    env.db.document("PRS-1", str(uuid.uuid4()))
    env.backends.fail["workflow_event"] = UpstreamError(409, "NOT_AWAITING_INTAKE")
    late = env.client.post("/api/presentations/PRS-1/submit", headers=auth(env, R.TRADEOPS))
    assert late.status_code == 409 and late.json()["error"] == "NOT_AWAITING_INTAKE"
    for role in (R.EXAMINER, R.AUDITOR, R.RM, R.HEAD):
        assert env.client.post("/api/presentations/PRS-1/submit", headers=auth(env, role)).status_code == 403
    assert env.client.post("/api/presentations/PRS-1/submit").status_code == 401


def test_register_from_pack_raises_intake_complete_after_the_flagged_document_and_never_forwards_the_flag(env):
    env.db.case("PRS-1", "RECEIVED")
    first = env.client.post("/api/presentations/PRS-1/documents", headers=auth(env, R.TRADEOPS), json={"blob_name": "packs/s1/a.pdf", "declared_type": "invoice"})
    assert first.status_code == 201 and env.backends.named("workflow_event") == []                                                    # more documents follow: not yet
    last = env.client.post("/api/presentations/PRS-1/documents", headers=auth(env, R.TRADEOPS), json={"blob_name": "packs/s1/b.pdf", "declared_type": "bill_of_lading", "complete_intake": True})
    assert last.status_code == 201 and last.json()["intake"] == "complete"
    assert [a for a, _ in env.backends.named("workflow_event")] == [("PRS-1", "intake_complete", {})]
    (_, _), (args, _) = env.backends.named("docs_register_pack")
    assert args == ("PRS-1", {"blob_name": "packs/s1/b.pdf", "declared_type": "bill_of_lading"})                                  # docs-service gets exactly the pack fields


def test_register_from_pack_surfaces_a_failed_intake_complete_after_the_document_was_stored(env):
    env.db.case("PRS-1", "RECEIVED")
    env.backends.fail["workflow_event"] = UpstreamError(502, "UPSTREAM_UNAVAILABLE")
    response = env.client.post("/api/presentations/PRS-1/documents", headers=auth(env, R.TRADEOPS), json={"blob_name": "packs/s1/a.pdf", "declared_type": "invoice", "complete_intake": True})
    assert response.status_code == 502 and len(env.backends.named("docs_register_pack")) == 1                                        # a repeat (idempotent by SHA-256) raises the event again


def test_only_the_trade_operations_officer_uploads(env):
    env.db.case("PRS-1", "RECEIVED")
    for role in (R.EXAMINER, R.AUDITOR, R.RM, R.HEAD):
        assert upload(env, PDF, "application/pdf", roles=(role,)).status_code == 403


def test_refusal_issuance_and_manual_handoff(env):
    env.db.case("PRS-1", "REFUSED")
    ok = env.client.post("/api/presentations/PRS-1/refusal-issuance", headers=auth(env, R.TRADEOPS), json={"issued_at": "2026-11-24T10:00:00Z", "bank_ref": "SWIFT-1"})
    assert ok.status_code == 200 and env.backends.named("workflow_event")[0][0] == ("PRS-1", "refusal_issuance_recorded", {"issued_at": "2026-11-24T10:00:00Z", "bank_ref": "SWIFT-1"})
    cannot = env.client.post("/api/presentations/PRS-1/refusal-issuance", headers=auth(env, R.TRADEOPS), json={"cannot_issue": True})
    assert cannot.status_code == 200 and env.backends.named("workflow_event")[1][0] == ("PRS-1", "refusal_issuance_recorded", {"cannot_issue": True})
    for bad in ({}, {"issued_at": "x"}, {"cannot_issue": True, "bank_ref": "x"}):
        assert env.client.post("/api/presentations/PRS-1/refusal-issuance", headers=auth(env, R.TRADEOPS), json=bad).status_code == 422
    hand = env.client.post("/api/presentations/PRS-1/manual-handoff", headers=auth(env, R.TRADEOPS), json={"note": "handed to courier"})
    assert hand.status_code == 200 and env.backends.named("workflow_event")[2][0] == ("PRS-1", "manual_handoff_attested", {"note": "handed to courier"})
