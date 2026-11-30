from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator

from conftest import DOC, REF, headers
from mcp_adapters.backends import BackendRefused

P = "/mcp-tf-extraction"
SAVE_ARGS = {
    "presentation_ref": REF, "document_id": DOC, "document_type": "commercial_invoice", "detected_type": "commercial_invoice", "catalogue_version": "fields-v1", "notes": "",
    "fields": [{"field_id": "invoice_number", "present": True, "value": "INV-1", "value_type": "code", "currency": "", "unit": "", "calendar": "none", "original_text": "INV-1",
                "translation": "", "transliteration": "", "page": 1, "bbox": "1 1 2 2", "confidence": 0.9, "reason_codes": ""}],
}


def call(client, tool, body, **kw):
    return client.post(f"{P}/{tool}", json=body, headers=headers(**kw))


def test_get_presentation_documents(env):
    r = call(env.client(), "get_presentation_documents", {"presentation_ref": REF})
    assert r.status_code == 200 and r.json()["documents"][0]["document_id"] == DOC
    assert env.docs.calls == [("documents", (REF,))] and env.leases.calls == [(REF, "tf-extraction")]


def test_get_layout_result_passes_the_page_range_and_returns_untrusted_text_fields(env):
    r = call(env.client(), "get_layout_result", {"presentation_ref": REF, "document_id": DOC, "page_from": 1, "page_to": 5})
    assert r.status_code == 200 and r.json()["pages"][0]["lines"][0]["untrusted_text"] == "INVOICE"
    assert env.docs.calls == [("layout", (REF, DOC, 1, 5))]


def test_save_extraction_result_takes_step_and_version_from_the_lease_not_from_the_model(env):
    r = call(env.client(), "save_extraction_result", SAVE_ARGS)
    assert r.status_code == 200 and r.json() == {"saved": True, "extraction_result_id": "e1", "validation_errors": []}
    name, (ref, body) = env.docs.calls[0]
    assert ref == REF and body["step_id"] == "STEP-EXT-01" and body["agent_version"] == "3" and body["run_id"] is None and "presentation_ref" not in body


def with_bbox(value):
    args = json.loads(json.dumps(SAVE_ARGS))
    args["fields"][0]["bbox"] = value
    return args


def test_the_box_string_goes_to_docs_service_as_four_floats(env):
    """HP-1: the contract carries bbox as "x1 y1 x2 y2" (Foundry drops number arrays); docs-service, the database and the workbench keep list[float]."""
    r = call(env.client(), "save_extraction_result", SAVE_ARGS)
    assert r.status_code == 200
    (_, (_, body)) = env.docs.calls[0]
    assert body["fields"][0]["bbox"] == [1.0, 1.0, 2.0, 2.0] and all(isinstance(v, float) for v in body["fields"][0]["bbox"])
    r = call(env.client(), "save_extraction_result", with_bbox("1.5  2\t3.25 -4e0"))
    assert r.status_code == 200 and env.docs.calls[1][1][1]["fields"][0]["bbox"] == [1.5, 2.0, 3.25, -4.0]
    r = call(env.client(), "save_extraction_result", with_bbox("1, 2, 3, 4"))             # commas between the numbers are tolerated
    assert r.status_code == 200 and env.docs.calls[2][1][1]["fields"][0]["bbox"] == [1.0, 2.0, 3.0, 4.0]


@pytest.mark.parametrize("empty", ["", "   "])
def test_an_empty_box_string_is_no_box(env, empty):
    r = call(env.client(), "save_extraction_result", with_bbox(empty))
    assert r.status_code == 200 and env.docs.calls[0][1][1]["fields"][0]["bbox"] == []


@pytest.mark.parametrize("bad, rule", [("1 2 3", "count"), ("1 2 3 4 5", "count"), ("a b c d", "number"), ("1 2 3 nan", "number"), ("1 2 3 inf", "number"), ("1 2 3 1e999", "finite"),
                                       ("1_0 2 3 4", "number"), ("[1, 2, 3, 4]", "number")])
def test_a_malformed_box_string_is_a_422_naming_the_field_and_reaches_no_backend(env, bad, rule):
    args = with_bbox(bad)
    args["fields"].append(dict(args["fields"][0], field_id="invoice_date"))                  # the second field is fine: the error names the first
    r = call(env.client(), "save_extraction_result", args)
    assert r.status_code == 422 and r.json() == {"error": "INVALID_ARGUMENTS", "path": "fields/0/bbox", "rule": rule}
    assert env.docs.calls == []
    args = with_bbox("1 1 2 2")
    args["fields"].append(dict(args["fields"][0], field_id="invoice_date", bbox=bad))
    assert call(env.client(), "save_extraction_result", args).json()["path"] == "fields/1/bbox"
    assert bad not in json.dumps(r.json())                                                    # the value is never echoed


def test_the_old_number_array_form_is_refused_by_the_schema(env):
    r = call(env.client(), "save_extraction_result", with_bbox([1, 1, 2, 2]))
    assert r.status_code == 422 and r.json()["error"] == "INVALID_ARGUMENTS" and r.json()["path"] == "fields/0/bbox" and env.docs.calls == []


def test_the_box_is_a_string_in_the_generated_input_schema_and_no_tool_input_has_a_number_array(contract):
    item = contract.tools["mcp-tf-extraction/save_extraction_result"].input_schema["properties"]["fields"]["items"]
    assert item["properties"]["bbox"]["type"] == "string" and "bbox" in item["required"]

    def number_arrays(schema, where=""):
        found = []
        if isinstance(schema, dict):
            if schema.get("type") == "array" and isinstance(schema.get("items"), dict) and schema["items"].get("type") in ("number", "integer"):
                found.append(where)
            for k, v in (schema.get("properties") or {}).items():
                found += number_arrays(v, f"{where}.{k}")
            found += number_arrays(schema.get("items"), where + "[]")
        return found
    assert {k: number_arrays(t.input_schema) for k, t in contract.tools.items() if number_arrays(t.input_schema)} == {}


def test_a_rejected_save_is_a_normal_answer_with_the_validation_errors(env):
    env.docs.save_result = {"saved": False, "extraction_result_id": "", "validation_errors": [{"field_id": "x", "code": "UNKNOWN_FIELD", "detail": "not a field"}]}
    r = call(env.client(), "save_extraction_result", SAVE_ARGS)
    assert r.status_code == 200 and r.json()["saved"] is False


def test_arguments_are_validated_against_the_generated_schema(env):
    c = env.client()
    assert call(c, "get_layout_result", {"presentation_ref": REF, "document_id": DOC, "page_from": 1}).status_code == 422            # missing page_to
    assert call(c, "get_layout_result", {"presentation_ref": REF, "document_id": DOC, "page_from": "1", "page_to": 2}).status_code == 422
    assert call(c, "get_presentation_documents", {"presentation_ref": REF, "caller": "someone-else"}).status_code == 422             # additionalProperties false
    r = c.post(f"{P}/get_presentation_documents", content=b"{not json", headers=headers())
    assert r.status_code == 422 and r.json()["error"] == "BAD_JSON"
    assert env.docs.calls == []                                                           # nothing reached a backend


def test_agent_identity_comes_from_the_apim_header_and_must_own_the_server(env):
    c = env.client()
    assert call(c, "get_presentation_documents", {"presentation_ref": REF}, agent="tf-examination").status_code == 403          # another agent's identity
    assert call(c, "get_presentation_documents", {"presentation_ref": REF}, agent=None).status_code == 403                       # header absent
    assert env.docs.calls == [] and env.leases.calls == []


def test_a_call_without_an_active_lease_for_that_presentation_and_agent_is_refused(env):
    c = env.client()
    assert call(c, "get_presentation_documents", {"presentation_ref": "PRS-OTHER"}).status_code == 403
    assert call(c, "get_presentation_documents", {"presentation_ref": "PRS-OTHER"}).json() == {"error": "NO_LEASE"}
    env.leases.leases.clear()
    assert call(c, "get_presentation_documents", {"presentation_ref": REF}).json() == {"error": "NO_LEASE"}
    assert env.docs.calls == []


def test_backend_refusals_are_passed_on_without_detail(env):
    env.docs.refuse = BackendRefused(409, "DOCUMENT_QUARANTINED")
    r = call(env.client(), "get_layout_result", {"presentation_ref": REF, "document_id": DOC, "page_from": 1, "page_to": 1})
    assert r.status_code == 409 and r.json() == {"error": "DOCUMENT_QUARANTINED"}


def test_a_slow_backend_answers_pending_within_the_deadline(env):
    env.deadline = 0.2
    env.docs.delay = 1.0
    r = call(env.client(), "get_presentation_documents", {"presentation_ref": REF})
    assert r.status_code == 200 and r.json() == {"status": "pending"}


def test_a_slow_lease_lookup_after_a_cold_sql_resume_also_answers_pending(env):
    env.deadline = 0.2
    env.leases.delay = 1.0
    assert call(env.client(), "get_presentation_documents", {"presentation_ref": REF}).json() == {"status": "pending"}
    assert env.docs.calls == []


def test_an_answer_that_breaks_the_output_contract_is_never_returned(env):
    env.docs.save_result = {"saved": True, "extraction_result_id": "e1"}               # validation_errors missing
    r = call(env.client(), "save_extraction_result", SAVE_ARGS)
    assert r.status_code == 500 and r.json() == {"error": "OUTPUT_CONTRACT"}


def test_unbuilt_servers_answer_501_after_authentication_and_validation(env):
    env.modules.pop("mcp-tf-supervisor")                          # a catalogue that grew ahead of the code: the route exists, the module does not
    c = env.client()
    r = c.post("/mcp-tf-supervisor/get_case_state", json={"presentation_ref": REF}, headers=headers(agent="tf-supervisor"))
    assert r.status_code == 501 and r.json() == {"error": "TOOL_NOT_IMPLEMENTED"}
    assert c.post("/mcp-tf-supervisor/get_case_state", json={"presentation_ref": REF}, headers=headers(agent="tf-extraction")).status_code == 403
    assert c.post("/mcp-tf-supervisor/get_case_state", json={}, headers=headers(agent="tf-supervisor")).status_code == 422


def test_healthz_is_anonymous_and_touches_no_backend(env):
    r = env.client().get("/healthz")
    assert r.status_code == 200 and r.json() == {"status": "ok"} and env.leases.calls == [] and env.docs.calls == []


def test_no_log_line_carries_a_token_or_document_text(env, caplog):
    with caplog.at_level("DEBUG"):
        call(env.client(), "get_layout_result", {"presentation_ref": REF, "document_id": DOC, "page_from": 1, "page_to": 1})
    text = "\n".join(r.getMessage() + json.dumps(r.__dict__, default=str) for r in caplog.records)
    assert "eyJ" not in text and "INVOICE" not in text


def test_every_implemented_answer_validates_against_its_own_output_schema(env, contract):
    """The fake docs answers above are the shapes docs-service returns; they must satisfy the generated output schemas."""
    for tool, args in (("get_presentation_documents", {"presentation_ref": REF}), ("get_layout_result", {"presentation_ref": REF, "document_id": DOC, "page_from": 1, "page_to": 1}), ("save_extraction_result", SAVE_ARGS)):
        r = call(env.client(), tool, args)
        assert r.status_code == 200
        Draft202012Validator(contract.tools[f"mcp-tf-extraction/{tool}"].output_schema).validate(r.json())
