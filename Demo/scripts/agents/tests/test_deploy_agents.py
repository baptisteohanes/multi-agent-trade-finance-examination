"""Unit tests of deploy_agents.py. No Azure, no network: the REST layer is a fake. Uses the REAL generated build output of the implementation.

Run (needs PyYAML, see requirements.txt):
    python -B -m unittest discover -s Demo/scripts/agents/tests -v
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import yaml  # noqa: F401  (fails loudly when PyYAML is missing: pip install -r Demo/scripts/agents/requirements.txt)

HERE = Path(__file__).resolve()
AGENTS_DIR = HERE.parents[1]
DEMO = HERE.parents[3]
ROOT = DEMO / "src" / "agents"
sys.path.insert(0, str(AGENTS_DIR))

import deploy_agents as d  # noqa: E402

SUB = "00000000-0000-4000-8000-0000000000a2"   # a fake subscription: the tests carry no real identifier
TENANT = "00000000-0000-4000-8000-0000000000a1"   # a fake tenant, the value the sign-in hint is built from in these tests
RG = "rg-cs22demo-tdev-sdc"
ACCT = "aif-cs22demo-tdev-abc12"
OP = "00000000-0000-0000-0000-0000000000aa"
TOOLS_SP = "00000000-0000-0000-0000-0000000000bb"
TOOLS_CLIENT = "d994196f-0000-4000-8000-000000000001"
OLD_TOOLS_CLIENT = "651c01eb-0000-4000-8000-000000000002"
SERVERS = ["mcp-tf-extraction", "mcp-tf-examination", "mcp-tf-sharia", "mcp-tf-screening", "mcp-tf-screening-actions", "mcp-tf-release", "mcp-tf-release-actions", "mcp-tf-supervisor"]
PRINCIPALS = {a: f"10000000-0000-0000-0000-00000000000{i}" for i, a in enumerate(d.AGENTS, 1)}


def make_config() -> dict:
    return {
        "subscriptionId": SUB, "resourceGroup": RG, "foundryAccountName": ACCT, "apimName": "apim-cs22demo-tdev-abc12", "apimGatewayUrl": "https://apim-cs22demo-tdev-abc12.azure-api.net",
        "apimMcpEndpoints": {s: f"https://apim-cs22demo-tdev-abc12.azure-api.net/{s}/mcp" for s in SERVERS}, "operatorObjectId": OP, "toolsServicePrincipalId": TOOLS_SP,
        "toolsAudience": "api://tf-agent-tools-demo", "toolsClientId": TOOLS_CLIENT,
        "appInsightsResourceId": f"/subscriptions/{SUB}/resourceGroups/{RG}/providers/microsoft.insights/components/appi-cs22demo-tdev",
        "projects": {a: {"name": f"proj-tf-{a}", "endpoint": f"https://{ACCT}.services.ai.azure.com/api/projects/proj-tf-{a}", "principalId": PRINCIPALS[a]} for a in d.AGENTS},
    }


class FakeAzure:
    """Routes the REST calls of the deployer. Records every call; keeps connections and agents so a second run sees the first."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object]] = []
        self.connections: dict[str, dict] = {}
        self.agents: dict[str, dict] = {}
        self.deployment = {"sku": {"name": "GlobalStandard"}, "properties": {"versionUpgradeOption": "NoAutoUpgrade", "model": {"name": "gpt-5.1", "version": "2025-11-13"}}}
        self.operator_has_role = True
        self.project_has_role = True
        self.named: dict[str, str] = {}
        self.exposed: dict[str, list[str]] = {}
        self.fail: set[str] = set()
        self.reuse_existing = False      # DEV-115: Foundry answers a version POST of an unchanged definition with the EXISTING version
        self.generated_names = False     # DEV-114: a fresh estate: the APIM tool entities have generated names,         the tool name is properties.displayName

    def send(self, method: str, url: str, headers: dict, body):
        self.calls.append((method, url, body))
        assert headers["Authorization"].startswith("Bearer ")
        for marker in self.fail:
            if marker in url:
                return 500, {"error": {"message": "boom Bearer abcdefghijklmnop"}}
        if "/deployments/" in url:
            return 200, self.deployment
        if "/raiPolicies/" in url:
            return 200, {"name": "rai"}
        if "/providers/Microsoft.Authorization/roleAssignments" in url:
            rid = f"/subscriptions/{SUB}/providers/Microsoft.Authorization/roleDefinitions/{d.FOUNDRY_USER_ROLE_ID}"
            return 200, {"value": [{"properties": {"principalId": OP, "roleDefinitionId": rid}}] if self.operator_has_role else []}
        if "graph.microsoft.com" in url:
            if "appRoleAssignedTo" in url or "$filter" in url:   # DEV-027: Graph answers 400 Request_UnsupportedQuery for this read; the deployer must not use it
                return 400, {"error": {"code": "Request_UnsupportedQuery", "message": "Links to EntitlementGrant are not supported between specified entities"}}
            m = re.search(r"/servicePrincipals/([0-9a-f-]+)/appRoleAssignments(\?page=2)?$", url)
            if m:
                pid = m.group(1)
                other = {"appRoleId": "role-other", "principalId": pid, "resourceId": "some-other-resource"}
                mine = {"appRoleId": "role-1", "principalId": pid, "resourceId": TOOLS_SP}
                if not m.group(2):   # two pages: the matching assignment is on the second one
                    return 200, {"value": [other], "@odata.nextLink": f"{url}?page=2"}
                return 200, {"value": [mine] if self.project_has_role else []}
            return 200, {"appRoles": [{"id": "role-1", "value": f"Tools.{a.capitalize()}"} for a in d.AGENTS]}
        m = re.search(r"/projects/([^/]+)/connections/([^/?]+)", url)
        if m and "management.azure.com" in url:
            key = f"{m.group(1)}/{m.group(2)}"
            if method == "GET":
                return (200, self.connections[key]) if key in self.connections else (404, {"error": {"message": "nf"}})
            if method == "PUT":
                self.connections[key] = body
                return 201, body
            if method == "DELETE":
                self.connections.pop(key, None)
                return 200, {}
        m = re.search(r"/namedValues/([^/?]+)", url)
        if m:
            v = self.named.get(m.group(1))
            return (200, {"properties": {"value": v}}) if v is not None else (404, {})
        m = re.search(r"/apis/(mcp-tf-[a-z-]+)/tools", url)
        if m:
            t = self.exposed.get(m.group(1))
            return (200, {"value": [({"name": f"6b06a0fc{i:016x}", "properties": {"displayName": x}} if self.generated_names else {"name": x}) for i, x in enumerate(t)]}) if t is not None else (404, {})
        m = re.search(r"/api/projects/([^/]+)/agents/?(tf-[a-z]+)?(?:/versions)?", url)
        if m:
            proj, name = m.group(1), m.group(2)
            if method == "GET":
                a = self.agents.get(f"{proj}/{name}")
                return (200, {"versions": {"latest": a}}) if a else (404, {"error": {"message": "nf"}})
            if method == "DELETE":
                self.agents.pop(f"{proj}/{name}", None)
                return 200, {"deleted": True}
            if method == "POST":
                key = f"{proj}/{name}"
                if self.reuse_existing and key in self.agents:
                    return 200, {"version": self.agents[key]["version"]}
                version = str(int((self.agents.get(key) or {"version": "0"})["version"]) + 1)
                self.agents[key] = {"version": version, "metadata": body["metadata"], "definition": body["definition"]}
                return 200, {"version": version}
        raise AssertionError(f"unexpected call {method} {url}")

    def writes(self):
        return [(m, u) for m, u, _ in self.calls if m in ("PUT", "POST", "PATCH", "DELETE")]


def make_deployer(az: FakeAzure, **kw):
    out: list = []
    sleeps: list = []
    dep = d.Deployer(make_config(), ROOT, d.Api(az.send, token=lambda scope: "tok"), sleep=sleeps.append, out=out.append, **kw)
    return dep, out, sleeps


class Definitions(unittest.TestCase):
    def test_definition_of_every_agent_from_the_generated_build_output(self):
        dep, _, _ = make_deployer(FakeAzure())
        seen_connections = set()
        for a in d.AGENTS:
            spec, compiled, fmt = dep.load(a)
            df = d.build_definition(spec, compiled, fmt, make_config())
            self.assertEqual(df["kind"], "prompt")
            self.assertEqual(df["model"], spec["model"]["deployment"])
            self.assertEqual(df["model"], "gpt-51-exam" if a == "examination" else "gpt-51-general")      # A34 (A26 rolled back)
            self.assertEqual((spec["model"]["model"], spec["model"]["version"]), ("gpt-5.1", "2025-11-13"))
            self.assertEqual(df["text"]["format"], fmt)
            self.assertTrue(fmt["strict"] and fmt["type"] == "json_schema")
            self.assertNotIn("temperature", df)
            self.assertEqual(df["reasoning"]["effort"], spec["model"]["settings"]["reasoning_effort"])
            self.assertGreater(df["max_output_tokens"], 0)
            self.assertNotIn("${", json.dumps(df))
            self.assertNotIn(".invalid", json.dumps(df))
            self.assertRegex(df["rai_config"]["rai_policy_name"], rf"^/subscriptions/{SUB}/resourceGroups/{RG}/providers/Microsoft.CognitiveServices/accounts/{ACCT}/raiPolicies/rai-tf-strict")
            self.assertEqual(df["instructions"], compiled)
            self.assertGreater(len(df["tools"]), 0)
            for t in df["tools"]:
                self.assertEqual(t["type"], "mcp")
                self.assertTrue(t["allowed_tools"])
                self.assertTrue(t["project_connection_id"].startswith(f"conn-{a}-"))
                self.assertTrue(t["server_url"].startswith("https://apim-cs22demo-tdev-abc12.azure-api.net/mcp-tf-"))
                if "actions" in t["server_url"]:
                    self.assertEqual(t["require_approval"], "always")
                seen_connections.add(t["project_connection_id"])
        self.assertEqual(len(seen_connections), 8)  # account-wide unique names: one per (agent, server), G0 D18

    def test_hash_is_stable_and_sensitive(self):
        dep, _, _ = make_deployer(FakeAzure())
        spec, compiled, fmt = dep.load("extraction")
        a = d.definition_hash(d.build_definition(spec, compiled, fmt, make_config()))
        self.assertEqual(a, d.definition_hash(d.build_definition(spec, compiled, fmt, make_config())))
        self.assertNotEqual(a, d.definition_hash(d.build_definition(spec, compiled + " ", fmt, make_config())))

    def test_placeholders_must_resolve(self):
        self.assertEqual(d.resolve_placeholders("/a/${X}/b", {"X": "1"}), "/a/1/b")
        with self.assertRaises(d.DeployError):
            d.resolve_placeholders("${MISSING}", {})
        with self.assertRaises(d.DeployError):
            d.resolve_placeholders("${X}", {"X": ""})

    def test_server_url_and_targets(self):
        self.assertEqual(d.server_from_url("https://apim-gateway.invalid/mcp-tf-extraction/mcp"), "mcp-tf-extraction")
        with self.assertRaises(d.DeployError):
            d.server_from_url("https://x/other/mcp")
        with self.assertRaises(d.DeployError):
            d.mcp_target("mcp-tf-extraction", {"apimMcpEndpoints": {"mcp-tf-extraction": "https://apim-gateway.invalid/mcp-tf-extraction/mcp"}})
        self.assertEqual(d.mcp_target("mcp-tf-sharia", {"apimGatewayUrl": "https://g.azure-api.net/"}), "https://g.azure-api.net/mcp-tf-sharia/mcp")

    def test_deployment_preflight_accepts_global_standard_and_pins(self):
        spec = {"name": "tf-extraction", "model": {"model": "gpt-5.1", "version": "2025-11-13"}}
        ok = {"sku": {"name": "GlobalStandard"}, "properties": {"versionUpgradeOption": "NoAutoUpgrade", "model": {"name": "gpt-5.1", "version": "2025-11-13"}}}
        self.assertEqual(d.check_deployment(spec, ok), [])
        for sku in ("Standard", "ProvisionedManaged"):
            self.assertEqual(d.check_deployment(spec, {**ok, "sku": {"name": sku}}), [])
        self.assertTrue(d.check_deployment(spec, {**ok, "sku": {"name": "DataZoneStandard"}}))
        self.assertTrue(d.check_deployment(spec, {**ok, "properties": {**ok["properties"], "versionUpgradeOption": "OnceNewDefaultVersionAvailable"}}))
        self.assertTrue(d.check_deployment(spec, {**ok, "properties": {**ok["properties"], "model": {"name": "gpt-5.1", "version": "2025-08-07"}}}))
        wrong = d.check_deployment(spec, {**ok, "properties": {**ok["properties"], "model": {"name": "gpt-6-sol", "version": "2025-11-13"}}})       # A26/A34: a deployment still holding another model (for example GPT-6-sol) is refused
        self.assertEqual(len(wrong), 1); self.assertIn("gpt-6-sol differs from agent.yaml gpt-5.1", wrong[0])

    def test_tool_containment_recheck(self):
        dep, _, _ = make_deployer(FakeAzure())
        spec, _, _ = dep.load("screening")
        self.assertEqual(d.check_tools_contract(spec), [])
        bad = json.loads(json.dumps(spec))
        bad["tools"][1]["require_approval"] = "never"
        bad["tools"].append({"type": "web_search", "project_connection_id": "conn-extraction-x", "server_url": "x"})
        self.assertGreaterEqual(len(d.check_tools_contract(bad)), 3)


class Connections(unittest.TestCase):
    def test_plan_for_every_agent_uses_the_proven_shape(self):
        dep, _, _ = make_deployer(FakeAzure())
        for a in d.AGENTS:
            spec, _, _ = dep.load(a)
            for c in d.plan_connections(spec, a, make_config()):
                p = c["body"]["properties"]
                self.assertEqual(c["name"], f"conn-{a}-{c['server']}")
                self.assertEqual((p["category"], p["authType"], p["audience"], p["isSharedToAll"], p["metadata"]), ("RemoteTool", "ProjectManagedIdentity", "api://tf-agent-tools-demo", False, {"ApiType": "Azure"}))
                self.assertEqual(p["target"], f"https://apim-cs22demo-tdev-abc12.azure-api.net/{c['server']}/mcp")

    def test_the_audience_comes_from_the_environment_value_and_there_is_no_built_in_default(self):
        dep, _, _ = make_deployer(FakeAzure())
        spec, _, _ = dep.load("extraction")
        cfg = make_config()
        cfg["toolsAudience"] = "api://tf-agent-tools-other"
        self.assertTrue(all(c["body"]["properties"]["audience"] == "api://tf-agent-tools-other" for c in d.plan_connections(spec, "extraction", cfg)))
        cfg.pop("toolsAudience")
        self.assertEqual(d.tools_audience(cfg, {"ENTRA_TOOLS_APP_ID_URI": "api://from-env"}), "api://from-env")
        with self.assertRaises(d.DeployError) as ctx:
            d.tools_audience(cfg, {})
        self.assertIn("ENTRA_TOOLS_APP_ID_URI", str(ctx.exception))
        with self.assertRaises(d.DeployError):
            d.tools_audience({"toolsAudience": "not a uri"}, {})
        self.assertFalse(hasattr(d, "TOOLS_AUDIENCE"))

    def test_wrong_connection_name_is_refused(self):
        dep, _, _ = make_deployer(FakeAzure())
        spec, _, _ = dep.load("extraction")
        spec = json.loads(json.dumps(spec))
        spec["tools"][0]["project_connection_id"] = "conn-mcp-tf-extraction"
        with self.assertRaises(d.DeployError):
            d.plan_connections(spec, "extraction", make_config())


class Flow(unittest.TestCase):
    def test_skeleton_extraction_end_to_end_then_idempotent(self):
        az = FakeAzure()
        az.named = {"tf-agent-oid-extraction": PRINCIPALS["extraction"], "tf-ks-extraction": "running"}
        az.exposed = {"mcp-tf-extraction": ["get_presentation_documents", "get_layout_result", "save_extraction_result"]}
        dep, out, sleeps = make_deployer(az)
        r1 = dep.deploy("extraction")
        self.assertEqual(r1["agent"], "tf-extraction")
        self.assertEqual(r1["connections"], [{"name": "conn-extraction-mcp-tf-extraction", "status": "created"}])
        self.assertEqual(sleeps, [120])  # the documented propagation wait
        self.assertEqual((r1["version"], r1["changed"]), ("1", True))
        self.assertTrue(r1["verify"]["apim"]["ok"], r1["verify"])
        self.assertEqual(set(r1["verify"]["agentTools"]), {"mcp_tf_extraction"})
        # only the extraction project was touched
        self.assertTrue(all("proj-tf-extraction" in u for m, u in az.writes()), az.writes())
        # a second run changes nothing
        az.calls.clear()
        dep2, out2, sleeps2 = make_deployer(az)
        r2 = dep2.deploy("extraction")
        self.assertEqual((r2["connections"][0]["status"], r2["changed"], sleeps2), ("unchanged", False, []))
        self.assertEqual(az.writes(), [])
        # a changed definition creates version 2
        dep3, _, _ = make_deployer(az, force=True)
        self.assertEqual(dep3.deploy("extraction")["version"], "2")

    def test_metadata_carries_the_definition_hash(self):
        az = FakeAzure()
        dep, _, _ = make_deployer(az)
        dep.deploy("extraction")
        meta = az.agents["proj-tf-extraction/tf-extraction"]["metadata"]
        self.assertEqual(set(meta), {"registry_id", "instructions_sha256", "definition_sha256", "stage", "tools_binding"})
        self.assertEqual(meta["tools_binding"], d.binding_fingerprint("api://tf-agent-tools-demo", TOOLS_CLIENT))
        self.assertEqual(len(meta["definition_sha256"]), 32)

    def test_dry_run_writes_nothing(self):
        az = FakeAzure()
        dep, _, sleeps = make_deployer(az, dry_run=True)
        r = dep.deploy("extraction")
        self.assertEqual(az.writes(), [])
        self.assertEqual(r["connections"][0]["status"], "would-create")
        self.assertEqual(sleeps, [])

    def test_six_agents_each_use_their_own_project(self):
        az = FakeAzure()
        dep, _, _ = make_deployer(az)
        for a in d.AGENTS:
            dep.deploy(a, propagation_seconds=0)
        for m, u in az.writes():
            proj = re.search(r"/projects/(proj-tf-[a-z]+)", u).group(1)
            self.assertIn(proj, {f"proj-tf-{a}" for a in d.AGENTS})
        self.assertEqual(len([k for k in az.connections]), 8)
        for k, body in az.connections.items():
            agent = k.split("/")[0].removeprefix("proj-tf-")
            self.assertTrue(k.split("/")[1].startswith(f"conn-{agent}-"), k)

    def test_preflight_failures_stop_before_any_write(self):
        for mutate, expect in ((lambda a: a.deployment["sku"].update(name="DataZoneStandard"), "not allowed"),
                               (lambda a: setattr(a, "operator_has_role", False), "Foundry User"),
                               (lambda a: setattr(a, "project_has_role", False), "lacks app role Tools.Extraction"),
                               (lambda a: a.deployment["properties"].update(versionUpgradeOption="OnceCurrentIsExpired"), "not pinned")):
            az = FakeAzure()
            mutate(az)
            dep, _, _ = make_deployer(az)
            with self.assertRaises(d.DeployError) as cm:
                dep.deploy("extraction")
            self.assertIn(expect, str(cm.exception))
            self.assertEqual(az.writes(), [])

    def test_app_role_is_read_from_the_principal_with_paging_and_no_unsupported_filter(self):
        """DEV-027: the assignments of the project identity are read from /servicePrincipals/{pid}/appRoleAssignments (two pages here) and never through appRoleAssignedTo?$filter (HTTP 400)."""
        az = FakeAzure()
        dep, out, _ = make_deployer(az)
        problems = dep.preflight("extraction", dep.load("extraction")[0])
        self.assertEqual(problems, [])
        graph = [u for m, u, _ in az.calls if "graph.microsoft.com" in u]
        self.assertFalse([u for u in graph if "appRoleAssignedTo" in u or "$filter" in u], graph)
        self.assertEqual(len([u for u in graph if "/appRoleAssignments" in u]), 2)   # page 1 and the nextLink
        self.assertFalse([o for o in out if isinstance(o, dict) and o.get("warning") == "app role not verifiable"])

    def test_a_failed_app_role_read_is_a_warning_not_a_crash(self):
        az = FakeAzure()
        az.fail = {"/appRoleAssignments"}
        dep, out, _ = make_deployer(az)
        problems = dep.preflight("extraction", dep.load("extraction")[0])
        self.assertFalse([p for p in problems if "lacks app role" in p])
        self.assertTrue([o for o in out if isinstance(o, dict) and o.get("warning") == "app role not verifiable"])

    def test_connection_failure_is_reported_without_secrets(self):
        az = FakeAzure()
        az.fail = {"/connections/conn-extraction"}
        dep, _, _ = make_deployer(az)
        with self.assertRaises(d.DeployError) as cm:
            dep.deploy("extraction")
        self.assertNotIn("abcdefghijklmnop", str(cm.exception))

    def test_apim_is_never_written(self):
        az = FakeAzure()
        az.named = {"tf-agent-oid-extraction": PRINCIPALS["extraction"], "tf-ks-extraction": "stopped"}
        dep, _, _ = make_deployer(az)
        r = dep.deploy("extraction")
        self.assertFalse([1 for m, u in az.writes() if "Microsoft.ApiManagement" in u])
        self.assertEqual(r["verify"]["apim"]["killSwitch"], "stopped")  # a stopped agent is reported, never re-armed

    def test_verify_only_reads_only(self):
        az = FakeAzure()
        dep, _, _ = make_deployer(az)
        dep.deploy("extraction", verify_only=True)
        self.assertEqual(az.writes(), [])

    def test_tracing_link_uses_the_environment_and_never_prints_the_string(self):
        az = FakeAzure()
        os.environ["APPLICATIONINSIGHTS_CONNECTION_STRING"] = "InstrumentationKey=00000000-0000-0000-0000-000000000000;IngestionEndpoint=https://x"
        try:
            dep, out, _ = make_deployer(az)
            r = dep.deploy("extraction", link_tracing=True, propagation_seconds=0)
            self.assertEqual(r["tracing"], "linked")
            buf = io.StringIO()
            with redirect_stdout(buf):
                print(json.dumps(r, sort_keys=True))
            self.assertNotIn("InstrumentationKey", buf.getvalue())
            self.assertNotIn("InstrumentationKey", json.dumps(out))
        finally:
            del os.environ["APPLICATIONINSIGHTS_CONNECTION_STRING"]
        dep2, _, _ = make_deployer(FakeAzure())
        self.assertTrue(dep2.link_tracing("extraction").startswith("skipped"))


class AllowList(unittest.TestCase):
    ALLOWED = {"mcp-tf-extraction": ["a", "b"]}

    def test_ok_mismatch_missing_and_gaps(self):
        pid = "AAAA"
        ok = d.allow_list_status("extraction", pid, {"tf-agent-oid-extraction": "aaaa", "tf-ks-extraction": "running"}, {"mcp-tf-extraction": ["a", "b", "c"]}, self.ALLOWED)
        self.assertTrue(ok["ok"] and ok["killSwitchArmed"] and ok["allowListOid"] == "match")
        mm = d.allow_list_status("extraction", pid, {"tf-agent-oid-extraction": "bbbb", "tf-ks-extraction": "running"}, {"mcp-tf-extraction": ["a", "b"]}, self.ALLOWED)
        self.assertEqual((mm["allowListOid"], mm["ok"]), ("mismatch", False))
        gap = d.allow_list_status("extraction", pid, {"tf-agent-oid-extraction": "aaaa", "tf-ks-extraction": "stopped"}, {"mcp-tf-extraction": ["a"]}, self.ALLOWED)
        self.assertEqual((gap["toolsMissingInApim"], gap["killSwitchArmed"], gap["ok"]), ({"mcp-tf-extraction": ["b"]}, False, False))
        miss = d.allow_list_status("extraction", pid, {}, {"mcp-tf-extraction": None}, self.ALLOWED)
        self.assertEqual((miss["allowListOid"], miss["killSwitch"], miss["serversUnreadable"], miss["ok"]), ("missing", "missing", ["mcp-tf-extraction"], False))


class StoredAllowedTools(unittest.TestCase):
    def test_stored_allow_list_shapes_give_the_tool_names(self):
        # DEV-109: the service stores the allow-list as {"tool_names": [...]}; list() of that object gave ['tool_names']
        self.assertEqual(d.stored_allowed_tools({"tool_names": ["a", "b"]}), ["a", "b"])
        self.assertEqual(d.stored_allowed_tools(["a", "b"]), ["a", "b"])
        self.assertEqual((d.stored_allowed_tools(None), d.stored_allowed_tools({}), d.stored_allowed_tools("x")), ([], [], []))


class SchemaProbe(unittest.TestCase):
    """RC-1: the live extraction agent saw `fields` as `never[]` and saved 0 fields in 102 of 102 calls. After the smoke call the deploy asks the agent to name the properties of
    one element of every array-of-objects tool parameter, and fails when it cannot."""

    NAMES = ["field_id", "present", "value", "value_type", "currency", "unit", "calendar", "original_text", "translation", "transliteration", "page", "bbox", "confidence", "reason_codes"]

    @staticmethod
    def answer(text):
        return 200, {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps({"issues": [{"type": "other", "detail": text}]})}]}]}

    def make(self, probe_answers):
        az = FakeAzure()
        base = az.send
        queue = list(probe_answers)
        seen = {"responses": 0, "bodies": []}

        def send(method, url, headers, body):
            if "/openai/v1/responses" in url:
                az.calls.append((method, url, body))
                seen["responses"] += 1
                seen["bodies"].append(body)
                if seen["responses"] == 1:
                    return 200, {"status": "completed"}   # the plain smoke call
                return queue.pop(0) if len(queue) > 1 else queue[0]
            return base(method, url, headers, body)

        out: list = []
        dep = d.Deployer(make_config(), ROOT, d.Api(send, token=lambda scope: "tok"), sleep=lambda s: None, out=out.append, smoke=True, schema_smoke=True)
        return dep, seen

    def test_probes_come_from_the_generated_catalogue(self):
        cat = json.loads((ROOT / "build" / "out" / "tool-catalogue.json").read_text(encoding="utf-8"))
        for agent, expect in {"extraction": [("save_extraction_result", "fields")], "examination": [("check_citations", "findings")],
                              "screening": [("classify_goods", "goods"), ("submit_screening", "parties")], "sharia": [], "release": [], "supervisor": []}.items():
            spec = yaml.safe_load((ROOT / "build" / "out" / "agents" / f"tf-{agent}" / "agent.yaml").read_text(encoding="utf-8"))
            self.assertEqual([(p["tool"], p["param"]) for p in d.schema_probes(agent, spec, cat)], expect, agent)
        spec = yaml.safe_load((ROOT / "build" / "out" / "agents" / "tf-extraction" / "agent.yaml").read_text(encoding="utf-8"))
        self.assertEqual(d.schema_probes("extraction", spec, cat)[0]["names"], sorted(self.NAMES))

    def test_compact_description_carries_every_probed_property_name(self):
        """DEV-112: the A19 element text is compact (APIM allows 1000 characters per MCP tool description) but still names every element property of every probed array parameter,
        as a whole word, so a model that reads the description passes the probe; every description stays within the limit."""
        cat = json.loads((ROOT / "build" / "out" / "tool-catalogue.json").read_text(encoding="utf-8"))
        probed = 0
        for agent in ("extraction", "examination", "sharia", "screening", "release", "supervisor"):
            spec = yaml.safe_load((ROOT / "build" / "out" / "agents" / f"tf-{agent}" / "agent.yaml").read_text(encoding="utf-8"))
            for probe in d.schema_probes(agent, spec, cat):
                tool = next(t for s in cat["servers"] for t in s["tools"] if t["name"] == probe["tool"])
                self.assertLessEqual(len(tool["description"]), 1000, tool["name"])
                for n in probe["names"]:
                    self.assertRegex(tool["description"], rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", f"{probe['tool']}.{probe['param']}[].{n}")
                self.assertTrue(d.classify_schema_probe(*self.answer(", ".join(probe["names"])), probe["names"])["ok"])
                probed += 1
        self.assertEqual(probed, 4)

    def test_classify_schema_probe(self):
        c = d.classify_schema_probe
        ok = c(*self.answer(", ".join(self.NAMES)), self.NAMES)
        self.assertEqual((ok["ok"], ok["missing"]), (True, []))
        some = c(*self.answer("field_id, present, value, original_text, page, bbox, confidence, reason_codes"), self.NAMES)   # what the model guessed in the run
        self.assertIs(some["ok"], False)
        self.assertEqual(some["missing"], ["value_type", "currency", "unit", "calendar", "translation", "transliteration"])
        self.assertIs(c(*self.answer("NO_ITEM_SCHEMA"), self.NAMES)["ok"], False)
        self.assertIs(c(*self.answer(", ".join(self.NAMES) + " NO_ITEM_SCHEMA"), self.NAMES)["ok"], False)
        self.assertIs(c(*self.answer("the element is never[]"), self.NAMES)["ok"], False)
        self.assertIsNone(c(429, {"error": {"message": "x"}}, self.NAMES)["ok"])
        self.assertIsNone(c(200, {"status": "failed", "error": {"code": "tool_user_error"}}, self.NAMES)["ok"])
        self.assertIsNone(c(200, {"status": "completed", "output": [{"type": "mcp_call", "name": "save_extraction_result"}]}, self.NAMES)["ok"])
        self.assertTrue(c(*self.answer("whole words only: value_type_x field_id_2"), ["value_type", "field_id"])["missing"])

    def test_the_deploy_passes_when_the_agent_names_every_property(self):
        dep, seen = self.make([self.answer("fields[]: " + ", ".join(self.NAMES))])
        rep = dep.deploy("extraction")
        self.assertEqual([(r["tool"], r["param"], r["ok"], r["attempts"]) for r in rep["schemaSmoke"]], [("save_extraction_result", "fields", True, 1)])
        self.assertEqual(seen["responses"], 2)
        self.assertIn("do NOT call any tool", seen["bodies"][1]["input"])
        self.assertNotIn("original_text", seen["bodies"][1]["input"])   # the prompt must not hand over the answer

    def test_the_deploy_fails_when_the_agent_cannot_see_the_element_type(self):
        dep, seen = self.make([self.answer("NO_ITEM_SCHEMA")])
        with self.assertRaises(d.DeployError) as cm:
            dep.deploy("extraction")
        self.assertIn("save_extraction_result.fields", str(cm.exception))
        self.assertIn("RC-1", str(cm.exception))
        self.assertEqual(seen["responses"], 1 + d.SCHEMA_PROBE_ATTEMPTS)

    def test_one_bad_answer_is_retried_once(self):
        dep, seen = self.make([self.answer("NO_ITEM_SCHEMA"), self.answer(", ".join(self.NAMES))])
        rep = dep.deploy("extraction")
        self.assertEqual((rep["schemaSmoke"][0]["ok"], rep["schemaSmoke"][0]["attempts"]), (True, 2))

    def test_an_inconclusive_probe_is_reported_not_fatal(self):
        dep, _ = self.make([(429, {"error": {"message": "rate"}})])
        rep = dep.deploy("extraction")
        self.assertIsNone(rep["schemaSmoke"][0]["ok"])

    def test_off_by_default_and_by_flag(self):
        az = FakeAzure()
        base = az.send

        def send(method, url, headers, body):
            return (200, {"status": "completed"}) if "/openai/v1/responses" in url else base(method, url, headers, body)

        dep = d.Deployer(make_config(), ROOT, d.Api(send, token=lambda scope: "tok"), sleep=lambda s: None, out=lambda o: None, smoke=True)
        self.assertNotIn("schemaSmoke", dep.deploy("extraction"))
        self.assertIn("--no-schema-smoke", (AGENTS_DIR / "deploy_agents.py").read_text(encoding="utf-8"))
        self.assertIn("--no-schema-smoke", (AGENTS_DIR / "Deploy-Agents.ps1").read_text(encoding="utf-8"))


def _decorated(node):
    """What the Foundry MCP import hands to the model (`mcp_list_tools`): every `enum` gone, every property rewritten with `properties: {}` and `required: []` added."""
    if isinstance(node, list):
        return [_decorated(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {k: _decorated(v) for k, v in node.items() if k != "enum"}
    if "type" in out:
        out.setdefault("properties", {})
        out.setdefault("required", [])
    return out


def imported_listing(server_tools: list[str] | None = None, *, drop: dict[str, list[str]] | None = None) -> dict:
    """The `mcp_list_tools` item of the extraction agent as Foundry imported the catalogue; `drop` maps a dotted path inside `save_extraction_result` to the property names removed from `properties`
    while they stay in `required` (the defect). Example `{"fields[]": ["bbox"]}` is the exact HP-1 shape: 13 properties, 14 required."""
    cat = json.loads((ROOT / "build" / "out" / "tool-catalogue.json").read_text(encoding="utf-8"))
    srv = next(s for s in cat["servers"] if s["server"] == "mcp-tf-extraction")
    tools = []
    for t in srv["tools"]:
        if server_tools is not None and t["name"] not in server_tools:
            continue
        schema = _decorated(t["input_schema"])
        if t["name"] == "save_extraction_result":
            for path, names in (drop or {}).items():
                node = schema["properties"][path.split("[]")[0]]["items"]
                for n in names:
                    node["properties"].pop(n)
        tools.append({"name": t["name"], "description": t["description"], "input_schema": schema})
    return {"type": "mcp_list_tools", "id": "mcpl_1", "server_label": "mcp_tf_extraction", "tools": tools}


def answer_with(listing, text):
    msg = {"type": "message", "content": [{"type": "output_text", "text": json.dumps({"issues": [{"type": "other", "detail": text}]})}]}
    return 200, {"status": "completed", "output": ([listing] if listing else []) + [msg]}


class ImportedSchemaProbe(unittest.TestCase):
    """HP-1: Foundry's MCP client dropped `fields[].bbox` from the imported schema but kept it in `required`; the probe passed because it only read the model's list of names."""

    NAMES = SchemaProbe.NAMES
    ITEMS = json.loads((ROOT / "build" / "out" / "tool-catalogue.json").read_text(encoding="utf-8"))["servers"][0]["tools"][2]["input_schema"]["properties"]["fields"]["items"]

    def classify(self, listing, text=None, **kw):
        return d.classify_schema_probe(*answer_with(listing, text if text is not None else ", ".join(self.NAMES)), self.NAMES, self.ITEMS, "save_extraction_result", "fields", **kw)

    def test_the_source_element_has_the_contract_of_the_fix(self):
        self.assertEqual(sorted(self.ITEMS["properties"]), sorted(self.NAMES))
        self.assertEqual(sorted(self.ITEMS["required"]), sorted(self.NAMES))
        self.assertEqual(self.ITEMS["properties"]["bbox"]["type"], "string")

    def test_the_exact_defective_shape_fails_even_when_the_model_names_every_property(self):
        listing = imported_listing(drop={"fields[]": ["bbox"]})
        item = listing["tools"][2]["input_schema"]["properties"]["fields"]["items"]
        self.assertEqual((len(item["properties"]), len(item["required"]), item["additionalProperties"]), (13, 14, False))      # as in the stored response resp_04b2e5c9…
        self.assertNotIn("bbox", item["properties"])
        self.assertIn("bbox", item["required"])
        res = self.classify(listing)                                                              # the model answers from the description digest: all 14 names, bbox included
        self.assertIs(res["ok"], False)
        self.assertTrue(res["namesOk"])
        self.assertIs(res["imported"], False)
        self.assertEqual(len(res["importedProblems"]), 2)
        self.assertIn("properties missing in the imported schema: bbox", res["importedProblems"][0])
        self.assertIn("required but not defined in properties: bbox", res["importedProblems"][1])
        self.assertIn("imported tool schema", res["detail"])

    def test_the_old_array_of_numbers_shape_is_caught_when_the_import_drops_it(self):
        items = json.loads(json.dumps(self.ITEMS))
        items["properties"]["bbox"] = {"type": "array", "items": {"type": "number"}}
        listing = imported_listing(drop={"fields[]": ["bbox"]})
        res = d.classify_schema_probe(*answer_with(listing, ", ".join(self.NAMES)), self.NAMES, items, "save_extraction_result", "fields")
        self.assertIs(res["ok"], False)

    def test_the_faithful_import_passes_without_enums_and_with_the_decorations(self):
        listing = imported_listing()
        item = listing["tools"][2]["input_schema"]["properties"]["fields"]["items"]
        self.assertNotIn("enum", item["properties"]["value_type"])                               # Foundry drops every enum: harmless
        self.assertEqual(item["properties"]["page"]["required"], [])                              # and decorates every property
        res = self.classify(listing)
        self.assertEqual((res["ok"], res["imported"], res["importedProblems"], res["detail"]), (True, True, [], None))

    def test_the_names_the_model_gives_are_secondary_once_the_imported_schema_is_read(self):
        res = self.classify(imported_listing(), text="NO_ITEM_SCHEMA")
        self.assertEqual((res["ok"], res["namesOk"]), (True, False))
        self.assertTrue(res["missing"])

    def test_a_property_or_required_name_lost_anywhere_in_the_element_is_found(self):
        for drop in ({"fields[]": ["page"]}, {"fields[]": ["bbox", "reason_codes"]}):
            res = self.classify(imported_listing(drop=drop))
            self.assertIs(res["ok"], False, drop)
            self.assertTrue(all(n in " ".join(res["importedProblems"]) for n in next(iter(drop.values()))), res["importedProblems"])

    def test_nested_arrays_of_objects_are_compared_too(self):
        cat = json.loads((ROOT / "build" / "out" / "tool-catalogue.json").read_text(encoding="utf-8"))
        exam = next(t for s in cat["servers"] if s["server"] == "mcp-tf-examination" for t in s["tools"] if t["name"] == "check_citations")
        items = exam["input_schema"]["properties"]["findings"]["items"]
        names = sorted(items["properties"])
        listing = {"type": "mcp_list_tools", "tools": [{"name": "check_citations", "input_schema": _decorated(exam["input_schema"])}]}
        self.assertIs(d.classify_schema_probe(*answer_with(listing, ", ".join(names)), names, items, "check_citations", "findings")["ok"], True)
        bad = json.loads(json.dumps(listing))
        del bad["tools"][0]["input_schema"]["properties"]["findings"]["items"]["properties"]["citations"]["items"]["properties"]["passage_id"]
        res = d.classify_schema_probe(*answer_with(bad, ", ".join(names)), names, items, "check_citations", "findings")
        self.assertIs(res["ok"], False)
        self.assertIn("findings[].citations[]: properties missing in the imported schema: passage_id", res["detail"])

    def test_a_type_change_a_missing_tool_or_parameter_and_a_missing_items_node_fail(self):
        listing = imported_listing()
        listing["tools"][2]["input_schema"]["properties"]["fields"]["items"]["properties"]["bbox"]["type"] = "array"
        self.assertIn("bbox: type is 'array'", self.classify(listing)["detail"])
        self.assertIn("not in the imported tool list", self.classify(imported_listing(["get_layout_result"]))["detail"])
        no_param = imported_listing()
        del no_param["tools"][2]["input_schema"]["properties"]["fields"]
        self.assertIs(self.classify(no_param)["ok"], False)
        no_items = imported_listing()
        del no_items["tools"][2]["input_schema"]["properties"]["fields"]["items"]
        self.assertIs(self.classify(no_items)["ok"], False)

    def test_an_answer_without_a_tool_listing_falls_back_to_the_names_of_the_model(self):
        res = self.classify(None)
        self.assertEqual((res["ok"], res["imported"]), (True, None))
        self.assertIs(self.classify(None, text="NO_ITEM_SCHEMA")["ok"], False)

    def test_the_inconclusive_answers_stay_inconclusive(self):
        self.assertIsNone(d.classify_schema_probe(429, {"error": {"message": "x"}}, self.NAMES, self.ITEMS, "save_extraction_result", "fields")["ok"])
        called = (200, {"status": "completed", "output": [{"type": "mcp_call", "name": "save_extraction_result"}]})
        self.assertIsNone(d.classify_schema_probe(*called, self.NAMES, self.ITEMS, "save_extraction_result", "fields")["ok"])

    def make(self, probe_answers):
        az = FakeAzure()
        base = az.send
        seen = {"responses": 0}

        def send(method, url, headers, body):
            if "/openai/v1/responses" in url:
                az.calls.append((method, url, body))
                seen["responses"] += 1
                return (200, {"status": "completed"}) if seen["responses"] == 1 else probe_answers[min(seen["responses"] - 2, len(probe_answers) - 1)]
            return base(method, url, headers, body)

        return d.Deployer(make_config(), ROOT, d.Api(send, token=lambda scope: "tok"), sleep=lambda s: None, out=lambda o: None, smoke=True, schema_smoke=True), seen

    def test_the_deploy_fails_on_the_defective_import_although_the_model_names_every_property(self):
        dep, seen = self.make([answer_with(imported_listing(drop={"fields[]": ["bbox"]}), ", ".join(self.NAMES))])
        with self.assertRaises(d.DeployError) as cm:
            dep.deploy("extraction")
        msg = str(cm.exception)
        self.assertIn("save_extraction_result.fields", msg)
        self.assertIn("properties missing in the imported schema: bbox", msg)
        self.assertIn("required but not defined in properties: bbox", msg)
        self.assertEqual(seen["responses"], 1 + d.SCHEMA_PROBE_ATTEMPTS)                          # retried once, then the deploy fails

    def test_the_deploy_passes_on_the_faithful_import_and_reports_the_evidence(self):
        dep, seen = self.make([answer_with(imported_listing(), ", ".join(self.NAMES))])
        rep = dep.deploy("extraction")
        r = rep["schemaSmoke"][0]
        self.assertEqual((r["ok"], r["imported"], r["importedProblems"], r["attempts"]), (True, True, [], 1))
        self.assertEqual(seen["responses"], 2)


class VersionAndToolNames(unittest.TestCase):
    def test_d_p14r_07_an_existing_version_returned_by_foundry_is_not_a_change(self):
        az = FakeAzure()
        dep, _, _ = make_deployer(az)
        self.assertEqual((dep.deploy("extraction")["version"], dep.deploy("extraction")["changed"]), ("1", False))
        az.reuse_existing = True
        dep2, _, _ = make_deployer(az, force=True)
        r = dep2.deploy("extraction")
        self.assertEqual((r["version"], r["changed"], r["foundryReturnedExistingVersion"]), ("1", False, True))
        self.assertEqual(az.agents["proj-tf-extraction/tf-extraction"]["version"], "1")

    def test_a_forced_deploy_that_creates_a_new_version_still_reports_a_change(self):
        az = FakeAzure()
        make_deployer(az)[0].deploy("extraction")
        r = make_deployer(az, force=True)[0].deploy("extraction")
        self.assertEqual((r["version"], r["changed"], "foundryReturnedExistingVersion" in r), ("2", True, False))

    def test_the_first_version_and_a_recreated_agent_are_changes(self):
        az = FakeAzure()
        az.reuse_existing = True
        self.assertTrue(make_deployer(az)[0].deploy("extraction")["changed"])

    def test_the_apim_tool_names_are_read_from_display_name_on_a_fresh_estate(self):
        tools = ["get_presentation_documents", "get_layout_result", "save_extraction_result"]
        for generated in (True, False):
            az = FakeAzure()
            az.generated_names = generated
            az.named = {"tf-agent-oid-extraction": PRINCIPALS["extraction"], "tf-ks-extraction": "running"}
            az.exposed = {"mcp-tf-extraction": tools}
            dep, _, _ = make_deployer(az)
            self.assertEqual(dep.read_exposed_tools("mcp-tf-extraction"), sorted(tools))
            v = dep.deploy("extraction")["verify"]["apim"]
            self.assertTrue(v["ok"], (generated, v))
            self.assertEqual(v["toolsMissingInApim"], {})
        az = FakeAzure()
        az.generated_names = True
        az.exposed = {"mcp-tf-extraction": ["get_layout_result"]}
        self.assertEqual(make_deployer(az)[0].verify("extraction", make_deployer(az)[0].load("extraction")[0])["apim"]["toolsMissingInApim"],
                         {"mcp-tf-extraction": ["get_presentation_documents", "save_extraction_result"]})


class Cli(unittest.TestCase):
    def test_unknown_agent_and_missing_config(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = Path(t) / "c.json"
            cfg.write_text(json.dumps(make_config()))
            self.assertEqual(d.main(["--config", str(cfg), "--agents", "rogue"]), 2)
            bad = Path(t) / "bad.json"
            bad.write_text("{}")
            self.assertEqual(d.main(["--config", str(bad), "--agents", "extraction"]), 2)

    def test_no_secret_patterns_in_the_script(self):
        src = (AGENTS_DIR / "deploy_agents.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"(?i)(open|write_text|write_bytes)\([^)]*(token|secret|password)")
        self.assertNotIn("listKeys", src)
        self.assertNotRegex(src, r"(?i)print\([^)]*(token|conn_str|connection_string)")
        # nothing is ever written to disk by this script (the config is read only)
        self.assertNotRegex(src, r"\.write_text\(|open\([^)]*['\"]w")


class StaleIdentity(unittest.TestCase):
    """DEV-031 (stale agent of a purged same-named account), DEV-040 (project not ready), DEV-042 (transient transport errors)."""

    PID = "20000000-0000-0000-0000-000000000001"

    def make(self, *, identity_state="missing", smoke_codes=(200,), project_not_found=0):
        az = FakeAzure()
        calls = {"smoke": 0, "pnf": project_not_found}
        base_send = az.send

        def send(method, url, headers, body):
            if "graph.microsoft.com" in url and f"/servicePrincipals/{self.PID}?" in url:
                az.calls.append((method, url, body))
                if identity_state == "missing":
                    return 404, {"error": {"code": "Request_ResourceNotFound"}}
                return 200, {"id": self.PID, "accountEnabled": identity_state == "enabled"}
            if "/openai/v1/responses" in url:
                az.calls.append((method, url, body))
                code = smoke_codes[min(calls["smoke"], len(smoke_codes) - 1)]
                calls["smoke"] += 1
                if code == 403:
                    return 403, {"error": {"code": "AgentIdentityDisabled", "message": "This agent's identity is disabled in Entra ID and the agent cannot accept requests."}}
                return code, {"status": "completed"}
            m = re.search(r"/api/projects/([^/]+)/agents/(tf-[a-z]+)(?:\?|$)", url)
            if m and method == "DELETE":
                az.calls.append((method, url, body))
                az.agents.pop(f"{m.group(1)}/{m.group(2)}", None)
                return 200, {"deleted": True}
            if m and method == "GET" and calls["pnf"] > 0:
                calls["pnf"] -= 1
                az.calls.append((method, url, body))
                return 404, {"error": {"code": "NotFound", "message": "Project not found"}}
            return base_send(method, url, headers, body)

        az.send = send
        out: list = []
        sleeps: list = []
        dep = d.Deployer(make_config(), ROOT, d.Api(send, token=lambda scope: "tok"), sleep=sleeps.append, out=out.append, smoke=True)
        return az, dep, out, sleeps

    def first_deploy(self, az, dep):
        dep.deploy("extraction", skip_connections=True)
        key = f"proj-tf-extraction/tf-extraction"
        az.agents[key]["instance_identity"] = {"principal_id": self.PID}
        return key

    def test_a_hash_match_does_not_keep_an_agent_whose_identity_is_gone(self):
        az, dep, out, _ = self.make(identity_state="missing")
        key = self.first_deploy(az, dep)
        az.agents[key]["version"] = "7"
        az.calls.clear()
        rep = dep.deploy("extraction", skip_connections=True)
        self.assertEqual(rep["recreated"], "identity missing")
        self.assertTrue(rep["changed"])
        deletes = [u for m, u in az.writes() if m == "DELETE"]
        self.assertEqual(len(deletes), 1)
        self.assertIn("/agents/tf-extraction?", deletes[0])
        self.assertTrue(any("staleIdentity" in o for o in out))

    def test_a_disabled_identity_is_stale_too(self):
        az, dep, _, _ = self.make(identity_state="disabled")
        self.first_deploy(az, dep)
        self.assertEqual(dep.deploy("extraction", skip_connections=True)["recreated"], "identity disabled")

    def test_an_enabled_identity_keeps_the_agent_on_a_hash_match(self):
        az, dep, _, _ = self.make(identity_state="enabled")
        key = self.first_deploy(az, dep)
        az.calls.clear()
        rep = dep.deploy("extraction", skip_connections=True)
        self.assertFalse(rep["changed"])
        self.assertNotIn("recreated", rep)
        self.assertEqual([m for m, _ in az.writes() if m == "DELETE"], [])
        self.assertEqual(az.agents[key]["version"], "1")

    def test_an_unreadable_identity_is_not_stale_and_the_graph_read_tries_v1_then_beta(self):
        az, dep, _, _ = self.make(identity_state="missing")
        self.assertEqual(dep.identity_state(self.PID), "missing")
        urls = [u for _, u, _ in az.calls if "graph.microsoft.com" in u]
        self.assertTrue(urls[0].startswith(d.GRAPH + "/") and urls[1].startswith(d.GRAPH_BETA + "/"))
        dep.api = d.Api(lambda m, u, h, b: (403, {}), token=lambda s: "t")
        self.assertEqual(dep.identity_state(self.PID), "unknown")

        def boom(*a):
            raise ConnectionError("ssl")

        dep.api = d.Api(boom, token=lambda s: "t")
        self.assertEqual(dep.identity_state(self.PID), "unknown")

    def test_dry_run_reports_the_recreate_and_changes_nothing(self):
        az, dep, _, _ = self.make(identity_state="missing")
        self.first_deploy(az, dep)
        dep.dry_run = True
        az.calls.clear()
        rep = dep.deploy("extraction", skip_connections=True)
        self.assertTrue(rep["wouldRecreate"])
        self.assertEqual(az.writes(), [])

    def test_a_smoke_call_with_agent_identity_disabled_recreates_the_agent_once(self):
        az, dep, out, _ = self.make(identity_state="enabled", smoke_codes=(403, 200))
        rep = dep.deploy("extraction", skip_connections=True)
        self.assertEqual(rep["recreated"], "smoke: AgentIdentityDisabled")
        self.assertEqual(rep["smoke"]["http"], 200)
        self.assertEqual(len([1 for m, u in az.writes() if m == "DELETE"]), 1)

    def test_a_smoke_call_that_stays_disabled_fails_the_deploy(self):
        _, dep, _, _ = self.make(identity_state="enabled", smoke_codes=(403, 403))
        with self.assertRaises(d.DeployError) as e:
            dep.deploy("extraction", skip_connections=True)
        self.assertIn("AgentIdentityDisabled", str(e.exception))

    def test_other_smoke_answers_are_reported_not_fatal(self):
        _, dep, _, _ = self.make(identity_state="enabled", smoke_codes=(429,))
        rep = dep.deploy("extraction", skip_connections=True)
        self.assertEqual(rep["smoke"]["http"], 429)
        self.assertFalse(rep["smoke"]["identityDisabled"])

    def test_project_not_found_is_retried_with_a_pause_then_succeeds(self):
        az, dep, out, sleeps = self.make(identity_state="enabled", project_not_found=3)
        rep = dep.deploy("extraction", skip_connections=True)
        self.assertEqual(rep["version"], "1")
        self.assertEqual(sleeps[:3], [15.0, 15.0, 15.0])
        self.assertTrue(any("project not ready" in str(o.get("waiting", "")) for o in out))

    def test_project_not_found_gives_up_after_the_wait_window(self):
        _, dep, _, sleeps = self.make(identity_state="enabled", project_not_found=10_000)
        with self.assertRaises(d.DeployError):
            dep.deploy("extraction", skip_connections=True)
        self.assertLessEqual(sum(sleeps), d.PROJECT_READY_WAIT_S)
        self.assertTrue(d.is_project_not_ready(404, {"error": {"message": "Project not found"}}))
        self.assertFalse(d.is_project_not_ready(404, {"error": {"message": "Agent not found"}}))
        self.assertFalse(d.is_project_not_ready(403, {"error": {"message": "Project not found"}}))

    def test_delete_all_removes_every_demo_agent_in_every_project_and_reports_the_rest(self):
        az = FakeAzure()
        listing = {a: ["tf-" + a, "skeleton-agent-c", "someone-elses"] for a in d.AGENTS}
        deleted: list[str] = []

        def send(method, url, headers, body):
            m = re.search(r"/api/projects/([^/]+)/agents(?:/([^/?]+))?\?", url)
            assert m, url
            proj, name = m.group(1), m.group(2)
            key = proj.removeprefix("proj-tf-")
            if method == "GET" and name is None:
                return 200, {"data": [{"name": n} for n in listing[key]], "has_more": False}
            if method == "DELETE":
                deleted.append(f"{proj}/{name}")
                listing[key].remove(name)
                return 200, {}
            if method == "GET":
                return (200, {"versions": {}}) if name in listing[key] else (404, {"error": {"message": "agent not found"}})
            raise AssertionError((method, url))

        dep = d.Deployer(make_config(), ROOT, d.Api(send, token=lambda s: "t"), sleep=lambda s: None, out=lambda o: None)
        res = dep.delete_all_agents()
        self.assertEqual((res["deleted"], res["failed"]), (12, 0))
        self.assertEqual(len(deleted), 12)
        self.assertTrue(all(not n.endswith("someone-elses") for n in deleted))
        self.assertTrue(all(p["foreign"] == ["someone-elses"] for p in res["projects"]))
        self.assertEqual(len(res["projects"]), 6)
        self.assertNotIn("Bearer", json.dumps(res))

    def test_delete_all_counts_a_failed_delete(self):
        def send(method, url, headers, body):
            if method == "GET" and "/agents?" in url:
                return 200, {"data": [{"name": "tf-extraction"}]}
            return 500, {"error": {"message": "boom"}}

        cfg = make_config()
        cfg["projects"] = {"extraction": cfg["projects"]["extraction"]}
        dep = d.Deployer(cfg, ROOT, d.Api(send, token=lambda s: "t"), sleep=lambda s: None, out=lambda o: None)
        res = dep.delete_all_agents()
        self.assertEqual((res["deleted"], res["failed"]), (0, 1))

    def test_a_failed_listing_falls_back_to_the_known_agent_name(self):
        seen = []

        def send(method, url, headers, body):
            seen.append((method, url))
            if method == "GET" and "/agents?" in url:
                return 500, {}
            return (404, {}) if method == "GET" else (200, {})

        cfg = make_config()
        cfg["projects"] = {"sharia": cfg["projects"]["sharia"]}
        dep = d.Deployer(cfg, ROOT, d.Api(send, token=lambda s: "t"), sleep=lambda s: None, out=lambda o: None)
        res = dep.delete_all_agents()
        self.assertEqual(res["deleted"], 1)
        self.assertIn("fallback", res["projects"][0]["listing"])
        self.assertTrue(any(m == "DELETE" and "/agents/tf-sharia?" in u for m, u in seen))


class ToolsBinding(unittest.TestCase):
    """DEV-002: a stored agent / connection bound to another tools app (a deleted one, same App ID URI) is thrown away and created again; a smoke call refused on a tool call fails the deploy."""

    KEY = "proj-tf-extraction/tf-extraction"
    CONN = "proj-tf-extraction/conn-extraction-mcp-tf-extraction"

    def make(self, smoke=((200, {"status": "completed"}),), cfg_extra=None):
        az = FakeAzure()
        queue = list(smoke)
        base = az.send
        seen = {"smoke": 0, "la": 0}

        def send(method, url, headers, body):
            if "/openai/v1/responses" in url:
                az.calls.append((method, url, body))
                seen["smoke"] += 1
                return queue.pop(0) if len(queue) > 1 else queue[0]
            if "api.loganalytics.io" in url:
                az.calls.append((method, url, body))
                seen["la"] += 1
                return 200, {"tables": [{"columns": [{"name": "TimeGenerated"}, {"name": "ResponseCode"}, {"name": "Reason"}, {"name": "Msg"}],
                                         "rows": [["2026-11-23T01:31:00Z", "401", "TokenValidationFailed", "Audience is not valid"]]}]}
            return base(method, url, headers, body)

        cfg = make_config()
        cfg.update(cfg_extra or {})
        out: list = []
        sleeps: list = []
        dep = d.Deployer(cfg, ROOT, d.Api(send, token=lambda scope: "tok"), sleep=sleeps.append, out=out.append, smoke=True)
        return az, dep, out, sleeps, seen

    def first(self, az, dep):
        dep.deploy("extraction")
        az.calls.clear()

    def test_a_stale_tools_binding_recreates_the_agent_and_its_connection(self):
        az, dep, out, sleeps, _ = self.make()
        self.first(az, dep)
        stale = d.binding_fingerprint("api://tf-agent-tools-demo", OLD_TOOLS_CLIENT)   # the deleted tools app of an earlier attempt
        az.agents[self.KEY]["metadata"]["tools_binding"] = stale
        az.agents[self.KEY]["version"] = "1"   # same hash, same name, identity not reported: an earlier run
        sleeps.clear()
        rep = dep.deploy("extraction")
        writes = [w for w in az.writes() if "/openai/v1/responses" not in w[1]]
        self.assertEqual([m for m, _ in writes], ["DELETE", "DELETE", "PUT", "POST"], writes)
        self.assertIn("/agents/tf-extraction?", writes[0][1])
        self.assertIn("/connections/conn-extraction-mcp-tf-extraction", writes[1][1])
        self.assertEqual(rep["connections"], [{"name": "conn-extraction-mcp-tf-extraction", "status": "recreated"}])
        self.assertIn("another tools audience or tools app client ID", rep["recreated"])
        self.assertEqual(az.agents[self.KEY]["metadata"]["tools_binding"], d.binding_fingerprint("api://tf-agent-tools-demo", TOOLS_CLIENT))
        self.assertEqual(sleeps, [120])
        self.assertTrue(any("driftReason" in o for o in out))
    def test_an_agent_without_a_recorded_binding_is_recreated(self):
        az, dep, _, _, _ = self.make()
        self.first(az, dep)
        az.agents[self.KEY]["metadata"].pop("tools_binding")
        rep = dep.deploy("extraction")
        self.assertIn("records no tools binding", rep["recreated"])
        self.assertIn("DELETE", [m for m, _ in az.writes()])

    def test_a_matching_binding_keeps_agent_and_connection(self):
        az, dep, _, sleeps, seen = self.make()
        self.first(az, dep)
        sleeps.clear()
        rep = dep.deploy("extraction")
        self.assertEqual([w for w in az.writes() if "/openai/v1/responses" not in w[1]], [])
        self.assertNotIn("recreated", rep)

    def test_a_connection_that_differs_or_is_missing_recreates_the_agent_too(self):
        for mutate in (lambda az: az.connections[self.CONN]["properties"].update(audience="api://tf-agent-tools-old"), lambda az: az.connections.pop(self.CONN)):
            az, dep, _, _, _ = self.make()
            self.first(az, dep)
            mutate(az)
            rep = dep.deploy("extraction")
            self.assertIn("connection(s) conn-extraction-mcp-tf-extraction", rep["recreated"])
            self.assertIn("DELETE", [m for m, u in az.writes() if "/agents/" in u])
            self.assertEqual(az.connections[self.CONN]["properties"]["audience"], "api://tf-agent-tools-demo")

    def test_the_client_id_of_the_tools_app_is_part_of_the_binding(self):
        az, dep, _, _, _ = self.make()
        self.first(az, dep)
        dep2 = self.make(cfg_extra={"toolsClientId": OLD_TOOLS_CLIENT})[1]
        dep2.api = dep.api
        self.assertIn("another tools audience", dep2.binding_drift(az.agents[self.KEY]))
        self.assertIsNone(dep.binding_drift(az.agents[self.KEY]))
        self.assertIsNone(dep.binding_drift(None))

    def test_dry_run_reports_the_drift_and_writes_nothing(self):
        az, dep, _, _, _ = self.make()
        self.first(az, dep)
        az.agents[self.KEY]["metadata"]["tools_binding"] = "0" * 32
        dep.dry_run = True
        rep = dep.deploy("extraction")
        self.assertTrue(rep["wouldRecreate"])
        self.assertEqual(az.writes(), [])

    def test_a_smoke_401_fails_the_deploy_with_the_apim_side_cause(self):
        for status, body in ((401, {"error": {"code": "unauthorized", "message": "Access denied"}}), (403, {"error": {"code": "forbidden", "message": "no"}}),
                             (424, {"error": {"code": "failed_dependency", "message": "tool"}}), (400, {"error": {"code": "tool_user_error", "message": "A user error occurred while using the tool"}})):
            az, dep, _, _, seen = self.make(smoke=((status, body),), cfg_extra={"logAnalyticsWorkspaceId": "11111111-1111-1111-1111-111111111111"})
            with self.assertRaises(d.DeployError) as e:   # first deploy: the connection is created in this run, nothing stale left to throw away
                dep.deploy("extraction")
            msg = str(e.exception)
            self.assertIn(f"HTTP {status}", msg)
            self.assertIn("Audience is not valid", msg)
            self.assertIn(TOOLS_CLIENT, msg)
            self.assertEqual(seen["smoke"], 1)

    def test_the_apim_cause_falls_back_to_a_hint_without_a_workspace(self):
        az, dep, _, _, _ = self.make(smoke=((401, {"error": {"message": "x"}}),))
        with self.assertRaises(d.DeployError) as e:
            dep.deploy("extraction")
        self.assertIn("ApiManagementGatewayLogs for mcp-tf-extraction", str(e.exception))

    def test_a_refused_smoke_with_kept_connections_recreates_once_then_passes(self):
        az, dep, out, sleeps, seen = self.make(smoke=((200, {"status": "completed"}),))
        self.first(az, dep)
        queue = [(400, {"error": {"code": "tool_user_error", "message": "A user error occurred while using the tool"}}), (200, {"status": "completed"})]
        base = dep.api._send
        dep.api._send = lambda m, u, h, b: queue.pop(0) if "/openai/v1/responses" in u else base(m, u, h, b)
        rep = dep.deploy("extraction")
        self.assertEqual(rep["recreated"], "smoke: tool call refused")
        self.assertEqual(rep["smoke"]["http"], 200)
        self.assertEqual([m for m, u in az.writes() if "/agents/" in u and m == "DELETE"], ["DELETE"])
        self.assertEqual(rep["connections"][0]["status"], "recreated")

    def test_a_refused_smoke_that_stays_refused_after_the_recreate_fails(self):
        az, dep, _, _, _ = self.make(smoke=((200, {"status": "completed"}),))
        self.first(az, dep)
        base = dep.api._send
        dep.api._send = lambda m, u, h, b: (401, {"error": {"message": "nope"}}) if "/openai/v1/responses" in u else base(m, u, h, b)
        with self.assertRaises(d.DeployError) as e:
            dep.deploy("extraction")
        self.assertIn("refused on a tool call", str(e.exception))
        self.assertEqual(len([1 for m, u in az.writes() if m == "DELETE" and "/agents/" in u]), 1)   # once, not a loop

    def test_classify_smoke(self):
        c = d.classify_smoke
        self.assertFalse(c(200, {"status": "completed"})["toolRefused"])
        self.assertFalse(c(429, {"error": {"message": "slow down"}})["toolRefused"])
        self.assertTrue(c(401, {})["toolRefused"] and c(403, {"error": {"code": "forbidden"}})["toolRefused"] and c(424, None)["toolRefused"])
        self.assertTrue(c(400, {"error": {"code": "tool_user_error"}})["toolRefused"])
        self.assertTrue(c(200, {"status": "failed", "error": {"code": "tool_user_error", "message": "x"}})["toolRefused"])
        ident = c(403, {"error": {"code": "AgentIdentityDisabled", "message": "off"}})
        self.assertTrue(ident["identityDisabled"])
        self.assertFalse(ident["toolRefused"])


class TransientTransport(unittest.TestCase):
    """DEV-042: bounded retries of SSL EOF / reset / timeout and of 429/5xx, TLS verification untouched."""

    def test_a_transient_exception_is_retried_with_exponential_backoff_then_succeeds(self):
        sleeps: list[float] = []
        n = {"i": 0}

        def once():
            n["i"] += 1
            if n["i"] < 3:
                raise ConnectionError("SSLError UNEXPECTED_EOF_WHILE_READING")
            return 200, {"ok": True}, None

        self.assertEqual(d.send_with_retries(once, (ConnectionError,), sleep=sleeps.append), (200, {"ok": True}))
        self.assertEqual(sleeps, [2.0, 4.0])

    def test_it_is_bounded_and_raises_the_last_error(self):
        sleeps: list[float] = []

        def once():
            raise ConnectionError("reset")

        with self.assertRaises(ConnectionError):
            d.send_with_retries(once, (ConnectionError,), attempts=4, sleep=sleeps.append)
        self.assertEqual(sleeps, [2.0, 4.0, 8.0])

    def test_other_exceptions_are_not_retried(self):
        def once():
            raise ValueError("bug")

        with self.assertRaises(ValueError):
            d.send_with_retries(once, (ConnectionError,), sleep=lambda s: self.fail("slept"))

    def test_429_and_5xx_honour_retry_after_capped_and_bounded(self):
        sleeps: list[float] = []
        answers = iter([(429, None, 7.0), (503, None, 500.0), (200, {"x": 1}, None)])
        self.assertEqual(d.send_with_retries(lambda: next(answers), (ConnectionError,), sleep=sleeps.append), (200, {"x": 1}))
        self.assertEqual(sleeps, [7.0, d.TRANSPORT_CAP_S])
        self.assertEqual(d.send_with_retries(lambda: (503, None, None), (ConnectionError,), attempts=2, sleep=lambda s: None), (503, None))
        self.assertEqual(d.send_with_retries(lambda: (404, {"e": 1}, None), (ConnectionError,), sleep=lambda s: self.fail("slept")), (404, {"e": 1}))

    def test_requests_send_never_disables_tls_verification_and_retries_ssl_errors(self):
        src = (AGENTS_DIR / "deploy_agents.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"verify\s*=\s*False")
        self.assertIn("requests.exceptions.SSLError", src)

    def test_az_token_retries_a_transient_az_failure(self):
        import subprocess
        from unittest import mock

        results = [subprocess.CompletedProcess([], 1, "", "SSLError(SSLEOFError(8, 'EOF occurred in violation of protocol'))"), subprocess.CompletedProcess([], 0, "tok\n", "")]
        sleeps: list[float] = []
        with mock.patch.object(d.shutil, "which", return_value="az"), mock.patch.object(d.subprocess, "run", side_effect=results):
            self.assertEqual(d.az_token("https://x", sleep=sleeps.append), "tok")
        self.assertEqual(sleeps, [2.0])
        with mock.patch.object(d.shutil, "which", return_value="az"), mock.patch.object(d.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "AADSTS70043 expired")):
            with self.assertRaises(d.DeployError):
                d.az_token("https://x", sleep=lambda s: self.fail("slept"))

class SignInHint(unittest.TestCase):
    """DEMO_AUTH_MODE: the error hint names the right sign-in and never contains a secret (the PEM path is a placeholder, not a value)."""

    def test_interactive_is_the_default(self):
        self.assertIn(f"az login --tenant {TENANT}", d.signin_hint({"AZURE_TENANT_ID": TENANT}))
        self.assertIn("az login --tenant <AZURE_TENANT_ID>", d.signin_hint({}))
        self.assertNotIn("service-principal", d.signin_hint({"DEMO_AUTH_MODE": "Interactive"}))

    def test_spn_mode_names_the_certificate_login(self):
        h = d.signin_hint({"DEMO_AUTH_MODE": "Spn", "DEMO_DEPLOYER_CLIENT_ID": "11111111-2222-3333-4444-555555555555", "AZURE_TENANT_ID": TENANT})
        self.assertIn("--service-principal --username 11111111-2222-3333-4444-555555555555", h)
        self.assertIn(f"--tenant {TENANT}", h)
        self.assertIn("--certificate <deployer PEM path>", h)
        self.assertNotRegex(h, r"(?i)BEGIN|secret")

    def test_az_failure_message_uses_the_hint(self):
        import subprocess
        from unittest import mock
        fake = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="AADSTS7000222")
        with mock.patch.object(d.shutil, "which", return_value="az"), mock.patch.object(d.subprocess, "run", return_value=fake), mock.patch.dict(os.environ, {"DEMO_AUTH_MODE": "Spn", "DEMO_DEPLOYER_CLIENT_ID": "11111111-2222-3333-4444-555555555555"}):
            with self.assertRaises(d.DeployError) as cm:
                d.az_token("https://management.azure.com")
        self.assertIn("--service-principal", str(cm.exception))
        self.assertNotIn("AADSTS", str(cm.exception))


class FakeClock:
    """A clock that only moves when the code under test sleeps (the readiness gate uses `clock` for its window and `sleep` for its pause)."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s

    def __call__(self) -> float:
        return self.now


NOT_FOUND_PROJECT = (404, {"error": {"code": "NotFound", "message": "Project not found"}})
NOT_FOUND_SUBDOMAIN = (404, {"error": {"code": "ResourceNotFound", "message": "Subdomain does not map to a resource."}})
AGENT_MISSING = (404, {"error": {"code": "NotFound", "message": "Agent tf-extraction was not found"}})


class DataPlaneReadiness(unittest.TestCase):
    """DEV-062: no connection or agent is written before N consecutive good data-plane reads over a window; 'Subdomain does not map to a resource' is 'not ready' like 'Project not found'."""

    def gate(self, answers, *, cycle=False, **kw):
        clock = FakeClock()
        out: list = []
        seq = list(answers)
        reads = {"n": 0}

        def send(method, url, headers, body):
            assert method == "GET" and "/agents/tf-extraction?" in url, (method, url)
            reads["n"] += 1
            a = seq[(reads["n"] - 1) % len(seq)] if cycle else seq[min(reads["n"] - 1, len(seq) - 1)]
            if isinstance(a, BaseException):
                raise a
            return a

        dep = d.Deployer(make_config(), ROOT, d.Api(send, token=lambda s: "t"), sleep=clock.sleep, out=out.append, clock=clock, ready_check=True, **kw)
        return dep, out, clock, reads

    def test_subdomain_and_project_not_found_are_both_not_ready_and_an_agent_404_is_not(self):
        self.assertTrue(d.is_project_not_ready(*NOT_FOUND_SUBDOMAIN))
        self.assertTrue(d.is_project_not_ready(*NOT_FOUND_PROJECT))
        self.assertTrue(d.is_project_not_ready(404, {"code": "ResourceNotFound", "message": "Subdomain does not map to a resource."}))
        self.assertFalse(d.is_project_not_ready(*AGENT_MISSING))
        self.assertFalse(d.is_project_not_ready(403, NOT_FOUND_SUBDOMAIN[1]))

    def test_five_good_reads_over_sixty_seconds_are_needed(self):
        dep, out, clock, reads = self.gate([(200, {"versions": {}})])
        res = dep.wait_data_plane_stable("extraction")
        self.assertEqual((res["stable"], res["reads"]), (True, 5))
        self.assertGreaterEqual(clock.now - 1000.0, 60.0)
        self.assertTrue(any(o.get("dataPlane") == "stable" for o in out))

    def test_a_flapping_data_plane_resets_the_count(self):
        good = AGENT_MISSING
        # 3 good, a subdomain miss, 4 good, a project miss, then good for ever: the first run that reaches 5 in a row is the last one
        dep, _, clock, reads = self.gate([good] * 3 + [NOT_FOUND_SUBDOMAIN] + [good] * 4 + [NOT_FOUND_PROJECT] + [good])
        res = dep.wait_data_plane_stable("extraction")
        self.assertEqual(res["reads"], 3 + 1 + 4 + 1 + 5)
        self.assertEqual(res["answers"]["404 subdomain does not map"], 1)
        self.assertEqual(res["answers"]["404 project not found"], 1)

    def test_a_transport_error_is_a_bad_read_not_a_stop(self):
        import requests
        dep, _, _, _ = self.gate([requests.exceptions.SSLError("UNEXPECTED_EOF_WHILE_READING"), (200, {})])
        res = dep.wait_data_plane_stable("extraction")
        self.assertEqual(res["answers"].get("transport SSLError"), 1)

    def test_it_gives_up_after_the_bounded_wait_with_the_counts(self):
        dep, _, clock, _ = self.gate([NOT_FOUND_PROJECT, NOT_FOUND_SUBDOMAIN, (200, {})], cycle=True, ready_wait_s=120)
        with self.assertRaises(d.DeployError) as e:
            dep.wait_data_plane_stable("extraction")
        msg = str(e.exception)
        self.assertIn("not stable after", msg)
        self.assertIn("longest run of consecutive good reads", msg)
        self.assertIn("404 project not found", msg)
        self.assertIn("FOUNDRY_NAME_SALT", msg)
        self.assertLessEqual(clock.now - 1000.0, 120 + d.PROJECT_READY_STEP_S)

    def test_an_authentication_failure_is_raised_at_once(self):
        dep, _, _, reads = self.gate([d.DeployError("az account get-access-token failed")])
        with self.assertRaises(d.DeployError):
            dep.wait_data_plane_stable("extraction")
        self.assertEqual(reads["n"], 1)

    def test_deploy_waits_before_it_writes_anything_and_dry_run_or_verify_only_do_not_wait(self):
        az = FakeAzure()
        clock = FakeClock()
        order: list[str] = []
        base = az.send

        def send(method, url, headers, body):
            if method in ("PUT", "POST", "DELETE", "PATCH"):
                order.append("write")
            elif re.search(r"/api/projects/[^/]+/agents/tf-extraction\?", url):
                order.append("agent-read")
            return base(method, url, headers, body)

        dep = d.Deployer(make_config(), ROOT, d.Api(send, token=lambda s: "t"), sleep=clock.sleep, out=lambda o: None, clock=clock, ready_check=True)
        dep.deploy("extraction", skip_connections=True)
        self.assertEqual(order[:5], ["agent-read"] * 5)
        self.assertLess(order.index("agent-read"), order.index("write"))
        order.clear()
        dep2 = d.Deployer(make_config(), ROOT, d.Api(send, token=lambda s: "t"), sleep=clock.sleep, out=lambda o: None, clock=clock, ready_check=True, dry_run=True)
        dep2.deploy("extraction", skip_connections=True)
        self.assertNotIn("write", order)
        self.assertLess(order.count("agent-read"), 5)   # dry run: the plan's own read only, no gate

    def test_project_call_waits_on_a_subdomain_miss_too_and_the_default_wait_is_900_seconds(self):
        self.assertEqual(d.PROJECT_READY_WAIT_S, 900)
        clock = FakeClock()
        answers = [NOT_FOUND_SUBDOMAIN, NOT_FOUND_PROJECT, (200, {"ok": True})]
        dep = d.Deployer(make_config(), ROOT, d.Api(lambda m, u, h, b: answers.pop(0), token=lambda s: "t"), sleep=clock.sleep, out=lambda o: None, clock=clock)
        self.assertEqual(dep.project_call("POST", "https://x/api/projects/p/agents?api-version=v1", {})[0], 200)
        self.assertEqual(clock.sleeps, [15.0, 15.0])


class TlsGroups(unittest.TestCase):
    """DEV-005: classical key-exchange groups for the operator-side client, configurable, off inside Azure."""

    def test_default_is_x25519_p256_and_off_values_disable_it(self):
        import tf_tls
        self.assertEqual(tf_tls.configured_groups({}), "X25519:P-256")
        self.assertEqual(tf_tls.configured_groups({"TF_TLS_GROUPS": "  "}), "X25519:P-256")
        for off in ("off", "OFF", "default", "none", "0"):
            self.assertEqual(tf_tls.configured_groups({"TF_TLS_GROUPS": off}), "")
        self.assertEqual(tf_tls.configured_groups({"TF_TLS_GROUPS": "P-256"}), "P-256")
        with self.assertRaises(ValueError):
            tf_tls.configured_groups({"TF_TLS_GROUPS": "P-256\n[evil]"})

    def test_apply_sets_the_config_and_the_groups_in_the_given_environment_only(self):
        import tf_tls
        env: dict[str, str] = {}
        info = tf_tls.apply(env)
        self.assertEqual((info["state"], info["groups"]), ("applied", "X25519:P-256"))
        self.assertEqual(env["TF_TLS_GROUPS"], "X25519:P-256")
        self.assertTrue(Path(env["OPENSSL_CONF"]).is_file())
        self.assertIn("$ENV::TF_TLS_GROUPS", Path(env["OPENSSL_CONF"]).read_text(encoding="utf-8"))
        self.assertEqual(tf_tls.apply(env)["state"], "already")

    def test_off_azure_and_an_own_config_are_left_alone(self):
        import tf_tls
        for env, state in (({"TF_TLS_GROUPS": "off"}, "off"), ({"CONTAINER_APP_JOB_NAME": "j"}, "azure"), ({"FUNCTIONS_WORKER_RUNTIME": "python"}, "azure"), ({"OPENSSL_CONF": "C:/mine/openssl.cnf"}, "own-config")):
            e = dict(env)
            self.assertEqual(tf_tls.apply(e)["state"], state)
            self.assertNotIn("TF_TLS_APPLIED", e)
            self.assertEqual({k: v for k, v in e.items() if k != "TF_TLS_GROUPS"}, {k: v for k, v in env.items() if k != "TF_TLS_GROUPS"})

    def test_the_config_file_is_a_valid_openssl_config_that_python_accepts(self):
        import ssl
        import subprocess
        import tf_tls
        env = {**os.environ, "OPENSSL_CONF": str(tf_tls.CONFIG_PATH), "TF_TLS_GROUPS": "X25519:P-256"}
        r = subprocess.run([sys.executable, "-c", "import ssl; ssl.create_default_context(); print('ok')"], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)
        self.assertTrue(ssl.OPENSSL_VERSION)

    def test_requests_send_keeps_tls_verification_on(self):
        src = (AGENTS_DIR / "deploy_agents.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"verify\s*=\s*False")
        self.assertIn("tf_tls.apply()", src)


if __name__ == "__main__":
    unittest.main()
