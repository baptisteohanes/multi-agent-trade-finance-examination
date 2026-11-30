"""rest: page images rendered with PDFium and Pillow, bounding boxes preserved, only for a clean and analysed document."""

from __future__ import annotations

import io

import pytest
from PIL import Image

import support
from docs_service import pageimage
from docs_service.models import ExtractionIn, FieldReviewIn
from docs_service.pageimage import PageImageError, render_page, target_size, to_pixels
from docs_service.pipeline import PipelineError
from support import app_token, bearer, di_result, make_pdf, make_png, make_tiff
from test_review import ABSENT, EXAMINER, extraction, field

REF = "PRS-1"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def pdf_document(env, pages=2, ref=REF, fields=None):
    """A clean, analysed 2-page PDF (layout 8.5 x 11 inch from the fake Document Intelligence) with fields whose boxes are in inches (top-left origin)."""
    doc = env.pipeline.register(presentation_ref=ref, data=make_pdf(pages), content_type="application/pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    env.pipeline.analyse(ref)
    doc_id = doc["document_id"]
    fields = fields if fields is not None else [
        field("invoice_number", "code", "INV-1", bbox=[1.0, 9.0, 3.0, 10.0], page=1),          # exactly the black rectangle drawn by make_pdf (1..3 in, 1 in above the bottom)
        field("invoice_date", "date", "2026-11-01", calendar="gregorian", bbox=[3.0, 1.0, 5.0, 2.0], page=1),
        field("quantity", "quantity", "10", unit="KGM", bbox=[1.0, 1.0, 2.0, 2.0], page=2),
        field("issuer_name", "party", **ABSENT),
    ]
    assert env.extraction.save(ref, extraction(doc_id, fields))["saved"]
    return doc_id


def png_of(response_or_bytes) -> Image.Image:
    data = response_or_bytes.content if hasattr(response_or_bytes, "content") else response_or_bytes
    assert data.startswith(PNG_MAGIC)
    return Image.open(io.BytesIO(data)).convert("RGB")


def get(env, path, role="Svc.Workbench"):
    return env.client().get(path, headers=bearer(app_token(role)))


# ---------------------------------------------------------------------------------------------- sizes and units
def test_target_size_uses_the_layout_unit_and_one_function_sizes_image_and_boxes():
    assert target_size("inch", 8.5, 11, 72) == (612, 792)
    assert target_size("inch", 8.5, 11, 110) == (935, 1210)
    assert target_size("pixel", 200, 100, 110) == (200, 100)                   # an image keeps its own pixels
    assert target_size("", 612, 792, 144) == (1224, 1584)                      # points
    assert max(target_size("inch", 40, 40, 200)) == pageimage.MAX_SIDE_PX      # the longest side is capped
    with pytest.raises(PageImageError):
        target_size("inch", 0, 11, 72)


def test_a_box_in_layout_units_becomes_pixels_and_is_clipped_to_the_page():
    assert to_pixels([1, 9, 3, 10], 8.5, 11, 612, 792) == [72.0, 648.0, 216.0, 720.0]
    assert to_pixels([-1, 10.5, 9, 12], 8.5, 11, 612, 792) == [0.0, 756.0, 612.0, 792.0]


# ---------------------------------------------------------------------------------------------- PDF through the service
def test_a_pdf_page_is_rendered_at_the_size_of_its_layout_with_the_headers_the_screen_needs(env):
    doc_id = pdf_document(env)
    r = get(env, f"/docs/documents/{doc_id}/pages/1/image?dpi=72")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.headers["cache-control"] == "no-store" and r.headers["x-content-type-options"] == "nosniff"
    assert (r.headers["x-image-width-px"], r.headers["x-image-height-px"], r.headers["x-page-unit"], r.headers["x-page-width"], r.headers["x-page-height"]) == ("612", "792", "inch", "8.5", "11.0")
    image = png_of(r)
    assert image.size == (612, 792)
    assert image.getpixel((144, 684)) == (0, 0, 0)                              # the black rectangle of the PDF is where the box says it is
    assert image.getpixel((400, 300)) == (255, 255, 255)


def test_the_default_resolution_and_the_second_page(env):
    doc_id = pdf_document(env)
    assert png_of(get(env, f"/docs/documents/{doc_id}/pages/2/image")).size == (935, 1210)


def test_boxes_are_preserved_in_the_layout_unit_and_in_pixels_beside_the_image(env):
    doc_id = pdf_document(env)
    r = get(env, f"/docs/documents/{doc_id}/pages/1/boxes?dpi=72")
    assert r.status_code == 200
    body = r.json()
    assert (body["unit"], body["width"], body["height"], body["image_width_px"], body["image_height_px"], body["dpi"]) == ("inch", 8.5, 11.0, 612, 792, 72)
    by_field = {f["field_id"]: f for f in body["fields"]}
    assert set(by_field) == {"invoice_number", "invoice_date"}                  # page 1 only; the absent field has no box
    assert by_field["invoice_number"]["bbox"] == [1.0, 9.0, 3.0, 10.0] and by_field["invoice_number"]["bbox_px"] == [72.0, 648.0, 216.0, 720.0]
    assert by_field["invoice_date"]["bbox_px"] == [216.0, 72.0, 360.0, 144.0] and by_field["invoice_date"]["review_status"] == "pending"
    page2 = get(env, f"/docs/documents/{doc_id}/pages/2/boxes?dpi=72").json()
    assert [f["field_id"] for f in page2["fields"]] == ["quantity"]


def test_a_chosen_field_can_be_highlighted_in_the_image_and_the_stored_box_does_not_change(env):
    doc_id = pdf_document(env)
    fid = {r["field_id"]: r["extracted_field_id"] for r in env.repo.review_rows(REF)}["invoice_date"]
    r = get(env, f"/docs/documents/{doc_id}/pages/1/image?dpi=72&highlight={fid}")
    image = png_of(r)
    assert image.getpixel((217, 100)) == pageimage.HIGHLIGHT and image.getpixel((288, 108)) == (255, 255, 255)
    assert env.repo.get_field(fid)["bbox_json"] == "[3.0, 1.0, 5.0, 2.0]"


def test_draw_fields_colours_each_box_by_its_review_state(env):
    doc_id = pdf_document(env)
    ids = {r["field_id"]: r["extracted_field_id"] for r in env.repo.review_rows(REF)}
    env.review.review(ids["invoice_date"], FieldReviewIn.model_validate({"action": "confirm"}), EXAMINER)
    image = png_of(get(env, f"/docs/documents/{doc_id}/pages/1/image?dpi=72&draw=fields"))
    assert image.getpixel((217, 100)) == pageimage.STATUS_COLOURS["confirmed"]
    plain = png_of(get(env, f"/docs/documents/{doc_id}/pages/1/image?dpi=72"))
    assert plain.getpixel((217, 100)) == (255, 255, 255)                        # nothing is drawn unless asked for


# ---------------------------------------------------------------------------------------------- refusals
def test_an_infected_document_is_never_read_for_rendering(env):
    doc = env.pipeline.register(presentation_ref=REF, data=support.eicar_in_pdf(), content_type="application/pdf", declared_type="packing_list", language_hint=None, created_by_oid=None)
    env.pipeline.analyse(REF)
    reads: list[str] = []
    original = env.blobs.get
    env.blobs.get = lambda c, n: (reads.append(n), original(c, n))[1]
    r = get(env, f"/docs/documents/{doc['document_id']}/pages/1/image")
    assert r.status_code == 409 and r.json()["error"] == "DOCUMENT_QUARANTINED" and reads == []
    assert get(env, f"/docs/documents/{doc['document_id']}/pages/1/boxes").json()["error"] == "DOCUMENT_QUARANTINED"


def test_a_document_without_a_ready_layout_is_not_rendered(env):
    doc = env.pipeline.register(presentation_ref=REF, data=make_pdf(1), content_type="application/pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    r = get(env, f"/docs/documents/{doc['document_id']}/pages/1/image")
    assert r.status_code == 409 and r.json()["error"] == "LAYOUT_NOT_READY"


@pytest.mark.parametrize("path, status, code", [
    ("pages/3/image", 404, "PAGE_NOT_FOUND"), ("pages/0/image", 404, "PAGE_NOT_FOUND"), ("pages/1/image?dpi=500", 422, "BAD_DPI"), ("pages/1/image?dpi=10", 422, "BAD_DPI"),
    ("pages/1/image?draw=everything", 422, "BAD_DRAW"), ("pages/3/boxes", 404, "PAGE_NOT_FOUND"),
])
def test_bad_page_resolution_or_draw_mode_is_refused(env, path, status, code):
    doc_id = pdf_document(env)
    r = get(env, f"/docs/documents/{doc_id}/{path}")
    assert (r.status_code, r.json()["error"]) == (status, code)


def test_unknown_document_and_a_tampered_original(env):
    doc_id = pdf_document(env)
    assert get(env, "/docs/documents/00000000-0000-4000-8000-000000000000/pages/1/image").status_code == 404
    assert get(env, "/docs/documents/not-a-guid/pages/1/image").status_code == 404
    doc = env.repo.get_document(doc_id)
    env.blobs.data[("docs", doc.blob_name)] = make_pdf(1)                           # the stored bytes no longer hash to the recorded SHA-256
    r = get(env, f"/docs/documents/{doc_id}/pages/1/image")
    assert r.status_code == 409 and r.json()["error"] == "ORIGINAL_MISMATCH"


def test_an_unreadable_pdf_is_a_refusal_not_a_crash(env):
    junk = b"%PDF-1.4\nthis is not a pdf at all"
    doc = env.pipeline.register(presentation_ref=REF, data=junk, content_type="application/pdf", declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    env.pipeline.analyse(REF)
    r = get(env, f"/docs/documents/{doc['document_id']}/pages/1/image")
    assert r.status_code == 422 and r.json()["error"] == "UNREADABLE_PDF"


def test_only_the_workbench_reads_page_images(env):
    doc_id = pdf_document(env)
    for role in ("Svc.Workflow", "Svc.Adapters", "Svc.Apim"):
        assert get(env, f"/docs/documents/{doc_id}/pages/1/image", role).status_code == 403
        assert get(env, f"/docs/documents/{doc_id}/pages/1/boxes", role).status_code == 403
    assert env.client().get(f"/docs/documents/{doc_id}/pages/1/image").status_code == 401


# ---------------------------------------------------------------------------------------------- raster originals
def raster_document(env, data, content_type, width, height, pages=1):
    env.di.result = di_result(pages)
    for p in env.di.result["pages"]:
        p.update({"unit": "pixel", "width": width, "height": height})
    doc = env.pipeline.register(presentation_ref=REF, data=data, content_type=content_type, declared_type="commercial_invoice", language_hint=None, created_by_oid=None)
    env.pipeline.analyse(REF)
    return doc["document_id"]


def test_a_png_keeps_its_pixels_and_the_boxes_stay_in_pixels(env):
    doc_id = raster_document(env, make_png(200, 100), "image/png", 200, 100)
    env.extraction.save(REF, extraction(doc_id, [field("invoice_number", "code", "INV-1", bbox=[20.0, 10.0, 60.0, 30.0], page=1)]))
    r = get(env, f"/docs/documents/{doc_id}/pages/1/image?highlight={next(iter(env.repo.review_rows(REF)))['extracted_field_id']}")
    image = png_of(r)
    assert image.size == (200, 100) and image.getpixel((21, 20)) == pageimage.HIGHLIGHT
    boxes = get(env, f"/docs/documents/{doc_id}/pages/1/boxes").json()
    assert boxes["unit"] == "pixel" and boxes["fields"][0]["bbox_px"] == [20.0, 10.0, 60.0, 30.0]


def test_every_frame_of_a_multi_page_tiff_is_a_page(env):
    doc_id = raster_document(env, make_tiff(2, 120, 80), "image/tiff", 120, 80, pages=2)
    assert png_of(get(env, f"/docs/documents/{doc_id}/pages/1/image")).getpixel((5, 5)) == (255, 255, 255)
    assert png_of(get(env, f"/docs/documents/{doc_id}/pages/2/image")).getpixel((5, 5)) == (215, 255, 255)
    # the layout has two pages but the original has two frames: a third page is refused by the layout first
    assert get(env, f"/docs/documents/{doc_id}/pages/3/image").status_code == 404


def test_a_raster_page_larger_than_the_pixel_budget_is_refused(env, monkeypatch):
    doc_id = raster_document(env, make_png(200, 100), "image/png", 200, 100)
    monkeypatch.setattr(pageimage, "MAX_SOURCE_PIXELS", 1000)
    r = get(env, f"/docs/documents/{doc_id}/pages/1/image")
    assert r.status_code == 422 and r.json()["error"] == "IMAGE_TOO_LARGE"


def test_a_raster_that_does_not_decode_is_refused(env):
    junk = b"\x89PNG\r\n\x1a\n" + b"not really a png"
    doc_id = raster_document(env, junk, "image/png", 200, 100)
    r = get(env, f"/docs/documents/{doc_id}/pages/1/image")
    assert r.status_code == 422 and r.json()["error"] == "UNREADABLE_IMAGE"


def test_render_page_rejects_a_type_outside_the_allow_list():
    with pytest.raises(PageImageError) as e:
        render_page(b"x", "image/gif", 1, layout_unit="pixel", layout_width=10, layout_height=10, dpi=72)
    assert e.value.status == 415
