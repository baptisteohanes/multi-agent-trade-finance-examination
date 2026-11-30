"""Per-field review of extracted fields and the examination read.

Rules (plan Details section 13, S4; FR-002):

* The examiner reviews **every** field of **every** document, one request per field. The API has no bulk action and no confidence threshold that confirms a field; the
  threshold (``low_confidence_threshold``) only marks a field for highlighting on the review screen.
* The reviewer is the forwarded user token (role ``Examiner``), never a property of the request body. Each action appends a ``doc.field_review`` row (who, what, the
  SHA-256 of the value before, the new value of an edit) and sets the field's status; an edit changes the value the examination reads but keeps ``original_text`` as read.
* The gate: a presentation's review is complete only when every stored field has at least one review row, at least one field exists, and every document that can be
  processed has an accepted extraction. ``review_status`` reports it for the workflow (``fields_review_complete``) as ``{complete, total, reviewed, ...}`` (``total`` and ``reviewed``
  count fields; ``fields_total`` and ``fields_reviewed`` carry the same numbers).
* The lock: once the workflow accepted ``fields_review_complete`` (``wf.v_case_state.fields_locked = 1``) no review action is written (409 ``FIELDS_LOCKED``). The check runs before
  the request is validated and again in the transaction of the write; an unreadable view fails the request (closed), never lets a review through.
* The examination read (``examination_fields``, tool ``get_extracted_fields``) serves reviewed fields only; fields without a review row are never returned and are listed
  by ids in ``blocked_by_pending_fields``. A rejected field is served as not present (the examiner found the extraction wrong and gave no replacement).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from tfdemo_common.auth import UserIdentity
from tfdemo_common.redact import log_event

from .clamav import CLEAN
from .extraction import check_value
from .models import FieldReviewIn
from .pipeline import PipelineError, check_ref
from .repository import DocsRepository, FieldsLocked

_LOG = logging.getLogger("tfdemo.docs")
_GUID_LEN = 36
TOOL_STATUS_PRESENT = {"confirmed": "confirmed", "edited": "corrected"}


def _bbox(raw: Any) -> list[float]:
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [float(v) for v in value] if isinstance(value, list) and len(value) == 4 else []


def _confidence(raw: Any) -> float:
    return round(float(raw), 4) if raw is not None else 0.0


class ReviewService:
    def __init__(self, repo: DocsRepository, *, low_confidence_threshold: float = 0.85) -> None:
        self._repo = repo
        self._threshold = low_confidence_threshold

    # ------------------------------------------------------------------ review screen (Svc.Workbench)
    def review_fields(self, presentation_ref: str, document_id: str | None = None) -> dict[str, Any]:
        """Every stored field of the presentation (or of one document) with bounding box, confidence, reason codes and review state, for the review screen."""
        check_ref(presentation_ref)
        if document_id is not None:
            self._document_of(presentation_ref, document_id)
        extractions = self._repo.accepted_extractions(presentation_ref)
        docs: dict[str, dict[str, Any]] = {}
        for r in self._repo.review_rows(presentation_ref, document_id):
            doc = docs.setdefault(r["document_id"], {"document_id": r["document_id"], "document_type": (extractions.get(r["document_id"]) or {}).get("document_type", ""), "fields": []})
            present = bool(r["present"])
            conf = _confidence(r["confidence"])
            doc["fields"].append({
                "extracted_field_id": r["extracted_field_id"], "field_id": r["field_id"], "present": present, "value": r["value_text"] or "", "original_text": r["original_text"] or "",
                "translation": r["translation_text"] or "", "transliteration": r["transliteration"] or "", "page": int(r["page_number"] or 0), "bbox": _bbox(r["bbox_json"]),
                "confidence": conf, "low_confidence": present and conf < self._threshold, "reason_codes": r["reason_codes"] or "", "value_type": r["value_type"] or "",
                "currency": (r["currency"] or "").strip(), "unit": r["unit"] or "", "calendar": r["calendar"] or "", "review_status": r["review_status"],
                "reviewed_by_oid": str(r["reviewed_by_oid"]).lower() if r["reviewed_by_oid"] else None, "reviewed_at": str(r["reviewed_at"]) if r["reviewed_at"] else None,
                "review_count": int(r["review_count"]),
            })
        return {"presentation_ref": presentation_ref, "low_confidence_threshold": self._threshold, "fields_locked": self._repo.fields_locked(presentation_ref), "documents": list(docs.values())}

    def review_status(self, presentation_ref: str) -> dict[str, Any]:
        """The review gate (``fields_review_complete`` is allowed only when ``complete``)."""
        check_ref(presentation_ref)
        documents = self._repo.list_documents(presentation_ref)
        extractions = self._repo.accepted_extractions(presentation_ref)
        rows = self._repo.review_rows(presentation_ref)
        pending = [r for r in rows if int(r["review_count"]) == 0]
        by_status = {"pending": 0, "confirmed": 0, "edited": 0, "rejected": 0}
        for r in rows:
            if int(r["review_count"]) > 0:
                by_status[r["review_status"] if r["review_status"] in by_status else "pending"] += 1
        not_processed, awaiting = [], []
        for d in documents:
            if d.malware_status != CLEAN or d.prompt_shield_status in ("flagged", "error") or d.layout_status == "failed":
                not_processed.append(d.document_id)         # infected, unscanned-with-error, flagged or unreadable: the examiner handles it outside the field review
            elif d.document_id not in extractions:
                awaiting.append(d.document_id)
        complete = bool(rows) and not pending and not awaiting
        return {
            "presentation_ref": presentation_ref, "complete": complete, "total": len(rows), "reviewed": len(rows) - len(pending), "fields_locked": self._repo.fields_locked(presentation_ref),
            "documents_total": len(documents), "documents_extracted": len(extractions),
            "awaiting_extraction": awaiting, "not_processed": not_processed, "fields_total": len(rows), "fields_reviewed": len(rows) - len(pending), "fields_pending": len(pending),
            "by_status": by_status, "pending_fields": [{"document_id": r["document_id"], "field_id": r["field_id"], "extracted_field_id": r["extracted_field_id"]} for r in pending],
        }

    def _document_of(self, presentation_ref: str, document_id: str) -> Any:
        if len(document_id) != _GUID_LEN:
            raise PipelineError(404, "DOCUMENT_NOT_FOUND")
        doc = self._repo.get_document(document_id)
        if doc is None or doc.presentation_ref != presentation_ref:
            raise PipelineError(404, "DOCUMENT_NOT_FOUND")
        return doc

    # ------------------------------------------------------------------ the review action (forwarded Examiner)
    def review(self, extracted_field_id: str, body: FieldReviewIn, reviewer: UserIdentity | None) -> dict[str, Any]:
        if reviewer is None or not reviewer.oid:
            raise PipelineError(403, "REVIEWER_REQUIRED")
        if len(extracted_field_id) != _GUID_LEN:
            raise PipelineError(404, "FIELD_NOT_FOUND")
        row = self._repo.get_field(extracted_field_id)
        if row is None:
            raise PipelineError(404, "FIELD_NOT_FOUND")
        present = bool(row["present"])
        if self._repo.fields_locked(row["presentation_ref"]):
            raise PipelineError(409, "FIELDS_LOCKED", "the workflow accepted the review as complete; the examination input is frozen")
        if body.action != "edit" and any(v is not None for v in (body.value, body.currency, body.unit, body.calendar)):
            raise PipelineError(422, "VALUE_ONLY_FOR_EDIT")
        if body.action == "reject" and not present:
            raise PipelineError(422, "NOTHING_TO_REJECT", "an absent field is confirmed as absent or given a value")
        new_value = None
        if body.action == "edit":
            new_value = (body.value or "").strip()
            if not new_value:
                raise PipelineError(422, "VALUE_REQUIRED")
            if new_value == (row["value_text"] or "") and present:
                raise PipelineError(422, "NO_CHANGE", "the value is the extracted value: confirm it instead")
            probe = {"value": new_value, "currency": body.currency or (row["currency"] or "").strip(), "unit": body.unit or row["unit"] or "", "calendar": body.calendar or row["calendar"] or "none"}
            problems = check_value(row["field_id"], row["value_type"] or "text", probe)
            if problems:
                raise PipelineError(422, "INVALID_VALUE", "; ".join(f"{p['code']}" for p in problems))
        try:
            after = self._repo.apply_review(
                extracted_field_id, action=body.action, new_value=new_value, currency=body.currency, unit=body.unit, calendar=body.calendar,
                reviewer_oid=reviewer.oid, reviewer_upn=reviewer.upn or "", note=body.note,
            )
        except FieldsLocked:
            raise PipelineError(409, "FIELDS_LOCKED", "the workflow accepted the review as complete; the examination input is frozen") from None
        if after is None:
            raise PipelineError(404, "FIELD_NOT_FOUND")
        remaining = sum(1 for r in self._repo.review_rows(after["presentation_ref"]) if int(r["review_count"]) == 0)
        log_event(_LOG, logging.INFO, "field_reviewed", presentation_ref=after["presentation_ref"], document_id=after["document_id"], field_id=after["field_id"],
                  action=body.action, reviewer=reviewer.oid, remaining=remaining)
        return {
            "extracted_field_id": after["extracted_field_id"], "presentation_ref": after["presentation_ref"], "document_id": after["document_id"], "field_id": after["field_id"],
            "review_status": after["review_status"], "reviewed_at": str(after["reviewed_at"]), "fields_pending": remaining,
        }

    # ------------------------------------------------------------------ examination read (Svc.Adapters; tool get_extracted_fields)
    def examination_fields(self, presentation_ref: str, document_id: str | None) -> dict[str, Any]:
        """Reviewed fields only, in the shape of the tool. Fields without a review row are not returned: they are listed in ``blocked_by_pending_fields``."""
        check_ref(presentation_ref)
        if document_id:
            self._document_of(presentation_ref, document_id)
        extractions = self._repo.accepted_extractions(presentation_ref)
        rows = self._repo.review_rows(presentation_ref, document_id or None)
        docs: dict[str, dict[str, Any]] = {}
        blocked: list[dict[str, str]] = []
        for doc_id, ext in extractions.items():
            if not document_id or doc_id == document_id.lower():
                docs[doc_id] = {"document_id": doc_id, "document_type": ext["document_type"], "fields": []}
        for r in rows:
            if int(r["review_count"]) == 0:
                blocked.append({"document_id": r["document_id"], "field_id": r["field_id"]})
                continue
            doc = docs.setdefault(r["document_id"], {"document_id": r["document_id"], "document_type": "", "fields": []})
            doc["fields"].append(self._tool_field(r))
        return {"documents": list(docs.values()), "blocked_by_pending_fields": blocked}

    @staticmethod
    def _tool_field(r: dict[str, Any]) -> dict[str, Any]:
        present, status = bool(r["present"]), r["review_status"]
        conf = _confidence(r["confidence"])
        if status == "rejected" or not present and status != "edited":
            # rejected: the examiner found the extraction wrong and gave no replacement, so the examination sees an absent field; confirmed-absent is "accepted"
            tool_status = "accepted" if status == "confirmed" else "corrected"
            return {"field_id": r["field_id"], "present": False, "untrusted_value": "", "untrusted_original_text": "", "translation": "", "page": 0, "confidence": conf, "review_status": tool_status}
        return {
            "field_id": r["field_id"], "present": True, "untrusted_value": r["value_text"] or "", "untrusted_original_text": r["original_text"] or "", "translation": r["translation_text"] or "",
            "page": int(r["page_number"] or 0), "confidence": conf, "review_status": TOOL_STATUS_PRESENT.get(status, "corrected"),
        }
