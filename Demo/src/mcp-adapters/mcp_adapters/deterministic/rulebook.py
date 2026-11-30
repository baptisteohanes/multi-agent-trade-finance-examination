"""``search_rulebook`` and ``search_sharia_corpus``: search over the paraphrased corpus in ``tfs.rulebook_passage``.

* The snapshot is the one pinned in the step lease (``tf.step_lease.corpus_snapshot``); the model's arguments cannot select another. A lease without a pin is accepted only when the
  table holds exactly one snapshot (then that one is the pin); with several it is refused (``NO_CORPUS_SNAPSHOT``), so a search never answers from a corpus nobody chose.
* ``search_rulebook`` reads the ``rulebook`` corpus (UCP600, ISBP821, EUCP21, BANK_POLICY); ``search_sharia_corpus`` reads the ``sharia`` corpus (AAOIFI_SS8, AAOIFI_SS14,
  AAOIFI_OTHER, HSA, BANK_FATWA, BANK_POLICY). ``sources`` narrows to a subset of those; an empty ``sources`` means all.
* The passages are an original paraphrase written for the demo. The answer returns the paraphrase in ``text`` and labels every ``licence_ref`` "demo paraphrase": the tools'
  descriptions speak of licensed text, which this demo does not hold.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..backends import BackendRefused
from ..data import RULEBOOK_CODES, SHARIA_CODES, Passage, RulebookStore

MAX_QUERY = 300
TOP_MIN, TOP_MAX = 1, 8
DEMO_LABEL = "demo paraphrase"


def parse_sources(sources: str, allowed: frozenset[str]) -> frozenset[str]:
    wanted = {s.strip().upper() for s in sources.split(",") if s.strip()}
    if not wanted:
        return allowed
    unknown = wanted - allowed
    if unknown:
        raise BackendRefused(422, "UNKNOWN_SOURCE", path="sources", rule="enum")
    return frozenset(wanted)


def licence_label(licence_ref: Any) -> str:
    text = str(licence_ref or "").strip()
    return text if DEMO_LABEL in text.lower() else f"{DEMO_LABEL}: {text}" if text else DEMO_LABEL


def tool_passage(p: Mapping[str, Any]) -> dict[str, str]:
    return {"passage_id": str(p["passage_id"]), "source": str(p["code"]), "clause": str(p["clause"]), "title": str(p["title"]), "text": str(p["passage_text"]),
            "version": str(p["version_no"]), "licence_ref": licence_label(p["licence_ref"])}


def resolve_snapshot(pinned: str | None, store: RulebookStore) -> str:
    if pinned:
        return pinned
    available = store.snapshots()
    if len(available) == 1:
        return available[0]
    raise BackendRefused(409, "NO_CORPUS_SNAPSHOT")


def search(store: RulebookStore, *, pinned_snapshot: str | None, corpus: str, args: Mapping[str, Any]) -> dict[str, Any]:
    allowed = RULEBOOK_CODES if corpus == "rulebook" else SHARIA_CODES
    query = str(args["query"]).strip()
    if not query or len(query) > MAX_QUERY:
        raise BackendRefused(422, "BAD_QUERY", path="query", rule="minLength" if not query else "maxLength")
    top = int(args["top"])
    if not TOP_MIN <= top <= TOP_MAX:
        raise BackendRefused(422, "TOP_OUT_OF_RANGE", path="top", rule="minimum" if top < TOP_MIN else "maximum")
    sources = parse_sources(str(args["sources"]), allowed)
    snapshot = resolve_snapshot(pinned_snapshot, store)
    found: list[Passage] = store.search(snapshot, corpus, sources, query, top)
    return {"snapshot_id": snapshot, "passages": [tool_passage(p) for p in found]}
