"""Extraction store: ``save_extraction_result`` (part) and the deterministic field rules.

``save`` validates against ``fields-v1`` and stores the fields as submitted (nothing is edited). Per-field review rows, the review-status gate and the
examination read are the implementation and extend this module: the fields are stored with ``review_status = 'pending'`` and an own row per field, so no bulk path exists.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from typing import Any

from tfdemo_common.hashing import canonical_json
from tfdemo_common.redact import log_event

from .clamav import CLEAN
from .extraction import CatalogueError, CatalogueProvider, field_rules, validate_extraction
from .models import ExtractionIn
from .pipeline import PipelineError, check_ref
from .repository import DocsRepository

_LOG = logging.getLogger("tfdemo.docs")


class ExtractionService:
    def __init__(self, repo: DocsRepository, catalogues: CatalogueProvider) -> None:
        self._repo = repo
        self._catalogues = catalogues

    def save(self, presentation_ref: str, body: ExtractionIn) -> dict[str, Any]:
        check_ref(presentation_ref)
        doc = self._repo.get_document(body.document_id)
        if doc is None or doc.presentation_ref != presentation_ref:
            raise PipelineError(404, "DOCUMENT_NOT_FOUND")
        if doc.malware_status != CLEAN:
            raise PipelineError(409, "DOCUMENT_QUARANTINED", "this document is not processed")
        if doc.layout_status not in ("ready", "cache_hit"):
            raise PipelineError(409, "LAYOUT_NOT_READY")
        if self._repo.has_reviews(doc.document_id):
            raise PipelineError(409, "EXTRACTION_LOCKED", "a field of this document has been reviewed; it is no longer replaced")
        try:
            catalogue = self._catalogues.get(body.catalogue_version)
        except CatalogueError as exc:
            raise PipelineError(422, "UNKNOWN_CATALOGUE_VERSION", str(exc)) from None
        payload = body.model_dump()
        errors = validate_extraction(catalogue, payload, page_count=doc.page_count)
        slot = self._repo.slot_for(presentation_ref, body.step_id, agent_version=body.agent_version, catalogue_version=body.catalogue_version, run_id=body.run_id)
        accepted = not errors
        self._repo.save_document_extraction(
            extraction_id=slot, presentation_ref=presentation_ref, document_id=doc.document_id, document_type=body.document_type, detected_type=body.detected_type,
            accepted=accepted, payload_sha256=hashlib.sha256(canonical_json(payload["fields"])).hexdigest(), fields=payload["fields"], errors=errors, notes=body.notes,
        )
        log_event(_LOG, logging.INFO, "extraction_saved", presentation_ref=presentation_ref, document_id=doc.document_id, accepted=accepted, fields=len(body.fields), errors=len(errors))
        return {"saved": accepted, "extraction_result_id": slot if accepted else "", "validation_errors": errors}

    def extraction_saved(self, presentation_ref: str, document_id: str, extraction_result_id: str) -> bool:
        """``True`` only for an accepted extraction of this document in this presentation. Both identifiers are GUIDs (the columns are ``uniqueidentifier``): a value that is not one can never
        name a saved extraction, and handing it to SQL would fail the conversion as a 500 that the caller retries. It is refused as 422 ``BAD_ID`` naming the parameter instead."""
        check_ref(presentation_ref)
        for name, value in (("document_id", document_id), ("extraction_result_id", extraction_result_id)):
            try:
                uuid.UUID(value)
            except (ValueError, AttributeError, TypeError):
                raise PipelineError(422, "BAD_ID", f"{name} is not a GUID") from None
        return self._repo.extraction_saved(presentation_ref, document_id, extraction_result_id)

    def rules(self, presentation_ref: str) -> list[dict[str, str]]:
        check_ref(presentation_ref)
        return field_rules(self._repo.fields_of_presentation(presentation_ref))
