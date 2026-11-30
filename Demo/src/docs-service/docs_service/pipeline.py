"""The intake pipeline.

Order for every file: validate type and size, store the original, hash, malware scan, and only then Document Intelligence. In this service the
first four steps happen when a file is registered, and the layout (with the Prompt Shields check on its text) when the workflow calls ``analyse``:

    register  ->  type allow-list + size cap (headers, then bytes)  ->  SHA-256  ->  original stored as ``docs/<sha256>``  ->  ClamAV INSTREAM
    analyse   ->  only ``clean`` documents  ->  layout cache ``layout/<sha256>`` (hit: no Layout call)  ->  Document Intelligence on a miss
              ->  per-page rows  ->  Prompt Shields on the layout text

An infected or unscannable file is never read by Document Intelligence or any agent: the row says so, the blob carries the metadata ``quarantined=true``, and
no read path in this service serves its bytes. A flagged (Prompt Shields) document stays visible to the examiner and is not auto-processed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from tfdemo_common.redact import log_event

from . import limits
from .blob import BlobNotFound, BlobStore
from .clamav import CLEAN, ERROR, INFECTED, ClamdClient, ScanUnavailable
from .config import DocsConfig
from .layout import MAX_PAGES_PER_CALL, DocumentIntelligenceClient, LayoutError, dumps_cache, normalise_layout, page_text
from .limits import IntakeRefused
from .repository import DocsRepository, DocumentRow
from .shields import PromptShieldsClient

_LOG = logging.getLogger("tfdemo.docs")
_REF = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_BLOB_NAME = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/-]{0,199}$")
_DECLARED = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_LANG = re.compile(r"^[A-Za-z]{2,8}(-[A-Za-z0-9]{1,8})?$")
_EXT_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".tif": "image/tiff", ".tiff": "image/tiff"}
SHIELD_TO_TOOL = {"clean": "clean", "flagged": "attack_detected", "pending": "pending", "error": "pending"}


class PipelineError(Exception):
    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(code if not detail else f"{code}: {detail}")
        self.status, self.code, self.detail = status, code, detail


def check_ref(ref: str) -> str:
    if not _REF.match(ref or ""):
        raise PipelineError(422, "BAD_PRESENTATION_REF", "1 to 32 letters, digits, dots, dashes or underscores")
    return ref


def check_declared_type(value: str) -> str:
    if not _DECLARED.match(value or ""):
        raise PipelineError(422, "BAD_DECLARED_TYPE", "a catalogue document type such as commercial_invoice")
    return value


@dataclass
class DocumentOutcome:
    document_id: str
    declared_type: str
    sha256: str
    page_count: int | None
    malware: str
    prompt_shields: str
    layout: str
    cache_hit: bool = False
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id, "declared_type": self.declared_type, "sha256": self.sha256, "page_count": self.page_count,
            "malware_scan": self.malware, "prompt_shields": self.prompt_shields, "layout_status": self.layout, "layout_cache_hit": self.cache_hit, "note": self.note,
        }


@dataclass
class AnalyseResult:
    presentation_ref: str
    documents: list[DocumentOutcome] = field(default_factory=list)

    @property
    def to_examiner(self) -> list[str]:
        """Documents that are not auto-processed: infected or unscannable, Prompt Shields flagged or errored, layout failed."""
        return [d.document_id for d in self.documents if d.malware != CLEAN or d.prompt_shields in ("flagged", "error") or d.layout == "failed"]

    @property
    def complete(self) -> bool:
        return bool(self.documents) and not self.to_examiner and all(d.layout in ("ready", "cache_hit") and d.prompt_shields == "clean" for d in self.documents)

    def as_dict(self) -> dict[str, Any]:
        return {"presentation_ref": self.presentation_ref, "complete": self.complete, "route_to_examiner": self.to_examiner, "documents": [d.as_dict() for d in self.documents]}


class IntakePipeline:
    def __init__(
        self,
        repo: DocsRepository,
        blobs: BlobStore,
        clam: ClamdClient,
        di: DocumentIntelligenceClient,
        shields: PromptShieldsClient,
        config: DocsConfig,
        *,
        max_workers: int = 5,
    ) -> None:
        self._repo, self._blobs, self._clam, self._di, self._shields, self._cfg = repo, blobs, clam, di, shields, config
        self._max_workers = max_workers

    # ------------------------------------------------------------------ register (validate, store, hash, scan)
    def register(
        self, *, presentation_ref: str, data: bytes, content_type: str, declared_type: str, language_hint: str | None, created_by_oid: str | None, intake_source: str = "upload",
    ) -> dict[str, Any]:
        check_ref(presentation_ref)
        check_declared_type(declared_type)
        if language_hint is not None and not _LANG.match(language_hint):
            raise PipelineError(422, "BAD_LANGUAGE_HINT")
        try:
            checked = limits.check_content(data, limits.normalise_content_type(content_type), self._cfg.max_upload_bytes)
        except IntakeRefused as exc:
            raise PipelineError(exc.status, exc.code, exc.detail) from None
        sha = hashlib.sha256(data).hexdigest()
        name = sha
        row, created = self._repo.insert_document(
            presentation_ref=presentation_ref, sha256=sha, blob_name=name, declared_type=declared_type, language_hint=language_hint, content_type=checked.content_type,
            size_bytes=checked.size_bytes, intake_source=intake_source, created_by_oid=created_by_oid, container=self._cfg.docs_container,
        )
        if not self._blobs.exists(self._cfg.docs_container, name):
            self._blobs.put(self._cfg.docs_container, name, data, content_type=checked.content_type, metadata={"sha256": sha, "scan": "pending"})
        if created or row.malware_status in ("pending", "error"):
            row = self._scan(row, data)
        log_event(_LOG, logging.INFO, "document_registered", presentation_ref=presentation_ref, document_id=row.document_id, malware=row.malware_status, created=created, size_bytes=row.size_bytes)
        if row.malware_status == ERROR:
            raise PipelineError(503, "SCAN_UNAVAILABLE", "the malware scan could not be completed; the document is not processed")
        return {
            "document_id": row.document_id, "sha256": row.sha256, "declared_type": row.declared_type, "content_type": row.content_type, "size_bytes": row.size_bytes,
            "malware_scan": row.malware_status, "quarantined": row.malware_status == INFECTED, "created": created,
        }

    def register_from_pack(self, *, presentation_ref: str, blob_name: str, declared_type: str, language_hint: str | None, created_by_oid: str | None) -> dict[str, Any]:
        """Register-from-pack intake (interfaces 10.2, Q9): read ``scenario-packs`` (read only) and run the same pipeline. Intake is never bypassed."""
        if not _BLOB_NAME.match(blob_name or "") or ".." in blob_name:
            raise PipelineError(422, "BAD_BLOB_NAME")
        ext = "." + blob_name.rsplit(".", 1)[-1].lower() if "." in blob_name else ""
        if ext not in _EXT_TYPES:
            raise PipelineError(415, "UNSUPPORTED_TYPE", "allowed: PDF, PNG, JPEG, TIFF")
        try:
            size = self._blobs.size(self._cfg.pack_container, blob_name)
            if size > self._cfg.max_upload_bytes:
                raise PipelineError(413, "TOO_LARGE", f"limit {self._cfg.max_upload_bytes} bytes")
            data = self._blobs.get(self._cfg.pack_container, blob_name)
        except BlobNotFound:
            raise PipelineError(404, "PACK_FILE_NOT_FOUND") from None
        return self.register(presentation_ref=presentation_ref, data=data, content_type=_EXT_TYPES[ext], declared_type=declared_type, language_hint=language_hint,
                             created_by_oid=created_by_oid, intake_source="scenario-pack")

    def _scan(self, row: DocumentRow, data: bytes) -> DocumentRow:
        try:
            result = self._clam.scan(data)
        except ScanUnavailable:
            self._repo.record_scan(row.document_id, ERROR, None)
            return self._repo.get_document(row.document_id) or row
        self._repo.record_scan(row.document_id, result.status, result.signature)
        if result.status == INFECTED:
            self._blobs.set_metadata(self._cfg.docs_container, row.blob_name, {"sha256": row.sha256, "scan": "infected", "quarantined": "true"})
        elif result.status == CLEAN:
            self._blobs.set_metadata(self._cfg.docs_container, row.blob_name, {"sha256": row.sha256, "scan": "clean"})
        return self._repo.get_document(row.document_id) or row

    # ------------------------------------------------------------------ analyse (layout, cache, Prompt Shields)
    def analyse(self, presentation_ref: str) -> AnalyseResult:
        check_ref(presentation_ref)
        docs = self._repo.list_documents(presentation_ref)
        result = AnalyseResult(presentation_ref)
        if not docs:
            return result
        with ThreadPoolExecutor(max_workers=min(self._max_workers, len(docs))) as pool:
            result.documents = list(pool.map(self._analyse_one, docs))
        return result

    def _analyse_one(self, doc: DocumentRow) -> DocumentOutcome:
        out = DocumentOutcome(doc.document_id, doc.declared_type, doc.sha256, doc.page_count, doc.malware_status, doc.prompt_shield_status, doc.layout_status)
        if doc.malware_status != CLEAN:
            out.note = "not scanned clean: not read by any parser"
            return out                                      # infected, error or pending: never parsed, never sent to an agent
        try:
            if not (doc.layout_status in ("ready", "cache_hit") and self._repo.layout_page_count(doc.document_id) > 0):
                pages, hit = self._layout_pages(doc)
                self._repo.replace_layout_pages(doc.document_id, doc.sha256, pages)
                out.layout, out.cache_hit, out.page_count = ("cache_hit" if hit else "ready"), hit, len(pages)
                self._repo.record_layout(doc.document_id, status=out.layout, page_count=len(pages))
            else:
                pages = self._repo.get_layout_pages(doc.document_id, 1, 10_000)
        except LayoutError as exc:
            out.layout, out.note = "failed", str(exc)[:200]
            self._repo.record_layout(doc.document_id, status="failed", page_count=None, error=out.note)
            log_event(_LOG, logging.WARNING, "layout_failed", document_id=doc.document_id, reason=out.note)
            return out
        if doc.prompt_shield_status in ("pending", "error"):       # clean and flagged are final; a pending or errored check is (re)run
            text = "\n".join(page_text(p) for p in pages)
            shield = self._shields.check_document_text(text)
            self._repo.record_shield(doc.document_id, shield.status, shield.detail or None)
            out.prompt_shields = shield.status
            out.note = shield.detail if shield.status != "clean" else out.note
        return out

    def _layout_pages(self, doc: DocumentRow) -> tuple[list[dict[str, Any]], bool]:
        """Pages from the layout cache (hit) or Document Intelligence (miss). The cache is named by the SHA-256 of the source file."""
        cache = self._cfg.layout_container
        if self._blobs.exists(cache, doc.sha256):
            try:
                cached = json.loads(self._blobs.get(cache, doc.sha256))
                return normalise_layout(cached), True
            except (ValueError, LayoutError, BlobNotFound):
                pass                                          # unreadable cache entry: recompute and overwrite
        original = self._blobs.get(self._cfg.docs_container, doc.blob_name)
        if hashlib.sha256(original).hexdigest() != doc.sha256:
            raise LayoutError("stored original does not match its SHA-256")
        analyze_result = self._di.analyse_layout(original, doc.content_type)
        pages = normalise_layout(analyze_result)
        self._blobs.put(cache, doc.sha256, dumps_cache(analyze_result), content_type="application/json", metadata={"source": "documentintelligence"}, overwrite=True)
        return pages, False

    # ------------------------------------------------------------------ reads for the adapters
    def documents_for_tool(self, presentation_ref: str) -> list[dict[str, Any]]:
        """``get_presentation_documents``: intake results per document (no text)."""
        check_ref(presentation_ref)
        out = []
        for d in self._repo.list_documents(presentation_ref):
            out.append({
                "document_id": d.document_id, "declared_type": d.declared_type, "language_hint": d.language_hint or "", "page_count": d.page_count or 0, "sha256": d.sha256,
                "malware_scan": d.malware_status if d.malware_status in ("clean", "infected") else "pending",
                "prompt_shields": SHIELD_TO_TOOL.get(d.prompt_shield_status, "pending"),
            })
        return out

    def layout_for_tool(self, presentation_ref: str, document_id: str, page_from: int, page_to: int) -> dict[str, Any]:
        """``get_layout_result``: at most five pages per call; only for a clean, analysed document of this presentation."""
        check_ref(presentation_ref)
        if page_from < 1 or page_to < page_from or page_to - page_from + 1 > MAX_PAGES_PER_CALL:
            raise PipelineError(422, "BAD_PAGE_RANGE", f"page_from >= 1 and at most {MAX_PAGES_PER_CALL} pages per call")
        doc = self._repo.get_document(document_id)
        if doc is None or doc.presentation_ref != presentation_ref:
            raise PipelineError(404, "DOCUMENT_NOT_FOUND")
        if doc.malware_status != CLEAN:
            raise PipelineError(409, "DOCUMENT_QUARANTINED", "this document is not served to any parser or agent")
        if doc.layout_status not in ("ready", "cache_hit"):
            raise PipelineError(409, "LAYOUT_NOT_READY")
        pages = self._repo.get_layout_pages(doc.document_id, page_from, page_to)
        return {"document_id": doc.document_id, "pages": pages}
