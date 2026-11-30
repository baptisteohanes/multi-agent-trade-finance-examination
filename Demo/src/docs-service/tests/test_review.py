"""the implementation: per-field review, the review gate (every field of every document has a review row), the examination read and the routes over HTTP."""

from __future__ import annotations

import jwt
import pytest

import support
from docs_service.models import ExtractionIn, FieldReviewIn
from docs_service.pipeline import PipelineError
from docs_service.routes import build_registry
from tfdemo_common.auth import UserIdentity
from support import PDF, app_token, bearer, user_token

REF = "PRS-1"
EXAMINER = UserIdentity(oid="11111111-1111-4111-8111-111111111111", upn="examiner@example.test", roles=frozenset({"Examiner"}), auth_time=None)


def field(fid="invoice_number", vt="code", value="INV-1", **kw):
    base = {"field_id": fid, "present": True, "value": value, "value_type": vt, "currency": "", "unit": "", "calendar": "none", "original_text": value, "translation": "",
            "transliteration": "", "page": 1, "bbox": [1.0, 1.0, 5.0, 5.0], "confidence": 0.95, "reason_codes": ""}
    base.update(kw)
    return base


ABSENT = dict(value="", present=False, original_text="", bbox=[], page=0, confidence=0.0)


def extraction(document_id, fields, document_type="commercial_invoice", step="STEP-EXT-01"):
    return ExtractionIn.model_validate({
        "step_id": step, "agent_version": "1", "run_id": None, "document_id": document_id, "document_type": document_type, "detected_type": document_type,
        "catalogue_version": "fields-v1", "fields": fields, "notes": "",
    })


def ready_document(env, data=PDF, declared="commercial_invoice", ref=REF):
    doc = env.pipeline.register(presentation_ref=ref, data=data, content_type="application/pdf", declared_type=declared, language_hint=None, created_by_oid=None)
    env.pipeline.analyse(ref)
    return doc["document_id"]


def saved(env, fields=None, ref=REF, data=PDF, declared="commercial_invoice"):
    doc_id = ready_document(env, data=data, declared=declared, ref=ref)
    fields = fields or [field(), field("invoice_date", "date", "2026-11-01", calendar="gregorian"), field("issuer_name", "party", **ABSENT)]
    out = env.extraction.save(ref, extraction(doc_id, fields, document_type=declared))
    assert out["saved"], out
    return doc_id


def ids(env, ref=REF):
    return {r["field_id"]: r["extracted_field_id"] for r in env.repo.review_rows(ref)}


def review(env, field_id, **body):
    return env.review.review(field_id, FieldReviewIn.model_validate(body), EXAMINER)


# ---------------------------------------------------------------------------------------------- the review action
def test_a_confirm_records_the_reviewer_from_the_token_and_the_hash_of_the_value_before(env):
    saved(env)
    fid = ids(env)["invoice_number"]
    out = review(env, fid, action="confirm", note="matches the page")
    assert out["review_status"] == "confirmed" and out["fields_pending"] == 2
    row = env.db.raw.execute("SELECT reviewer_oid, reviewer_upn, action, previous_value_sha256, new_value, note FROM field_review").fetchall()
    import hashlib
    assert row == [(EXAMINER.oid, EXAMINER.upn, "confirm", hashlib.sha256(b"INV-1").hexdigest(), None, "matches the page")]
    assert env.db.raw.execute("SELECT review_status, reviewed_by_oid FROM extracted_field WHERE extracted_field_id = ?", (fid,)).fetchone() == ("confirmed", EXAMINER.oid)


def test_the_body_cannot_name_the_reviewer_or_review_several_fields():
    for body in ({"action": "confirm", "reviewer_oid": EXAMINER.oid}, {"action": "confirm", "field_ids": ["a", "b"]}, {"action": "confirm_all"}, {"action": "auto_confirm", "threshold": 0.9},
                 {"fields": [{"action": "confirm"}]}, {}):
        with pytest.raises(ValueError):
            FieldReviewIn.model_validate(body)


def test_an_edit_changes_the_value_the_examination_reads_and_keeps_the_text_as_read(env):
    saved(env)
    fid = ids(env)["invoice_number"]
    out = review(env, fid, action="edit", value="INV-2")
    assert out["review_status"] == "edited"
    row = env.repo.get_field(fid)
    assert row["value_text"] == "INV-2" and row["original_text"] == "INV-1"
    history = env.repo.review_history(fid)
    assert history[0]["new_value"] == "INV-2" and history[0]["action"] == "edit"


def test_an_edit_is_checked_against_the_catalogue_format_and_cannot_be_a_no_op(env):
    saved(env, [field("total_amount", "amount", "1250.50", currency="USD"), field("invoice_date", "date", "2026-11-01", calendar="gregorian")])
    fields = ids(env)
    with pytest.raises(PipelineError) as e:
        review(env, fields["total_amount"], action="edit", value="1,250.50")
    assert (e.value.status, e.value.code) == (422, "INVALID_VALUE")
    with pytest.raises(PipelineError) as e:
        review(env, fields["invoice_date"], action="edit", value="01/11/2026")
    assert e.value.code == "INVALID_VALUE"
    with pytest.raises(PipelineError) as e:
        review(env, fields["total_amount"], action="edit", value="1250.50")
    assert e.value.code == "NO_CHANGE"
    with pytest.raises(PipelineError) as e:
        review(env, fields["total_amount"], action="edit")
    assert e.value.code == "VALUE_REQUIRED"
    assert env.db.raw.execute("SELECT COUNT(*) FROM field_review").fetchone() == (0,)               # nothing was recorded by a refused action
    review(env, fields["total_amount"], action="edit", value="1300.00", currency="AED")
    row = env.repo.get_field(fields["total_amount"])
    assert (row["value_text"], row["currency"]) == ("1300.00", "AED")


def test_value_properties_are_for_an_edit_only_and_an_absent_field_cannot_be_rejected(env):
    saved(env)
    fields = ids(env)
    with pytest.raises(PipelineError) as e:
        review(env, fields["invoice_number"], action="confirm", value="X")
    assert e.value.code == "VALUE_ONLY_FOR_EDIT"
    with pytest.raises(PipelineError) as e:
        review(env, fields["issuer_name"], action="reject")
    assert e.value.code == "NOTHING_TO_REJECT"
    out = review(env, fields["issuer_name"], action="confirm")                                      # the examiner confirms that the field is absent
    assert out["review_status"] == "confirmed"


def test_an_absent_field_can_be_given_a_value_by_the_examiner(env):
    saved(env)
    fid = ids(env)["issuer_name"]
    review(env, fid, action="edit", value="Gulf Trading LLC")
    row = env.repo.get_field(fid)
    assert row["present"] == 1 and row["value_text"] == "Gulf Trading LLC" and row["original_text"] is None


def test_unknown_field_and_missing_reviewer_are_refused(env):
    saved(env)
    with pytest.raises(PipelineError) as e:
        review(env, "00000000-0000-4000-8000-000000000000", action="confirm")
    assert e.value.status == 404
    with pytest.raises(PipelineError) as e:
        env.review.review(ids(env)["invoice_number"], FieldReviewIn.model_validate({"action": "confirm"}), None)
    assert e.value.status == 403


def test_every_action_appends_a_review_row_and_the_latest_sets_the_status(env):
    from datetime import datetime, timedelta, timezone

    ticks = iter(datetime(2026, 11, 22, 9, 0, 0, tzinfo=timezone.utc) + timedelta(seconds=n) for n in range(1, 1000))
    saved(env)
    env.repo._clock = lambda: next(ticks)                      # the host clock can repeat an instant; the history is ordered by it
    fid = ids(env)["invoice_number"]
    review(env, fid, action="confirm")
    review(env, fid, action="reject")
    assert [h["action"] for h in env.repo.review_history(fid)] == ["confirm", "reject"]
    assert env.repo.get_field(fid)["review_status"] == "rejected"


def test_an_extraction_is_no_longer_replaced_once_a_field_of_the_document_was_reviewed(env):
    doc_id = saved(env)
    review(env, ids(env)["invoice_number"], action="confirm")
    with pytest.raises(PipelineError) as e:
        env.extraction.save(REF, extraction(doc_id, [field()], step="STEP-EXT-02"))
    assert e.value.code == "EXTRACTION_LOCKED"


# ---------------------------------------------------------------------------------------------- the gate
def test_the_gate_opens_only_when_every_field_of_every_document_has_a_review_row(env):
    saved(env)
    status = env.review.review_status(REF)
    assert status["complete"] is False and status["fields_total"] == 3 and status["fields_pending"] == 3
    fields = ids(env)
    review(env, fields["invoice_number"], action="confirm")
    review(env, fields["invoice_date"], action="confirm")
    s = env.review.review_status(REF)
    assert s["complete"] is False and s["fields_reviewed"] == 2 and [p["field_id"] for p in s["pending_fields"]] == ["issuer_name"]
    review(env, fields["issuer_name"], action="confirm")
    s = env.review.review_status(REF)
    assert s["complete"] is True and s["fields_pending"] == 0 and s["by_status"] == {"pending": 0, "confirmed": 3, "edited": 0, "rejected": 0}


def test_a_field_with_a_high_confidence_is_still_pending_until_a_person_reviews_it(env):
    saved(env, [field(confidence=1.0), field("invoice_date", "date", "2026-11-01", calendar="gregorian", confidence=0.2)])
    status = env.review.review_status(REF)
    assert status["fields_pending"] == 2 and status["complete"] is False
    listing = {f["field_id"]: f for f in env.review.review_fields(REF)["documents"][0]["fields"]}
    assert listing["invoice_number"]["low_confidence"] is False and listing["invoice_date"]["low_confidence"] is True       # highlighted, not decided
    assert listing["invoice_date"]["review_status"] == "pending" and listing["invoice_date"]["review_count"] == 0


def test_a_clean_document_without_an_accepted_extraction_keeps_the_gate_closed(env):
    saved(env)
    ready_document(env, data=support.PDF + b" second", declared="bill_of_lading")                    # a second, analysed document nobody extracted
    fields = ids(env)
    for fid in fields.values():
        review(env, fid, action="confirm")
    s = env.review.review_status(REF)
    assert s["complete"] is False and len(s["awaiting_extraction"]) == 1 and s["fields_pending"] == 0


def test_documents_that_are_never_processed_do_not_hold_the_gate_and_are_listed(env):
    saved(env)
    infected = env.pipeline.register(presentation_ref=REF, data=support.eicar_in_pdf(), content_type="application/pdf", declared_type="packing_list", language_hint=None, created_by_oid=None)
    env.pipeline.analyse(REF)
    for fid in ids(env).values():
        review(env, fid, action="confirm")
    s = env.review.review_status(REF)
    assert s["complete"] is True and s["not_processed"] == [infected["document_id"]]


def test_a_presentation_without_any_field_is_not_complete(env):
    ready_document(env)
    s = env.review.review_status(REF)
    assert s["complete"] is False and s["fields_total"] == 0 and len(s["awaiting_extraction"]) == 1


def test_the_gate_is_per_presentation(env):
    saved(env)
    other = saved(env, ref="PRS-2", data=support.PDF + b" other")
    for fid in ids(env).values():
        review(env, fid, action="confirm")
    assert env.review.review_status(REF)["complete"] is True and env.review.review_status("PRS-2")["complete"] is False
    assert other


# ---------------------------------------------------------------------------------------------- examination read
def test_the_examination_read_excludes_pending_fields_and_lists_them_by_id(env):
    doc_id = saved(env)
    fields = ids(env)
    review(env, fields["invoice_number"], action="confirm")
    out = env.review.examination_fields(REF, None)
    assert {(b["document_id"], b["field_id"]) for b in out["blocked_by_pending_fields"]} == {(doc_id, "invoice_date"), (doc_id, "issuer_name")}
    served = out["documents"][0]
    assert served["document_id"] == doc_id and served["document_type"] == "commercial_invoice" and [f["field_id"] for f in served["fields"]] == ["invoice_number"]
    assert served["fields"][0] == {"field_id": "invoice_number", "present": True, "untrusted_value": "INV-1", "untrusted_original_text": "INV-1", "translation": "", "page": 1,
                                   "confidence": 0.95, "review_status": "confirmed"}


def test_review_states_map_to_the_tool_vocabulary(env):
    saved(env, [field(), field("invoice_date", "date", "2026-11-01", calendar="gregorian"), field("quantity", "quantity", "10", unit="KGM"), field("issuer_name", "party", **ABSENT),
                field("credit_number", "code", "LC-1")])
    f = ids(env)
    review(env, f["invoice_number"], action="confirm")
    review(env, f["invoice_date"], action="edit", value="2026-11-02")
    review(env, f["quantity"], action="reject")
    review(env, f["issuer_name"], action="confirm")
    review(env, f["credit_number"], action="edit", value="LC-2")
    got = {x["field_id"]: x for x in env.review.examination_fields(REF, None)["documents"][0]["fields"]}
    assert got["invoice_number"]["review_status"] == "confirmed" and got["invoice_number"]["present"] is True
    assert got["invoice_date"]["review_status"] == "corrected" and got["invoice_date"]["untrusted_value"] == "2026-11-02" and got["invoice_date"]["untrusted_original_text"] == "2026-11-01"
    assert got["quantity"] == {"field_id": "quantity", "present": False, "untrusted_value": "", "untrusted_original_text": "", "translation": "", "page": 0, "confidence": 0.95, "review_status": "corrected"}
    assert got["issuer_name"]["review_status"] == "accepted" and got["issuer_name"]["present"] is False
    assert got["credit_number"]["review_status"] == "corrected"


def test_the_examination_read_of_one_document_refuses_another_presentations_document(env):
    saved(env)
    other = saved(env, ref="PRS-2", data=support.PDF + b" other")
    with pytest.raises(PipelineError) as e:
        env.review.examination_fields(REF, other)
    assert e.value.status == 404
    with pytest.raises(PipelineError):
        env.review.examination_fields(REF, "not-a-guid")


def test_a_document_with_only_pending_fields_is_listed_with_no_fields(env):
    doc_id = saved(env)
    out = env.review.examination_fields(REF, doc_id)
    assert out["documents"] == [{"document_id": doc_id, "document_type": "commercial_invoice", "fields": []}] and len(out["blocked_by_pending_fields"]) == 3


# ---------------------------------------------------------------------------------------------- the routes
def forwarded(role="Examiner"):
    token = user_token(role)
    return token, jwt.decode(token, options={"verify_signature": False})["oid"]


def put_review(client, field_id, body, role="Examiner", app_role="Svc.Workbench", with_assertion=True):
    token, _ = forwarded(role)
    headers = bearer(app_token(app_role))
    if with_assertion:
        headers["x-tf-user-assertion"] = token
    return client.put(f"/docs/fields/{field_id}/review", json=body, headers=headers)


def test_the_review_route_takes_the_reviewer_from_the_forwarded_examiner_token(env):
    saved(env)
    client = env.client()
    fid = ids(env)["invoice_number"]
    token, oid = forwarded()
    r = client.put(f"/docs/fields/{fid}/review", json={"action": "confirm"}, headers={**bearer(app_token("Svc.Workbench")), "x-tf-user-assertion": token})
    assert r.status_code == 200 and r.json()["review_status"] == "confirmed" and r.json()["fields_pending"] == 2
    assert env.db.raw.execute("SELECT reviewer_oid FROM field_review").fetchone() == (oid,)


def test_only_the_workbench_with_a_forwarded_examiner_may_review(env):
    saved(env)
    client = env.client()
    fid = ids(env)["invoice_number"]
    assert put_review(client, fid, {"action": "confirm"}, with_assertion=False).status_code == 401              # no user assertion
    assert put_review(client, fid, {"action": "confirm"}, role="ShariaBoard").status_code == 403                  # the user does not hold Examiner
    assert put_review(client, fid, {"action": "confirm"}, role="Auditor.ReadOnly").status_code == 403
    assert put_review(client, fid, {"action": "confirm"}, app_role="Svc.Workflow").status_code == 403             # another service
    assert put_review(client, fid, {"action": "confirm"}, app_role="Svc.Adapters").status_code == 403             # the tools can read, never review
    assert client.put(f"/docs/fields/{fid}/review", json={"action": "confirm"}).status_code == 401
    assert env.db.raw.execute("SELECT COUNT(*) FROM field_review").fetchone() == (0,)


def test_the_review_route_refuses_bulk_or_unknown_bodies_and_unknown_fields(env):
    saved(env)
    client = env.client()
    fid = ids(env)["invoice_number"]
    for body in ({"action": "confirm_all"}, {"action": "confirm", "extra": 1}, {"fields": ["a"]}, {"action": "edit", "value": 5}):
        assert put_review(client, fid, body).status_code == 422, body
    assert put_review(client, "00000000-0000-4000-8000-000000000000", {"action": "confirm"}).status_code == 404
    assert put_review(client, "abc", {"action": "confirm"}).status_code == 404
    r = put_review(client, fid, {"action": "edit", "value": "INV-1"})
    assert r.status_code == 422 and r.json()["error"] == "NO_CHANGE"


def test_there_is_no_bulk_review_route_in_the_registry():
    for route in build_registry().export():
        assert "bulk" not in route["path"] and "confirm" not in route["path"] and "all" not in route["path"].split("/")
    reviews = [r for r in build_registry().export() if r["path"].endswith("/review")]
    assert reviews == [{"app": "docs-service", "method": "PUT", "path": "/docs/fields/{field_id}/review", "token_type": "app", "allowed_roles": ["Svc.Workbench"],
                        "forwarded_user_roles": ["Examiner"], "step_up_seconds": None}]


def test_review_status_and_the_two_field_reads_over_http_by_caller(env):
    doc_id = saved(env)
    client = env.client()
    review(env, ids(env)["invoice_number"], action="confirm")
    status = client.get(f"/docs/presentations/{REF}/review-status", headers=bearer(app_token("Svc.Workflow")))
    assert status.status_code == 200 and status.json()["complete"] is False and status.json()["fields_pending"] == 2
    assert client.get(f"/docs/presentations/{REF}/review-status", headers=bearer(app_token("Svc.Adapters"))).status_code == 200
    assert client.get(f"/docs/presentations/{REF}/review-status", headers=bearer(app_token("Svc.Apim"))).status_code == 403
    tool = client.get(f"/docs/presentations/{REF}/fields?document_id={doc_id}", headers=bearer(app_token("Svc.Adapters")))
    assert tool.status_code == 200 and [f["field_id"] for f in tool.json()["documents"][0]["fields"]] == ["invoice_number"] and len(tool.json()["blocked_by_pending_fields"]) == 2
    assert client.get(f"/docs/presentations/{REF}/fields", headers=bearer(app_token("Svc.Workbench"))).status_code == 403          # the review screen has its own read
    screen = client.get(f"/docs/presentations/{REF}/review-fields", headers=bearer(app_token("Svc.Workbench")))
    assert screen.status_code == 200 and len(screen.json()["documents"][0]["fields"]) == 3 and screen.json()["low_confidence_threshold"] == 0.85
    assert client.get(f"/docs/presentations/{REF}/review-fields", headers=bearer(app_token("Svc.Adapters"))).status_code == 403
    assert client.get(f"/docs/presentations/{REF}/fields?document_id=00000000-0000-4000-8000-000000000000", headers=bearer(app_token("Svc.Adapters"))).status_code == 404


# ---------------------------------------------------------------------------------------------- the response shape the workflow reads, and the lock
def lock(env, ref=REF, state="UNDER_EXAMINATION"):
    env.db.raw.execute("INSERT OR REPLACE INTO v_case_state (presentation_ref, state, fields_locked) VALUES (?, ?, 1)", (ref, state))
    env.db.raw.commit()


def test_the_review_status_carries_the_shape_the_workflow_reads_complete_total_reviewed(env):
    saved(env)
    client = env.client()
    path = f"/docs/presentations/{REF}/review-status"
    s = client.get(path, headers=bearer(app_token("Svc.Workflow"))).json()
    assert s["complete"] is False and s["total"] == 3 and s["reviewed"] == 0 and (s["total"], s["reviewed"]) == (s["fields_total"], s["fields_reviewed"])
    for field_id in ids(env).values():
        review(env, field_id, action="confirm")
    s = client.get(path, headers=bearer(app_token("Svc.Workflow"))).json()
    assert s["complete"] is True and s["total"] == 3 and s["reviewed"] == 3 and s["fields_locked"] is False
    assert client.get(path, headers=bearer(app_token("Svc.Workflow"))).status_code == 200


def test_once_the_workflow_locked_the_fields_no_review_is_written(env):
    saved(env)
    fid = ids(env)["invoice_number"]
    review(env, fid, action="confirm")
    lock(env)
    other = ids(env)["invoice_date"]
    for body in ({"action": "confirm"}, {"action": "edit", "value": "2026-11-02", "calendar": "gregorian"}, {"action": "reject"}):
        with pytest.raises(PipelineError) as e:
            review(env, other, **body)
        assert e.value.status == 409 and e.value.code == "FIELDS_LOCKED"
    with pytest.raises(PipelineError) as again:
        review(env, fid, action="confirm")                               # even a repeated action on an already reviewed field
    assert again.value.code == "FIELDS_LOCKED"
    assert env.db.raw.execute("SELECT COUNT(*) FROM field_review").fetchone() == (1,)
    assert env.db.raw.execute("SELECT review_status FROM extracted_field WHERE extracted_field_id = ?", (other,)).fetchone() == ("pending",)


def test_the_lock_is_checked_before_the_body_is_validated(env):
    saved(env)
    lock(env)
    with pytest.raises(PipelineError) as e:
        review(env, ids(env)["invoice_number"], action="confirm", value="x")      # would be VALUE_ONLY_FOR_EDIT (422) on an unlocked case
    assert e.value.code == "FIELDS_LOCKED"


def test_the_lock_answers_409_over_http_and_unknown_fields_stay_404(env):
    saved(env)
    client = env.client()
    lock(env)
    r = put_review(client, ids(env)["invoice_number"], {"action": "confirm"})
    assert r.status_code == 409 and r.json()["error"] == "FIELDS_LOCKED"
    assert put_review(client, "00000000-0000-4000-8000-000000000000", {"action": "confirm"}).status_code == 404
    assert env.db.raw.execute("SELECT COUNT(*) FROM field_review").fetchone() == (0,)


def test_a_lock_set_between_the_check_and_the_write_still_wins(env, monkeypatch):
    saved(env)
    fid = ids(env)["invoice_number"]
    monkeypatch.setattr(type(env.repo), "fields_locked", lambda self, ref: False)     # the early check passes (the lock arrives later) ...
    lock(env)                                                                          # ... the transaction of the write sees it
    with pytest.raises(PipelineError) as e:
        review(env, fid, action="confirm")
    assert e.value.status == 409 and e.value.code == "FIELDS_LOCKED"
    assert env.db.raw.execute("SELECT COUNT(*) FROM field_review").fetchone() == (0,)


def test_the_lock_is_per_presentation_and_an_unknown_presentation_has_nothing_to_lock(env):
    saved(env)
    saved(env, ref="PRS-2", data=support.PDF + b"\n% second")
    lock(env, "PRS-2")
    assert review(env, ids(env)["invoice_number"], action="confirm")["review_status"] == "confirmed"
    with pytest.raises(PipelineError):
        review(env, ids(env, "PRS-2")["invoice_number"], action="confirm")
    assert env.repo.fields_locked("PRS-404") is False


def test_a_locked_case_still_reads_and_reports_the_lock_and_the_screen_can_show_it(env):
    saved(env)
    client = env.client()
    review(env, ids(env)["invoice_number"], action="confirm")
    lock(env)
    screen = client.get(f"/docs/presentations/{REF}/review-fields", headers=bearer(app_token("Svc.Workbench"))).json()
    assert screen["fields_locked"] is True and len(screen["documents"][0]["fields"]) == 3
    assert client.get(f"/docs/presentations/{REF}/review-status", headers=bearer(app_token("Svc.Workflow"))).json()["fields_locked"] is True
    assert client.get(f"/docs/presentations/{REF}/fields", headers=bearer(app_token("Svc.Adapters"))).status_code == 200


def test_an_unreadable_lock_view_fails_the_review_closed(env):
    saved(env)
    env.db.raw.execute("DROP TABLE v_case_state")
    with pytest.raises(Exception) as e:
        review(env, ids(env)["invoice_number"], action="confirm")
    assert not isinstance(e.value, PipelineError)                    # a database error, never a 200 and never a PipelineError that could be mistaken for a decision
    assert env.db.raw.execute("SELECT COUNT(*) FROM field_review").fetchone() == (0,)
