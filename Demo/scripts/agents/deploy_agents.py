"""Deploy the six CS22 agents to their own Foundry projects: connections, agent versions, verification, optional tracing link.

ORIGIN: adapted from the LLD agent deployment pack `deploy/deploy_agents.py` (read-only source, the LLD agent deployment pack (not included in this repository)),
which creates one new version per agent and wires its identity. What changed, and why (full list in the P10/P08 change record):

* input is the GENERATED build output `Demo/src/agents/build/out/**` of the implementation (agent.yaml, compiled instructions, output schemas), not the pack tree;
* no hard-coded `ENVS` table: a non-secret JSON config built by `Deploy-Agents.ps1` from the azd outputs gives the per-agent project endpoint map (`FOUNDRY_PROJECTS`), the account,
  the APIM name and the MCP endpoints (`APIM_MCP_ENDPOINTS`); `--agents` takes a subset (the walking skeleton passes `extraction`);
* the preflight ACCEPTS `GlobalStandard` (the pack allowed only ProvisionedManaged and Standard), still requires `NoAutoUpgrade` and the pinned model version, and checks the guardrail policy;
* it creates the project connections itself, one per MCP server in the agent's OWN project: `conn-<agent>-<server>` (names are unique per Foundry account, G0 D18), category RemoteTool,
  auth `ProjectManagedIdentity`, audience = the tools app's App ID URI from `ENTRA_TOOLS_APP_ID_URI` (config `toolsAudience`; APIM's tf-tools-audience is the client ID, interfaces section 2), target `APIM_MCP_ENDPOINTS[server]`
  (proven shape: probe PR-04, api-version 2025-04-01-preview, metadata ApiType=Azure); waits for the documented propagation (about 120 s) after a change;
* `create_version` is kept (REST `POST /agents/<name>/versions?api-version=v1`, the same operation the SDK wraps; the SDK is not required because it cannot be installed on Windows arm64 with
  Python 3.14, G0) and so is the metadata-hash idea, extended: the version metadata carries `definition_sha256` (the whole definition) and an unchanged definition creates no new version;
* principal IDs are read by documented fields (the config's FOUNDRY_PROJECTS map), not guessed from SDK attributes; the app-role check is READ ONLY (the postprovision hook grants roles);
* the `tf-ks-*` named values are only READ here (created create-if-absent by the hook, interfaces section 8); nothing here writes APIM;
* a verification step lists each agent's tools from the stored definition and reports the APIM allow-list status: `tf-agent-oid-<agent>` equals the project principal ID, the kill switch value,
  and whether the MCP APIs expose every allowed tool (a tool call refused by APIM reaches Foundry as 400 or 424, never 403, G0 D23, so the cause is read from APIM, not from a run);
* tracing: when `--link-tracing` is set, each project gets an `AppInsights` connection to the shared Application Insights (the connection string comes from the process environment,
  never from disk or output), because Bicep does not link it (infra/modules/ai/foundry.bicep). Best effort: a failure is a warning (unproven API shape, confirm);
* fallback from G0 (pass-through MCP, gpt-5.4) is a parameter of the build/config (`model`/deployment names come from agent.yaml), not a fork;
* stale agents (DEV-031): a Foundry account re-created under the same name after `azd down --purge` returns the OLD agents, whose Entra Agent Identity is gone (every call: 403 AgentIdentityDisabled). Before
  an agent is kept on a hash match, its `instance_identity.principal_id` is read in Graph (missing or disabled = stale: the agent is deleted with all versions and created again), and a smoke call after the deploy
  (`--no-smoke` skips it) treats 403 AgentIdentityDisabled as stale too. `--delete-all` (used by the predown hook) deletes every demo agent of every project BEFORE the account is purged;
* tools binding (DEV-002): the audience a tool call's token is minted for is bound in the PROJECT CONNECTION (`audience`, ProjectManagedIdentity), which Foundry resolves and caches per
  connection and agent; it is not in the agent definition, so the definition hash cannot see it. A same-named account re-created after a purge kept `tf-extraction` and its connection (hash match,
  identity enabled) and went on minting tokens for a DELETED tools app (APIM: "Audience is not valid"). Every agent version therefore records `tools_binding` in its metadata (a fingerprint of the
  tools App ID URI and the tools app CLIENT ID, config `toolsAudience` / `toolsClientId`). A stored agent with a missing or different binding, a connection that is missing or differs from the plan,
  or a smoke call refused on a tool call (HTTP 401 / 403 / 424, `tool_user_error`) while the connections were kept, is DELETED together with its connections and created again; a smoke call that
  is still refused fails the deploy, with the APIM-side cause (`ApiManagementGatewayLogs`, config `logAnalyticsWorkspaceId`) when it can be read;
* a project that answers 404 "Project not found" or 404 "Subdomain does not map to a resource" shortly after provisioning is waited for (DEV-040; DEV-062: up to 900 s, `TF_AGENTS_READY_WAIT_S` /
  `--ready-wait-seconds`); transient SSL / connection / 429 / 5xx errors are retried with a bounded back-off, TLS verification stays on (DEV-042);
* readiness gate (DEV-062): ARM says `Succeeded` long before the data plane of a re-created Foundry account is consistent (30 to 70 % of reads and most writes answered 404 for more than an
  hour). Before the first connection or agent is written, `wait_data_plane_stable` requires `--ready-reads` (default 5) CONSECUTIVE good reads of the agent over at least `--ready-min-seconds` (default 60)
  and fails with the counts of every answer it saw when the bounded window runs out. `--no-ready-check` skips it;
* TLS key-exchange groups (DEV-005): `tf_tls.apply()` restricts the groups the operator-side client offers to `TF_TLS_GROUPS` (default `X25519:P-256`), because OpenSSL 3.5's default hybrid post-quantum
  key share is dropped by part of the regional front end (`SSLEOFError` on about 90 % of handshakes). Verification stays on. Not applied inside Azure;
* no key, token or secret is ever written to disk or printed: tokens live in memory, output lines carry names, versions, hashes and statuses only.

Usage:  python deploy_agents.py --config <config.json> [--agents extraction,examination|all] [--dry-run] [--force] [--skip-connections] [--link-tracing] [--verify-only]
Needs:  Python 3.12+, `requests`, `pyyaml` (Demo/scripts/agents/requirements.txt) and an `az` login of the deployment principal (the interactive operator, or the certificate service principal
        of DEMO_AUTH_MODE=Spn) that holds Foundry User on the account.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))  # tf_tls.py sits next to this file (importers such as skeleton_foundry.py add this folder too)
import tf_tls  # noqa: E402  (DEV-005: TLS key-exchange groups of the operator-side client)

AGENTS = ("extraction", "examination", "sharia", "screening", "release", "supervisor")
FOUNDRY_USER_ROLE_ID = "53ca6127-db72-4b80-b1b0-d745d6d5456d"  # formerly "Azure AI User"; by ID, never by name (G0 D10)
ALLOWED_SKUS = ("GlobalStandard", "ProvisionedManaged", "Standard")
TOOLS_AUDIENCE_ENV = "ENTRA_TOOLS_APP_ID_URI"  # written to the azd environment by New-EntraApps.ps1 / preprovision (the App ID URI of the tools app): never hard-coded here
TOOLS_CLIENT_ENV = "ENTRA_TOOLS_CLIENT_ID"  # the CLIENT ID of the tools app (the token `aud` of a v2 token); part of the tools binding fingerprint
TOOL_REFUSAL_STATUSES = (401, 403, 424)  # a tool call refused by APIM reaches Foundry as 400 or 424 (G0 D23); 401/403 are failures of the smoke call as well
TOOL_ERROR_CODES = ("tool_user_error",)
SCHEMA_PROBE_ATTEMPTS = 2  # RC-1: the model's own answer decides, so one retry before the deploy fails
SCHEMA_PROBE_MISSING = "NO_ITEM_SCHEMA"
LOG_ANALYTICS = "https://api.loganalytics.io"
ARM = "https://management.azure.com"
GRAPH = "https://graph.microsoft.com/v1.0"
FOUNDRY_SCOPE = "https://ai.azure.com"
APIM_API = "2024-05-01"
APIM_MCP_API = "2025-09-01-preview"
CONNECTION_API = "2025-04-01-preview"  # proven by G0 PR-04
ACCOUNT_API = "2025-06-01"
AGENTS_API = "v1"
PLACEHOLDER_GATEWAY = "https://apim-gateway.invalid"
GRAPH_BETA = "https://graph.microsoft.com/beta"
GRAPH_SCOPE = "https://graph.microsoft.com"
DEMO_AGENT_PREFIXES = ("tf-", "skeleton-")  # names the demo (and the walking skeleton's throwaway agents) create; anything else in a demo project is only reported


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


PROJECT_READY_WAIT_S = _env_int("TF_AGENTS_READY_WAIT_S", 900)  # DEV-040 / DEV-062: a project of a new or re-created account answers 404 "Project not found" / "Subdomain does not map to a resource" for minutes, once for over an hour
PROJECT_READY_STEP_S = 15
READY_CONSECUTIVE_READS = 5  # DEV-062: consecutive good data-plane reads before anything is written ...
READY_MIN_WINDOW_S = 60.0  # ... over at least this many seconds
TRANSPORT_ATTEMPTS = 5  # DEV-042: intermittent SSL EOF / connection resets from the operator network; bounded, never disables TLS verification
TRANSPORT_BASE_S = 2.0
TRANSPORT_CAP_S = 30.0
RETRY_STATUSES = (429, 502, 503, 504)
_NAME = re.compile(r"^[a-z][a-z0-9-]{1,62}$")
_GUID = re.compile(r"^[0-9a-fA-F-]{36}$")


class DeployError(Exception):
    """A failure with a message that is safe to print."""


# ---------------------------------------------------------------------------------------------------------------------------------------
# pure helpers (unit-tested)
# ---------------------------------------------------------------------------------------------------------------------------------------
def sha(data: bytes | str) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def load_yaml(path: Path) -> dict[str, Any]:
    import yaml  # PyYAML (Demo/src/agents/build/requirements.txt pins 6.0.3)

    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict):
        raise DeployError(f"{path.name} is not a YAML mapping")
    return data


def resolve_placeholders(text: str, values: Mapping[str, str]) -> str:
    """`${NAME}` placeholders of agent.yaml (guardrail ID). A placeholder without a value is an error: never send a half-resolved ID."""

    def sub(m: re.Match[str]) -> str:
        if m.group(1) not in values or not values[m.group(1)]:
            raise DeployError(f"no value for placeholder ${{{m.group(1)}}}")
        return values[m.group(1)]

    return re.sub(r"\$\{([A-Z_]+)\}", sub, text)


def server_from_url(url: str) -> str:
    """`https://apim-gateway.invalid/mcp-tf-extraction/mcp` -> `mcp-tf-extraction`."""
    m = re.match(r"^https://[^/]+/(mcp-tf-[a-z-]+)/mcp$", url)
    if not m:
        raise DeployError(f"unexpected MCP server_url shape: {url}")
    return m.group(1)


def stored_allowed_tools(value: Any) -> list[str]:
    """Tool names of a STORED agent tool's `allowed_tools` (DEV-109). The service returns the allow-list either as a plain list or as an object `{"tool_names": [...]}`;
    `list()` of the object gave the key (`['tool_names']`) instead of the names."""
    if isinstance(value, Mapping):
        value = value.get("tool_names") or []
    if isinstance(value, (list, tuple)):
        return [str(n) for n in value]
    return []


def mcp_target(server: str, config: Mapping[str, Any]) -> str:
    """Target of the connection and `server_url` of the tool: APIM_MCP_ENDPOINTS[server], else `<gateway>/<server>/mcp`."""
    endpoints = config.get("apimMcpEndpoints") or {}
    if server in endpoints:
        url = str(endpoints[server])
    else:
        gw = str(config.get("apimGatewayUrl", "")).rstrip("/")
        if not gw:
            raise DeployError("neither APIM_MCP_ENDPOINTS nor APIM_GATEWAY_URL is known")
        url = f"{gw}/{server}/mcp"
    if not url.startswith("https://") or PLACEHOLDER_GATEWAY in url:
        raise DeployError(f"MCP target for {server} is not a real https endpoint")
    return url


def connection_name(agent: str, server: str) -> str:
    return f"conn-{agent}-{server}"


def build_definition(spec: Mapping[str, Any], compiled: str, text_format: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
    """The agent definition (pack `definition()` mapping, REST field names): kind prompt, model deployment, instructions, MCP tools, strict JSON output, guardrail, reasoning, token cap."""
    values = {
        "AZURE_SUBSCRIPTION_ID": str(config.get("subscriptionId", "")),
        "AZURE_RESOURCE_GROUP": str(config.get("resourceGroup", "")),
        "FOUNDRY_ACCOUNT_NAME": str(config.get("foundryAccountName", "")),
    }
    tools = []
    for t in spec["tools"]:
        if not t.get("allowed_tools"):
            raise DeployError(f"{spec['name']}: allowed_tools must not be empty (an empty list allows every tool of the server)")
        server = server_from_url(t["server_url"])
        tools.append({
            "type": t["type"],
            "server_label": t["server_label"],
            "server_url": mcp_target(server, config),
            "project_connection_id": t["project_connection_id"],
            "allowed_tools": list(t["allowed_tools"]),
            "require_approval": t["require_approval"],
        })
    d: dict[str, Any] = {
        "kind": "prompt",
        "model": spec["model"]["deployment"],
        "instructions": compiled,
        "tools": tools,
        "text": {"format": dict(text_format)},
        "rai_config": {"rai_policy_name": resolve_placeholders(spec["guardrail"]["rai_policy_id"], values)},
    }
    st = spec["model"]["settings"]
    if "temperature" in st:  # the demo build does not set it (A26: the documented default applies); honoured if a future build sets it
        d["temperature"] = st["temperature"]
    if "reasoning_effort" in st:
        d["reasoning"] = {"effort": st["reasoning_effort"]}
    if "max_output_tokens" in st:
        d["max_output_tokens"] = st["max_output_tokens"]
    return d


def definition_hash(definition: Mapping[str, Any]) -> str:
    return sha(canonical(definition))


def check_deployment(spec: Mapping[str, Any], deployment: Mapping[str, Any]) -> list[str]:
    """Preflight of the model deployment. Returns problems (empty = ok). GlobalStandard is accepted (the pack rejected it)."""
    problems = []
    sku = (deployment.get("sku") or {}).get("name")
    if sku not in ALLOWED_SKUS:
        problems.append(f"{spec['name']}: deployment type {sku} is not allowed (allowed: {', '.join(ALLOWED_SKUS)})")
    props = deployment.get("properties") or {}
    if props.get("versionUpgradeOption") != "NoAutoUpgrade":
        problems.append(f"{spec['name']}: model version is not pinned (versionUpgradeOption must be NoAutoUpgrade)")
    version = ((props.get("model") or {}).get("version"))
    if version != spec["model"]["version"]:
        problems.append(f"{spec['name']}: deployment model version {version} differs from agent.yaml {spec['model']['version']}")
    expected_model, live_model = spec["model"].get("model"), (props.get("model") or {}).get("name")      # A26/A34: the live deployment must hold the model the definition names (gpt-5.1 since A34)
    if expected_model and live_model and live_model != expected_model:
        problems.append(f"{spec['name']}: deployment model {live_model} differs from agent.yaml {expected_model}")
    return problems


def check_tools_contract(spec: Mapping[str, Any]) -> list[str]:
    """Containment re-check at deploy time (the build already enforces it): only MCP tools, own connections, action servers always ask for approval."""
    agent = spec["name"].removeprefix("tf-")
    problems = []
    for t in spec["tools"]:
        if t.get("type") != "mcp":
            problems.append(f"{spec['name']}: tool type {t.get('type')} is not allowed (MCP only)")
        if not str(t.get("project_connection_id", "")).startswith(f"conn-{agent}-"):
            problems.append(f"{spec['name']}: connection {t.get('project_connection_id')} is not the agent's own")
        if "actions" in str(t.get("server_url", "")) and t.get("require_approval") != "always":
            problems.append(f"{spec['name']}: action server {t.get('server_label')} must use require_approval always")
    return problems


def tools_audience(config: Mapping[str, Any] | None = None, environ: Mapping[str, str] | None = None) -> str:
    """The connection `audience`: the App ID URI of the tools app. From `config['toolsAudience']` (Deploy-Agents.ps1 passes ENTRA_TOOLS_APP_ID_URI), else the process environment.
    There is no built-in default: an environment that never created the app must stop here, not authenticate against a guessed audience."""
    env = os.environ if environ is None else environ
    value = str((config or {}).get("toolsAudience") or env.get(TOOLS_AUDIENCE_ENV) or "").strip()
    if not re.match(r"^(api|https)://[A-Za-z0-9._:/-]{3,200}$", value):
        raise DeployError(f"{TOOLS_AUDIENCE_ENV} is not set to the tools app's App ID URI (api://...): run preprovision (New-EntraApps.ps1) first")
    return value


def tools_client_id(config: Mapping[str, Any] | None = None, environ: Mapping[str, str] | None = None) -> str:
    """The CLIENT ID of the tools app (config `toolsClientId`, else ENTRA_TOOLS_CLIENT_ID), or '' when unknown. Unknown is not an error (the binding then covers the audience only), a malformed value is."""
    env = os.environ if environ is None else environ
    value = str((config or {}).get("toolsClientId") or env.get(TOOLS_CLIENT_ENV) or "").strip()
    if value and not _GUID.match(value):
        raise DeployError(f"{TOOLS_CLIENT_ENV} is not a GUID")
    return value.lower()


def binding_fingerprint(audience: str, client_id: str) -> str:
    """DEV-002: what a stored agent / connection is bound to (tools App ID URI + tools app client ID). Stored in the agent version metadata as `tools_binding`; 32 hex characters."""
    return sha(f"audience={audience}\nclient={client_id.lower()}")[:32]


def classify_smoke(status: int, data: Any) -> dict[str, Any]:
    """Reads the smoke answer. `toolRefused`: HTTP 401/403/424 (not AgentIdentityDisabled), or a `tool_user_error` (HTTP 400, or a failed response), i.e. the tool call of the agent was refused (DEV-002)."""
    code = error_code(data)
    text = err_text(status, data)
    failed = isinstance(data, dict) and data.get("status") == "failed"
    identity = "AgentIdentityDisabled" in f"{code} {text}"
    tool_error = code.lower() in TOOL_ERROR_CODES or "tool_user_error" in text.lower()
    refused = not identity and (status in TOOL_REFUSAL_STATUSES or (status in (200, 400) and tool_error) or (failed and tool_error))
    return {"http": status, "errorCode": code or None, "identityDisabled": identity, "toolRefused": refused, "detail": None if status == 200 and not failed else text}


def schema_probes(agent: str, spec: Mapping[str, Any], catalogue: Mapping[str, Any]) -> list[dict[str, Any]]:
    """RC-1: one probe per allowed tool of `agent` that has an array-of-objects parameter: {tool, param, names = the property names of one element}. Read from the generated tool catalogue."""
    allowed = {str(n) for t in spec.get("tools") or [] for n in t.get("allowed_tools") or []}
    out: list[dict[str, Any]] = []
    for srv in catalogue.get("servers") or []:
        if srv.get("agent") != f"tf-{agent}":
            continue
        for tool in srv.get("tools") or []:
            if tool.get("name") not in allowed:
                continue
            for param, sch in ((tool.get("input_schema") or {}).get("properties") or {}).items():
                items = sch.get("items") if isinstance(sch, Mapping) and sch.get("type") == "array" else None
                if isinstance(items, Mapping) and items.get("type") == "object" and items.get("properties"):
                    out.append({"tool": tool["name"], "param": param, "names": sorted(items["properties"]), "items": items})
                    break  # one array parameter per tool is enough to prove that the element type reaches the model
    return out


def schema_probe_prompt(probe: Mapping[str, Any]) -> str:
    return (f"Schema check, not a real step: do NOT call any tool. Look at the definition of your tool `{probe['tool']}`. As free text in any string field of your reply, write the JSON property names "
            f"of ONE element of its array parameter `{probe['param']}`, exactly as defined, comma separated. If you cannot see the element type, write {SCHEMA_PROBE_MISSING}.")


def _compare_imported(source: Any, imported: Any, where: str) -> list[str]:
    """Problems of one node of the schema Foundry imported, measured against the node of the tool catalogue it was built from. Descriptions and `enum` lists are NOT compared (Foundry drops every
    `enum`: harmless, the descriptions list the values and the services validate them). Object: every source property is present, every `required` name is defined in `properties` (an element
    that requires a property it does not define can never be built, with `additionalProperties: false`: the HP-1 defect, 13 properties and 14 required). Array: the `items` node is compared the same way."""
    if not isinstance(source, Mapping):
        return []
    if not isinstance(imported, Mapping):
        return [f"{where}: missing"]
    out: list[str] = []
    if source.get("type") and imported.get("type") != source.get("type"):
        return [f"{where}: type is {imported.get('type')!r}, the source says {source.get('type')!r}"]
    if source.get("type") == "array":
        return _compare_imported(source.get("items"), imported.get("items"), where + "[]") if isinstance(source.get("items"), Mapping) else []
    if source.get("type") != "object":
        return out
    sprops = source.get("properties") or {}
    iprops = imported.get("properties") if isinstance(imported.get("properties"), Mapping) else {}
    missing = [n for n in sprops if n not in iprops]
    if missing:
        out.append(f"{where}: properties missing in the imported schema: {', '.join(missing)}")
    undefined = [str(n) for n in imported.get("required") or [] if n not in iprops]
    if undefined:
        out.append(f"{where}: required but not defined in properties: {', '.join(undefined)} (no element can satisfy this schema)")
    for n, sub in sprops.items():
        if n in iprops:
            out += _compare_imported(sub, iprops[n], f"{where}.{n}")
    return out


def imported_schema_problems(items: list[Mapping[str, Any]], tool: str, param: str, source_items: Mapping[str, Any]) -> tuple[bool | None, list[str]]:
    """Reads the `mcp_list_tools` items of a Responses answer: the tool list Foundry imported from API Management and gave the model. (True, []) when `tool.param` carries every property of the
    source element and every required name is defined; (False, problems) otherwise; (None, [reason]) when the answer lists no tools at all (nothing to read: the probe cannot conclude)."""
    listings = [i for i in items if i.get("type") == "mcp_list_tools"]
    if not listings:
        return None, ["the probe answer has no mcp_list_tools item"]
    entry = next((t for i in listings for t in i.get("tools") or [] if isinstance(t, Mapping) and t.get("name") == tool), None)
    if entry is None:
        return False, [f"{tool}: not in the imported tool list"]
    schema = entry.get("input_schema") if "input_schema" in entry else entry.get("inputSchema")
    prop = ((schema or {}).get("properties") or {}).get(param) if isinstance(schema, Mapping) else None
    if not isinstance(prop, Mapping):
        return False, [f"{tool}.{param}: missing in the imported input schema"]
    problems = _compare_imported({"type": "array", "items": source_items}, prop, f"{tool}.{param}")
    return (not problems), problems


def classify_schema_probe(status: int, data: Any, names: list[str], source_items: Mapping[str, Any] | None = None, tool: str | None = None, param: str | None = None) -> dict[str, Any]:
    """Reads the answer of a schema probe.

    The decisive evidence is the IMPORTED tool schema in the answer (`mcp_list_tools`, given `source_items`, `tool` and `param`): `ok` is False when an element property of the source is missing
    or a `required` name is not defined (HP-1: Foundry dropped `bbox` and still required it, the model saw `fields` as `never[]`, while the model still NAMED `bbox` from the description; turn
    242 passed on that false positive). The model's own list of names is secondary information (`missing`, `namesOk`) and decides only when the answer lists no tools, as before:
    `ok` is True when every name is in the model's output as a whole word and {SCHEMA_PROBE_MISSING} is not; False when the answer is complete but misses names; None when nothing can be
    concluded (HTTP other than 200, a failed response, or the model called a tool instead of answering)."""
    out = data.get("output") if isinstance(data, dict) else None
    items = [i for i in (out or []) if isinstance(i, dict)]
    called = any(i.get("type") in ("mcp_call", "function_call") for i in items)
    failed = isinstance(data, dict) and data.get("status") == "failed"
    if status != 200 or failed or not items or (called and source_items is None):
        return {"http": status, "ok": None, "missing": [], "toolCalled": called, "detail": "tool called instead of answering" if called else err_text(status, data)[:200]}
    imported, problems = (None, []) if source_items is None or not tool or not param else imported_schema_problems(items, tool, param, source_items)
    text = json.dumps([i for i in items if i.get("type") == "message"], ensure_ascii=False)
    missing = [n for n in names if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", text)]
    marked = SCHEMA_PROBE_MISSING in text
    names_ok = not missing and not marked
    if imported is not None:
        return {"http": status, "ok": imported, "imported": imported, "importedProblems": problems, "missing": missing, "namesOk": names_ok, "toolCalled": called,
                "detail": None if imported else "imported tool schema: " + "; ".join(problems)}
    if called:
        return {"http": status, "ok": None, "missing": [], "toolCalled": True, "detail": "tool called instead of answering"}
    return {"http": status, "ok": names_ok, "imported": None, "importedProblems": problems, "missing": missing, "namesOk": names_ok, "toolCalled": False, "detail": None if names_ok else
            f"names not seen: {', '.join(missing) or 'none'}{'; the model reports ' + SCHEMA_PROBE_MISSING if marked else ''}"}


def plan_connections(spec: Mapping[str, Any], agent: str, config: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One connection per MCP server of the agent, in the agent's own project, with the ARM body of the G0-proven shape."""
    out = []
    audience = tools_audience(config)
    for t in spec["tools"]:
        server = server_from_url(t["server_url"])
        name = t["project_connection_id"]
        if name != connection_name(agent, server):
            raise DeployError(f"{spec['name']}: connection '{name}' does not follow conn-<agent>-<server>")
        out.append({
            "name": name,
            "server": server,
            "body": {"properties": {"category": "RemoteTool", "target": mcp_target(server, config), "authType": "ProjectManagedIdentity",
                                    "isSharedToAll": False, "audience": audience, "metadata": {"ApiType": "Azure"}}},
        })
    return out


def connection_up_to_date(existing: Mapping[str, Any] | None, body: Mapping[str, Any]) -> bool:
    if not existing:
        return False
    p = existing.get("properties") or {}
    want = body["properties"]
    return p.get("target") == want["target"] and p.get("authType") == want["authType"] and p.get("audience") == want["audience"] and p.get("category") == want["category"]


def allow_list_status(agent: str, principal_id: str, named_values: Mapping[str, str | None], exposed: Mapping[str, list[str] | None], allowed: Mapping[str, list[str]]) -> dict[str, Any]:
    """APIM allow-list status of one agent from READ-ONLY facts. `named_values` maps name -> value (None when missing); `exposed` maps MCP server -> tool names (None when unreadable)."""
    oid = named_values.get(f"tf-agent-oid-{agent}")
    ks = named_values.get(f"tf-ks-{agent}")
    missing: dict[str, list[str]] = {}
    unreadable = []
    for server, tools in allowed.items():
        got = exposed.get(server)
        if got is None:
            unreadable.append(server)
        else:
            gap = sorted(set(tools) - set(got))
            if gap:
                missing[server] = gap
    return {
        "allowListOid": "match" if oid and oid.lower() == principal_id.lower() else ("missing" if oid is None else "mismatch"),
        "killSwitch": ks if ks is not None else "missing",
        "killSwitchArmed": ks == "running",
        "toolsMissingInApim": missing,
        "serversUnreadable": unreadable,
        "ok": bool(oid and oid.lower() == principal_id.lower() and ks is not None and not missing and not unreadable),
    }


# ---------------------------------------------------------------------------------------------------------------------------------------
# HTTP (thin, injectable)
# ---------------------------------------------------------------------------------------------------------------------------------------
def signin_hint(environ: dict[str, str] | None = None) -> str:
    """How to sign in again, by DEMO_AUTH_MODE: the certificate service principal (`Spn`, no MFA, the PEM path is not a secret) or the interactive operator (default). Never prints a secret."""
    env = os.environ if environ is None else environ
    tenant = env.get("AZURE_TENANT_ID") or "<AZURE_TENANT_ID>"
    if str(env.get("DEMO_AUTH_MODE", "")).strip().lower() == "spn":
        cid = env.get("DEMO_DEPLOYER_CLIENT_ID", "<DEMO_DEPLOYER_CLIENT_ID>")
        return (f"DEMO_AUTH_MODE=Spn: sign in with: az login --service-principal --username {cid} --certificate <deployer PEM path> --tenant {tenant} "
                "(or run the script through Deploy-Agents.ps1, which signs in by itself)")
    return f"sign in with: az login --tenant {tenant}"


_TRANSIENT_AZ = re.compile(r"(?i)SSLError|UNEXPECTED_EOF|EOF occurred in violation|ConnectionResetError|Connection aborted|forcibly closed|ConnectTimeout|ReadTimeout")


def az_token(resource: str, *, sleep: Callable[[float], None] = time.sleep) -> str:
    az = shutil.which("az")
    if not az:
        raise DeployError("Azure CLI (az) is not on PATH")
    for attempt in range(1, 4):
        out = subprocess.run([az, "account", "get-access-token", "--resource", resource, "--query", "accessToken", "-o", "tsv"], capture_output=True, text=True, timeout=120)
        if out.returncode == 0:
            return out.stdout.strip()
        if attempt < 3 and _TRANSIENT_AZ.search(out.stderr or ""):  # DEV-042: az reaches Entra over the same unstable path
            sleep(retry_delay(attempt))
            continue
        break
    raise DeployError(f"az account get-access-token failed ({signin_hint()})")


def retry_delay(attempt: int, retry_after: float | None = None, *, base: float = TRANSPORT_BASE_S, cap: float = TRANSPORT_CAP_S) -> float:
    """Back-off before attempt `attempt + 1` (1-based): `retry-after` when the server gave one, else base * 2^(earlier-run); never more than `cap`."""
    return min(cap, max(float(retry_after or 0.0), base * (2 ** (attempt - 1))))


def send_with_retries(once: Callable[[], tuple[int, Any, float | None]], transient: tuple[type[BaseException], ...], *, attempts: int = TRANSPORT_ATTEMPTS,
                      sleep: Callable[[float], None] = time.sleep) -> tuple[int, Any]:
    """Runs `once() -> (status, data, retry_after)` and retries, bounded, on `transient` transport exceptions (SSL EOF, connection reset, timeout) and on 429/502/503/504 (DEV-042).
    TLS verification stays ON: only the failed attempt is repeated. The last transport exception is raised when every attempt failed; the last HTTP status is returned."""
    for attempt in range(1, attempts + 1):
        try:
            status, data, retry_after = once()
        except transient:
            if attempt >= attempts:
                raise
            sleep(retry_delay(attempt))
            continue
        if status in RETRY_STATUSES and attempt < attempts:
            sleep(retry_delay(attempt, retry_after))
            continue
        return status, data
    raise AssertionError("unreachable")


def is_project_not_ready(status: int, data: Any) -> bool:
    """DEV-040 / DEV-062: HTTP 404 whose error says the PROJECT is not found, or that the custom SUBDOMAIN does not map to a resource (not the agent): the data plane of a fresh or re-created
    project is not ready yet. Both answers alternate with good ones for a while, so both are 'not ready'."""
    if status != 404 or not isinstance(data, dict):
        return False
    e = data.get("error", data)
    text = (e.get("message") if isinstance(e, dict) else str(e)) or ""
    code = str(e.get("code", "")) if isinstance(e, dict) else ""
    low = f"{code} {text}".lower()
    return "project not found" in low or "subdomain does not map" in low or code.lower() == "projectnotfound"


def error_code(data: Any) -> str:
    e = data.get("error") if isinstance(data, dict) else None
    return str(e.get("code") or "") if isinstance(e, dict) else ""


class Api:
    """REST client. A fresh token per call (an interactive MFA user, or the certificate service principal: `az` renews either). `send` is replaceable in tests."""

    def __init__(self, send: Callable[..., tuple[int, Any]] | None = None, token: Callable[[str], str] = az_token) -> None:
        self._send = send or self._requests_send
        self._token = token

    @staticmethod
    def _requests_send(method: str, url: str, headers: dict[str, str], body: Any) -> tuple[int, Any]:
        import requests

        def once() -> tuple[int, Any, float | None]:
            r = requests.request(method, url, headers=headers, json=body, timeout=90)  # verify stays at its default (True)
            try:
                data = r.json() if r.text else None
            except ValueError:
                data = None
            try:
                retry_after = float(r.headers.get("retry-after", "")) if r.headers.get("retry-after") else None
            except ValueError:
                retry_after = None
            return r.status_code, data, retry_after

        return send_with_retries(once, (requests.exceptions.SSLError, requests.exceptions.ConnectionError, requests.exceptions.Timeout, requests.exceptions.ChunkedEncodingError))

    def call(self, method: str, url: str, scope: str, body: Any = None) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {self._token(scope)}", "Content-Type": "application/json"}
        return self._send(method, url, headers, body)

    def arm(self, method: str, path: str, api: str, body: Any = None) -> tuple[int, Any]:
        sep = "&" if "?" in path else "?"
        return self.call(method, f"{ARM}{path}{sep}api-version={api}", ARM, body)


def err_text(status: int, data: Any) -> str:
    msg = ""
    if isinstance(data, dict):
        e = data.get("error")
        msg = (e.get("message") if isinstance(e, dict) else str(e)) or ""
    msg = re.sub(r"(?i)(bearer\s+)\S+|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*", "[redacted]", str(msg))
    return f"HTTP {status} {msg[:200]}".strip()


# ---------------------------------------------------------------------------------------------------------------------------------------
# deployment
# ---------------------------------------------------------------------------------------------------------------------------------------
class ReadyTracker:
    """Pure (DEV-062): counts the data-plane reads of the readiness gate. Ready = `need` consecutive good reads that span at least `min_window_s` seconds (first good read of the run to the last)."""

    def __init__(self, need: int = READY_CONSECUTIVE_READS, min_window_s: float = READY_MIN_WINDOW_S) -> None:
        self.need, self.min_window_s = need, min_window_s
        self.reads = self.good = self.streak = self.best = 0
        self.streak_start = 0.0
        self.answers: dict[str, int] = {}
        self.last = ""

    def record(self, ok: bool, label: str, now: float) -> None:
        self.reads += 1
        self.answers[label] = self.answers.get(label, 0) + 1
        self.last = label
        if ok:
            self.good += 1
            if self.streak == 0:
                self.streak_start = now
            self.streak += 1
            self.best = max(self.best, self.streak)
        else:
            self.streak = 0

    def ready(self, now: float) -> bool:
        return self.streak >= self.need and (now - self.streak_start) >= self.min_window_s

    def summary(self) -> str:
        answers = ", ".join(f"{k} x{v}" for k, v in sorted(self.answers.items(), key=lambda kv: -kv[1])) or "none"
        return (f"{self.reads} reads, {self.good} good, longest run of consecutive good reads {self.best} (need {self.need} over at least {self.min_window_s:.0f}s); answers: {answers}; last: {self.last or 'none'}")


class Deployer:
    def __init__(self, config: Mapping[str, Any], root: Path, api: Api, *, dry_run: bool = False, force: bool = False, sleep: Callable[[float], None] = time.sleep, out: Callable[[Mapping[str, Any]], None] | None = None,
                 smoke: bool = False, ready_check: bool = False, ready_reads: int = READY_CONSECUTIVE_READS, ready_min_s: float = READY_MIN_WINDOW_S, ready_wait_s: float | None = None,
                 clock: Callable[[], float] = time.monotonic, schema_smoke: bool = False) -> None:
        self.cfg = config
        self.smoke_enabled = smoke
        self.schema_smoke_enabled = schema_smoke  # RC-1: main() turns it on with the smoke; the tests of the other steps leave it off (it is one more Responses call per array-of-objects tool)
        self._warned_client = False
        self.root = root  # Demo/src/agents
        self.api = api
        self.dry_run = dry_run
        self.force = force
        self.sleep = sleep
        self.clock = clock
        self.ready_check = ready_check  # DEV-062: the readiness gate before anything is written (main() turns it on; tests of the other steps leave it off)
        self.ready_reads, self.ready_min_s = ready_reads, ready_min_s
        self.ready_wait_s = float(PROJECT_READY_WAIT_S if ready_wait_s is None else ready_wait_s)
        self._out = out or (lambda o: print(json.dumps(o, sort_keys=True), flush=True))
        sub, rg, acct = config.get("subscriptionId"), config.get("resourceGroup"), config.get("foundryAccountName")
        if not (sub and rg and acct):
            raise DeployError("config needs subscriptionId, resourceGroup and foundryAccountName")
        self.account_id = f"/subscriptions/{sub}/resourceGroups/{rg}/providers/Microsoft.CognitiveServices/accounts/{acct}"
        self.apim_id = f"/subscriptions/{sub}/resourceGroups/{rg}/providers/Microsoft.ApiManagement/service/{config['apimName']}" if config.get("apimName") else ""

    # ---- inputs ----
    def project(self, agent: str) -> dict[str, Any]:
        p = (self.cfg.get("projects") or {}).get(agent)
        if not p or not p.get("name") or not p.get("endpoint") or not p.get("principalId"):
            raise DeployError(f"FOUNDRY_PROJECTS has no name, endpoint and principalId for '{agent}'")
        if not str(p["endpoint"]).startswith("https://") or not _GUID.match(str(p["principalId"])):
            raise DeployError(f"FOUNDRY_PROJECTS[{agent}] has an invalid endpoint or principalId")
        return p

    def load(self, agent: str) -> tuple[dict[str, Any], str, dict[str, Any]]:
        d = self.root / "build" / "out" / "agents" / f"tf-{agent}"
        spec = load_yaml(d / "agent.yaml")
        compiled = (self.root / spec["instructions"]["compiled_file"]).read_text(encoding="utf-8")
        text_format = json.loads((self.root / spec["output"]["text_format_file"]).read_text(encoding="utf-8"))
        return spec, compiled, text_format

    # ---- preflight ----
    def preflight(self, agent: str, spec: Mapping[str, Any]) -> list[str]:
        problems = check_tools_contract(spec)
        st, dep = self.api.arm("GET", f"{self.account_id}/deployments/{spec['model']['deployment']}", ACCOUNT_API)
        if st != 200:
            problems.append(f"{spec['name']}: model deployment {spec['model']['deployment']} not readable ({err_text(st, dep)})")
        else:
            problems += check_deployment(spec, dep)
        st, rai = self.api.arm("GET", f"{self.account_id}/raiPolicies/{spec['guardrail']['rai_policy']}", ACCOUNT_API)
        if st != 200:  # an unknown policy would fail open
            problems.append(f"{spec['name']}: guardrail policy {spec['guardrail']['rai_policy']} not found ({err_text(st, rai)})")
        op = self.cfg.get("operatorObjectId")
        if op:
            st, ra = self.api.arm("GET", f"{self.account_id}/providers/Microsoft.Authorization/roleAssignments?$filter=atScope()", "2022-04-01")
            if st == 200 and isinstance(ra, dict):
                mine = [a for a in ra.get("value", []) if str((a.get("properties") or {}).get("principalId", "")).lower() == str(op).lower()
                        and str((a.get("properties") or {}).get("roleDefinitionId", "")).lower().endswith(FOUNDRY_USER_ROLE_ID)]
                if not mine:
                    problems.append(f"the deployment principal (operator user or deployer service principal) does not hold the Foundry User role ({FOUNDRY_USER_ROLE_ID}) on the Foundry account: Owner alone cannot create agents (G0 D10). Bicep assigns it to AZURE_PRINCIPAL_ID with principalType AZURE_PRINCIPAL_TYPE (User or ServicePrincipal)")
            else:
                self._out({"warning": "operator role not verifiable", "detail": err_text(st, ra)})
        tools_sp = self.cfg.get("toolsServicePrincipalId")
        pid = self.project(agent)["principalId"]
        if tools_sp:
            role = spec["identity"]["app_role"]
            st, sp = self.api.call("GET", f"{GRAPH}/servicePrincipals/{tools_sp}?$select=appRoles", "https://graph.microsoft.com")
            # DEV-027: Graph refuses `appRoleAssignedTo?$filter=principalId eq ...` (HTTP 400 Request_UnsupportedQuery). The assignments granted TO the project identity are read from the
            # identity itself (`/servicePrincipals/{pid}/appRoleAssignments`, every page) and filtered here by resource and role.
            st2, have = self.read_app_role_assignments(pid)
            if st == 200 and st2 == 200:
                rid = next((r["id"] for r in sp.get("appRoles", []) if r.get("value") == role), None)
                if not rid or not any(str(a.get("appRoleId", "")).lower() == str(rid).lower() and str(a.get("resourceId", tools_sp)).lower() == str(tools_sp).lower() for a in have):
                    problems.append(f"project identity {pid} lacks app role {role}: run the postprovision hook (it grants Tools.<Agent>), then re-run")
            else:
                self._out({"warning": "app role not verifiable", "detail": err_text(st if st != 200 else st2, sp if st != 200 else have)})
        return problems

    def read_app_role_assignments(self, principal_id: str) -> tuple[int, Any]:
        """All app role assignments granted to a service principal (every page). Returns (status, list) or (status, error body) on a failed page."""
        url = f"{GRAPH}/servicePrincipals/{principal_id}/appRoleAssignments"
        items: list[Any] = []
        for _page in range(50):
            st, body = self.api.call("GET", url, "https://graph.microsoft.com")
            if st != 200 or not isinstance(body, dict):
                return st, body
            items.extend(body.get("value", []))
            url = body.get("@odata.nextLink") or ""
            if not url:
                break
        return 200, items

    # ---- connections ----
    def connection_states(self, agent: str, spec: Mapping[str, Any]) -> dict[str, str]:
        """READ ONLY: each planned connection is `ok` (as planned), `drift` (exists, differs: target, auth type, audience, category) or `missing`."""
        proj = self.project(agent)
        states: dict[str, str] = {}
        for c in plan_connections(spec, agent, self.cfg):
            st, cur = self.api.arm("GET", f"{self.account_id}/projects/{proj['name']}/connections/{c['name']}", CONNECTION_API)
            states[c["name"]] = ("ok" if connection_up_to_date(cur, c["body"]) else "drift") if st == 200 else "missing"
        return states

    def delete_connection(self, agent: str, name: str) -> None:
        proj = self.project(agent)
        st, resp = self.api.arm("DELETE", f"{self.account_id}/projects/{proj['name']}/connections/{name}", CONNECTION_API)
        if st not in (200, 202, 204, 404):
            raise DeployError(f"deleting connection {name} in {proj['name']} failed: {err_text(st, resp)}")

    def ensure_connections(self, agent: str, spec: Mapping[str, Any], recreate: bool = False) -> tuple[list[dict[str, Any]], bool]:
        """`recreate`: DEV-002, an existing connection is deleted and created again even when it matches the plan (Foundry resolves and caches the token audience per connection)."""
        proj = self.project(agent)
        results, changed = [], False
        for c in plan_connections(spec, agent, self.cfg):
            path = f"{self.account_id}/projects/{proj['name']}/connections/{c['name']}"
            st, cur = self.api.arm("GET", path, CONNECTION_API)
            if st == 200 and not recreate and connection_up_to_date(cur, c["body"]):
                results.append({"name": c["name"], "status": "unchanged"})
                continue
            if self.dry_run:
                results.append({"name": c["name"], "status": ("would-recreate" if recreate else "would-update") if st == 200 else "would-create"})
                continue
            if st == 200 and recreate:
                self.delete_connection(agent, c["name"])
            st2, resp = self.api.arm("PUT", path, CONNECTION_API, c["body"])
            if st2 not in (200, 201):
                raise DeployError(f"connection {c['name']} in {proj['name']} failed: {err_text(st2, resp)}")
            results.append({"name": c["name"], "status": ("recreated" if recreate else "updated") if st == 200 else "created"})
            changed = True
        return results, changed

    def link_tracing(self, agent: str) -> str:
        """Best effort: AppInsights connection to the shared Application Insights (the connection string comes from the environment, never from disk)."""
        conn_str = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING", "")
        appi = self.cfg.get("appInsightsResourceId", "")
        if not conn_str or not appi:
            return "skipped: no Application Insights connection string or resource ID"
        proj = self.project(agent)
        name = f"appi-{agent}"
        path = f"{self.account_id}/projects/{proj['name']}/connections/{name}"
        st, cur = self.api.arm("GET", path, CONNECTION_API)
        if st == 200 and (cur.get("properties") or {}).get("target") == appi:
            return "unchanged"
        if self.dry_run:
            return "would-link"
        body = {"properties": {"category": "AppInsights", "target": appi, "authType": "ApiKey", "isSharedToAll": False, "credentials": {"key": conn_str}, "metadata": {"ApiType": "Azure", "ResourceId": appi}}}
        st, resp = self.api.arm("PUT", path, CONNECTION_API, body)
        body = None  # the connection string leaves memory with the request
        return "linked" if st in (200, 201) else f"warning: {err_text(st, resp)}"

    # ---- Foundry data plane (project calls) ----
    def project_call(self, method: str, url: str, body: Any = None, *, wait_s: float | None = None) -> tuple[int, Any]:
        """A Foundry project data-plane call. HTTP 404 "Project not found" / "Subdomain does not map to a resource" is retried with a pause for up to `wait_s` seconds (default `ready_wait_s`, 900 s;
        DEV-040, DEV-062: a project of a new or re-created account is not ready for a long time and alternates between ready and not ready); the same for reads and writes.
        Any other answer, including 404 "agent not found", is returned at once."""
        wait_s = self.ready_wait_s if wait_s is None else wait_s
        waited = 0.0
        while True:
            st, data = self.api.call(method, url, FOUNDRY_SCOPE, body)
            if not is_project_not_ready(st, data) or waited >= wait_s:
                return st, data
            step = min(float(PROJECT_READY_STEP_S), wait_s - waited)
            self._out({"waiting": f"project not ready ({err_text(st, data)[:70]}), next try in {step:.0f}s", "waitedSeconds": int(waited)})
            self.sleep(step)
            waited += step

    def wait_data_plane_stable(self, agent: str) -> dict[str, Any]:
        """DEV-062: the Foundry data plane of the agent's project must answer `ready_reads` reads in a row, over at least `ready_min_s` seconds, before a connection or an agent is written.
        A read is good when it is HTTP 200 or a JSON 404 that is not a "project not found" / "subdomain does not map" answer (the agent just does not exist yet). Anything else, and a transport
        error that survived the bounded retries, restarts the count. The wait is bounded by `ready_wait_s` (default 900 s); a failure names the counts of every answer seen. An authentication
        failure is not a data-plane flap and is raised at once."""
        proj = self.project(agent)
        url = f"{proj['endpoint'].rstrip('/')}/agents/tf-{agent}?api-version={AGENTS_API}"
        tracker = ReadyTracker(self.ready_reads, self.ready_min_s)
        t0 = self.clock()
        while True:
            try:
                st, data = self.api.call("GET", url, FOUNDRY_SCOPE)
                if st == 200 or (st == 404 and isinstance(data, dict) and not is_project_not_ready(st, data)):
                    ok, label = True, f"HTTP {st}"
                elif is_project_not_ready(st, data):
                    ok, label = False, "404 " + ("subdomain does not map" if "subdomain" in err_text(st, data).lower() else "project not found")
                else:
                    ok, label = False, f"HTTP {st} {error_code(data)}".strip()
            except DeployError:
                raise
            except Exception as exc:  # noqa: BLE001 - a transport failure that survived the bounded retries (for example an SSL EOF) is a bad read, not a stop
                ok, label = False, f"transport {type(exc).__name__}"
            now = self.clock()
            tracker.record(ok, label, now)
            if tracker.ready(now):
                self._out({"agent": f"tf-{agent}", "dataPlane": "stable", "reads": tracker.reads, "seconds": int(now - t0), "answers": tracker.answers})
                return {"stable": True, "reads": tracker.reads, "seconds": int(now - t0), "answers": dict(tracker.answers)}
            if now - t0 >= self.ready_wait_s:
                raise DeployError(
                    f"the Foundry data plane of project {proj['name']} is not stable after {int(now - t0)}s: {tracker.summary()}. ARM reports the project as Succeeded, so this is the platform's routing of a new or "
                    "re-created account (custom subdomain), not a script error: re-run the Deploy phase later, or provision a new estate (a new FOUNDRY_NAME_SALT gives the account a new name)")
            if not ok:
                self._out({"agent": f"tf-{agent}", "waiting": f"data plane read not good ({label}); {tracker.good}/{tracker.reads} good so far, next read in {PROJECT_READY_STEP_S}s", "waitedSeconds": int(now - t0)})
            self.sleep(float(PROJECT_READY_STEP_S))

    # ---- agent version ----
    def read_agent(self, agent_name: str, endpoint: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """(latest version, whole agent record) of a stored agent, or (None, None) when it does not exist."""
        st, data = self.project_call("GET", f"{endpoint}/agents/{agent_name}?api-version={AGENTS_API}")
        if is_project_not_ready(st, data):  # still not ready after the wait window: say so, do not read it as "no such agent"
            raise DeployError(f"the Foundry project is not ready after {int(self.ready_wait_s)}s (HTTP 404 Project not found / Subdomain does not map to a resource) while reading agent {agent_name}")
        if st == 404 or not isinstance(data, dict):
            return None, None
        if st != 200:
            raise DeployError(f"reading agent {agent_name} failed: {err_text(st, data)}")
        latest = (data.get("versions") or {}).get("latest") or {}
        return (latest or None), data

    def latest_version(self, agent_name: str, endpoint: str) -> dict[str, Any] | None:
        return self.read_agent(agent_name, endpoint)[0]

    def identity_state(self, principal_id: str) -> str:
        """DEV-033: is the Entra identity behind a stored agent version still there and enabled? `enabled` | `disabled` | `missing` | `unknown` (unreadable: never treated as stale).
        A Foundry account re-created under the same name after a purge returns the OLD agents; their Agent Identity no longer exists and every call fails with 403 AgentIdentityDisabled."""
        try:
            for base in (GRAPH, GRAPH_BETA):  # an agent identity is a servicePrincipal subtype; v1.0 first, the beta endpoint when v1.0 does not return it
                st, body = self.api.call("GET", f"{base}/servicePrincipals/{principal_id}?$select=id,accountEnabled", GRAPH_SCOPE)
                if st == 200 and isinstance(body, dict):
                    return "disabled" if body.get("accountEnabled") is False else "enabled"
                if st != 404:
                    return "unknown"
            return "missing"
        except Exception:  # noqa: BLE001 - a transport failure after the bounded retries: unknown, the smoke call decides
            return "unknown"

    def check_identity(self, latest: Mapping[str, Any] | None, data: Mapping[str, Any] | None) -> dict[str, Any]:
        pid = None
        for src in (latest, data):
            ident = (src or {}).get("instance_identity") if isinstance(src, Mapping) else None
            if isinstance(ident, Mapping) and ident.get("principal_id"):
                pid = str(ident["principal_id"])
                break
        if not pid:
            return {"state": "not-reported"}
        return {"state": self.identity_state(pid), "principalId": pid}

    def delete_agent(self, agent_name: str, endpoint: str) -> dict[str, Any]:
        """`DELETE /agents/<name>` removes EVERY version and the per-agent Entra Agent Identity (proven, an earlier run). 404 is fine; the deletion is read back."""
        st, data = self.project_call("DELETE", f"{endpoint}/agents/{agent_name}?api-version={AGENTS_API}", wait_s=30)
        if st not in (200, 202, 204, 404):
            raise DeployError(f"deleting agent {agent_name} failed: {err_text(st, data)}")
        gone = st == 404
        for _ in range(0 if gone else 6):
            gst, _body = self.api.call("GET", f"{endpoint}/agents/{agent_name}?api-version={AGENTS_API}", FOUNDRY_SCOPE)
            if gst == 404:
                gone = True
                break
            self.sleep(5)
        if not gone:
            raise DeployError(f"agent {agent_name} is still readable after the delete")
        return {"name": agent_name, "deleteHttp": st, "gone": True}

    def list_agent_names(self, endpoint: str) -> list[str]:
        """Names of every agent of a project (paged)."""
        names: list[str] = []
        after = ""
        for _ in range(20):
            st, data = self.project_call("GET", f"{endpoint}/agents?api-version={AGENTS_API}&limit=100{after}", wait_s=30)
            if st != 200 or not isinstance(data, dict):
                raise DeployError(f"listing the agents failed: {err_text(st, data)}")
            rows = [r for r in (data.get("data") or []) if isinstance(r, dict) and r.get("name")]
            names += [str(r["name"]) for r in rows]
            if not data.get("has_more") or not rows:
                break
            after = f"&after={data.get('last_id') or rows[-1].get('id') or rows[-1]['name']}"
        return names

    def delete_all_agents(self) -> dict[str, Any]:
        """DEV-032: delete every demo agent (all versions) in EVERY project of the account, BEFORE the account is purged. Agents that do not carry a demo name are only reported.
        Returns a record of what was found, deleted and failed; nothing secret."""
        projects: list[dict[str, Any]] = []
        failed = deleted = 0
        for key, proj in sorted((self.cfg.get("projects") or {}).items()):
            endpoint = str(proj.get("endpoint", "")).rstrip("/")
            row: dict[str, Any] = {"project": proj.get("name") or key, "agents": [], "foreign": []}
            if not endpoint.startswith("https://"):
                row["error"] = "no https project endpoint in the configuration"
                failed += 1
                projects.append(row)
                continue
            try:
                names = self.list_agent_names(endpoint)
                row["listing"] = "ok"
            except DeployError as exc:  # the listing failed: fall back to the names the demo itself creates
                names = [f"tf-{key}"]
                row["listing"] = f"fallback to the known name: {exc}"
            for name in sorted(set(names)):
                if not name.startswith(DEMO_AGENT_PREFIXES):
                    row["foreign"].append(name)
                    continue
                if self.dry_run:
                    row["agents"].append({"name": name, "status": "would-delete"})
                    continue
                try:
                    rec = self.delete_agent(name, endpoint)
                    row["agents"].append({"name": name, "status": "deleted", "deleteHttp": rec["deleteHttp"]})
                    deleted += 1
                except DeployError as exc:
                    row["agents"].append({"name": name, "status": f"failed: {exc}"})
                    failed += 1
            projects.append(row)
        return {"deleteAll": True, "dryRun": self.dry_run, "account": self.cfg.get("foundryAccountName"), "projects": projects, "deleted": deleted, "failed": failed}

    def binding(self) -> str:
        """The tools binding fingerprint this deploy wants (tools App ID URI + tools app client ID)."""
        client = tools_client_id(self.cfg)
        if not client and not self._warned_client:
            self._warned_client = True
            self._out({"warning": f"{TOOLS_CLIENT_ENV} is not known: the tools binding covers the audience only, a re-created tools app behind the same App ID URI is not detected"})
        return binding_fingerprint(tools_audience(self.cfg), client)

    def binding_drift(self, latest: Mapping[str, Any] | None) -> str | None:
        """DEV-002: why a stored agent version is bound to another tools app than the desired one (None = same binding, or no agent). A version without `tools_binding` predates the check: unknown binding = drift."""
        if not latest:
            return None
        have = (latest.get("metadata") or {}).get("tools_binding")
        if not have:
            return "the stored agent records no tools binding (created before the binding check)"
        if have != self.binding():
            return "the stored agent is bound to another tools audience or tools app client ID"
        return None

    def _post_version(self, agent: str, spec: Mapping[str, Any], definition: dict[str, Any], dhash: str, previous_version: Any = None) -> dict[str, Any]:
        proj = self.project(agent)
        name = spec["name"]
        body = {"definition": definition, "description": str(spec.get("description", ""))[:500],
                "metadata": {"registry_id": spec["registry"]["id"], "instructions_sha256": sha(definition["instructions"])[:32], "definition_sha256": dhash[:32], "stage": "demo",
                             "tools_binding": self.binding()}}
        st, data = self.project_call("POST", f"{proj['endpoint']}/agents/{name}/versions?api-version={AGENTS_API}", body)
        if st not in (200, 201) or not isinstance(data, dict):
            # first version of an agent: some API versions create the agent and its first version in one call
            st, data = self.project_call("POST", f"{proj['endpoint']}/agents?api-version={AGENTS_API}", {"name": name, **body})
            if st not in (200, 201) or not isinstance(data, dict):
                raise DeployError(f"creating a version of {name} failed: {err_text(st, data)}")
        version = data.get("version") or ((data.get("versions") or {}).get("latest") or {}).get("version")
        # DEV-115: with an unchanged definition Foundry answers with the EXISTING version; that is not a change (nothing new was created)
        existing = previous_version is not None and version is not None and str(version) == str(previous_version)
        res: dict[str, Any] = {"version": version, "changed": not existing, "definitionSha256": dhash}
        if existing:
            res["foundryReturnedExistingVersion"] = True
        return res

    def create_version(self, agent: str, spec: Mapping[str, Any], definition: dict[str, Any]) -> dict[str, Any]:
        proj = self.project(agent)
        name = spec["name"]
        dhash = definition_hash(definition)
        latest, data = self.read_agent(name, proj["endpoint"])
        identity = self.check_identity(latest, data) if latest else {"state": "no-agent"}
        stale = identity["state"] in ("missing", "disabled")
        reason = f"identity {identity['state']}" if stale else None
        drift = self.binding_drift(latest)
        if drift and not reason:  # DEV-002: bound to another tools app: a hash match must NOT keep it
            stale, reason = True, drift
        if latest and not stale and (latest.get("metadata") or {}).get("definition_sha256") == dhash[:32] and not self.force:
            return {"version": latest.get("version"), "changed": False, "definitionSha256": dhash, "identity": identity}
        if self.dry_run:
            return {"version": None, "changed": True, "definitionSha256": dhash, "dryRun": True, "identity": identity, "wouldRecreate": stale}
        out: dict[str, Any] = {}
        if stale:
            # DEV-031: the stored agent belongs to an Entra identity that is gone (a same-named account re-created after a purge): a hash match must NOT keep it
            self._out({"agent": name, "staleIdentity": identity, "staleReason": reason, "action": "delete the stored agent (all versions) and create it again"})
            self.delete_agent(name, proj["endpoint"])
            out["recreated"] = reason
        res = self._post_version(agent, spec, definition, dhash, None if stale or not latest else latest.get("version"))
        out.update(res)
        out["identity"] = self.check_identity(*self.read_agent(name, proj["endpoint"])) if stale else identity
        return out

    def smoke(self, agent: str, spec: Mapping[str, Any]) -> dict[str, Any]:
        """One Responses call with `agent_reference` as the deployment principal (a few thousand tokens). Only the HTTP status and the error code are read; MCP approvals are not answered.
        `AgentIdentityDisabled` (403) means the agent's identity is gone or disabled: the agent is stale (DEV-034)."""
        proj = self.project(agent)
        st, data = self.project_call("POST", proj["endpoint"].rstrip("/") + "/openai/v1/responses", {"agent_reference": {"type": "agent_reference", "name": spec["name"]}, "input": "Reply with the single word OK."}, wait_s=60)
        return classify_smoke(st, data)

    def schema_smoke(self, agent: str, spec: Mapping[str, Any]) -> list[dict[str, Any]]:
        """RC-1 and HP-1: one Responses call per tool with an array-of-objects parameter, no tool call (a few hundred tokens). The check reads the IMPORTED tool schema in the answer
        (`mcp_list_tools`, what Foundry made of API Management's `tools/list`): every source property of the element must be there and every `required` name defined. A model that saw `fields` as
        `never[]` saved 0 fields (102 of 102 calls, 0 in HP-1) while every status was 200 and the model could still name `bbox` from the description, so the deploy fails here instead of at
        the scenario run. The model's own list of names is kept as secondary information."""
        catalogue = json.loads((self.root / "build" / "out" / "tool-catalogue.json").read_text(encoding="utf-8"))
        proj = self.project(agent)
        results: list[dict[str, Any]] = []
        for probe in schema_probes(agent, spec, catalogue):
            res: dict[str, Any] = {}
            for attempt in range(1, SCHEMA_PROBE_ATTEMPTS + 1):
                st, data = self.project_call("POST", proj["endpoint"].rstrip("/") + "/openai/v1/responses",
                                             {"agent_reference": {"type": "agent_reference", "name": spec["name"]}, "input": schema_probe_prompt(probe)}, wait_s=60)
                res = classify_schema_probe(st, data, probe["names"], probe.get("items"), probe["tool"], probe["param"])
                if res["ok"] is not False:
                    break
            results.append({"tool": probe["tool"], "param": probe["param"], "expected": probe["names"], "attempts": attempt, **res})
        return results

    def apim_cause(self, agent: str) -> str | None:
        """Best effort, READ ONLY: the last refusals of the agent's MCP API in `ApiManagementGatewayLogs` (config `logAnalyticsWorkspaceId`), or None. Ingestion lags by 1 to 5 minutes, so a fresh refusal may not be there yet."""
        ws = str(self.cfg.get("logAnalyticsWorkspaceId") or "").strip()
        if not _GUID.match(ws):
            return None
        server = f"mcp-tf-{agent}"
        q = (f"ApiManagementGatewayLogs | where TimeGenerated > ago(30m) | where ApiId startswith '{server}' | where toint(ResponseCode) >= 400 "
             "| extend Reason = tostring(column_ifexists('LastErrorReason', '')), Msg = tostring(column_ifexists('LastErrorMessage', '')) "
             "| project TimeGenerated, ResponseCode, Reason, Msg | order by TimeGenerated desc | take 3")
        try:
            st, data = self.api.call("POST", f"{LOG_ANALYTICS}/v1/workspaces/{ws}/query", LOG_ANALYTICS, {"query": q})
            tables = (data or {}).get("tables") if isinstance(data, dict) else None
            if st != 200 or not tables:
                return None
            rows = tables[0].get("rows") or []
            cols = [c.get("name") for c in tables[0].get("columns") or []]
            lines = []
            for r in rows:
                rec = dict(zip(cols, r))
                lines.append(f"{rec.get('ResponseCode')} {rec.get('Reason') or ''} {rec.get('Msg') or ''}".strip())
            return re.sub(r"(?i)(bearer\s+)\S+|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*", "[redacted]", "; ".join(lines))[:400] or None
        except Exception:  # noqa: BLE001 - diagnostics only: never mask the smoke failure
            return None

    def refused_error(self, agent: str, spec: Mapping[str, Any], smoke: Mapping[str, Any]) -> DeployError:
        cause = self.apim_cause(agent)
        client = tools_client_id(self.cfg)
        expect = f"expected tools audience {tools_audience(self.cfg)}" + (f" / client ID {client}" if client else "")
        return DeployError(f"{spec['name']}: the smoke call was refused on a tool call (HTTP {smoke['http']} {smoke.get('errorCode') or ''}: {smoke.get('detail')}); {expect}; "
                           f"APIM side: {cause or f'not readable (set logAnalyticsWorkspaceId; gateway logs lag 1 to 5 min: read ApiManagementGatewayLogs for mcp-tf-{agent})'}".replace("  ", " "))
    # ---- verification (read-only) ----
    def read_named_value(self, name: str) -> str | None:
        if not self.apim_id:
            return None
        st, nv = self.api.arm("GET", f"{self.apim_id}/namedValues/{name}", APIM_API)
        return str((nv.get("properties") or {}).get("value")) if st == 200 and isinstance(nv, dict) else None

    def read_exposed_tools(self, server: str) -> list[str] | None:
        if not self.apim_id:
            return None
        st, data = self.api.arm("GET", f"{self.apim_id}/apis/{server}/tools", APIM_MCP_API)
        if st != 200 or not isinstance(data, dict):
            return None
        # a fresh estate has generated entity names (`6b06a0fc…`): the tool name is the `properties.displayName` (the name on an estate that was cleaned up, DEV-114)
        return sorted(str(((t.get("properties") or {}).get("displayName")) or t.get("name")) for t in data.get("value", []) if isinstance(t, dict))

    def verify(self, agent: str, spec: Mapping[str, Any]) -> dict[str, Any]:
        proj = self.project(agent)
        stored = None
        st, data = self.project_call("GET", f"{proj['endpoint']}/agents/{spec['name']}?api-version={AGENTS_API}")
        if st == 200 and isinstance(data, dict):
            stored = ((data.get("versions") or {}).get("latest") or {})
        defn = (stored or {}).get("definition") or {}
        listed = {t.get("server_label"): stored_allowed_tools(t.get("allowed_tools")) for t in (defn.get("tools") or [])}   # DEV-109: the stored value can be {"tool_names": [...]}
        allowed_by_server: dict[str, list[str]] = {}
        for t in spec["tools"]:
            allowed_by_server[server_from_url(t["server_url"])] = list(t["allowed_tools"])
        nv = {n: self.read_named_value(n) for n in (f"tf-agent-oid-{agent}", f"tf-ks-{agent}")}
        exposed = {s: self.read_exposed_tools(s) for s in allowed_by_server}
        status = allow_list_status(agent, proj["principalId"], nv, exposed, allowed_by_server)
        return {"agentTools": listed, "storedVersion": (stored or {}).get("version"), "apim": status}

    # ---- one agent ----
    def deploy(self, agent: str, *, skip_connections: bool = False, link_tracing: bool = False, verify_only: bool = False, propagation_seconds: int = 120) -> dict[str, Any]:
        spec, compiled, text_format = self.load(agent)
        report: dict[str, Any] = {"agent": spec["name"], "project": self.project(agent)["name"], "model": spec["model"]["deployment"], "dryRun": self.dry_run}
        if self.ready_check and not verify_only and not self.dry_run:
            report["dataPlane"] = self.wait_data_plane_stable(agent)   # DEV-062: before the preflight writes or reads anything of the project's data plane
        if not verify_only:
            problems = self.preflight(agent, spec)
            if problems:
                raise DeployError("PREFLIGHT FAILED: " + " | ".join(problems))
            recreate_connections = False
            if not self.dry_run:
                # DEV-002: converge on drift BEFORE anything is written. The stored agent is bound to the tools app (audience / client ID), its connection to the audience; neither is in the definition hash.
                latest, _data = self.read_agent(spec["name"], self.project(agent)["endpoint"])
                reason = self.binding_drift(latest)
                if latest and not skip_connections:
                    states = self.connection_states(agent, spec)
                    bad = sorted(n for n, s in states.items() if s != "ok")
                    if bad:
                        reason = reason or f"connection(s) {', '.join(bad)} missing or different from the plan"
                if reason and latest:
                    self._out({"agent": spec["name"], "driftReason": reason, "action": "delete the stored agent (all versions) and its connections, create both again"})
                    self.delete_agent(spec["name"], self.project(agent)["endpoint"])
                    report["recreated"] = reason
                    recreate_connections = True
            if not skip_connections:
                report["connections"], changed = self.ensure_connections(agent, spec, recreate=recreate_connections)
                if changed and propagation_seconds > 0:
                    self._out({"agent": spec["name"], "waiting": f"{propagation_seconds}s for connection propagation (Foundry caches connection details)"})
                    self.sleep(propagation_seconds)
            if link_tracing:
                report["tracing"] = self.link_tracing(agent)
            definition = build_definition(spec, compiled, text_format, self.cfg)
            recreated = report.get("recreated")
            report.update(self.create_version(agent, spec, definition))
            if recreated and "recreated" not in report:
                report["recreated"] = recreated
            if self.smoke_enabled and not self.dry_run:
                report["smoke"] = self.smoke(agent, spec)
                if report["smoke"]["identityDisabled"]:
                    # the Graph read could not tell (identity not visible there), the data plane did: delete the agent with all versions and create it once more
                    self._out({"agent": spec["name"], "smoke": "AgentIdentityDisabled", "action": "delete the stored agent (all versions) and create it again"})
                    self.delete_agent(spec["name"], self.project(agent)["endpoint"])
                    report.update(self._post_version(agent, spec, definition, definition_hash(definition)))
                    report["recreated"] = "smoke: AgentIdentityDisabled"
                    report["smoke"] = self.smoke(agent, spec)
                    if report["smoke"]["identityDisabled"]:
                        raise DeployError(f"{spec['name']} still answers 403 AgentIdentityDisabled after it was created again: the Foundry project cannot issue an Agent Identity (check the tenant Agent ID settings)")
                if report["smoke"]["toolRefused"]:
                    connections_touched = any(c.get("status") != "unchanged" for c in report.get("connections", []))
                    if skip_connections or connections_touched:
                        raise self.refused_error(agent, spec, report["smoke"])  # the connections were created this run: nothing stale left to throw away
                    # DEV-002: the connections and the agent were kept (hash and binding match) but the platform still presents a wrong token: throw both away once and try again
                    self._out({"agent": spec["name"], "smoke": f"tool call refused (HTTP {report['smoke']['http']})", "action": "delete the agent and its connections and create them again, once"})
                    self.delete_agent(spec["name"], self.project(agent)["endpoint"])
                    report["connections"], _ = self.ensure_connections(agent, spec, recreate=True)
                    if propagation_seconds > 0:
                        self._out({"agent": spec["name"], "waiting": f"{propagation_seconds}s for connection propagation (Foundry caches connection details)"})
                        self.sleep(propagation_seconds)
                    report.update(self._post_version(agent, spec, definition, definition_hash(definition)))
                    report["recreated"] = "smoke: tool call refused"
                    report["smoke"] = self.smoke(agent, spec)
                    if report["smoke"]["identityDisabled"] or report["smoke"]["toolRefused"]:
                        raise self.refused_error(agent, spec, report["smoke"])
                if self.schema_smoke_enabled and report["smoke"]["http"] == 200 and not report["smoke"]["identityDisabled"] and not report["smoke"]["toolRefused"]:
                    report["schemaSmoke"] = self.schema_smoke(agent, spec)
                    bad = [r for r in report["schemaSmoke"] if r["ok"] is False]
                    if bad:
                        raise DeployError(f"{spec['name']}: the tool schema Foundry imported does not give the model a usable element type for every array parameter of its tools (RC-1/HP-1: it would save `fields: []` or nothing): "
                                          + " | ".join(f"{r['tool']}.{r['param']}: {r['detail']}" for r in bad)
                                          + ". Check what API Management serves on tools/list and avoid constructs the Foundry MCP import drops (arrays of numbers); `--no-schema-smoke` skips this check.")
        report["verify"] = self.verify(agent, spec)
        return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", required=True, help="non-secret JSON config written by Deploy-Agents.ps1")
    ap.add_argument("--agents", default="all", help="comma-separated subset (extraction,...) or all (walking skeleton: extraction)")
    ap.add_argument("--agents-root", default=str(Path(__file__).resolve().parents[2] / "src" / "agents"))
    ap.add_argument("--dry-run", action="store_true", help="preflight and plan only: no connection, no agent version")
    ap.add_argument("--force", action="store_true", help="create a new version even if the definition hash is unchanged")
    ap.add_argument("--skip-connections", action="store_true")
    ap.add_argument("--link-tracing", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--propagation-seconds", type=int, default=120)
    ap.add_argument("--no-smoke", action="store_true", help="skip the one Responses call per agent after the deploy (it detects AgentIdentityDisabled)")
    ap.add_argument("--no-schema-smoke", action="store_true", help="skip the schema probe after the smoke call (RC-1/HP-1: reads the imported tool schema of each agent's array-of-objects tool parameters and fails the deploy when an element property is missing or a required name is undefined)")
    ap.add_argument("--delete-all", action="store_true", help="delete every demo agent (all versions) in every project of the config, then exit (predown, before the account is purged)")
    ap.add_argument("--no-ready-check", action="store_true", help="skip the data-plane readiness gate (N consecutive good reads) before anything is written")
    ap.add_argument("--ready-wait-seconds", type=int, default=PROJECT_READY_WAIT_S, help="longest wait for the Foundry data plane (default 900, env TF_AGENTS_READY_WAIT_S)")
    ap.add_argument("--ready-reads", type=int, default=READY_CONSECUTIVE_READS, help="consecutive good reads required (default 5)")
    ap.add_argument("--ready-min-seconds", type=int, default=int(READY_MIN_WINDOW_S), help="the consecutive good reads must span at least this long (default 60)")
    a = ap.parse_args(argv)
    try:
        print(json.dumps({"tls": tf_tls.apply()}, sort_keys=True), flush=True)   # DEV-005: python / OpenSSL versions and the key-exchange groups offered; before the first HTTPS call
        config = json.loads(Path(a.config).read_text(encoding="utf-8"))
        names = list(AGENTS) if a.agents == "all" else [x.strip() for x in a.agents.split(",") if x.strip()]
        for n in names:
            if n not in AGENTS:
                raise DeployError(f"unknown agent '{n}' (known: {', '.join(AGENTS)})")
        dep = Deployer(config, Path(a.agents_root), Api(), dry_run=a.dry_run, force=a.force, smoke=not a.no_smoke, schema_smoke=not a.no_smoke and not a.no_schema_smoke, ready_check=not a.no_ready_check, ready_reads=max(1, a.ready_reads),
                       ready_min_s=float(max(0, a.ready_min_seconds)), ready_wait_s=float(max(1, a.ready_wait_seconds)))
        if a.delete_all:
            result = dep.delete_all_agents()
            print(json.dumps(result, sort_keys=True), flush=True)
            return 1 if result["failed"] else 0
        failed = 0
        for n in names:
            try:
                print(json.dumps(dep.deploy(n, skip_connections=a.skip_connections, link_tracing=a.link_tracing, verify_only=a.verify_only, propagation_seconds=a.propagation_seconds), sort_keys=True), flush=True)
            except DeployError as exc:
                failed += 1
                print(json.dumps({"agent": f"tf-{n}", "error": str(exc)}), flush=True)
        return 1 if failed else 0
    except DeployError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
