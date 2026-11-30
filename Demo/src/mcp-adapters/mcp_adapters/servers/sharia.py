"""``mcp-tf-sharia``: ``get_transaction_events``, ``get_contract_terms``, ``check_murabaha_sequence``, ``search_sharia_corpus``, ``get_goods_classification`` (interfaces 9).

Backends: ``sim-trade-finance`` (events and contract terms of the Murabaha linked to the presentation's credit), the sequence rules (``tfs.murabaha_rule``, evaluated in
``deterministic/murabaha.py``), the rulebook module (``sharia`` corpus), ``sim-screening`` (the stored goods classification) and ``docs-service`` (the supporting documents of the events).

``get_contract_terms`` is assembled from the recorded events and the contract's terms: each recorded promise, purchase, agency appointment and Murabaha sale is one entry with its
date, and the terms of the contract are attached to the entry they belong to (``agency`` to the agency, ``supplier_relationship`` to the purchase, every other term to the sale).

The evidence of an event (A29, unit gpt6sol-fix2-agents-dev). The simulator records an event's evidence only when the scenario defines it, and the scenario packs do not: the supporting document of each recorded
event exists only once the presentation is registered (its id is assigned then). Every such document prints its reference on page 1 as ``Ref: <contract id>/<event type>`` (for example
``MUR-26-0031/PROMISE``), so ``EventEvidence`` finds it by that printed reference and fills the empty ``evidence`` of the event with its document id and page. Nothing is guessed: an event
with no registered supporting document keeps an empty list, and an event the simulator already holds evidence for keeps it. ``check_murabaha_sequence`` reads the events as recorded.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping

from tfdemo_common.redact import log_event

from ..backends import BackendRefused, DocsClient, TradeFinanceClient, ScreeningClient
from ..data import PresentationDirectory, RuleStore, RulebookStore
from ..deterministic import murabaha, rulebook
from .base import ServerModule, ToolCall

SERVER = "mcp-tf-sharia"
EVENT_CONTRACT = {"PROMISE": "promise", "PURCHASE": "purchase", "AGENCY_APPOINTMENT": "agency", "SALE": "murabaha_sale"}
_CONTRACT_ORDER = ("promise", "purchase", "agency", "murabaha_sale")
_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
_LOG = logging.getLogger("tfdemo.adapters")
EVIDENCE_DOCUMENT_TYPE = "other"            # the Murabaha supporting documents are registered with the declared type `other`
EVIDENCE_MAX_DOCUMENTS = 12                 # at most this many `other` documents are read (page 1 each) to find the supporting documents


class EventEvidence:
    """The supporting documents of the events of one Murabaha, found through docs-service by the reference printed on page 1 (``<contract id>/<event type>``). Read once per tool call."""

    def __init__(self, docs: DocsClient, presentation_ref: str, contract_id: str) -> None:
        self._docs, self._ref = docs, presentation_ref
        self._pattern = re.compile(re.escape(contract_id) + r"\s*/\s*([A-Za-z_]+)", re.I)
        self._found: dict[str, dict[str, Any]] | None = None

    def _scan(self) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        listing = self._docs.documents(self._ref).get("documents", [])
        candidates = sorted((str(d["document_id"]) for d in listing if str(d.get("declared_type", "")) == EVIDENCE_DOCUMENT_TYPE))[:EVIDENCE_MAX_DOCUMENTS]
        for document_id in candidates:
            try:
                pages = self._docs.layout(self._ref, document_id, 1, 1).get("pages", [])
            except BackendRefused as exc:               # quarantined or not yet analysed: it cannot be cited
                log_event(_LOG, logging.WARNING, "event_evidence_unreadable", code=exc.code)
                continue
            for page in pages:
                texts = [str(ln.get("untrusted_text", "")) for ln in page.get("lines", [])]
                for text in texts:
                    hit = self._pattern.search(text)
                    if hit:
                        found.setdefault(hit.group(1).upper(), {"document_id": document_id, "page": int(page.get("page", 1)), "untrusted_description": text.strip()[:200]})
        return found

    def of(self, event_type: str) -> list[dict[str, Any]]:
        if self._found is None:
            self._found = self._scan()
        hit = self._found.get(str(event_type).upper())
        return [dict(hit)] if hit else []


def with_evidence(answer: Mapping[str, Any], evidence: EventEvidence) -> dict[str, Any]:
    """The events answer with the evidence of every event that has none (and a supporting document registered) filled in. docs-service is not called when no event needs it."""
    events = [dict(e) for e in answer.get("events", [])]
    if not any(not e.get("evidence") for e in events):
        return {**answer, "events": events}
    for e in events:
        if not e.get("evidence"):
            e["evidence"] = evidence.of(str(e.get("type", "")))
    return {**answer, "events": events}


def amount_text(value: Any) -> str:
    """The number in an amount text (``AED 12,345.67`` is ``12345.67``); ``""`` when there is none."""
    found = _NUMBER.search(str(value or ""))
    return found.group().replace(",", "") if found else ""


def term_owner(clause: str) -> str:
    key = clause.strip().lower()
    return "agency" if key == "agency" else ("purchase" if key == "supplier_relationship" else "murabaha_sale")


def _murabaha_contract(tf: TradeFinanceClient, credit_ref: str) -> tuple[Mapping[str, Any] | None, Mapping[str, Any]]:
    """The Murabaha contract of a credit (the first by id when there are several) and the answer it came in (which carries ``qualifying_clause_present``)."""
    answer = tf.contracts(credit_ref)
    found = sorted((c for c in answer.get("contracts", []) if str(c.get("contract_type", "murabaha")) == "murabaha"), key=lambda c: str(c["contract_id"]))
    return (found[0] if found else None), answer


def build_contract_terms(answer: Mapping[str, Any], contract: Mapping[str, Any] | None, events: Mapping[str, Any] | None) -> dict[str, Any]:
    """The ``get_contract_terms`` answer from the simulator's contract and event answers."""
    terms_by_clause = {str(t["clause"]): str(t["untrusted_text"]) for t in (contract or {}).get("terms", [])}
    entries = []
    for e in sorted((events or {}).get("events", []), key=lambda e: (str(e["date"]), str(e["event_id"]))):
        kind = EVENT_CONTRACT.get(str(e["type"]))
        if kind is None:
            continue
        evidence = e.get("evidence") or []
        entries.append({
            "contract_type": kind, "date": str(e["date"])[:10], "document_id": str(evidence[0]["document_id"]) if evidence else "",
            "untrusted_terms": [{"clause": c, "untrusted_text": t} for c, t in terms_by_clause.items() if term_owner(c) == kind],
        })
    entries.sort(key=lambda x: (x["date"], _CONTRACT_ORDER.index(x["contract_type"])))
    figures = (contract or {}).get("sale_figures") or {}

    def figure(value: Any) -> str:
        """The amount of one ``sale_figures`` entry (the simulator fills them from the dataset term text, e.g. ``USD 2,760.00``); an empty entry stays empty: no guess from the terms."""
        return amount_text(value)

    return {
        "contracts": entries,
        "sale_figures": {
            "cost": figure(figures.get("cost") or (contract or {}).get("cost_price")), "profit": figure(figures.get("profit")),
            "sale_price": figure(figures.get("sale_price")), "currency": str((contract or {}).get("currency") or "").strip(),
        },
        "qualifying_clause_present": bool(answer.get("qualifying_clause_present")),
    }


def build(*, tf: TradeFinanceClient, scr: ScreeningClient, docs: DocsClient, directory: PresentationDirectory, rules: RuleStore, rulebook_store: RulebookStore) -> ServerModule:
    def _events(ref: str, *, evidence: bool = False) -> dict[str, Any]:
        credit_ref = directory.credit_ref(ref)
        contract, _ = _murabaha_contract(tf, credit_ref)
        if contract is None:
            return {"murabaha_ref": "", "events": []}
        contract_id = str(contract["contract_id"])
        answer = tf.events(contract_id)
        return with_evidence(answer, EventEvidence(docs, ref, contract_id)) if evidence else answer

    def get_transaction_events(call: ToolCall) -> dict[str, Any]:
        return call.shape(_events(call.args["presentation_ref"], evidence=True))

    def get_contract_terms(call: ToolCall) -> dict[str, Any]:
        ref = call.args["presentation_ref"]
        credit_ref = directory.credit_ref(ref)
        contract, answer = _murabaha_contract(tf, credit_ref)
        events = None
        if contract is not None:
            contract_id = str(contract["contract_id"])
            events = with_evidence(tf.events(contract_id), EventEvidence(docs, ref, contract_id))
        return call.shape(build_contract_terms(answer, contract, events))

    def check_murabaha_sequence(call: ToolCall) -> dict[str, Any]:
        events = _events(call.args["presentation_ref"])["events"]
        return call.shape(murabaha.evaluate(rules.murabaha_rules(), events))

    def search_sharia_corpus(call: ToolCall) -> dict[str, Any]:
        return rulebook.search(rulebook_store, pinned_snapshot=call.lease.corpus_snapshot, corpus="sharia", args=call.args)

    def get_goods_classification(call: ToolCall) -> dict[str, Any]:
        return call.shape(scr.goods(call.args["presentation_ref"]))

    return ServerModule(SERVER, {
        "get_transaction_events": get_transaction_events, "get_contract_terms": get_contract_terms, "check_murabaha_sequence": check_murabaha_sequence,
        "search_sharia_corpus": search_sharia_corpus, "get_goods_classification": get_goods_classification,
    })
