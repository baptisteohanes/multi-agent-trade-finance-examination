"""Operator-side Foundry helper of the walking skeleton (Gate GS): call an agent through Responses, and create or remove the THROWAWAY agent of project B (PR-04 replay).

Copied in part from the G0-proven probe code, see DESIGN-NOTES.md: `Demo/scripts/probes/tools/foundry_setup.py` (agent definition shape, REST create with the `/agents/<name>/versions` form and the
`/agents` fallback) and `Demo/scripts/agents/deploy_agents.py` (connection body, `Api` client, constants), which this file IMPORTS instead of copying (no edit of either).

Subcommands (REST only: the `azure-ai-projects` SDK cannot be installed on a Windows arm64 operator machine with a very new Python, G0 D-S13). Output is ONE JSON line on stdout, never a token.
  invoke    --endpoint <project endpoint> --agent <name> --text <text> | --text-file <file> [--approve] [--max-rounds 4]
            POST {endpoint}/openai/v1/responses with `agent_reference`, approving MCP approval requests with `mcp_approval_response` when --approve. Reports counts and short statuses.
            A refusal by API Management reaches Foundry as 400 or 424 and shows here as an MCP error, never as 403 (G0 finding 7): the cause is read from the APIM gateway logs by the harness.
  create-b  --config <file>   connection `conn-skeleton-b-extraction` in project B bound to the EXTRACTION MCP endpoint, and agent `skeleton-agent-b` that calls get_presentation_documents once.
  remove-b  --config <file>   deletes that agent and that connection (404 is fine) and verifies both are gone.
Config (non-secret): {"accountId": "<ARM id>", "projectName": "proj-tf-examination", "endpoint": "<project endpoint>", "deployment": "gpt-51-general", "serverUrl": "<APIM MCP endpoint>",
"connection": "conn-skeleton-b-extraction", "agent": "skeleton-agent-b"}.
Needs `requests` (PyYAML is not needed) and the `az` login of the deployment principal: the interactive operator, or the certificate service principal of DEMO_AUTH_MODE=Spn (Foundry User on the account, Foundry data-plane scope https://ai.azure.com).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agents"))
import deploy_agents as da  # noqa: E402  (Demo/scripts/agents/deploy_agents.py; read-only reuse)

NAME = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
B_INSTRUCTIONS = (
    "You are a throwaway connectivity test agent of the walking skeleton. Call the tool get_presentation_documents exactly once with presentation_ref set to GS-B-1. "
    "Then reply with the single word DONE, whatever the tool answered."
)
_SECRET = re.compile(r"(?i)(bearer\s+\S+|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)")


def short(text: Any, limit: int = 160) -> str:
    return _SECRET.sub("[redacted]", str(text))[:limit]


# ---------------------------------------------------------------------------------------------------------------------------------------
# pure helpers (unit-tested)
# ---------------------------------------------------------------------------------------------------------------------------------------
def b_definition(deployment: str, server_url: str, connection: str) -> dict[str, Any]:
    """Prompt agent with ONE MCP tool bound to the given project connection; approvals are required so the harness decides."""
    return {
        "kind": "prompt", "model": deployment, "instructions": B_INSTRUCTIONS,
        "tools": [{"type": "mcp", "server_label": "mcp_tf_extraction", "server_url": server_url, "project_connection_id": connection,
                   "allowed_tools": ["get_presentation_documents"], "require_approval": "always"}],
    }


def b_connection_body(server_url: str, audience: str | None = None) -> dict[str, Any]:
    """Same shape as `deploy_agents.plan_connections` (G0-proven): RemoteTool, ProjectManagedIdentity, audience = the tools app's App ID URI (config `toolsAudience` or ENTRA_TOOLS_APP_ID_URI)."""
    return {"properties": {"category": "RemoteTool", "target": server_url, "authType": "ProjectManagedIdentity", "isSharedToAll": False,
                           "audience": audience or da.tools_audience(), "metadata": {"ApiType": "Azure"}}}


def validate_config(cfg: Mapping[str, Any]) -> None:
    if not str(cfg.get("endpoint", "")).startswith("https://"):
        raise da.DeployError("config.endpoint must be an https project endpoint")
    if not re.match(r"^/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[^/]+/providers/Microsoft.CognitiveServices/accounts/[^/]+$", str(cfg.get("accountId", ""))):
        raise da.DeployError("config.accountId must be the Foundry account resource ID")
    for key in ("connection", "agent", "projectName"):
        if not NAME.match(str(cfg.get(key, ""))):
            raise da.DeployError(f"config.{key} is not a valid name")
    if not str(cfg.get("serverUrl", "")).endswith("/mcp-tf-extraction/mcp"):
        raise da.DeployError("config.serverUrl must be the extraction MCP endpoint (the throwaway agent is bound to it on purpose)")


def summarize_response(status: int, data: Any) -> dict[str, Any]:
    """Counts and short texts of one Responses reply. MCP errors are the ones Foundry reports when API Management refuses the call (400 or 424 text), never the APIM status."""
    out: dict[str, Any] = {"http": status, "status": None, "approvalRequests": 0, "mcpCalls": 0, "mcpErrors": [], "outputTypes": [], "error": None}
    if not isinstance(data, dict):
        return out
    out["status"] = data.get("status")
    out["id"] = data.get("id")
    err = data.get("error")
    if err:
        out["error"] = short(err.get("message") if isinstance(err, dict) else err)
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        t = str(item.get("type"))
        out["outputTypes"].append(t)
        if t == "mcp_approval_request":
            out["approvalRequests"] += 1
        elif t == "mcp_call":
            out["mcpCalls"] += 1
            if item.get("error"):
                e = item["error"]
                out["mcpErrors"].append(short(e.get("message") if isinstance(e, dict) else e))
    return out


def approval_items(data: Any) -> list[dict[str, Any]]:
    return [{"type": "mcp_approval_response", "approval_request_id": it["id"], "approve": True}
            for it in (data.get("output") or []) if isinstance(it, dict) and it.get("type") == "mcp_approval_request" and it.get("id")] if isinstance(data, dict) else []


# ---------------------------------------------------------------------------------------------------------------------------------------
# calls
# ---------------------------------------------------------------------------------------------------------------------------------------
def responses_url(endpoint: str) -> str:
    return endpoint.rstrip("/") + "/openai/v1/responses"


def create_response(api: Any, endpoint: str, agent: str, input_: Any, previous: str | None = None) -> tuple[int, Any]:
    body: dict[str, Any] = {"agent_reference": {"type": "agent_reference", "name": agent}, "input": input_}
    if previous:
        body["previous_response_id"] = previous
    return api.call("POST", responses_url(endpoint), da.FOUNDRY_SCOPE, body)


def invoke(api: Any, endpoint: str, agent: str, text: str, *, approve: bool, max_rounds: int, clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    t0 = clock()
    status, data = create_response(api, endpoint, agent, text)
    summary = summarize_response(status, data)
    total = {"approvalRequests": summary["approvalRequests"], "mcpCalls": summary["mcpCalls"], "mcpErrors": list(summary["mcpErrors"])}
    ids = [summary.get("id")] if summary.get("id") else []
    rounds = 0
    while approve and rounds < max_rounds and approval_items(data) and isinstance(data, dict) and data.get("id"):
        rounds += 1
        status, data = create_response(api, endpoint, agent, approval_items(data), previous=data["id"])
        s = summarize_response(status, data)
        total["approvalRequests"] += s["approvalRequests"]
        total["mcpCalls"] += s["mcpCalls"]
        total["mcpErrors"] += s["mcpErrors"]
        summary = s
        if s.get("id"):
            ids.append(s["id"])
    return {"agent": agent, "http": summary["http"], "status": summary["status"], "error": summary["error"], "rounds": rounds, "approvalRequests": total["approvalRequests"],
            "mcpCalls": total["mcpCalls"], "mcpErrors": total["mcpErrors"][:6], "toolCallAttempted": bool(total["mcpCalls"] or total["approvalRequests"]),
            "responseIds": ids, "elapsedMs": int((clock() - t0) * 1000)}


def create_b(api: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
    validate_config(cfg)
    conn_path = f"{cfg['accountId']}/projects/{cfg['projectName']}/connections/{cfg['connection']}"
    st, resp = api.arm("PUT", conn_path, da.CONNECTION_API, b_connection_body(str(cfg["serverUrl"]), str(cfg["toolsAudience"]) if cfg.get("toolsAudience") else None))
    if st not in (200, 201):
        raise da.DeployError(f"connection {cfg['connection']} failed: {da.err_text(st, resp)}")
    definition = b_definition(str(cfg["deployment"]), str(cfg["serverUrl"]), str(cfg["connection"]))
    body = {"definition": definition, "description": "CS22 walking-skeleton throwaway agent (removed after the PR-04 replay)"}
    endpoint = str(cfg["endpoint"]).rstrip("/")
    errors = []
    version = None
    for url, payload in ((f"{endpoint}/agents/{cfg['agent']}/versions?api-version={da.AGENTS_API}", body), (f"{endpoint}/agents?api-version={da.AGENTS_API}", {"name": cfg["agent"], **body})):
        st, data = api.call("POST", url, da.FOUNDRY_SCOPE, payload)
        if st in (200, 201) and isinstance(data, dict):
            version = data.get("version") or ((data.get("versions") or {}).get("latest") or {}).get("version")
            break
        errors.append(da.err_text(st, data))
    else:
        raise da.DeployError("creating the throwaway agent failed: " + "; ".join(errors))
    return {"created": True, "agent": cfg["agent"], "version": version, "connection": cfg["connection"], "project": cfg["projectName"]}


def remove_b(api: Any, cfg: Mapping[str, Any]) -> dict[str, Any]:
    validate_config(cfg)
    endpoint = str(cfg["endpoint"]).rstrip("/")
    conn_path = f"{cfg['accountId']}/projects/{cfg['projectName']}/connections/{cfg['connection']}"
    ast, adata = api.call("DELETE", f"{endpoint}/agents/{cfg['agent']}?api-version={da.AGENTS_API}", da.FOUNDRY_SCOPE)
    cst, cdata = api.arm("DELETE", conn_path, da.CONNECTION_API)
    agent_gone = api.call("GET", f"{endpoint}/agents/{cfg['agent']}?api-version={da.AGENTS_API}", da.FOUNDRY_SCOPE)[0] == 404
    conn_gone = api.arm("GET", conn_path, da.CONNECTION_API)[0] == 404
    ok_delete = ast in (200, 202, 204, 404) and cst in (200, 202, 204, 404)
    return {"removed": bool(ok_delete and agent_gone and conn_gone), "agentDeleteHttp": ast, "connectionDeleteHttp": cst, "agentGone": agent_gone, "connectionGone": conn_gone}


def main(argv: list[str] | None = None, api: Any = None) -> int:
    ap = argparse.ArgumentParser(prog="skeleton_foundry")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("invoke")
    pi.add_argument("--endpoint", required=True)
    pi.add_argument("--agent", required=True)
    g = pi.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--text-file")
    pi.add_argument("--approve", action="store_true")
    pi.add_argument("--max-rounds", type=int, default=4)
    for n in ("create-b", "remove-b"):
        sub.add_parser(n).add_argument("--config", required=True)
    ns = ap.parse_args(argv)
    if api is None:
        da.tf_tls.apply()   # DEV-005: classical TLS key-exchange groups (TF_TLS_GROUPS, default X25519:P-256) before the first HTTPS call of the real client; off with TF_TLS_GROUPS=off
    api = api or da.Api()
    try:
        if ns.cmd == "invoke":
            if not str(ns.endpoint).startswith("https://") or not NAME.match(ns.agent):
                raise da.DeployError("endpoint must be https and the agent name a valid name")
            text = ns.text if ns.text is not None else Path(ns.text_file).read_text(encoding="utf-8")
            result = invoke(api, ns.endpoint, ns.agent, text, approve=ns.approve, max_rounds=ns.max_rounds)
        else:
            cfg = json.loads(Path(ns.config).read_text(encoding="utf-8"))
            result = create_b(api, cfg) if ns.cmd == "create-b" else remove_b(api, cfg)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": type(exc).__name__, "message": short(exc, 300)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
