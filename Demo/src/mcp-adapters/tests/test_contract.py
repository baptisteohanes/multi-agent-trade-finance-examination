"""Contract tests: routes, schemas and agent identities of the adapters equal the build output (``Demo/src/agents/build/out``), in both directions."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from conftest import OUT, headers
from mcp_adapters.contract import Contract
from mcp_adapters.routes import build_registry
from tfdemo_common.routes import APP

OPENAPI = {p.name.removesuffix(".openapi.json"): json.loads(p.read_text(encoding="utf-8")) for p in sorted((OUT / "openapi").glob("*.openapi.json"))}
MANIFEST = json.loads((OUT / "manifest.json").read_text(encoding="utf-8"))
POLICIES = {p.name.removesuffix(".policy.xml"): p.read_text(encoding="utf-8") for p in sorted((OUT / "policies").glob("*.policy.xml"))}


def test_the_catalogue_lists_21_tools_on_8_servers(contract):
    assert len(contract.tools) == 21 and len(contract.servers()) == 8 == len(OPENAPI)


def test_route_list_equals_the_openapi_paths_of_every_server(contract):
    registered = {r["path"] for r in build_registry(contract).export() if r["path"] != "/healthz"}
    expected = set()
    for server, doc in OPENAPI.items():
        prefix = "/" + doc["servers"][0]["url"].rstrip("/").rsplit("/", 1)[-1]
        assert prefix == "/" + server
        expected |= {f"{prefix}{path}" for path in doc["paths"]}
    assert registered == expected and len(registered) == 21


def test_every_route_is_post_only_for_svc_apim(contract):
    for r in build_registry(contract).export():
        if r["path"] == "/healthz":
            continue
        assert (r["method"], r["token_type"], r["allowed_roles"], r["forwarded_user_roles"]) == ("POST", APP, ["Svc.Apim"], [])


@pytest.mark.parametrize("server", sorted(OPENAPI))
def test_input_and_output_schemas_equal_the_openapi_documents(contract, server):
    for path, item in OPENAPI[server]["paths"].items():
        tool = contract.tools[f"{server}/{path.lstrip('/')}"]
        op = item["post"]
        assert op["operationId"] == tool.name
        assert op["requestBody"]["content"]["application/json"]["schema"] == tool.input_schema
        assert op["responses"]["200"]["content"]["application/json"]["schema"] == tool.output_schema


def test_schemas_use_no_composition_keywords(contract):
    text = json.dumps([t.input_schema for t in contract.tools.values()] + [t.output_schema for t in contract.tools.values()])
    assert not re.search(r'"(anyOf|allOf|oneOf)"', text)


@pytest.mark.parametrize("server", sorted(OPENAPI))
def test_agent_per_server_equals_the_apim_policy_header_and_the_manifest(contract, server):
    agent = next(t.agent for t in contract.tools.values() if t.server == server)
    assert re.search(rf'name="x-tf-agent"[^>]*>\s*<value>{re.escape(agent)}</value>', POLICIES[server]), "policy sets a different x-tf-agent"
    entry = next(a for a in MANIFEST["agents"] if a["name"] == agent)
    assert server in entry["mcp_servers"]
    assert {t.name for t in contract.tools.values() if t.server == server} <= set(entry["tools"])


def test_each_agent_tool_list_in_the_manifest_is_exactly_the_union_of_its_servers_tools(contract):
    for entry in MANIFEST["agents"]:
        tools = {t.name for t in contract.tools.values() if t.server in entry["mcp_servers"]}
        assert set(entry["tools"]) == tools, entry["name"]


def test_every_built_handler_is_a_tool_of_the_catalogue_and_every_tool_has_a_handler(env, contract):
    built = {f"{server}/{name}" for server, module in env.modules.items() for name in module.handlers}
    assert built == set(contract.tools) and len(built) == 21


def test_the_eight_servers_are_built_with_their_documented_tools(env):
    expected = {
        "mcp-tf-extraction": {"get_presentation_documents", "get_layout_result", "save_extraction_result"},
        "mcp-tf-examination": {"get_credit_terms", "get_extracted_fields", "search_rulebook", "check_citations"},
        "mcp-tf-sharia": {"get_transaction_events", "get_contract_terms", "check_murabaha_sequence", "search_sharia_corpus", "get_goods_classification"},
        "mcp-tf-screening": {"read_reference_data", "classify_goods", "submit_screening"},
        "mcp-tf-screening-actions": {"place_hold", "raise_aml_alert"},
        "mcp-tf-release": {"get_approved_case", "get_sharia_fees"},
        "mcp-tf-release-actions": {"submit_payment_instruction"},
        "mcp-tf-supervisor": {"get_case_state"},
    }
    assert {s: set(m.handlers) for s, m in env.modules.items()} == expected


def test_auth_matrix_every_route(env, contract):
    """T1: unauthenticated 401; wrong role 403; a user token or an unregistered path 403."""
    client = env.client()
    for r in build_registry(contract).export():
        if r["path"] == "/healthz":
            continue
        assert client.post(r["path"], json={}).status_code == 401, r
        assert client.post(r["path"], json={}, headers=headers(role="Svc.Workflow")).status_code == 403, r
        assert client.post(r["path"], json={}, headers=headers(role="Tools.Extraction")).status_code == 403, r
    assert client.post("/mcp-tf-extraction/not_a_tool", json={}, headers=headers()).status_code == 403
    assert client.get("/mcp-tf-extraction/get_layout_result", headers=headers()).status_code == 403


def test_the_generated_files_the_image_copies_exist():
    for name in ("tool-catalogue.json", "openapi", "manifest.json"):
        assert (Path(OUT) / name).exists()
