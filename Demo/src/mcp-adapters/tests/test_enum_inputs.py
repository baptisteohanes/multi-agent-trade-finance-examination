"""Run 3 SC-10 (2026-11-28): Foundry's MCP import drops ``enum`` from the tool input schema, so the model never saw the allowed values and ``tf-screening`` called ``place_hold`` with
``reason_code: "POTENTIAL_MATCH"``. The adapter was right to refuse it. The fix is in the contract text (the generated catalogue states every enum value in the property description);
the adapter's validation is unchanged and still accepts exactly the enum values, so these tests pin both halves: the schema keyword and the sentence the model reads."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from conftest import headers
from test_all_tools import EXAMPLES

PLACE_HOLD = "mcp-tf-screening-actions/place_hold"
ALERT = "mcp-tf-screening-actions/raise_aml_alert"


def enum_inputs(contract):
    """``{tool key: {property path: node}}`` for every enum node of every tool input (arrays are walked through ``[]``)."""
    found: dict[str, dict[str, dict]] = {}

    def walk(node, key, path):
        if "enum" in node:
            found.setdefault(key, {})[path] = node
        for name, child in (node.get("properties") or {}).items():
            walk(child, key, f"{path}.{name}" if path else name)
        if isinstance(node.get("items"), dict):
            walk(node["items"], key, path + "[]")
    for key, tool in contract.tools.items():
        walk(tool.input_schema, key, "")
    return found


def test_every_enum_input_states_every_value_in_its_description(contract):
    found = enum_inputs(contract)
    assert {(k, p) for k, props in found.items() for p in props} == {
        ("mcp-tf-extraction/save_extraction_result", "fields[].value_type"), ("mcp-tf-extraction/save_extraction_result", "fields[].calendar"),
        ("mcp-tf-screening/read_reference_data", "dataset"), ("mcp-tf-screening/submit_screening", "screening_moment"), ("mcp-tf-screening/submit_screening", "ports[].role"),
        (PLACE_HOLD, "reason_code"), (ALERT, "alert_type"), ("mcp-tf-release-actions/submit_payment_instruction", "charge_bearer")}
    for key, props in found.items():
        for path, node in props.items():
            assert "One of: " + ", ".join(node["enum"]) + "." in node["description"], f"{key}.{path}"
            for value in node["enum"]:
                assert re.search(rf"(?<!\w){re.escape(value)}(?!\w)", node["description"]), f"{key}.{path}: {value}"


def test_place_hold_tells_the_model_which_reason_code_goes_with_which_engine_result(contract):
    catalogue = json.loads((Path(__file__).resolve().parents[2] / "agents" / "build" / "out" / "tool-catalogue.json").read_text(encoding="utf-8"))
    description = next(t["description"] for s in catalogue["servers"] for t in s["tools"] if t["name"] == "place_hold")
    assert "placeholder" not in description and len(description) <= 1000
    assert "SANCTIONS_POTENTIAL_MATCH when the engine reports a potential match, SANCTIONS_CONFIRMED_MATCH when any result is a confirmed match" in description
    reason = contract.tools[PLACE_HOLD].input_schema["properties"]["reason_code"]
    assert reason["enum"] == ["SANCTIONS_POTENTIAL_MATCH", "SANCTIONS_CONFIRMED_MATCH"]
    assert "SANCTIONS_POTENTIAL_MATCH when the engine result is potential_match" in reason["description"]
    assert "SANCTIONS_CONFIRMED_MATCH when any result is confirmed_match" in reason["description"]


@pytest.mark.parametrize("value", ["SANCTIONS_POTENTIAL_MATCH", "SANCTIONS_CONFIRMED_MATCH"])
def test_the_adapter_accepts_exactly_the_documented_reason_codes(env, value):
    tool = env.contract.tools[PLACE_HOLD]
    r = env.client().post(tool.path, json={**EXAMPLES[PLACE_HOLD], "reason_code": value}, headers=headers(agent=tool.agent))
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("value", ["POTENTIAL_MATCH", "SANCTIONS_MATCH", "CONFIRMED_MATCH", "sanctions_potential_match", "SANCTIONS", ""])
def test_the_adapter_still_refuses_any_other_reason_code_naming_the_field_and_the_rule(env, value):
    tool = env.contract.tools[PLACE_HOLD]
    r = env.client().post(tool.path, json={**EXAMPLES[PLACE_HOLD], "reason_code": value}, headers=headers(agent=tool.agent))
    assert (r.status_code, r.json()) == (422, {"error": "INVALID_ARGUMENTS", "path": "reason_code", "rule": "enum"})
    assert env.cbs.calls == []


def test_every_enum_input_accepts_each_documented_value_and_refuses_a_guess(contract):
    """The validator built from the catalogue accepts exactly the enum values of every enum input of every tool."""
    for key, props in enum_inputs(contract).items():
        tool = contract.tools[key]
        validator = Draft202012Validator(tool.input_schema)
        for path, node in props.items():
            for value in node["enum"]:
                assert _errors(validator, tool.input_schema, EXAMPLES[key], path, value) == [], f"{key}.{path}={value}"
            errors = _errors(validator, tool.input_schema, EXAMPLES[key], path, "NOT_A_DOCUMENTED_VALUE")
            assert [e.validator for e in errors] == ["enum"], f"{key}.{path}"


def _errors(validator, schema, example, path, value):
    """Errors of the example with the enum property at ``path`` set to ``value`` (a deep copy; the example is the contract tests' own sample call)."""
    args = copy.deepcopy(example)
    if "ports[]" in path:
        args["ports"] = [{"port_ref": "PT-1", "original": "Santos", "unlocode": "BRSSZ", "role": "loading"}]
    node = args
    parts = path.split(".")
    for part in parts[:-1]:
        node = node[part[:-2]][0] if part.endswith("[]") else node[part]
    last = parts[-1]
    if last.endswith("[]"):
        raise AssertionError("an enum of an array element is not expected here")
    node[last] = value
    return list(validator.iter_errors(args))
