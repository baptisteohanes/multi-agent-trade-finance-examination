"""``check_citations``: the deterministic citation checker (BR-15, FR-EXM-04).

For each draft finding it checks, against the rulebook snapshot pinned for the step and the documents of the presentation:

| Code | Meaning |
|---|---|
| ``CLAUSE_NOT_IN_SNAPSHOT`` | no passage of the snapshot has the cited source code and clause |
| ``PASSAGE_CLAUSE_MISMATCH`` | the clause exists, but not under the cited ``passage_id`` (or the passage belongs to another source) |
| ``DOCUMENT_NOT_IN_PRESENTATION`` | an evidence item names a document that is not one of this presentation's documents |
| ``QUOTE_NOT_FOUND`` | an evidence quote does not appear in the text of the document it names (layout text and reviewed field values); an empty quote (an absence) is not checked |
| ``MISSING_UCP`` / ``MISSING_ISBP`` | the finding carries no UCP 600 citation / no ISBP 821 citation (the examination agent needs both for every finding) |

A quote matches when it appears in the document text after Unicode compatibility folding, removal of bidi and zero-width marks, case folding and whitespace
collapsing; digits and scripts are NOT converted (a quote keeps the digits as printed). Details never repeat the quoted text. Nothing is edited: a failed finding is returned
to the agent as it is.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Iterable, Mapping, Sequence

_CONTROLS = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff\u00ad"))
_SPACE = re.compile(r"\s+")


def fold(text: str) -> str:
    """The comparison form of a text: see the module docstring."""
    return _SPACE.sub(" ", unicodedata.normalize("NFKC", text).translate(_CONTROLS).casefold()).strip()


def _clause_key(text: str) -> str:
    return _SPACE.sub(" ", text.strip()).casefold()


def check(
    findings: Sequence[Mapping[str, Any]],
    passages: Sequence[Mapping[str, Any]],
    document_ids: Iterable[str],
    text_of: Callable[[str], str],
) -> dict[str, Any]:
    """``passages``: every passage of the pinned snapshot with its ``code``; ``text_of(document_id)``: the folded text of a presentation document (called at most once per document by the caller's cache)."""
    by_id = {str(p["passage_id"]): p for p in passages}
    by_clause: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for p in passages:
        by_clause.setdefault((p["code"], _clause_key(str(p["clause"]))), []).append(p)
    known_docs = {d.lower() for d in document_ids}
    results = []
    for finding in findings:
        errors: list[dict[str, str]] = []
        cited_sources = set()
        for n, c in enumerate(finding["citations"], 1):
            cited_sources.add(c["source"])
            candidates = by_clause.get((c["source"], _clause_key(c["clause"])), [])
            if not candidates:
                errors.append({"code": "CLAUSE_NOT_IN_SNAPSHOT", "detail": f"citation {n}: {c['source']} clause {c['clause'][:60]!r} is not in the pinned snapshot"})
                continue
            passage = by_id.get(c["passage_id"])
            if passage is None or passage not in candidates:
                errors.append({"code": "PASSAGE_CLAUSE_MISMATCH", "detail": f"citation {n}: passage {c['passage_id'][:40]!r} is not the passage of that clause"})
        for n, e in enumerate(finding["evidence"], 1):
            doc = str(e["document_id"]).lower()
            if doc not in known_docs:
                errors.append({"code": "DOCUMENT_NOT_IN_PRESENTATION", "detail": f"evidence {n}: the document is not one of this presentation's documents"})
                continue
            quote = fold(e["quote"])
            if quote and quote not in text_of(doc):
                errors.append({"code": "QUOTE_NOT_FOUND", "detail": f"evidence {n}: the quote does not appear in the extracted text of document {doc[:8]}"})
        if "UCP600" not in cited_sources:
            errors.append({"code": "MISSING_UCP", "detail": "the finding has no UCP 600 citation"})
        if "ISBP821" not in cited_sources:
            errors.append({"code": "MISSING_ISBP", "detail": "the finding has no ISBP 821 citation"})
        results.append({"finding_id": finding["finding_id"], "valid": not errors, "errors": errors})
    return {"results": results}
