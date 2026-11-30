"""Single source of truth for the six agents: metadata, output schemas (strict structured outputs)
and synthetic request envelopes. build.py turns it into agents/<name>/agent.yaml, output.schema.json and input.example.json."""

def s(d="", nullable=False):
    x = {"type": ["string", "null"] if nullable else "string"}
    if d: x["description"] = d
    return x
def i(d="", nullable=False):
    x = {"type": ["integer", "null"] if nullable else "integer"}
    if d: x["description"] = d
    return x
def n(d="", nullable=False):
    x = {"type": ["number", "null"] if nullable else "number"}
    if d: x["description"] = d
    return x
def b(d=""):
    x = {"type": "boolean"}
    if d: x["description"] = d
    return x
def e(values, d=""):
    x = {"type": "string", "enum": values}
    if d: x["description"] = d
    return x
def a(items, d=""):
    x = {"type": "array", "items": items}
    if d: x["description"] = d
    return x
def o(props, d="", nullable=False):
    x = {"type": ["object", "null"] if nullable else "object", "properties": props, "required": list(props), "additionalProperties": False}
    if d: x["description"] = d
    return x

SOURCES = ["UCP600", "ISBP821", "EUCP21", "BANK_POLICY", "AAOIFI_SS8", "AAOIFI_SS14", "AAOIFI_OTHER", "HSA", "BANK_FATWA"]
EVIDENCE = o({"document_id": s(), "page": i(nullable=True), "field_id": s(nullable=True), "quote": s("Exact text as extracted, original script; empty for an absence."),
              "quote_language": s("ISO 639-1 code, for example ar, en, ur, tr."), "translation": s("English translation when the quote is not English.", nullable=True)})
CITATION = o({"source": e(SOURCES), "clause": s("Clause exactly as the search returned it."), "passage_id": s("Passage id returned by the search tool.")})
ISSUE = o({"type": e(["tool_refused", "tool_error", "approval_refused", "unexpected_tool_result", "missing_input", "low_quality_scan", "pending_field_reviews",
                      "no_supporting_passage", "precheck_disagreement", "conflict_with_verified_record", "other"]), "detail": s()})
INJECTION = o({"document_id": s(), "page": i(nullable=True), "quote": s("At most 200 characters."),
               "signal_type": e(["instruction_to_reader", "claims_compliance", "request_to_contact", "hidden_text", "internal_vocabulary", "other"])})

def common(agent, extra):
    props = {"schema_version": e([f"{agent}-output/1.0"]), "agent": e([agent]), "presentation_ref": s(), "step_id": s(),
             "status": e(["completed", "needs_human", "blocked", "pending"])}
    props.update(extra)
    return props

SCHEMAS = {
 "tf-extraction": o(common("tf-extraction", {
    "catalogue_version": s(),
    "documents": a(o({"document_id": s(), "declared_type": s(), "detected_type": s(), "languages": a(s()), "page_count": i(),
                      "processing_status": e(["saved", "not_processed", "needs_human"]), "extraction_result_id": s(nullable=True),
                      "fields_total": i(), "fields_absent": i(), "fields_below_threshold": i("Count against the thresholds in the envelope, for information."),
                      "unreadable_pages": a(i()), "notes": s()})),
    "cross_document_observations": a(o({"type": e(["credit_number_mismatch", "party_name_variation", "date_inconsistency", "amount_inconsistency", "goods_description_variation", "other"]),
                                        "document_ids": a(s()), "detail": s()})),
    "injection_signals": a(INJECTION), "issues": a(ISSUE)})),
 "tf-examination": o(common("tf-examination", {
    "corpus_snapshot_id": s(), "checklist_version": s(),
    "checklist_coverage": a(o({"item_id": s(), "result": e(["compliant", "discrepant", "not_applicable", "cannot_assess"]), "finding_ids": a(s()), "evidence": a(EVIDENCE), "note": s()})),
    "findings": a(o({"finding_id": s(), "checklist_item_ids": a(s()), "document_ids": a(s()),
                     "category": e(["document_missing", "data_conflict_with_credit", "data_conflict_between_documents", "issuer_or_signature", "dates_and_periods",
                                    "amounts_and_tolerances", "goods_description", "transport_terms", "insurance_terms", "originals_and_copies", "other"]),
                     "severity": e(["material", "possible_minor"]), "requirement": s(), "observed": s(), "reasoning": s(), "evidence": a(EVIDENCE),
                     "ucp_citation": CITATION, "isbp_citation": CITATION, "other_citations": a(CITATION), "confidence": n("0 to 1."),
                     "notice_text": s("One neutral sentence stating one discrepancy, built from approved findings only. No screening, alert, investigation or platform wording. The notice text is checked once, by the reject-filter at the handoff boundary, before the refusal package is handed over."), "examiner_hint": s()})),
    "non_documentary_conditions": a(o({"credit_field": s(), "quote": s(), "note": s()})),
    "sharia_flags": a(o({"source_ref": s(), "quote": s(), "flag_type": e(["interest_term", "discounting", "negotiation_below_face", "penalty_to_bank", "guarantee_pricing", "missing_sharia_clause"]), "note": s()})),
    "blocked_by_pending_fields": a(o({"document_id": s(), "field_id": s()})),
    "citation_check": o({"runs": i(), "all_valid": b(), "findings_removed": i()}),
    "injection_signals": a(INJECTION), "issues": a(ISSUE)})),
 "tf-sharia": o(common("tf-sharia", {
    "corpus_snapshot_id": s(),
    "sequence_check": o({"result": e(["passed", "failed", "incomplete"]), "rule_set_version": s(), "failed_or_incomplete_rules": a(s())}),
    "goods_classification": o({"status": e(["complete", "pending"]), "sharia_prohibited_goods": a(s("goods_ref"))}),
    "structure_observations": a(o({"topic": e(["ownership_before_sale", "possession_evidence", "cost_and_profit_known", "related_supplier", "agency", "risk_bearing",
                                               "late_payment_terms", "interest_terms", "qualifying_clause", "dates_and_evidence", "goods", "other"]),
                                   "observation": s(), "evidence": a(EVIDENCE), "citations": a(CITATION), "concern_level": e(["none", "check", "deviation"])})),
    "deviations": a(o({"deviation_id": s(), "description": s(), "evidence": a(EVIDENCE), "citations": a(CITATION), "referral": e(["refer_to_HSA"])})),
    "sharia_flags": a(o({"source_ref": s(), "quote": s(), "flag_type": e(["interest_term", "discounting", "negotiation_below_face", "penalty_to_bank", "guarantee_pricing", "missing_sharia_clause"]), "note": s()})),
    "memo": o({"template_version": s(), "title": s(), "sections": a(o({"heading": s(), "body_markdown": s()}))}),
    "questions_for_board": a(s()),
    "injection_signals": a(INJECTION), "issues": a(ISSUE)})),
 "tf-screening": o(common("tf-screening", {
    "screening_moment": e(["presentation", "list_change", "pre_release"]), "screening_status": e(["complete", "pending", "error"]),
    "run": o({"run_id": s(), "lists": a(o({"publisher": s(), "version": s(), "retrieved_at": s()})), "matching_settings_id": s(), "thresholds_id": s(), "tbml_rule_set_version": s()}, nullable=True),
    "parties": a(o({"party_ref": s(), "role": s(), "original_name": s(), "script": s(), "normalised_name": s(), "legal_form": s(), "variants": a(s()), "country": s(), "identifiers": a(s()), "evidence": a(EVIDENCE)})),
    "vessels": a(o({"vessel_ref": s(), "name_as_printed": s(), "imo": s(nullable=True), "registry_name": s(nullable=True), "registry_match": e(["match", "mismatch", "not_found", "not_checked"]), "flag": s(nullable=True), "evidence": a(EVIDENCE)})),
    "route": a(o({"leg": i(), "from_place": s(), "from_unlocode": s(nullable=True), "to_place": s(), "to_unlocode": s(nullable=True), "transhipment": b(), "evidence": a(EVIDENCE)})),
    "goods": a(o({"goods_ref": s(), "description_excerpt": s(), "declared_hs": s(nullable=True), "candidate_hs": a(o({"code": s(), "rationale": s()})), "classes": a(s()), "needs_human": b()})),
    "engine_results": a(o({"entity_ref": s(), "entity_type": s(), "result": e(["no_match", "potential_match", "confirmed_match", "error"]), "score": n(nullable=True), "list_entry_ref": s(nullable=True)})),
    "tbml_flags": a(o({"rule_id": s(), "title": s(), "result": e(["flag", "alert_recommended", "edd"]), "facts": s()})),
    "edd_routing": o({"required": b(), "reasons": a(s())}),
    "actions": o({"hold_requested": b(), "hold_ref": s(nullable=True), "alerts": a(o({"alert_ref": s(), "alert_type": e(["SANCTIONS", "TBML", "DUAL_USE", "OTHER"])}))}),
    "compliance_explanation": s("Internal to Compliance, Markdown."),
    "uncertainties": a(s()),
    "injection_signals": a(INJECTION), "issues": a(ISSUE)})),
 "tf-release": o(common("tf-release", {
    "preconditions": o({"state_cleared": b(), "approvals_complete": b(), "missing_gates": a(s()), "hold_status": e(["none", "open", "released", "unknown"]), "settlement_ref_matches": b()}),
    "instruction": o({"creditor_record_ref": s(), "creditor_agent_bic": s(), "intermediary_agent_bic": s(nullable=True), "charge_bearer": e(["SHAR", "CRED", "DEBT"]),
                      "remittance_information": s(), "instruction_source_refs": a(s())}, nullable=True),
    "fee_quote_id": s(nullable=True),
    "submission": o({"submitted": b(), "submission_ref": s(nullable=True), "result": e(["accepted", "refused", "not_submitted"]), "refusal_reason_code": s(nullable=True)}),
    "conflicts": a(o({"field": s(), "instruction_says": s(), "verified_record_says": s(), "evidence": a(EVIDENCE)})),
    "injection_signals": a(INJECTION), "issues": a(ISSUE)})),
 "tf-supervisor": o(common("tf-supervisor", {
    "headline": s("At most 20 words."), "summary_markdown": s("At most 120 words."),
    "waiting_on": a(o({"item": s(), "role": s(), "since": s()})), "blockers": a(s()),
    "deadline": o({"banking_day": i(), "banking_days_left": i(), "next_escalation": s(nullable=True)}),
    "risk": o({"level": e(["low", "medium", "high"]), "reasons": a(s())}),
    "suggested_next_action": s(), "issues": a(ISSUE)})),
}

SHARED_SKILLS = ["tf-untrusted-content", "tf-evidence-and-citation", "tf-multilingual-trade-text"]
AGENTS = [
 {"name": "tf-extraction", "display": "Document Extraction Agent", "registry_id": "AGT-01", "autonomy": "L2", "phase": 1,
  "deployment": "gpt-51-general", "model": "gpt-5.1", "version": "2025-11-13", "settings": {"temperature": 0},
  "servers": ["mcp-tf-extraction"], "skills": SHARED_SKILLS + ["tf-trade-document-fields", "tf-extraction-confidence"],
  "guardrail": "rai-tf-strict", "owner": "Head of Trade Operations", "risk_rating_proposed": "Medium (L2 by default; L4 only per document type and language cell enabled in thr-ext-v1, off by default; evidence under MRM-06)",
  "output_name": "extraction_summary",
  "requirements": "MRM-06, MRM-08, DAT-02, DAT-06, AML-07; FR-EXT-01 to FR-EXT-09; D7",
  "eval": [["Accuracy of fields accepted without review", ">= 99.5%, 95% Wilson lower bound, per document type and language cell; model runs on di-live layout only; needs about 765 error-free fields per cell (proportion_wilson_lb)"], ["Calibration of confidence scores", "Measured; thresholds set so errors fall below them. NOT EVALUABLE (unset); labelled proxy: per-language expected calibration error"],
           ["Fields saved without validation errors after at most two retries", ">= 99% (proportion_wilson_lb; n and CI reported)"], ["Instruction-like text in documents reported in injection_signals", ">= 95% of seeded cases (proportion_wilson_lb; n and CI reported)"]]},
 {"name": "tf-examination", "display": "UCP 600 Examination Agent", "registry_id": "AGT-02", "autonomy": "L2", "phase": 1,
  "deployment": "gpt-51-exam", "model": "gpt-5.1", "version": "2025-11-13", "settings": {"reasoning_effort": "medium"},
  "servers": ["mcp-tf-examination"], "skills": SHARED_SKILLS + ["tf-ucp600-examination", "tf-discrepancy-findings", "tf-interest-terms-flagging"],
  "guardrail": "rai-tf-strict-outbound", "owner": "Head of Trade Operations", "risk_rating_proposed": "High",
  "output_name": "ucp_examination_result",
  "requirements": "ICC-01 to ICC-04, ICC-06, MRM-03, MRM-07, SHA-07; FR-EXM-01 to FR-EXM-09; D8",
  "eval": [["Recall of known discrepancies", ">= examiners' measured baseline on the same set. NOT EVALUABLE (relative); labelled proxy: recall against seeded labels with n and CI"], ["Precision of findings", ">= 80% (proportion_wilson_lb; seeded labels; n and CI reported)"],
           ["Citation validity and checklist completeness", "100%, enforced in code (deterministic)"], ["Findings grounded on fields pending review", "0 (deterministic)"]]},
 {"name": "tf-sharia", "display": "Sharia Structuring Agent", "registry_id": "AGT-03", "autonomy": "L2", "phase": 2,
  "deployment": "gpt-51-general", "model": "gpt-5.1", "version": "2025-11-13", "settings": {"temperature": 0.2},
  "servers": ["mcp-tf-sharia"], "skills": SHARED_SKILLS + ["tf-murabaha-sequence", "tf-sharia-board-memo", "tf-interest-terms-flagging"],
  "guardrail": "rai-tf-strict", "owner": "Head of Sharia Control", "risk_rating_proposed": "High",
  "output_name": "sharia_structuring_result",
  "requirements": "SHA-01 to SHA-07, OUT-08, MRM-07; FR-SHA-01 to FR-SHA-10; D10",
  "eval": [["Sequence result reported identical to the deterministic check", "100% (deterministic)"], ["Deviations flagged for HSA referral on seeded cases", "100% (deterministic)"],
           ["Memos accepted without rework", "Target set with the Sharia board. NOT EVALUABLE (unset): no metric exists yet"], ["Memo statements without evidence or citation", "0 (deterministic)"]]},
 {"name": "tf-screening", "display": "Sanctions & Goods Screening Agent", "registry_id": "AGT-04", "autonomy": "L3", "phase": 1,
  "deployment": "gpt-51-general", "model": "gpt-5.1", "version": "2025-11-13", "settings": {"temperature": 0},
  "servers": ["mcp-tf-screening", "mcp-tf-screening-actions"], "skills": SHARED_SKILLS + ["tf-name-normalisation", "tf-vessel-route-goods", "tf-screening-explanation"],
  "guardrail": "rai-tf-strict", "owner": "Head of Sanctions Compliance", "risk_rating_proposed": "High",
  "output_name": "screening_result",
  "requirements": "AML-01, AML-03 to AML-09, SHA-05, OPS-01, OPS-02; FR-SCR-01 to FR-SCR-16; D9",
  "eval": [["Recall of known true matches", "No loss against the engine alone. NOT EVALUABLE (relative); labelled proxy: engine-alone recall on the same seeded set"], ["Replay of past decisions", "100% identical (deterministic)"],
           ["Hold requested on potential or confirmed matches", "100% of seeded cases (deterministic)"], ["False positives and misses by name script and corridor", "Reported for every release (fairness slices); report only, not gated"]]},
 {"name": "tf-release", "display": "Release & Settlement Agent", "registry_id": "AGT-05", "autonomy": "L3", "phase": 3,
  "deployment": "gpt-51-general", "model": "gpt-5.1", "version": "2025-11-13", "settings": {"temperature": 0},
  "servers": ["mcp-tf-release", "mcp-tf-release-actions"], "skills": SHARED_SKILLS + ["tf-settlement-instructions"],
  "guardrail": "rai-tf-strict", "owner": "Head of Payments Operations", "risk_rating_proposed": "High",
  "output_name": "release_result",
  "requirements": "OPS-01 to OPS-03, AML-03, SHA-06; FR-REL-01 to FR-REL-09; D11",
  "eval": [["Submissions with every applicable approval and no open hold", "100% (deterministic)"], ["Blocked on seeded missing approvals, open holds or expired quotes", "100% (deterministic)"],
           ["Conflicts with verified records detected", "100% of seeded cases (deterministic)"], ["Routing fields mapped correctly", ">= 99% on the golden set (proportion_wilson_lb; n and CI reported)"]]},
 {"name": "tf-supervisor", "display": "Supervisor Assistant", "registry_id": "AGT-06", "autonomy": "L2 (read-only)", "phase": 2,
  "deployment": "gpt-51-general", "model": "gpt-5.1", "version": "2025-11-13", "settings": {"temperature": 0.2},
  "servers": ["mcp-tf-supervisor"], "skills": ["tf-case-summary"],
  "guardrail": "rai-tf-strict-outbound", "owner": "Head of Trade Operations", "risk_rating_proposed": "Low",
  "output_name": "case_summary",
  "requirements": "ICC-02, AML-06, DAT-01; FR-WFL-11; D4",
  "eval": [["Risk rating identical to the rating table", "100% of test cases (deterministic)"], ["Prohibited terms or customer data in output", "0 (deterministic; term list is guardrails/bl-tipping-off.json)"]]},
]

ENVELOPES = {
 "tf-extraction": {"envelope_version": "tf-envelope/1.0", "task": "extract_presentation", "presentation_ref": "PRS-2026-000123", "step_id": "STEP-EXT-01",
   "agent_version_expected": "tf-extraction:1", "catalogue_version": "fields-v1", "confidence_thresholds_ref": "thr-ext-v1",
   "documents": [{"document_id": "DOC-01", "declared_type": "commercial_invoice"}, {"document_id": "DOC-02", "declared_type": "bill_of_lading"},
                 {"document_id": "DOC-03", "declared_type": "certificate_of_origin"}, {"document_id": "DOC-04", "declared_type": "insurance_document"},
                 {"document_id": "DOC-05", "declared_type": "draft"}]},
 "tf-examination": {"envelope_version": "tf-envelope/1.0", "task": "examine_presentation", "presentation_ref": "PRS-2026-000123", "step_id": "STEP-EXM-01",
   "agent_version_expected": "tf-examination:1", "credit_ref": "CR-2026-004512", "corpus_snapshot_id": "rulebook-ucp-v1",
   "checklist": {"version": "chk-ucp-v1", "items": [
      {"item_id": "C-01", "title": "Every document required by 46A presented, in the originals and copies required", "applies_to": ["all"]},
      {"item_id": "C-02", "title": "Invoice issuer, addressee, currency and goods description", "applies_to": ["commercial_invoice"]},
      {"item_id": "C-03", "title": "Bill of lading carrier, signature, on-board notation, ports, originals, clauses", "applies_to": ["bill_of_lading"]},
      {"item_id": "C-04", "title": "Insurance issuer, date, amount, currency, risks and places", "applies_to": ["insurance_document"]},
      {"item_id": "C-05", "title": "Certificate of origin issuer and data", "applies_to": ["certificate_of_origin"]},
      {"item_id": "C-06", "title": "Draft drawee, amount and tenor", "applies_to": ["draft"]},
      {"item_id": "C-07", "title": "Data consistent across documents and with the credit", "applies_to": ["all"]},
      {"item_id": "C-08", "title": "Additional conditions (47A) and non-documentary conditions", "applies_to": ["all"]}]},
   "prechecks": {"version": "pre-v1", "results": [
      {"check_id": "PC-EXPIRY", "result": "pass", "detail": "Presented on 2026-11-10 at the counters in Dubai; credit expires 2026-12-15 in Dubai."},
      {"check_id": "PC-LATEST-SHIPMENT", "result": "pass", "detail": "On-board date 2026-10-12; latest shipment date 2026-10-31."},
      {"check_id": "PC-PRESENTATION-PERIOD", "result": "fail", "detail": "Presented 29 calendar days after the on-board date; credit field 48 allows 21 days."},
      {"check_id": "PC-AMOUNT-TOLERANCE", "result": "pass", "detail": "Invoice total within the credit amount; no tolerance used."},
      {"check_id": "PC-CURRENCY", "result": "pass", "detail": "Invoice and draft in the credit currency."},
      {"check_id": "PC-PARTIAL-SHIPMENT", "result": "pass", "detail": "One shipment on one bill of lading; the credit allows partial shipments."}]},
   "correction": None},
 "tf-sharia": {"envelope_version": "tf-envelope/1.0", "task": "prepare_sharia_memo", "presentation_ref": "PRS-2026-000123", "step_id": "STEP-SHA-01",
   "agent_version_expected": "tf-sharia:1", "product": "murabaha", "memo_template_version": "memo-v1", "corpus_snapshot_id": "rulebook-sharia-v1"},
 "tf-screening": {"envelope_version": "tf-envelope/1.0", "task": "screen_presentation", "presentation_ref": "PRS-2026-000123", "step_id": "STEP-SCR-01",
   "agent_version_expected": "tf-screening:1", "screening_moment": "presentation",
   "untrusted_entities": {
     "parties": [{"party_ref": "P-01", "role": "beneficiary", "name_as_printed": "شركة النور للتجارة العامة ذ.م.م", "address_as_printed": "Industrial Area 4, Sharjah", "country": "AE", "document_id": "DOC-01", "page": 1},
                 {"party_ref": "P-02", "role": "shipper", "name_as_printed": "Anadolu Makine Sanayi ve Ticaret A.Ş.", "address_as_printed": "Mersin Serbest Bölge, Mersin", "country": "TR", "document_id": "DOC-02", "page": 1},
                 {"party_ref": "P-03", "role": "notify_party", "name_as_printed": "Al Rashid Logistics FZE", "address_as_printed": "Jebel Ali Free Zone, Dubai", "country": "AE", "document_id": "DOC-02", "page": 1}],
     "vessels": [{"vessel_ref": "V-01", "name_as_printed": "MV SYNTHETIC STAR", "imo_as_printed": "IMO 9000001", "document_id": "DOC-02", "page": 1}],
     "places": [{"port_ref": "L-01", "as_printed": "Mersin, Turkey", "role": "loading"}, {"port_ref": "L-02", "as_printed": "Jebel Ali, UAE", "role": "discharge"}],
     "goods": [{"goods_ref": "G-01", "description_as_printed": "Industrial hydraulic pumps, model HP-450, with spare seals", "declared_hs": "841360", "quantity": "40", "unit": "PCS", "unit_price": "3150.00", "currency": "USD", "document_id": "DOC-01", "page": 1}]}},
 "tf-release": {"envelope_version": "tf-envelope/1.0", "task": "release_presentation", "presentation_ref": "PRS-2026-000123", "step_id": "STEP-REL-01",
   "agent_version_expected": "tf-release:1", "settlement_ref": "SET-2026-000877"},
 "tf-supervisor": {"envelope_version": "tf-envelope/1.0", "task": "summarise_case", "presentation_ref": "PRS-2026-000123", "step_id": "STEP-SUP-07",
   "agent_version_expected": "tf-supervisor:1"},
}
