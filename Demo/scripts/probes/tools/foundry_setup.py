"""Creates the three probe agents (operator-side) after the Foundry connections exist.

  probe-agent-a      project A  MCP tool through APIM (require_approval=always, one allowed tool) + strict json_schema output (PR-04, PR-05)
  probe-agent-b      project B  same definition, its own project connection / identity (must be refused by APIM: PR-04)
  probe-agent-plain  project A  no tools; used only to find the narrowest data-plane role for the Function app identity (no MCP involved)

The agent definition mapping follows the LLD pack's deploy_agents.py (kind=prompt, mcp tool with project_connection_id, text.format json_schema).
The model temperature is not set (research flagged temperature on a reasoning model). Prints one JSON line per agent. No secrets.

Two transports: the azure-ai-projects SDK when it can be installed (preferred), otherwise a plain REST call with an `az` access token. On some platforms
(for example Windows ARM64 with a very new Python) the SDK cannot be installed because its storage dependency needs a compiled `cryptography` wheel; the REST
path covers that and reports which transport was used. Usage: python foundry_setup.py --state <state.json>
"""
import argparse
import json
import shutil
import subprocess
import sys

import requests

STRICT_SCHEMA = {
    "type": "json_schema", "name": "probe_summary", "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["ok", "tool_error"]},
            "document_count": {"type": "integer"},
            "tool_called": {"type": "boolean"},
        },
        "required": ["status", "document_count", "tool_called"],
        "additionalProperties": False,
    },
}

TOOL_INSTRUCTIONS = (
    "You are a connectivity probe agent. Call the tool get_presentation_documents exactly once with presentation_ref set to PROBE-1. "
    "Then reply ONLY with JSON matching the required schema: status 'ok' if the tool answered, otherwise 'tool_error'; "
    "document_count = number of documents listed (0 if none); tool_called = true if you called the tool."
)


def definition(model, server_url, connection, with_tool):
    d = {"kind": "prompt", "model": model, "instructions": TOOL_INSTRUCTIONS if with_tool else "Reply with the single word OK.", "tools": []}
    if with_tool:
        d["tools"] = [{"type": "mcp", "server_label": "mcp_tf_extraction", "server_url": server_url, "project_connection_id": connection,
                       "allowed_tools": ["get_presentation_documents"], "require_approval": "always"}]
        d["text"] = {"format": STRICT_SCHEMA}
    return d


def az_token(resource):
    az = shutil.which("az")
    out = subprocess.run([az, "account", "get-access-token", "--resource", resource, "--query", "accessToken", "-o", "tsv"], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def create_with_sdk(endpoint, name, d):
    from azure.ai.projects import AIProjectClient
    from azure.ai.projects.models import PromptAgentDefinition
    from azure.identity import AzureCliCredential

    client = AIProjectClient(endpoint=endpoint, credential=AzureCliCredential())
    v = client.agents.create_version(agent_name=name, definition=PromptAgentDefinition(d), description="CS22 phase-0 probe agent (throwaway)")
    return {"transport": "sdk", "version": getattr(v, "version", None), "id": getattr(v, "id", None)}


def create_with_rest(endpoint, name, d):
    h = {"Authorization": f"Bearer {az_token('https://ai.azure.com')}", "Content-Type": "application/json"}
    body = {"definition": d, "description": "CS22 phase-0 probe agent (throwaway)"}
    errors = []
    for url, payload in ((f"{endpoint}/agents/{name}/versions?api-version=v1", body), (f"{endpoint}/agents?api-version=v1", {"name": name, **body})):
        r = requests.post(url, headers=h, json=payload, timeout=60)
        if r.status_code in (200, 201):
            j = r.json()
            return {"transport": "rest", "version": (j.get("versions", {}).get("latest", {}) or {}).get("version") or j.get("version"), "id": j.get("id")}
        errors.append(f"{r.status_code} {r.text[:200]}")
    raise RuntimeError("; ".join(errors))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    a = ap.parse_args()
    state = json.load(open(a.state, encoding="utf-8"))
    try:
        import azure.ai.projects  # noqa: F401
        import azure.identity  # noqa: F401
        use_sdk = True
    except ImportError:
        use_sdk = False

    az, names = state["azure"], state["names"]
    server_url = f"{az['apimGateway'].rstrip('/')}/mcp-tf-extraction/mcp"
    conn = az["connectionName"]
    plan = [("A", az["projectAEndpoint"], "probe-agent-a", True), ("B", az["projectBEndpoint"], "probe-agent-b", True), ("A", az["projectAEndpoint"], "probe-agent-plain", False)]
    for label, endpoint, name, with_tool in plan:
        d = definition(names["deployment"], server_url, conn, with_tool)
        res = create_with_sdk(endpoint, name, d) if use_sdk else create_with_rest(endpoint, name, d)
        print(json.dumps({"agent": name, "project": label, **res}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
