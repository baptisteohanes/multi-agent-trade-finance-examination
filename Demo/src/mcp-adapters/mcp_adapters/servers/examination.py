"""``mcp-tf-examination``: ``get_credit_terms``, ``get_extracted_fields``, ``search_rulebook``, ``check_citations`` (interfaces 9).

Backends: ``sim-trade-finance`` (the credit, resolved from the presentation), ``docs-service`` (reviewed fields only, layout text for the citation check), the rulebook module
over ``tfs.rulebook_passage`` and the citation checker (``deterministic/``)."""

from __future__ import annotations

import logging
from typing import Any

from tfdemo_common.redact import log_event

from ..backends import BackendRefused, DocsClient, TradeFinanceClient
from ..data import PresentationDirectory, RulebookStore
from ..deterministic import citations, rulebook
from .base import ServerModule, ToolCall

SERVER = "mcp-tf-examination"
PAGES_PER_CALL = 5
_LOG = logging.getLogger("tfdemo.adapters")


class DocumentText:
    """The text of the documents of one presentation, read through docs-service once per call: layout lines and table cells plus the reviewed field values (what ``get_extracted_fields`` serves)."""

    def __init__(self, docs: DocsClient, presentation_ref: str) -> None:
        self._docs, self._ref = docs, presentation_ref
        self._listing: dict[str, int] | None = None
        self._text: dict[str, str] = {}

    def documents(self) -> dict[str, int]:
        """``document_id -> page count`` of the presentation."""
        if self._listing is None:
            found = self._docs.documents(self._ref)["documents"]
            self._listing = {str(d["document_id"]).lower(): int(d.get("page_count") or 0) for d in found}
        return self._listing

    def text_of(self, document_id: str) -> str:
        doc = document_id.lower()
        if doc not in self._text:
            parts: list[str] = []
            try:
                pages = max(self.documents().get(doc, 0), 1)
                for start in range(1, pages + 1, PAGES_PER_CALL):
                    for page in self._docs.layout(self._ref, doc, start, min(start + PAGES_PER_CALL - 1, pages)).get("pages", []):
                        parts.extend(str(ln.get("untrusted_text", "")) for ln in page.get("lines", []))
                        for table in page.get("tables", []):
                            parts.extend(str(c.get("untrusted_text", "")) for c in table.get("untrusted_cells", []))
                for d in self._docs.fields(self._ref, doc).get("documents", []):
                    for f in d.get("fields", []):
                        parts.extend(str(f.get(k, "")) for k in ("untrusted_value", "untrusted_original_text", "translation"))
            except BackendRefused as exc:               # a quarantined or not yet analysed document has no readable text: no quote can be found in it
                log_event(_LOG, logging.WARNING, "citation_text_unavailable", code=exc.code)
            self._text[doc] = citations.fold("\n".join(p for p in parts if p))
        return self._text[doc]


def build(*, tf: TradeFinanceClient, docs: DocsClient, directory: PresentationDirectory, rulebook_store: RulebookStore) -> ServerModule:
    def get_credit_terms(call: ToolCall) -> dict[str, Any]:
        credit_ref = directory.credit_ref(call.args["presentation_ref"])
        return call.shape(tf.credit(credit_ref))

    def get_extracted_fields(call: ToolCall) -> dict[str, Any]:
        return call.shape(docs.fields(call.args["presentation_ref"], call.args["document_id"]))

    def search_rulebook(call: ToolCall) -> dict[str, Any]:
        return rulebook.search(rulebook_store, pinned_snapshot=call.lease.corpus_snapshot, corpus="rulebook", args=call.args)

    def check_citations(call: ToolCall) -> dict[str, Any]:
        snapshot = rulebook.resolve_snapshot(call.lease.corpus_snapshot, rulebook_store)
        text = DocumentText(docs, call.args["presentation_ref"])
        result = citations.check(call.args["findings"], rulebook_store.passages(snapshot), text.documents().keys(), text.text_of)
        return call.shape(result)

    return ServerModule(SERVER, {"get_credit_terms": get_credit_terms, "get_extracted_fields": get_extracted_fields, "search_rulebook": search_rulebook, "check_citations": check_citations})
