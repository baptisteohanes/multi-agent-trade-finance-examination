"""Page images and bounding boxes for the workbench review screen (page images are rendered here with the bounding boxes preserved).

A page is rendered only for a document that is ``clean`` (malware scan) and whose layout is ready, from the original stored as ``docs/<sha256>`` after its SHA-256 has been
re-checked. ``boxes`` answers the page size in the layout's own unit, the size of the image in pixels and, per stored field of the page, its box in both. ``image`` can draw
the boxes (``draw=fields`` colours them by review status, ``highlight=<extracted_field_id>`` marks chosen fields); the stored boxes are never changed.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Sequence

from tfdemo_common.redact import log_event

from .blob import BlobNotFound, BlobStore
from .clamav import CLEAN
from .config import DocsConfig
from .pageimage import PageImageError, RenderedPage, clamp_dpi, page_size_from_layout, render_page, target_size, to_pixels
from .pipeline import PipelineError
from .repository import DocsRepository, DocumentRow
from .review import _bbox, _confidence

_LOG = logging.getLogger("tfdemo.docs")


class PageService:
    def __init__(self, repo: DocsRepository, blobs: BlobStore, config: DocsConfig) -> None:
        self._repo, self._blobs, self._cfg = repo, blobs, config

    def _ready_document(self, document_id: str, page: int) -> tuple[DocumentRow, dict[str, Any]]:
        if len(document_id) != 36:
            raise PipelineError(404, "DOCUMENT_NOT_FOUND")
        doc = self._repo.get_document(document_id)
        if doc is None:
            raise PipelineError(404, "DOCUMENT_NOT_FOUND")
        if doc.malware_status != CLEAN:
            raise PipelineError(409, "DOCUMENT_QUARANTINED", "this document is not rendered")
        if doc.layout_status not in ("ready", "cache_hit"):
            raise PipelineError(409, "LAYOUT_NOT_READY")
        pages = self._repo.get_layout_pages(doc.document_id, page, page)
        if page < 1 or not pages:
            raise PipelineError(404, "PAGE_NOT_FOUND")
        return doc, pages[0]

    def _page_fields(self, doc: DocumentRow, page: int) -> list[dict[str, Any]]:
        return [r for r in self._repo.review_rows(doc.presentation_ref, doc.document_id) if int(r["page_number"] or 0) == page and r["present"] and _bbox(r["bbox_json"])]

    def boxes(self, document_id: str, page: int, dpi: int | None) -> dict[str, Any]:
        try:
            dpi = clamp_dpi(dpi)
            doc, layout = self._ready_document(document_id, page)
            unit, width, height = page_size_from_layout(layout)
            w_px, h_px = target_size(unit, width, height, dpi)
        except PageImageError as exc:
            raise PipelineError(exc.status, exc.code, exc.detail) from None
        fields = []
        for r in self._page_fields(doc, page):
            box = _bbox(r["bbox_json"])
            fields.append({
                "extracted_field_id": r["extracted_field_id"], "field_id": r["field_id"], "bbox": box, "bbox_px": to_pixels(box, width, height, w_px, h_px),
                "confidence": _confidence(r["confidence"]), "review_status": r["review_status"],
            })
        return {"document_id": doc.document_id, "page": page, "unit": unit, "width": width, "height": height, "dpi": dpi, "image_width_px": w_px, "image_height_px": h_px, "fields": fields}

    def image(self, document_id: str, page: int, *, dpi: int | None, draw: str, highlight: Sequence[str]) -> tuple[RenderedPage, dict[str, Any]]:
        try:
            dpi = clamp_dpi(dpi)
            doc, layout = self._ready_document(document_id, page)
            unit, width, height = page_size_from_layout(layout)
            if draw not in ("none", "fields"):
                raise PageImageError(422, "BAD_DRAW")
            drawn: list[tuple[Sequence[float], str]] = []
            fields = self._page_fields(doc, page) if (draw == "fields" or highlight) else []
            wanted = {h.lower() for h in highlight}
            for r in fields:
                if r["extracted_field_id"] in wanted:
                    drawn.append((_bbox(r["bbox_json"]), "highlight"))
                elif draw == "fields":
                    drawn.append((_bbox(r["bbox_json"]), r["review_status"]))
            data = self._original(doc)
            rendered = render_page(data, doc.content_type, page, layout_unit=unit, layout_width=width, layout_height=height, dpi=dpi, boxes=drawn)
        except PageImageError as exc:
            raise PipelineError(exc.status, exc.code, exc.detail) from None
        log_event(_LOG, logging.INFO, "page_rendered", document_id=doc.document_id, page=page, dpi=dpi, boxes=len(drawn), width_px=rendered.width_px)
        meta = {"unit": unit, "width": width, "height": height, "dpi": dpi}
        return rendered, meta

    def _original(self, doc: DocumentRow) -> bytes:
        try:
            data = self._blobs.get(self._cfg.docs_container, doc.blob_name)
        except BlobNotFound:
            raise PageImageError(404, "ORIGINAL_NOT_FOUND") from None
        if hashlib.sha256(data).hexdigest() != doc.sha256:
            raise PageImageError(409, "ORIGINAL_MISMATCH", "the stored original does not match its SHA-256")
        return data
