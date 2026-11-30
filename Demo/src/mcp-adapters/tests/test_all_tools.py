"""Contract tests for ALL 21 tools against the generated catalogue (``Demo/src/agents/build/out``): the route exists, the call passes the guards, the answer validates against the
tool's own output schema; and the guards hold for every tool (wrong agent, no lease, extra property, missing property)."""

from __future__ import annotations

import pytest
from jsonschema import Draft202012Validator

from conftest import AGENTS, DOC, REF, headers

SAVE = {"presentation_ref": REF, "document_id": DOC, "document_type": "commercial_invoice", "detected_type": "commercial_invoice", "catalogue_version": "fields-v1", "notes": "",
        "fields": [{"field_id": "invoice_number", "present": True, "value": "INV-1", "value_type": "code", "currency": "", "unit": "", "calendar": "none", "original_text": "INV-1",
                    "translation": "", "transliteration": "", "page": 1, "bbox": "1 1 2 2", "confidence": 0.9, "reason_codes": ""}]}
FINDING = {"finding_id": "F1", "citations": [{"source": "UCP600", "clause": "UCP 600 Art. 14(a)", "passage_id": "UCP600-14a"}, {"source": "ISBP821", "clause": "ISBP 821 Section C", "passage_id": "ISBP821-C"}],
           "evidence": [{"document_id": DOC, "page": 1, "quote": "INVOICE"}]}
GOODS = {"goods_ref": "G1", "description": "centrifugal pumps", "declared_hs": "841370", "candidate_hs": ["841370"], "origin_country": "DE", "quantity": "10", "unit": "PCE"}

EXAMPLES: dict[str, dict] = {
    "mcp-tf-extraction/get_presentation_documents": {"presentation_ref": REF},
    "mcp-tf-extraction/get_layout_result": {"presentation_ref": REF, "document_id": DOC, "page_from": 1, "page_to": 2},
    "mcp-tf-extraction/save_extraction_result": SAVE,
    "mcp-tf-examination/get_credit_terms": {"presentation_ref": REF},
    "mcp-tf-examination/get_extracted_fields": {"presentation_ref": REF, "document_id": DOC},
    "mcp-tf-examination/search_rulebook": {"presentation_ref": REF, "query": "bill of lading on board notation", "sources": "", "top": 5},
    "mcp-tf-examination/check_citations": {"presentation_ref": REF, "findings": [FINDING]},
    "mcp-tf-sharia/get_transaction_events": {"presentation_ref": REF},
    "mcp-tf-sharia/get_contract_terms": {"presentation_ref": REF},
    "mcp-tf-sharia/check_murabaha_sequence": {"presentation_ref": REF},
    "mcp-tf-sharia/search_sharia_corpus": {"presentation_ref": REF, "query": "Murabaha sale before possession of goods", "sources": "", "top": 3},
    "mcp-tf-sharia/get_goods_classification": {"presentation_ref": REF},
    "mcp-tf-screening/read_reference_data": {"presentation_ref": REF, "dataset": "country_risk", "key": "XQ"},
    "mcp-tf-screening/classify_goods": {"presentation_ref": REF, "goods": [GOODS]},
    "mcp-tf-screening/submit_screening": {"presentation_ref": REF, "run_id": "", "screening_moment": "presentation", "parties": [], "vessels": [], "ports": [], "goods": []},
    "mcp-tf-screening-actions/place_hold": {"presentation_ref": REF, "run_id": "RUN-1", "entity_refs": ["E1"], "reason_code": "SANCTIONS_POTENTIAL_MATCH"},
    "mcp-tf-screening-actions/raise_aml_alert": {"presentation_ref": REF, "run_id": "RUN-1", "alert_type": "TBML", "rule_ids": ["TB-1"], "summary": "price outside the band"},
    "mcp-tf-release/get_approved_case": {"presentation_ref": REF},
    "mcp-tf-release/get_sharia_fees": {"presentation_ref": REF, "settlement_ref": f"STL-{REF}"},
    "mcp-tf-release-actions/submit_payment_instruction": {"presentation_ref": REF, "settlement_ref": f"STL-{REF}", "fee_quote_id": "FQ-1", "creditor_record_ref": "BEN-001",
                                                           "creditor_agent_bic": "SYNBAEXXXXX", "intermediary_agent_bic": "", "charge_bearer": "SHAR", "remittance_information": "CS22 settlement",
                                                           "instruction_source_refs": []},
    "mcp-tf-supervisor/get_case_state": {"presentation_ref": REF},
}


def test_the_examples_cover_exactly_the_catalogue_and_satisfy_the_input_schemas(contract):
    assert set(EXAMPLES) == set(contract.tools)
    for key, args in EXAMPLES.items():
        errors = list(Draft202012Validator(contract.tools[key].input_schema).iter_errors(args))
        assert errors == [], (key, errors[:1])


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_every_tool_answers_200_with_a_body_that_satisfies_its_own_output_schema(env, contract, key):
    tool = contract.tools[key]
    r = env.client().post(tool.path, json=EXAMPLES[key], headers=headers(agent=tool.agent))
    assert r.status_code == 200, (key, r.status_code, r.text[:200])
    assert list(Draft202012Validator(tool.output_schema).iter_errors(r.json())) == []
    assert r.json() != {"status": "pending"}


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_every_tool_refuses_another_agent_a_missing_lease_unknown_and_missing_arguments(env, contract, key):
    tool = contract.tools[key]
    c = env.client()
    other = next(a for a in set(AGENTS.values()) if a != tool.agent)
    assert c.post(tool.path, json=EXAMPLES[key], headers=headers(agent=other)).status_code == 403                                  # the agent that owns the server only
    assert c.post(tool.path, json={**EXAMPLES[key], "caller": "x"}, headers=headers(agent=tool.agent)).status_code == 422          # additionalProperties false
    missing = {k: v for k, v in EXAMPLES[key].items() if k != "presentation_ref"}
    assert c.post(tool.path, json=missing, headers=headers(agent=tool.agent)).status_code == 422                                   # the presentation is always required
    env.leases.leases.pop((REF, tool.agent))
    r = c.post(tool.path, json=EXAMPLES[key], headers=headers(agent=tool.agent))
    assert (r.status_code, r.json()) == (403, {"error": "NO_LEASE"})
    # nothing reached a backend or a table with a refused call
    assert env.docs.calls == [] and env.tf.calls == [] and env.scr.calls == [] and env.cbs.calls == [] and env.pay.calls == []


@pytest.mark.parametrize("key", sorted(EXAMPLES))
def test_a_lease_of_one_presentation_does_not_open_another_for_any_tool(env, contract, key):
    tool = contract.tools[key]
    r = env.client().post(tool.path, json={**EXAMPLES[key], "presentation_ref": "PRS-OTHER"}, headers=headers(agent=tool.agent))
    assert (r.status_code, r.json()) == (403, {"error": "NO_LEASE"})


def test_a_backend_that_is_down_is_a_502_and_a_defect_is_a_500_without_detail(env, contract):
    from mcp_adapters.backends import BackendUnavailable

    class Broken:
        def credit(self, ref):
            raise BackendUnavailable("HTTP 503")

    env.tf.credit = Broken().credit
    tool = contract.tools["mcp-tf-examination/get_credit_terms"]
    r = env.client().post(tool.path, json=EXAMPLES["mcp-tf-examination/get_credit_terms"], headers=headers(agent=tool.agent))
    assert (r.status_code, r.json()) == (502, {"error": "BACKEND_UNAVAILABLE"})
    env.tf.credit = lambda ref: 1 / 0
    r = env.client().post(tool.path, json=EXAMPLES["mcp-tf-examination/get_credit_terms"], headers=headers(agent=tool.agent))
    assert (r.status_code, r.json()) == (500, {"error": "INTERNAL"})
