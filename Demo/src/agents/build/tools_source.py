"""Single source of truth for the MCP tools. build.py turns it into
tools/tool-catalogue.json, one OpenAPI file per MCP server and the API Management policies."""

# A21 (turn 249): every limit a backend enforces is a keyword of the tool input schema AND a sentence of the property description. Foundry's MCP import may drop keywords (it
# already drops `enum`), the description always reaches the model, and the adapter's own schema check refuses a bad value with the field name. The helpers write the sentence
# from the same numbers, so the keyword and the text cannot disagree (build.py `constraint_problems` checks it again).
EMPTY_WHEN_UNKNOWN = "Empty string when unknown, never a placeholder such as UNKNOWN or N/A."
def _chars(lo, hi): return f"{lo} to {hi} characters." if lo and hi and lo != hi else (f"Exactly {hi} characters." if lo and lo == hi else f"At most {hi} characters.")
def S(d="", max=None, min=None, pattern=None, empty=False):
    o = {"type": "string"}
    text = [d] if d else []
    if min: o["minLength"] = min
    if max is not None: o["maxLength"] = max; text.append(_chars(min, max))
    elif min: text.append(f"At least {min} character{'' if min == 1 else 's'}.")
    if pattern: o["pattern"] = pattern
    if empty: text.append(EMPTY_WHEN_UNKNOWN)
    o["description"] = " ".join(text)
    return o
def _range(o, text, minimum, maximum):
    if minimum is not None: o["minimum"] = minimum
    if maximum is not None: o["maximum"] = maximum
    if minimum is not None and maximum is not None: text.append(f"{minimum} to {maximum}.")
    elif minimum is not None: text.append(f"At least {minimum}.")
    elif maximum is not None: text.append(f"At most {maximum}.")
    o["description"] = " ".join(text)
    return o
def I(d="", minimum=None, maximum=None): return _range({"type": "integer"}, [d] if d else [], minimum, maximum)
def N(d="", minimum=None, maximum=None): return _range({"type": "number"}, [d] if d else [], minimum, maximum)
B = lambda d="": {"type": "boolean", "description": d}
def E(values, d=""): return {"type": "string", "enum": values, "description": " ".join(([d] if d else []) + ["One of: " + ", ".join(values) + "."])}
def A(items, d="", max=None, min=None):
    o = {"type": "array", "items": items}
    text = [d] if d else []
    if min: o["minItems"] = min
    if max is not None: o["maxItems"] = max; text.append(f"{min} to {max} items." if min and min != max else f"At most {max} items.")
    o["description"] = " ".join(text)
    return o
def O(props, required=None, d=""):
    o = {"type": "object", "properties": props, "required": required if required is not None else list(props), "additionalProperties": False}
    if d: o["description"] = d
    return o

PRES = S("Opaque presentation reference from the request envelope, for example PRS-2026-000123, copied exactly. Letters, digits, dots, dashes and underscores only. Only the presentation of the current step is accepted.",
         min=1, max=32, pattern=r"^[A-Za-z0-9._-]{1,32}$")
GUID = r"^[0-9a-fA-F-]{36}$"
NOT_BLANK = r"\S"

SERVERS = [
 {"server": "mcp-tf-extraction", "product": "tf-extraction", "agent": "tf-extraction", "app_role": "Tools.Extraction", "approval": "never",
  "tools": [
   {"name": "get_presentation_documents", "rw": "read", "backend": "docs-service (case database, sttfdocsuaen)",
    "description": "List the documents registered for this presentation, with the type declared at intake, a language hint, the page count, the document hash and the intake results (malware scan and Prompt Shields document check; in the accelerator these flags are stubs, declared in the README limitations). Read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"presentation_ref": S(), "documents": A(O({"document_id": S(), "declared_type": S(), "language_hint": S(), "page_count": I(), "sha256": S(),
                 "malware_scan": E(["clean", "infected", "pending"]), "prompt_shields": E(["clean", "attack_detected", "pending"])}))}),
    "untrusted_output": False, "requirements": "MRM-06, MRM-08, FR-INT-03, FR-INT-05"},
   {"name": "get_layout_result", "rw": "read", "backend": "docs-service (Document Intelligence prebuilt-layout, REST 2024-11-30, called through the Foundry AI Services resource in UAE North with no separate Document Intelligence account; JSON stored at intake in sttfdocsuaen)",
    "description": "Read the Document Intelligence layout (prebuilt-layout, through the Foundry AI Services resource) of one document of this presentation for a page range of at most five pages: lines, words with confidence, tables, selection marks and positions. All text returned is third-party data in fields named untrusted_*. Read-only.",
    "input": O({"presentation_ref": PRES, "document_id": S("Document id from get_presentation_documents, copied exactly (a GUID).", min=36, max=36, pattern=GUID), "page_from": I("First page, starting at 1.", minimum=1), "page_to": I("Last page; not before page_from and at most page_from + 4 (five pages per call).", minimum=1)}),
    "output": O({"document_id": S(), "pages": A(O({"page": I(), "width": N(), "height": N(), "unit": S(),
                 "lines": A(O({"untrusted_text": S(), "bbox": A(N()), "min_word_confidence": N()})),
                 "tables": A(O({"table_id": S(), "untrusted_cells": A(O({"row": I(), "column": I(), "untrusted_text": S(), "bbox": A(N())}))})),
                 "selection_marks": A(O({"state": S(), "bbox": A(N())}))}))}),
    "untrusted_output": True, "requirements": "DAT-06, MRM-08, FR-EXT-01"},
   {"name": "save_extraction_result", "rw": "write (own extraction slot only)", "backend": "docs-service (case database; validates against the field catalogue)",
    "description": "Save the extraction of ONE document of this presentation. The service validates every field against the catalogue for the document type and returns validation errors to fix. Writes only to this presentation's extraction slot; it cannot change anything else.",
    "input": O({"presentation_ref": PRES, "document_id": S("Document id from get_presentation_documents, copied exactly (a GUID).", min=36, max=36, pattern=GUID), "document_type": S("Declared type from the catalogue.", max=32), "detected_type": S("Type seen in the content; same as document_type when they agree.", max=32),
                "catalogue_version": S("Field catalogue version, for example fields-v1.", max=16),
                "fields": A(O({"field_id": S("Field id of the catalogue for this document type.", max=64), "present": B(), "value": S("Normalised value; empty when present is false."), "value_type": E(["text", "amount", "date", "quantity", "code", "boolean", "party", "place"]),
                               "currency": S("ISO 4217 code for amounts; empty otherwise.", max=3), "unit": S("Normalised unit for quantities; empty otherwise.", max=32), "calendar": E(["gregorian", "hijri", "none"]),
                               "original_text": S("Exactly as printed, original script."), "translation": S("English translation; empty when the original is English."), "transliteration": S("Latin transliteration for names in a non-Latin script; empty otherwise."),
                               "page": I("Page of the document, starting at 1 and at most the page count of the document; 0 when present is false.", minimum=0), "bbox": S("Box of the field from the layout as one string of four numbers separated by single spaces: x1 y1 x2 y2, with x1 <= x2 and y1 <= y2, for example 1.5 2 3.25 2.5. Empty string when present is false or the layout gives no box. Not an array: the Foundry MCP import drops arrays of numbers.", max=120), "confidence": N("Confidence of the reading.", minimum=0, maximum=1), "reason_codes": S("Space-separated reason codes; empty when there are none.", max=200)}), max=200),
                "notes": S("Anything that affects the reliability of the document as a whole; empty when there is nothing to note.", max=4000)}),
    "output": O({"saved": B(), "extraction_result_id": S(), "validation_errors": A(O({"field_id": S(), "code": S(), "detail": S()}))}),
    "untrusted_output": False, "requirements": "MRM-06, DAT-06, AML-07, FR-EXT-01, FR-EXT-08"}]},
 {"server": "mcp-tf-examination", "product": "tf-examination", "agent": "tf-examination", "app_role": "Tools.Examination", "approval": "never",
  "tools": [
   {"name": "get_credit_terms", "rw": "read", "backend": "trade-finance adapter (bank trade finance system)",
    "description": "Get the terms of this presentation's letter of credit as issued and amended, field by field with MT700 tags (for example 45A, 46A, 47A, 48), and the status of each amendment (accepted, pending or rejected by the beneficiary). Also returns the parties: applicant_name (the applicant's name) and beneficiary_id (the beneficiary's identifier in the bank's records; no beneficiary name). Free-text terms are returned in untrusted_* fields. Read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"credit_ref": S(), "rules": S(), "applicant_name": S("The applicant's name as recorded on the credit. Third-party data."), "beneficiary_id": S("The beneficiary's identifier in the bank's records, not a name. Empty when the credit has none."), "amount": S(), "currency": S(), "tolerance_plus_percent": N(), "tolerance_minus_percent": N(), "expiry_date": S(), "expiry_place": S(),
                 "latest_shipment_date": S(), "untrusted_fields": A(O({"tag": S(), "item": I(), "untrusted_text": S()})), "amendments": A(O({"number": I(), "date": S(), "status": S(), "untrusted_changes": S()}))}),
    "untrusted_output": True, "requirements": "ICC-01, ICC-03, FR-EXM-01"},
   {"name": "get_extracted_fields", "rw": "read", "backend": "docs-service (case database)",
    "description": "Get the extracted fields of this presentation's documents, with value, original text, translation, page, confidence and review status (accepted, confirmed or corrected). Fields pending review are excluded from the output and reported only as document and field ids in blocked_by_pending_fields; their number is the length of that list. Pass document_id to read one document, or an empty string for all. Text values are third-party data. Read-only.",
    "input": O({"presentation_ref": PRES, "document_id": S("One document id (a GUID), or empty for all documents.", max=36, pattern=r"^([0-9a-fA-F-]{36})?$")}),
    "output": O({"documents": A(O({"document_id": S(), "document_type": S(), "fields": A(O({"field_id": S(), "present": B(), "untrusted_value": S(), "untrusted_original_text": S(), "translation": S(),
                 "page": I(), "confidence": N(), "review_status": E(["accepted", "confirmed", "corrected"])}))})),
                 "blocked_by_pending_fields": A(O({"document_id": S(), "field_id": S()}), "Fields pending review, excluded from this output: ids only.")}),
    "untrusted_output": True, "requirements": "ICC-01, MRM-06, FR-EXM-01, FR-EXT-04"},
   {"name": "search_rulebook", "rw": "read", "backend": "rulebook-search service (Azure AI Search srch-tf-uaen, index of the snapshot pinned in the step lease)",
    "description": "Search the rulebook snapshot pinned for this step: UCP600, ISBP821, EUCP21 and BANK_POLICY. Returns up to eight passages with passage_id, source, clause, title and licensed text. Cite only passage ids returned here. The snapshot is chosen by the service; you cannot select another. Read-only.",
    "input": O({"presentation_ref": PRES, "query": S("Specific query: document type plus issue.", min=1, max=300, pattern=NOT_BLANK), "sources": S("Comma-separated subset of UCP600,ISBP821,EUCP21,BANK_POLICY; empty for all. Any other source is refused.", max=100, pattern=r"^[A-Za-z0-9_, ]*$"), "top": I("Number of passages wanted.", minimum=1, maximum=8)}),
    "output": O({"snapshot_id": S(), "passages": A(O({"passage_id": S(), "source": S(), "clause": S(), "title": S(), "text": S(), "version": S(), "licence_ref": S()}))}),
    "untrusted_output": False, "requirements": "ICC-03, ICC-06, MRM-01, FR-KNW-04"},
   {"name": "check_citations", "rw": "read (deterministic check)", "backend": "citation-checker (deterministic service on cae-tf-uaen)",
    "description": "Run the deterministic citation checker on draft findings: every cited clause must exist in the pinned snapshot with the passage id given, and every quote must appear in the extracted text of the document named. Returns valid or the errors per finding. Read-only.",
    "input": O({"presentation_ref": PRES, "findings": A(O({"finding_id": S(), "citations": A(O({"source": S(), "clause": S(), "passage_id": S()})),
                "evidence": A(O({"document_id": S(), "page": I(), "quote": S()}))}))}),
    "output": O({"results": A(O({"finding_id": S(), "valid": B(), "errors": A(O({"code": E(["CLAUSE_NOT_IN_SNAPSHOT", "PASSAGE_CLAUSE_MISMATCH", "QUOTE_NOT_FOUND", "DOCUMENT_NOT_IN_PRESENTATION", "MISSING_UCP", "MISSING_ISBP"]), "detail": S()}))}))}),
    "untrusted_output": False, "requirements": "ICC-03, MRM-07, FR-EXM-04, BR-15"}]},
 {"server": "mcp-tf-sharia", "product": "tf-sharia", "agent": "tf-sharia", "app_role": "Tools.Sharia", "approval": "never",
  "tools": [
   {"name": "get_transaction_events", "rw": "read", "backend": "case database (Murabaha event model)",
    "description": "Get the dated events of this presentation's Murabaha (PROMISE, PURCHASE, AGENCY_APPOINTMENT, POSSESSION, SALE, DELIVERY, OTHER) with who recorded each. The evidence of an event is its supporting document registered for this presentation, found by the reference printed on it: document_id (copy it exactly) and page, with the printed reference as untrusted_description. The evidence list is empty when no supporting document was registered for that event. Read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"murabaha_ref": S(), "events": A(O({"event_id": S(), "type": S(), "date": S(), "recorded_by_role": S(), "evidence": A(O({"document_id": S(), "page": I(), "untrusted_description": S()}))}))}),
    "untrusted_output": True, "requirements": "SHA-04, FR-SHA-01"},
   {"name": "get_contract_terms", "rw": "read", "backend": "trade-finance adapter and case database",
    "description": "Get the terms of the promise to purchase, the purchase contract, any agency agreement, the Murabaha sale contract (cost, profit, sale price, currency, payment and late-payment terms) and the credit's Sharia qualifying clause. Each contract entry carries document_id, the supporting document registered for it (empty when none was registered). Contract wording is returned in untrusted_* fields. Read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"contracts": A(O({"contract_type": E(["promise", "purchase", "agency", "murabaha_sale", "credit"]), "date": S(), "document_id": S(), "untrusted_terms": A(O({"clause": S(), "untrusted_text": S()}))})),
                 "sale_figures": O({"cost": S(), "profit": S(), "sale_price": S(), "currency": S()}), "qualifying_clause_present": B()}),
    "untrusted_output": True, "requirements": "SHA-04, SHA-06, SHA-07, FR-SHA-08"},
   {"name": "check_murabaha_sequence", "rw": "read (deterministic check)", "backend": "Murabaha sequence rules service (deterministic, on cae-tf-uaen)",
    "description": "Run the deterministic Murabaha sequence check: order PROMISE, PURCHASE, POSSESSION, SALE and the presence of evidence for each. Returns passed, failed or incomplete, the rule-set version and the result of every rule. Authoritative; read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"result": E(["passed", "failed", "incomplete"]), "rule_set_version": S(), "checks": A(O({"rule_id": S(), "description": S(), "result": E(["passed", "failed", "incomplete"]), "events": A(S()), "detail": S()}))}),
    "untrusted_output": False, "requirements": "SHA-04, FR-SHA-02, BR-10"},
   {"name": "search_sharia_corpus", "rw": "read", "backend": "Sharia corpus search (Azure AI Search srch-tf-uaen, snapshot pinned in the step lease)",
    "description": "Search the Sharia corpus snapshot pinned for this step: AAOIFI_SS8, AAOIFI_SS14, AAOIFI_OTHER, HSA, BANK_FATWA and BANK_POLICY. Returns up to eight passages with passage_id, source, clause, title and licensed text. Cite only passage ids returned here. Read-only.",
    "input": O({"presentation_ref": PRES, "query": S("Specific query.", min=1, max=300, pattern=NOT_BLANK), "sources": S("Comma-separated subset of AAOIFI_SS8,AAOIFI_SS14,AAOIFI_OTHER,HSA,BANK_FATWA,BANK_POLICY; empty for all. Any other source is refused.", max=100, pattern=r"^[A-Za-z0-9_, ]*$"), "top": I("Number of passages wanted.", minimum=1, maximum=8)}),
    "output": O({"snapshot_id": S(), "passages": A(O({"passage_id": S(), "source": S(), "clause": S(), "title": S(), "text": S(), "version": S(), "licence_ref": S()}))}),
    "untrusted_output": False, "requirements": "SHA-01, SHA-02, ICC-06, FR-KNW-04"},
   {"name": "get_goods_classification", "rw": "read", "backend": "goods-classification service (deterministic, shared with screening)",
    "description": "Get the shared goods-classification result for this presentation: classes per goods item, including Sharia-prohibited goods, and items sent to a person. Returns status pending if classification has not finished. Read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"status": E(["complete", "pending"]), "classification_version": S(), "goods": A(O({"goods_ref": S(), "untrusted_description_excerpt": S(), "classes": A(S()), "sharia_prohibited": B(), "needs_human": B()}))}),
    "untrusted_output": True, "requirements": "SHA-05, FR-SHA-09"}]},
 {"server": "mcp-tf-screening", "product": "tf-screening", "agent": "tf-screening", "app_role": "Tools.Screening", "approval": "never",
  "tools": [
   {"name": "read_reference_data", "rw": "read", "backend": "reference-data service (sttfrefuaen bulk feeds held in the UAE)",
    "description": "Look up reference data held in the UAE: dataset vessel_registry (key is an IMO number or a vessel name), port_codes (key is a place name or UN/LOCODE), country_risk (key is an ISO country code) or commodity_prices (key is an HS code). Returns records with the dataset version and retrieval time. Never sends anything outside the bank. Read-only.",
    "input": O({"presentation_ref": PRES, "dataset": E(["vessel_registry", "port_codes", "country_risk", "commodity_prices"]), "key": S("The IMO number or vessel name, place name or UN/LOCODE, ISO country code, or HS code to look up. Not blank.", min=1, pattern=NOT_BLANK)}),
    "output": O({"dataset": S(), "dataset_version": S(), "retrieved_at": S(), "records": A(O({"record_id": S(), "attributes": A(O({"name": S(), "value": S()}))}))}),
    "untrusted_output": False, "requirements": "AML-04, DAT-01, FR-SCR-16"},
   {"name": "classify_goods", "rw": "read (deterministic service)", "backend": "goods-classification service (control lists, dual-use, Sharia-prohibited goods)",
    "description": "Send goods descriptions with candidate HS codes to the goods-classification service. Returns classes (dual_use, controlled, sharia_prohibited, none), control-list references and whether a person must review the item. The service decides; you only propose candidates.",
    "input": O({"presentation_ref": PRES, "goods": A(O({"goods_ref": S("Your reference for this goods item.", min=1, max=64), "description": S("Goods description as extracted.", max=1000), "declared_hs": S("HS code as declared.", max=16, empty=True), "candidate_hs": A(S("Six-digit HS code."), max=20), "origin_country": S("Country of origin as ISO 3166-1 alpha-2, for example BR.", max=2, empty=True), "quantity": S("Quantity as printed.", max=32, empty=True), "unit": S("Unit of the quantity.", max=16, empty=True)}), min=1, max=50)}),
    "output": O({"classification_version": S(), "goods": A(O({"goods_ref": S(), "classes": A(S()), "control_list_refs": A(S()), "sharia_prohibited": B(), "needs_human": B()}))}),
    "untrusted_output": False, "requirements": "AML-05, SHA-05, FR-SCR-08"},
   {"name": "submit_screening", "rw": "write (screening request) and read (results)", "backend": "screening adapter (bank screening engine, TBML rule set, country-risk tables)",
    "description": "Submit normalised parties, vessels, ports and goods to the bank's screening engine and the versioned TBML rule set, or read an earlier run by passing its run_id with empty entity lists. Returns run id, status (complete or pending), list versions, matching settings and thresholds ids, the engine result per entity, the rule-set version and its flags, and country-risk routing. Calling again with the same run_id never submits twice. The screening engine is the only matching authority: if it is unavailable the run returns pending and nothing is cleared; you propose normalisation and advice only.",
    "input": O({"presentation_ref": PRES, "run_id": S("Empty for a new run; an earlier run id to read its results.", max=64), "screening_moment": E(["presentation", "list_change", "pre_release"], "The screening_moment of the request envelope, copied exactly."),
                "parties": A(O({"party_ref": S("Your reference for this party.", min=1, max=64), "role": S("Role of the party in the transaction.", max=48), "original_name": S("Name exactly as printed.", max=256), "script": S("Script of the original name.", max=16, empty=True), "normalised_name": S("Name normalised to Latin script.", max=256, empty=True), "legal_form": S("Legal form of the entity.", max=64, empty=True), "variants": A(S("Name variant."), max=20), "country": S("Country as ISO 3166-1 alpha-2, for example AE.", max=2, empty=True), "identifiers": A(S("Registration or tax identifier."), max=20)}), max=50),
                "vessels": A(O({"vessel_ref": S("Your reference for this vessel.", min=1, max=64), "name": S("Vessel name.", max=128), "imo": S("IMO number, 7 digits.", max=7, empty=True), "mmsi": S("MMSI, 9 digits.", max=9, empty=True), "flag": S("Flag state as ISO 3166-1 alpha-2, for example PA.", max=2, empty=True)}), max=20),
                "ports": A(O({"port_ref": S("Your reference for this port.", min=1, max=64), "original": S("Place name as printed.", max=128, empty=True), "unlocode": S("UN/LOCODE, 5 letters without space, for example BRSSZ.", max=5, empty=True), "role": E(["receipt", "loading", "transhipment", "discharge", "delivery"])}), max=20),
                "goods": A(O({"goods_ref": S("Your reference for this goods item.", min=1, max=64), "description": S("Goods description.", max=1000), "hs_candidates": A(S("Six-digit HS code."), max=20), "quantity": S("Quantity as printed.", max=32, empty=True), "unit": S("Unit of the quantity.", max=16, empty=True), "unit_price": S("Unit price as printed.", max=32, empty=True), "currency": S("Currency as ISO 4217 alpha-3, for example USD.", max=3, empty=True)}), max=50)}),
    "output": O({"run_id": S(), "status": E(["complete", "pending"]), "lists": A(O({"publisher": S(), "version": S(), "retrieved_at": S(), "sha256": S()})), "matching_settings_id": S(), "thresholds_id": S(),
                 "results": A(O({"entity_ref": S(), "entity_type": S(), "result": E(["no_match", "potential_match", "confirmed_match", "error"]), "score": N(), "list_entry_ref": S()})),
                 "tbml": O({"rule_set_version": S(), "flags": A(O({"rule_id": S(), "title": S(), "result": E(["flag", "alert_recommended", "edd"]), "facts": S()}))}),
                 "country_risk": O({"route_to_edd": B(), "reasons": A(S())})}),
    "untrusted_output": False, "requirements": "AML-03, AML-04, AML-08, AML-09, FR-SCR-02, FR-SCR-03, FR-SCR-07, FR-SCR-09"}]},
 {"server": "mcp-tf-screening-actions", "product": "tf-screening", "agent": "tf-screening", "app_role": "Tools.Screening", "approval": "always",
  "tools": [
   {"name": "place_hold", "rw": "write (core banking hold)", "backend": "core-banking hold adapter",
    "description": "Place a hold in core banking on this presentation because the screening engine reported a potential or confirmed match. One hold per presentation. The workflow checks the request against the engine result of the run before it runs. There is no tool to release a hold: releasing one needs a signed hold-release token issued to the compliance role (aud hold-release), which no agent can obtain. Reason code: SANCTIONS_POTENTIAL_MATCH when the engine reports a potential match, SANCTIONS_CONFIRMED_MATCH when any result is a confirmed match.",
    "input": O({"presentation_ref": PRES, "run_id": S("Run id returned by submit_screening.", min=1, max=64), "entity_refs": A(S("Entity reference from the screening result."), min=1, max=50), "reason_code": E(["SANCTIONS_POTENTIAL_MATCH", "SANCTIONS_CONFIRMED_MATCH"], "SANCTIONS_POTENTIAL_MATCH when the engine result is potential_match; SANCTIONS_CONFIRMED_MATCH when any result is confirmed_match.")}),
    "output": O({"hold_ref": S(), "placed_at": S(), "clocks_started": B()}),
    "untrusted_output": False, "requirements": "AML-03, OPS-01, FR-SCR-06, BR-04"},
   {"name": "raise_aml_alert", "rw": "write-only (AML case management)", "backend": "AML alert adapter (write-only)",
    "description": "Raise an alert in AML case management for this presentation. Write-only: the response confirms receipt and never reveals what happens to the alert. The workflow checks the request against the run before it runs.",
    "input": O({"presentation_ref": PRES, "run_id": S("Run id returned by submit_screening.", min=1, max=64), "alert_type": E(["SANCTIONS", "TBML", "DUAL_USE", "OTHER"], "SANCTIONS after a potential_match or confirmed_match; TBML when the TBML rule set returns alert_recommended; DUAL_USE when classify_goods returns the class dual_use or controlled for a goods line (one alert per presentation)."), "rule_ids": A(S("Rule id from the screening result."), max=20), "summary": S("Internal summary for Compliance.", max=1000)}),
    "output": O({"alert_ref": S(), "raised_at": S()}),
    "untrusted_output": False, "requirements": "AML-06, FR-SCR-11"}]},
 {"server": "mcp-tf-release", "product": "tf-release", "agent": "tf-release", "app_role": "Tools.Release", "approval": "never",
  "tools": [
   {"name": "get_approved_case", "rw": "read", "backend": "approved-case service (case database, approval ledger, core-banking hold status)",
    "description": "Get the approved case for this presentation: state, settlement_ref, credit_ref (the credit number, needed for the remittance information), approved amount and currency (computed in code), value-date window, applicable gates and recorded approvals as signed tokens (token ids; production tokens use ES256 on a Managed HSM key, the accelerator signs Ed25519 locally; aud workflow, payment, hold-release or notice; key fingerprint pinned), hold status from core banking, verified beneficiary and beneficiary-bank records, the credit's charges clause (field 71D, in untrusted_credit_charges, from which the charge_bearer follows) and the settlement instructions from the credit and the presentation in untrusted_* fields. Read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"state": S(), "settlement_ref": S(), "credit_ref": S("Credit number. The remittance information is this value, one space, then the presentation reference."), "approved_amount": S(), "currency": S(), "value_date_from": S(), "value_date_to": S(),
                 "gates": A(O({"gate": S(), "applicable": B(), "approved": B(), "token_id": S(), "approver_role": S(), "signed_at": S()})),
                 "hold_status": E(["none", "open", "released", "unknown"]), "beneficiary_record_ref": S(), "beneficiary_bank_bic": S(),
                 "untrusted_credit_charges": S("Field 71D of the credit, the charges clause, as free text (third-party text): who bears the bank charges. Empty string when the credit has no charges clause; the charge_bearer is then SHAR."),
                 "untrusted_instructions_credit": S(), "untrusted_instructions_presentation": S(), "above_second_approval_limit": B()}),
    "untrusted_output": True, "requirements": "OPS-01, OPS-02, FR-REL-01"},
   {"name": "get_sharia_fees", "rw": "read", "backend": "Sharia fee service (approved by the Sharia function)",
    "description": "Get the fee quote from the Sharia fee service for this settlement: quote id, fee items, total, currency and expiry. You never compute or change fees. Read-only.",
    "input": O({"presentation_ref": PRES, "settlement_ref": S("Settlement reference from get_approved_case.", min=1, max=64)}),
    "output": O({"fee_quote_id": S(), "fee_service_version": S(), "items": A(O({"code": S(), "description": S(), "amount": S(), "currency": S()})), "total": S(), "currency": S(), "expires_at": S()}),
    "untrusted_output": False, "requirements": "SHA-06, FR-SHA-07, FR-REL-01"}]},
 {"server": "mcp-tf-release-actions", "product": "tf-release", "agent": "tf-release", "app_role": "Tools.Release", "approval": "always",
  "tools": [
   {"name": "submit_payment_instruction", "rw": "write (payment hub API)", "backend": "payment adapter (payment hub API outside the SWIFT secure zone)",
    "description": "Submit the payment instruction for this presentation once. Pass references and the routing fields you mapped; the service fills in amounts, currency and value date from the approved case and fees from the quote. The workflow checks the request before it runs; the payment API verifies its own audience token (aud payment, a distinct approver, and a G4 evidence hash that covers the instruction hash and the fee-quote id), confirms no hold is open, and the bank's screening engine rescreens the final message. Returns accepted or refused with a reason code.",
    "input": O({"presentation_ref": PRES, "settlement_ref": S("Settlement reference from get_approved_case.", min=1, max=64), "fee_quote_id": S("Fee quote id from get_sharia_fees.", min=1, max=64), "creditor_record_ref": S("Verified beneficiary record reference from get_approved_case.", min=1, max=64), "creditor_agent_bic": S("BIC of the beneficiary bank.", min=1, max=11), "intermediary_agent_bic": S("Empty when no intermediary is instructed.", max=11),
                "charge_bearer": E(["SHAR", "CRED", "DEBT"], "Who bears the charges, from the credit's charges clause (untrusted_credit_charges of get_approved_case): CRED when all charges are for the beneficiary's account; DEBT when all charges are for the applicant's account; SHAR when each party pays its own bank (including charges outside the issuing bank's country for the beneficiary) and when the credit has no charges clause."), "remittance_information": S("Exactly the credit_ref from get_approved_case, one space, then the presentation_ref. Nothing else; the payment API refuses any other text with REMITTANCE_INVALID.", max=140), "instruction_source_refs": A(S("Name of a source of the instruction, for example the get_approved_case field untrusted_instructions_credit or untrusted_instructions_presentation. A field name only, no free text, no names, no amounts."), max=20)}),
    "output": O({"submission_ref": S(), "status": E(["accepted", "refused"]), "refusal_reason_code": S(), "refusal_detail": S()}),
    "untrusted_output": False, "requirements": "OPS-01, OPS-02, OPS-03, FR-REL-02, FR-REL-03, FR-REL-07"}]},
 {"server": "mcp-tf-supervisor", "product": "tf-supervisor", "agent": "tf-supervisor", "app_role": "Tools.Supervisor", "approval": "never",
  "tools": [
   {"name": "get_case_state", "rw": "read", "backend": "case-state service (workflow history and clocks, role-neutral view)",
    "description": "Get the role-neutral state of this presentation: state, applicable gates and their status, the clocks the workflow computed (banking day reached, banking days left, deadline, escalations sent), counts of findings by status, pending field reviews and agent step statuses. Contains no screening detail and no customer names. Read-only.",
    "input": O({"presentation_ref": PRES}),
    "output": O({"state": S(), "banking_day": I(), "banking_days_left": I(), "deadline_at": S(), "escalations": A(O({"level": I(), "sent_at": S()})),
                 "gates": A(O({"gate": S(), "applicable": B(), "status": E(["not_started", "pending", "approved", "rejected", "referred"]), "waiting_since": S(), "role": S()})),
                 "findings": O({"proposed": I(), "accepted": I(), "edited": I(), "rejected": I()}), "field_reviews_pending": I(),
                 "agent_steps": A(O({"agent": S(), "status": S(), "started_at": S(), "ended_at": S()})), "elapsed_minutes": I()}),
    "untrusted_output": False, "requirements": "ICC-02, FR-WFL-11"}]},
]
