from __future__ import annotations

import pytest

from docs_service.extraction import CatalogueProvider, FieldCatalogue, field_rules, validate_extraction
from docs_service.models import ExtractionIn
from docs_service.pipeline import PipelineError
from conftest import CATALOGUE
from support import PDF


def field(fid="invoice_number", vt="code", value="INV-1", **kw):
    base = {"field_id": fid, "present": True, "value": value, "value_type": vt, "currency": "", "unit": "", "calendar": "none", "original_text": value, "translation": "",
            "transliteration": "", "page": 1, "bbox": [1.0, 1.0, 5.0, 5.0], "confidence": 0.9, "reason_codes": ""}
    base.update(kw)
    return base


def payload(document_id, fields, **kw):
    base = {"step_id": "STEP-EXT-01", "agent_version": "1", "run_id": None, "document_id": document_id, "document_type": "commercial_invoice", "detected_type": "commercial_invoice",
            "catalogue_version": "fields-v1", "fields": fields, "notes": ""}
    base.update(kw)
    return ExtractionIn.model_validate(base)


CAT = FieldCatalogue.from_pack_json(CATALOGUE)


def errors_of(fields, page_count=2, **kw):
    p = {"catalogue_version": "fields-v1", "document_type": "commercial_invoice", "fields": fields}
    p.update(kw)
    return {(e["field_id"], e["code"]) for e in validate_extraction(CAT, p, page_count=page_count)}


# ---------------------------------------------------------------------------------------------- validation against fields-v1
def test_valid_payload_has_no_errors():
    fields = [field(), field("invoice_date", "date", "2026-11-01", calendar="gregorian"), field("total_amount", "amount", "1250.50", currency="USD"),
              field("quantity", "quantity", "10", unit="KGM")]
    assert errors_of(fields) == set()


@pytest.mark.parametrize("f, expected", [
    (field("nope", "text"), ("nope", "UNKNOWN_FIELD")),
    (field("invoice_number", "text"), ("invoice_number", "VALUE_TYPE_MISMATCH")),
    (field("total_amount", "amount", "1,250.50", currency="USD"), ("total_amount", "BAD_AMOUNT")),
    (field("total_amount", "amount", "1250.50"), ("total_amount", "CURRENCY_REQUIRED")),
    (field("invoice_date", "date", "01/11/2026", calendar="gregorian"), ("invoice_date", "BAD_DATE")),
    (field("invoice_date", "date", "2026-02-30", calendar="gregorian"), ("invoice_date", "BAD_DATE")),
    (field("invoice_date", "date", "2026-11-01"), ("invoice_date", "CALENDAR_REQUIRED")),
    (field("quantity", "quantity", "ten", unit="KGM"), ("quantity", "BAD_QUANTITY")),
    (field("quantity", "quantity", "10"), ("quantity", "UNIT_REQUIRED")),
    (field(confidence=1.5), ("invoice_number", "CONFIDENCE_RANGE")),
    (field(bbox=[5.0, 5.0, 1.0, 1.0]), ("invoice_number", "BAD_BBOX")),
    (field(page=9), ("invoice_number", "PAGE_OUT_OF_RANGE")),
    (field(original_text=" "), ("invoice_number", "ORIGINAL_TEXT_REQUIRED")),
    (field(value=" "), ("invoice_number", "PRESENT_WITHOUT_VALUE")),
    (field(present=False, value="x", original_text=""), ("invoice_number", "ABSENT_WITH_VALUE")),
])
def test_validation_rules(f, expected):
    assert expected in errors_of([f])


def test_duplicate_fields_unknown_type_and_wrong_catalogue_version():
    assert ("invoice_number", "DUPLICATE_FIELD") in errors_of([field(), field()])
    assert ("", "UNKNOWN_DOCUMENT_TYPE") in errors_of([field()], document_type="packing_list")
    assert ("", "CATALOGUE_VERSION") in errors_of([field()], catalogue_version="fields-v0")


def test_absent_fields_are_valid_when_empty():
    assert errors_of([field("invoice_number", "code", "", present=False, original_text="", bbox=[], page=0, confidence=0.0)]) == set()


# ---------------------------------------------------------------------------------------------- save_extraction_result store
def ready_document(env, ref="PRS-1"):
    doc = env.pipeline.register(presentation_ref=ref, data=PDF, content_type="application/pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    env.pipeline.analyse(ref)
    return doc["document_id"]


def test_accepted_save_stores_every_field_as_submitted_with_a_pending_review_row_each(env):
    doc_id = ready_document(env)
    fields = [field(), field("invoice_date", "date", "2026-11-01", calendar="gregorian"), field("issuer_name", "party", "", present=False, original_text="", bbox=[], page=0, confidence=0.0)]
    out = env.extraction.save("PRS-1", payload(doc_id, fields))
    assert out["saved"] is True and out["validation_errors"] == [] and out["extraction_result_id"]
    rows = env.db.raw.execute("SELECT field_id, present, value_text, review_status, value_type FROM extracted_field ORDER BY field_id").fetchall()
    assert rows == [("invoice_date", 1, "2026-11-01", "pending", "date"), ("invoice_number", 1, "INV-1", "pending", "code"), ("issuer_name", 0, None, "pending", "party")]
    assert env.extraction.extraction_saved("PRS-1", doc_id, out["extraction_result_id"]) is True
    assert env.extraction.extraction_saved("PRS-2", doc_id, out["extraction_result_id"]) is False


def test_rejected_save_stores_no_fields_and_returns_the_errors(env):
    doc_id = ready_document(env)
    out = env.extraction.save("PRS-1", payload(doc_id, [field("nope", "text")]))
    assert out["saved"] is False and out["extraction_result_id"] == "" and out["validation_errors"][0]["code"] == "UNKNOWN_FIELD"
    assert env.db.raw.execute("SELECT COUNT(*) FROM extracted_field").fetchone()[0] == 0
    assert env.db.raw.execute("SELECT status FROM extraction_document").fetchone()[0] == "rejected"


def test_a_corrected_resave_replaces_the_document_fields_in_the_same_slot(env):
    doc_id = ready_document(env)
    env.extraction.save("PRS-1", payload(doc_id, [field("nope", "text")]))
    first = env.extraction.save("PRS-1", payload(doc_id, [field(value="INV-1")]))
    second = env.extraction.save("PRS-1", payload(doc_id, [field(value="INV-2")]))
    assert first["extraction_result_id"] == second["extraction_result_id"]
    assert env.db.raw.execute("SELECT value_text FROM extracted_field").fetchall() == [("INV-2",)]
    assert env.db.raw.execute("SELECT status, schema_valid FROM extraction_result").fetchone() == ("accepted", 1)


def test_a_reviewed_document_is_never_replaced(env):
    doc_id = ready_document(env)
    env.extraction.save("PRS-1", payload(doc_id, [field()]))
    fid = env.db.raw.execute("SELECT extracted_field_id FROM extracted_field").fetchone()[0]
    env.db.raw.execute("INSERT INTO field_review (review_id, extracted_field_id, presentation_ref, reviewer_oid, reviewer_upn, action) VALUES ('r1', ?, 'PRS-1', 'o', 'u', 'confirm')", (fid,))
    with pytest.raises(PipelineError) as e:
        env.extraction.save("PRS-1", payload(doc_id, [field(value="CHANGED")]))
    assert e.value.status == 409 and e.value.code == "EXTRACTION_LOCKED"


def test_save_is_refused_for_quarantined_unknown_and_unanalysed_documents(env):
    unanalysed = env.pipeline.register(presentation_ref="PRS-1", data=PDF, content_type="application/pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    with pytest.raises(PipelineError) as e:
        env.extraction.save("PRS-1", payload(unanalysed["document_id"], [field()]))
    assert e.value.code == "LAYOUT_NOT_READY"
    from support import eicar_in_pdf
    bad = env.pipeline.register(presentation_ref="PRS-1", data=eicar_in_pdf(), content_type="application/pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    with pytest.raises(PipelineError) as e:
        env.extraction.save("PRS-1", payload(bad["document_id"], [field()]))
    assert e.value.code == "DOCUMENT_QUARANTINED"
    with pytest.raises(PipelineError) as e:
        env.extraction.save("PRS-1", payload("00000000-0000-0000-0000-000000000000", [field()]))
    assert e.value.status == 404


def test_catalogue_is_loaded_into_the_table_once_and_read_from_it(env):
    assert env.repo.catalogue_rows("fields-v1") == []
    cat = env.catalogues.get("fields-v1")
    assert cat.fields["bill_of_lading"]["on_board_date"] == "date"
    n = len(env.repo.catalogue_rows("fields-v1"))
    assert n == 8 and CatalogueProvider(env.repo, CATALOGUE).get("fields-v1").version == "fields-v1" and len(env.repo.catalogue_rows("fields-v1")) == n      # insert-if-absent
    with pytest.raises(Exception):
        env.catalogues.get("fields-v9")


def test_field_rules_report_credit_number_mismatch_and_unverified_hijri(env):
    rows = [{"document_id": "d1", "field_id": "credit_number", "present": 1, "value_text": "LC-1", "value_type": "code", "calendar": "none"},
            {"document_id": "d2", "field_id": "credit_number", "present": 1, "value_text": "LC-2", "value_type": "code", "calendar": "none"},
            {"document_id": "d2", "field_id": "invoice_date", "present": 1, "value_text": "2026-11-01", "value_type": "date", "calendar": "hijri"}]
    codes = {f["code"] for f in field_rules(rows)}
    assert codes == {"CREDIT_NUMBER_MISMATCH", "HIJRI_CONVERSION_NOT_VERIFIED"}
    assert field_rules(rows[:1]) == []
