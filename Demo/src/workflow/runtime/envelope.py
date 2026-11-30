"""Request envelopes of the agent steps, built from stored data only (never from ``input.example.json``).

The extraction envelope lists the documents that docs-service has analysed and that are processable (malware scan clean, layout ready, Prompt Shields clean). Documents
that were quarantined or flagged are routed to the examiner and are not part of the envelope: no agent is told they exist beyond the intake status that
``get_presentation_documents`` reports. The envelope carries references and types only, no document text.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

ENVELOPE_VERSION = "tf-envelope/1.0"
FIELD_CATALOGUE_VERSION = "fields-v1"
EXTRACTION_THRESHOLDS_REF = "thr-ext-v1"


def step_id_for(prefix: str, attempt: int = 1) -> str:
    """Deterministic step id (the orchestrator replays): ``STEP-EXT-01``. A correction turn is a new step id."""
    return f"STEP-{prefix}-{attempt:02d}"


def processable(documents: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [d for d in documents if d["malware_scan"] == "clean" and d["layout_status"] in ("ready", "cache_hit") and d["prompt_shields"] == "clean"]


def extraction_envelope(presentation_ref: str, step_id: str, documents: Iterable[Mapping[str, Any]], *, agent_version_expected: str = "", correction: Mapping[str, Any] | None = None) -> dict[str, Any]:
    docs = [{"document_id": d["document_id"], "declared_type": d["declared_type"]} for d in processable(documents)]
    if not docs:
        raise ValueError("no processable document: the step is not started")
    envelope: dict[str, Any] = {
        "envelope_version": ENVELOPE_VERSION, "task": "extract_presentation", "presentation_ref": presentation_ref, "step_id": step_id,
        "catalogue_version": FIELD_CATALOGUE_VERSION, "confidence_thresholds_ref": EXTRACTION_THRESHOLDS_REF, "documents": docs,
    }
    if correction is not None:                                         # the one correction turn of the step (HP-2): the documents the post-check found unsaved
        envelope["correction"] = dict(correction)
    if agent_version_expected:
        envelope["agent_version_expected"] = agent_version_expected
    return envelope


# ------------------------------------------------------------------------------------------------ the other agents: built from stored data, never from ``input.example.json``
CHECKLIST_VERSION = "chk-ucp-v1"
MEMO_TEMPLATE_VERSION = "memo-v1"
CHECKLIST_ITEMS: tuple[dict[str, Any], ...] = (
    {"item_id": "C-01", "title": "Every document required by 46A presented, in the originals and copies required", "applies_to": ["all"]},
    {"item_id": "C-02", "title": "Invoice issuer, addressee, currency and goods description", "applies_to": ["commercial_invoice"]},
    {"item_id": "C-03", "title": "Bill of lading carrier, signature, on-board notation, ports, originals, clauses", "applies_to": ["bill_of_lading"]},
    {"item_id": "C-04", "title": "Insurance issuer, date, amount, currency, risks and places", "applies_to": ["insurance_document"]},
    {"item_id": "C-05", "title": "Certificate of origin issuer and data", "applies_to": ["certificate_of_origin"]},
    {"item_id": "C-06", "title": "Draft drawee, amount and tenor", "applies_to": ["draft"]},
    {"item_id": "C-07", "title": "Data consistent across documents and with the credit", "applies_to": ["all"]},
    {"item_id": "C-08", "title": "Additional conditions (47A) and non-documentary conditions", "applies_to": ["all"]},
)
SCREENING_MOMENTS = ("presentation", "list_change", "pre_release")


def _with_pin(envelope: dict[str, Any], agent_version_expected: str) -> dict[str, Any]:
    if agent_version_expected:
        envelope["agent_version_expected"] = agent_version_expected
    return envelope


def examination_envelope(presentation_ref: str, step_id: str, *, credit_ref: str, corpus_snapshot_id: str, prechecks: list[Mapping[str, Any]], correction: Mapping[str, Any] | None = None,
                         agent_version_expected: str = "") -> dict[str, Any]:
    """The examination request: the checklist, the deterministic pre-checks (facts the agent may not overrule) and, on the one correction turn of a step, the checkers' results."""
    envelope = {
        "envelope_version": ENVELOPE_VERSION, "task": "examine_presentation", "presentation_ref": presentation_ref, "step_id": step_id, "credit_ref": credit_ref,
        "corpus_snapshot_id": corpus_snapshot_id, "checklist": {"version": CHECKLIST_VERSION, "items": [dict(i) for i in CHECKLIST_ITEMS]},
        "prechecks": {"version": "pre-v1", "results": [dict(p) for p in prechecks]}, "correction": None if correction is None else dict(correction),
    }
    return _with_pin(envelope, agent_version_expected)


def sharia_envelope(presentation_ref: str, step_id: str, *, corpus_snapshot_id: str, product: str = "murabaha", correction: Mapping[str, Any] | None = None,
                    agent_version_expected: str = "") -> dict[str, Any]:
    envelope = {"envelope_version": ENVELOPE_VERSION, "task": "prepare_sharia_memo", "presentation_ref": presentation_ref, "step_id": step_id, "product": product,
                "memo_template_version": MEMO_TEMPLATE_VERSION, "corpus_snapshot_id": corpus_snapshot_id}
    if correction is not None:                                         # the one correction turn of the step: the checkers' results
        envelope["correction"] = dict(correction)
    return _with_pin(envelope, agent_version_expected)


def screening_envelope(presentation_ref: str, step_id: str, *, moment: str, entities: Mapping[str, Any], agent_version_expected: str = "") -> dict[str, Any]:
    if moment not in SCREENING_MOMENTS:
        raise ValueError(f"unknown screening moment {moment}")
    return _with_pin({"envelope_version": ENVELOPE_VERSION, "task": "screen_presentation", "presentation_ref": presentation_ref, "step_id": step_id, "screening_moment": moment,
                      "untrusted_entities": dict(entities)}, agent_version_expected)


def release_envelope(presentation_ref: str, step_id: str, *, settlement_ref: str, agent_version_expected: str = "") -> dict[str, Any]:
    return _with_pin({"envelope_version": ENVELOPE_VERSION, "task": "release_presentation", "presentation_ref": presentation_ref, "step_id": step_id, "settlement_ref": settlement_ref}, agent_version_expected)


def supervisor_envelope(presentation_ref: str, step_id: str, *, agent_version_expected: str = "") -> dict[str, Any]:
    return _with_pin({"envelope_version": ENVELOPE_VERSION, "task": "summarise_case", "presentation_ref": presentation_ref, "step_id": step_id}, agent_version_expected)


def screening_entities(fields: Iterable[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The third-party entities of the screening envelope, from the REVIEWED extracted fields (an examiner's edit counts): parties with their roles, vessels, places and goods lines.

    Party roles follow the document that names them: the invoice issuer is the beneficiary and its addressee the applicant; the transport document names shipper, consignee, notify party and
    carrier. References are positional (``P-01``...): the engine and the post-checks match results by them."""
    by: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for f in fields:
        if f.get("value_text") not in (None, ""):
            by.setdefault((str(f["declared_type"]), str(f["field_id"])), []).append(f)

    def first(doc_type: str, field_id: str) -> Mapping[str, Any] | None:
        found = by.get((doc_type, field_id))
        return found[0] if found else None

    def text(f: Mapping[str, Any] | None) -> str:
        return "" if f is None else str(f["value_text"])

    transport = next((t for t in ("bill_of_lading", "sea_waybill", "multimodal_transport_document", "air_waybill") if any(k[0] == t for k in by)), None)
    party_sources = [("beneficiary", "commercial_invoice", "issuer_name", "issuer_address"), ("applicant", "commercial_invoice", "addressee_name", "addressee_address")]
    if transport:
        party_sources += [("shipper", transport, "shipper_name", "shipper_address"), ("consignee", transport, "consignee", ""), ("notify_party", transport, "notify_party", ""), ("carrier", transport, "carrier_name", "")]
    parties: list[dict[str, Any]] = []
    for role, doc_type, name_field, address_field in party_sources:
        name = first(doc_type, name_field)
        if name is None:
            continue
        address = first(doc_type, address_field) if address_field else None
        parties.append({"party_ref": f"P-{len(parties) + 1:02d}", "role": role, "name_as_printed": text(name), "address_as_printed": text(address), "country": "", "document_id": str(name["document_id"]),
                        "page": name.get("page_number") or 1})
    vessels: list[dict[str, Any]] = []
    if transport:
        vessel = first(transport, "vessel_name")
        if vessel is not None:
            imo = first(transport, "imo_number")
            vessels.append({"vessel_ref": "V-01", "name_as_printed": text(vessel), "imo_as_printed": text(imo), "document_id": str(vessel["document_id"]), "page": vessel.get("page_number") or 1})
    places: list[dict[str, Any]] = []
    if transport:
        for field_id, role in (("port_of_loading", "loading"), ("port_of_discharge", "discharge")):
            place = first(transport, field_id)
            if place is not None:
                places.append({"port_ref": f"L-{len(places) + 1:02d}", "as_printed": text(place), "role": role})
    goods: list[dict[str, Any]] = []
    description = first("commercial_invoice", "goods_description")
    if description is not None:
        quantity = text(first("commercial_invoice", "quantity")).split()
        total = text(first("commercial_invoice", "total_amount"))
        currency = next((tok for tok in total.replace(",", " ").split() if len(tok) == 3 and tok.isalpha() and tok.isupper()), "")
        goods.append({"goods_ref": "G-01", "description_as_printed": text(description), "declared_hs": text(first("commercial_invoice", "hs_codes_declared")),
                      "quantity": quantity[0] if quantity else "", "unit": quantity[1] if len(quantity) > 1 else "", "unit_price": text(first("commercial_invoice", "unit_price")),
                      "currency": currency, "document_id": str(description["document_id"]), "page": description.get("page_number") or 1})
    return {"parties": parties, "vessels": vessels, "places": places, "goods": goods}
