"""Tests of the security-runner fixes of the security-run diagnosis: executable resolution, cold-start retries, token lifetime in the stale-auth test, ARM-backed T13 checks,
the log query, live image digests, the upload allow-list reference and the deferred-SKIP evidence. No Azure call is made: every command is a fake."""

from __future__ import annotations

import json
import re
import subprocess
import sys

import pytest

from conftest import FakeClock
from fake_estate import APPS, b64, token_for
from tfe2e import security as sec
from tfe2e.api import WorkbenchApi
from tfe2e.auth import StaticProvider, Token
from tfe2e.cli import build_parser
from tfe2e.http import Response
from tfe2e.personas import PERSONAS
from tfe2e.util import jwt_claims

JWT_PREFIX = "ey" + "J"                     # never written literally: a repository grep for the prefix must find nothing


@pytest.fixture(scope="module")
def regs():
    r, errs = sec.load_registries()
    assert errs == {}
    return r


def configure(w):
    w.cfg.app_urls = {a: f"https://{a}.example.test" for a in APPS if a != "workbench"}
    return w


# ---------------------------------------------------------------------------------------------------------------- 1. run_cmd resolves executables
class _Done:
    returncode, stdout, stderr = 0, "ok", ""


def test_run_cmd_runs_the_resolved_path_of_a_bare_name_and_inherits_the_environment():
    seen = {}

    def runner(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return _Done()
    code, out, _ = sec.run_cmd(["az", "account", "show"], 5, which=lambda n: r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.CMD" if n == "az" else None, runner=runner)
    assert (code, out) == (0, "ok") and seen["argv"] == [r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.CMD", "account", "show"]
    assert "env" not in seen["kw"] and "cwd" not in seen["kw"]            # AZURE_CONFIG_DIR and the rest are inherited
    assert seen["kw"]["stdin"] == subprocess.DEVNULL


def test_run_cmd_reports_127_only_when_which_finds_nothing():
    calls = []
    assert sec.run_cmd(["sqlcmd", "-?"], 5, which=lambda n: None, runner=lambda *a, **k: calls.append(a)) == (127, "", "not installed") and calls == []
    def boom(*a, **k):
        raise FileNotFoundError()
    assert sec.run_cmd(["az"], 5, which=lambda n: "az.CMD", runner=boom)[0] == 127
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("az", 1)
    assert sec.run_cmd(["az"], 1, which=lambda n: "az.CMD", runner=slow)[0] == 124


def test_a_command_with_a_directory_is_not_looked_up_on_the_path():
    asked = []
    exe = sys.executable
    code, out, _ = sec.run_cmd([exe, "-c", "print(41 + 1)"], 30, which=lambda n: asked.append(n))
    assert code == 0 and out.strip() == "42" and asked == []


@pytest.mark.skipif(sys.platform != "win32", reason="PATHEXT resolution of .CMD shims is a Windows behaviour")
def test_a_cmd_shim_on_the_path_is_found_by_its_bare_name(tmp_path, monkeypatch):
    (tmp_path / "fakeaz.cmd").write_text("@echo shim-ran %1\r\n", encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path) + ";" + __import__("os").environ["PATH"])
    code, out, _ = sec.run_cmd(["fakeaz", "hello"], 30)
    assert code == 0 and "shim-ran hello" in out


# ---------------------------------------------------------------------------------------------------------------- 2. T1 retries a cold-start 5xx
def _flaky(w, failures, status=503):
    """The workflow app answers ``status`` the first ``failures`` times it is asked for GET /api/agents, then behaves."""
    inner = w.http._t.inner
    orig = inner.request
    state = {"n": 0}

    def req(method, url, headers, body, timeout):
        if url == "https://workflow.example.test/api/agents" and method == "GET" and "Authorization" in headers:
            state["n"] += 1
            if state["n"] <= failures:
                return Response(status, {}, b"")
        return orig(method, url, headers, body, timeout)
    inner.request = req
    return state


def test_a_user_token_503_then_a_refusal_is_a_pass_with_the_attempts_recorded(world, regs):
    w = configure(world())
    state = _flaky(w, 1)
    res = sec.user_token_on_service_routes(w.cfg, w.api, w.http, regs, clock=w.clock)
    assert res.status == "pass" and state["n"] == 2
    assert res.evidence["retried_count"] == 1 and res.evidence["retried"][0]["route"] == "GET /api/agents" and res.evidence["retried"][0]["attempts"] == 2
    assert w.clock.slept[:1] == [5.0]


def test_two_503_then_a_refusal_still_passes_and_a_persistent_5xx_fails(world, regs):
    w = configure(world())
    _flaky(w, 2)
    assert sec.user_token_on_service_routes(w.cfg, w.api, w.http, regs, clock=w.clock).status == "pass"
    assert w.clock.slept[:2] == [5.0, 10.0]
    w2 = configure(world())
    state = _flaky(w2, 99, status=503)
    bad = sec.user_token_on_service_routes(w2.cfg, w2.api, w2.http, regs, clock=w2.clock)
    assert bad.status == "fail" and state["n"] == 3                      # first try plus two retries, then the failure stands
    assert bad.evidence["failures"][0]["status"] == 503 and bad.evidence["failures"][0]["attempts"] == 3 and bad.evidence["max_attempts"] == 3


def test_a_5xx_other_than_502_503_504_is_never_retried(world, regs):
    w = configure(world())
    state = _flaky(w, 99, status=500)
    assert sec.user_token_on_service_routes(w.cfg, w.api, w.http, regs, clock=w.clock).status == "fail" and state["n"] == 1


def test_the_unauthenticated_matrix_retries_a_cold_start_too(world, regs):
    w = configure(world())
    inner = w.http._t.inner
    orig = inner.request
    state = {"n": 0}

    def req(method, url, headers, body, timeout):
        if url == "https://workflow.example.test/api/agents" and "Authorization" not in headers:
            state["n"] += 1
            if state["n"] == 1:
                return Response(503, {}, b"")
        return orig(method, url, headers, body, timeout)
    inner.request = req
    res = sec.unauthenticated_matrix(w.cfg, w.http, regs, clock=w.clock)
    assert res.status == "pass" and res.evidence["retried_count"] == 1


# ---------------------------------------------------------------------------------------------------------------- 3. T2-stale-auth reads the token lifetime
def _token(persona, now, *, lifetime, auth_age=0.0):
    payload = {"oid": "00000000-0000-0000-0000-000000000009", "roles": list(PERSONAS[persona].roles), "auth_time": int(now - auth_age), "iat": int(now - auth_age), "exp": int(now - auth_age + lifetime)}
    jwt = f"{b64({'alg': 'none'})}.{b64(payload)}.sig"
    c = jwt_claims(jwt)
    return Token(persona, jwt, float(c["exp"]), float(c["auth_time"]), c["oid"], tuple(c["roles"]), now)


class _Provider(StaticProvider):
    def __init__(self, tokens, refreshed=None):
        super().__init__(tokens)
        self._refreshed = refreshed
        self.refresh_calls = 0
        if refreshed is not None:
            self.refresh_without_reauthentication = self._refresh

    def _refresh(self, persona):
        self.refresh_calls += 1
        return self._refreshed


def _api(w, provider):
    return WorkbenchApi(w.cfg.workbench_url, w.http, provider)


def test_the_stale_auth_evidence_records_iat_exp_auth_time_lifetime_and_the_wait(world):
    w = world()
    clock = w.clock
    orig = clock.sleep
    clock.sleep = lambda s: (orig(s), setattr(w.estate, "now", clock.t))
    res = sec.stale_auth_time(w.api, clock=clock)
    ev = res.evidence
    assert res.status == "pass" and ev["code"] == "STALE_AUTH" and ev["lifetime_s"] == 3600 and ev["exp"] - ev["iat"] == 3600 and ev["auth_time"] == ev["iat"]
    assert 360 <= ev["waited_s"] <= 365 and ev["refreshed_without_reauthentication"] is False
    assert JWT_PREFIX not in json.dumps(res.to_json())                    # never the token


def test_a_token_that_expires_before_the_stale_threshold_is_a_skip_never_a_fail(world):
    w = world()
    api = _api(w, _Provider({"examiner": _token("examiner", w.clock.t, lifetime=300)}))
    res = sec.stale_auth_time(api, clock=w.clock)
    assert res.status == "skip" and res.reason.startswith("TOKEN_LIFETIME_TOO_SHORT") and "300" in res.reason
    assert res.evidence["lifetime_s"] == 300 and res.evidence["silent_refresh"] is False and w.clock.slept == []         # no wait for a token that cannot get there
    assert not [c for c in w.estate.calls if c[1].endswith("/sign")]                                                       # and no request was made with it


def test_a_silent_refresh_that_keeps_the_old_auth_time_makes_the_check_possible(world):
    w = world()
    short = _token("examiner", w.clock.t, lifetime=300)
    old_auth_long = _token("examiner", w.clock.t, lifetime=3600 + 400, auth_age=400)           # refreshed: auth_time 400 s ago, exp still in the future
    provider = _Provider({"examiner": short}, refreshed=old_auth_long)
    res = sec.stale_auth_time(_api(w, provider), clock=w.clock)
    assert provider.refresh_calls == 1 and res.status == "pass" and res.evidence["refreshed_without_reauthentication"] is True and res.evidence["code"] == "STALE_AUTH"
    assert res.evidence["waited_s"] == 0
    assert sec.stale_auth_time(_api(w, _Provider({"examiner": short}, refreshed=short)), clock=w.clock).status == "skip"      # a refresh that does not help is a skip too


def test_a_401_token_expired_after_the_wait_is_a_skip_and_the_pass_condition_is_not_weakened(world):
    w = world()
    inner = w.http._t.inner
    orig = inner.request
    inner.request = lambda m, u, h, b, t: Response(401, {}, b'{"error":"TOKEN_EXPIRED"}') if u.endswith("/sign") else orig(m, u, h, b, t)
    res = sec.stale_auth_time(w.api, clock=w.clock)
    assert res.status == "skip" and res.reason.startswith("TOKEN_LIFETIME_TOO_SHORT") and res.evidence["code"] == "TOKEN_EXPIRED"
    inner.request = lambda m, u, h, b, t: Response(403, {}, b'{"error":"ROLE_NOT_ALLOWED"}') if u.endswith("/sign") else orig(m, u, h, b, t)
    assert sec.stale_auth_time(w.api, clock=w.clock).status == "fail"            # any other answer, including a different 403, is still a failure


def test_token_timing_decodes_without_verifying(world):
    w = world()
    t = sec.token_timing(_token("auditor", w.clock.t, lifetime=1234, auth_age=100), w.clock.t)
    assert t["lifetime_s"] == 1234 and t["auth_time_to_exp_s"] == 1234 and 1133 <= t["valid_for_s"] <= 1134


# ---------------------------------------------------------------------------------------------------------------- 4. T13 from ARM
def arm(table):
    """A fake ``az``: the first key found in the joined command answers; unknown commands fail with exit 1."""
    calls = []

    def cmd(c, timeout=0):
        calls.append(list(c))
        line = " ".join(c)
        for key, val in table.items():
            if key in line:
                return val if isinstance(val, tuple) else (0, json.dumps(val), "")
        return 1, "", "ERROR"
    cmd.calls = calls
    return cmd


def kv_doc(*, public="Disabled", action="Deny", ips=(), vnets=(), pe=("Approved",), inline=True):
    props = {"publicNetworkAccess": public, "networkAcls": {"defaultAction": action, "bypass": "AzureServices", "ipRules": list(ips), "virtualNetworkRules": list(vnets)}}
    if inline:
        props["privateEndpointConnections"] = [{"properties": {"privateLinkServiceConnectionState": {"status": s}}} for s in pe]
    return {"id": "/subscriptions/s/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/kv-demo", "name": "kv-demo", "properties": props}


KV_FACTS = dict(resource_group="rg", key_vault_uri="https://kv-demo.vault.azure.net/")


def probe_http(world, kv=(401, b""), blob=(403, b"<Code>AuthorizationFailure</Code>"), kv_auth=None):
    w = world()

    def req(method, url, headers, body, timeout):
        if "blob.core" in url:
            return Response(blob[0], {}, blob[1])
        if "vault.azure.net" in url:
            if "Authorization" in headers and kv_auth is not None:
                return Response(kv_auth[0], {}, kv_auth[1])
            return Response(kv[0], {"WWW-Authenticate": "Bearer"}, kv[1])
        return Response(0, error="timeout")
    w.http._t.inner.request = req
    return w


def kv_result(w, cmd, **extra):
    facts = sec.EstateFacts(**KV_FACTS, **extra)
    return {r.id: r for r in sec.private_posture(facts, w.http, resolver=lambda h: [], cmd=cmd)}["T13-keyvault"]


def test_a_private_vault_passes_from_arm_even_though_the_probe_only_sees_a_401(world):
    w = probe_http(world)
    res = kv_result(w, arm({"keyvault show": kv_doc()}))
    assert res.status == "pass" and res.evidence["decided_by"] == "arm" and res.evidence["unauthenticated_probe_status"] == 401
    assert res.evidence["arm"] == {"publicNetworkAccess": "Disabled", "defaultAction": "Deny", "ip_rules": 0, "vnet_rules": 0, "private_endpoints_approved": 1, "private_endpoints_total": 1}


@pytest.mark.parametrize("doc, needle", [
    (kv_doc(public="Enabled"), "publicNetworkAccess is Enabled"), (kv_doc(action="Allow"), "defaultAction is Allow"), (kv_doc(ips=[{"value": "1.2.3.4"}]), "IP rule"),
    (kv_doc(vnets=[{"id": "x"}]), "virtual-network rule"), (kv_doc(pe=("Pending",)), "no approved private endpoint"), (kv_doc(pe=()), "no approved private endpoint")])
def test_a_public_or_half_open_vault_fails(world, doc, needle):
    res = kv_result(probe_http(world), arm({"keyvault show": doc}))
    assert res.status == "fail" and needle in res.reason


def test_the_private_endpoint_list_is_read_when_the_vault_description_does_not_carry_it(world):
    cmd = arm({"keyvault show": kv_doc(inline=False), "private-endpoint-connection list": [{"properties": {"privateLinkServiceConnectionState": {"status": "Approved"}}}]})
    res = kv_result(probe_http(world), cmd)
    assert res.status == "pass" and any("private-endpoint-connection" in " ".join(c) for c in cmd.calls)


def test_a_vault_that_answers_200_without_a_token_fails_whatever_arm_says(world):
    res = kv_result(probe_http(world, kv=(200, b"{}")), arm({"keyvault show": kv_doc()}))
    assert res.status == "fail" and "200" in res.reason


def test_without_arm_an_authenticated_forbidden_by_connection_passes_and_the_token_never_leaks(world):
    secret = "hdr.payload-part.signature-part"
    w = probe_http(world, kv_auth=(403, b'{"error":{"code":"Forbidden","innererror":{"code":"ForbiddenByConnection"}}}'))
    res = kv_result(w, arm({"get-access-token": (0, secret + "\n", "")}))                # `keyvault show` is not in the table: ARM unavailable
    assert res.status == "pass" and res.evidence["decided_by"] == "authenticated-probe" and res.evidence["authenticated_probe_status"] == 403
    assert secret not in json.dumps(res.to_json())


@pytest.mark.parametrize("auth", [(403, b'{"error":{"code":"Forbidden","innererror":{"code":"ForbiddenByRbac"}}}'), (401, b"")])
def test_without_arm_a_401_or_a_forbidden_by_rbac_is_inconclusive_not_a_pass_or_a_fail(world, auth):
    w = probe_http(world, kv_auth=auth)
    res = kv_result(w, arm({"get-access-token": (0, "a.b.c", "")}))
    assert res.status == "skip" and res.reason.startswith("INCONCLUSIVE")
    assert kv_result(probe_http(world), lambda c, t=0: (127, "", "not installed")).status == "skip"


def storage_doc(public="Disabled", action="Deny", ips=()):
    return {"publicNetworkAccess": public, "networkRuleSet": {"defaultAction": action, "ipRules": list(ips)}, "allowSharedKeyAccess": False}


def test_blob_needs_the_probe_and_arm_and_reads_the_azd_key_storage_data_account(world):
    facts = sec.EstateFacts.from_env_values({"STORAGE_DATA_ACCOUNT": "stdemo", "STORAGE_ACCOUNT_NAME": "other", "AZURE_RESOURCE_GROUP": "rg"})
    assert facts.storage_account == "stdemo"
    w = probe_http(world)
    run = lambda cmd: {r.id: r for r in sec.private_posture(facts, w.http, resolver=lambda h: [], cmd=cmd)}["T13-blob"]          # noqa: E731
    ok = run(arm({"storage account show": storage_doc()}))
    assert ok.status == "pass" and ok.evidence["arm"]["publicNetworkAccess"] == "Disabled" and ok.evidence["probe_status"] == 403
    assert run(arm({"storage account show": storage_doc(public="Enabled")})).status == "fail"
    assert run(arm({"storage account show": storage_doc(action="Allow")})).status == "fail"
    assert run(arm({"storage account show": storage_doc(ips=[{"value": "1.1.1.1"}])})).status == "fail"
    unreadable = run(lambda c, t=0: (127, "", "not installed"))
    assert unreadable.status == "pass" and unreadable.evidence["arm"].startswith("unavailable")                # the probe alone still passes, and says ARM was not read
    w2 = probe_http(world, blob=(200, b"<EnumerationResults/>"))
    assert {r.id: r for r in sec.private_posture(facts, w2.http, resolver=lambda h: [], cmd=arm({"storage account show": storage_doc()}))}["T13-blob"].status == "fail"


SQL_FACTS = dict(resource_group="rg", sql_server_fqdn="sql-demo.database.windows.net")


def sql_result(world, table):
    w = probe_http(world)
    facts = sec.EstateFacts(**SQL_FACTS)
    return {r.id: r for r in sec.private_posture(facts, w.http, resolver=lambda h: ["20.1.2.3"], cmd=arm(table))}["T13-sql"]


def test_sql_passes_from_arm_with_no_tds_client(world):
    res = sql_result(world, {"sqlcmd": (127, "", "not installed"), "sql server show": {"publicNetworkAccess": "Disabled"}, "firewall-rule list": []})
    assert res.status == "pass" and res.evidence["decided_by"] == "arm" and res.evidence["arm"] == {"publicNetworkAccess": "Disabled", "firewall_rules": 0}
    assert res.evidence["resolved_addresses"] == 1 and "not installed" in res.evidence["sqlcmd"]


def test_sql_fails_on_public_access_or_a_firewall_rule(world):
    assert sql_result(world, {"sqlcmd": (127, "", ""), "sql server show": {"publicNetworkAccess": "Enabled"}, "firewall-rule list": []}).status == "fail"
    bad = sql_result(world, {"sqlcmd": (127, "", ""), "sql server show": {"publicNetworkAccess": "Disabled"}, "firewall-rule list": [{"name": "AllowAll"}]})
    assert bad.status == "fail" and "1 firewall rule" in bad.reason


def test_sqlcmd_error_47073_is_the_live_refusal_and_a_connection_is_a_failure(world):
    refused = (1, "", "Msg 47073, Level 20: Public network access is denied")
    assert sql_result(world, {"sqlcmd": refused}).status == "pass"                                  # ARM unreadable: the live refusal decides
    both = sql_result(world, {"sqlcmd": refused, "sql server show": {"publicNetworkAccess": "Disabled"}, "firewall-rule list": []})
    assert both.status == "pass" and both.evidence["sqlcmd"].startswith("error 47073")
    assert sql_result(world, {"sqlcmd": (0, "1", "")}).status == "fail"
    other = sql_result(world, {"sqlcmd": (1, "", "Login timeout")})
    assert other.status == "skip" and other.reason.startswith("INCONCLUSIVE")                      # no 47073 and no ARM: not a pass


def role_rows(*pairs):
    return [{"principalId": p, "roleDefinitionName": r} for p, r in pairs]


def test_the_signing_key_is_signable_only_by_the_approval_service(world):
    facts = sec.EstateFacts(**KV_FACTS, approval_principal_id="approval", signing_key_id="https://kv-demo.vault.azure.net/keys/tf-approval-signing/abc")
    ok = arm({"keyvault show": kv_doc(), "role assignment list": role_rows(("approval", "Key Vault Crypto User"), ("wf", "tf-key-public-reader"), ("sim", "Reader"))})
    res = sec.signing_key_roles(facts, cmd=ok)
    assert res.status == "pass" and res.evidence["signing_principals"] == 1 and res.evidence["key"] == "tf-approval-signing"
    assert any("/keys/tf-approval-signing" in " ".join(c) and "--include-inherited" in c for c in ok.calls)
    extra = sec.signing_key_roles(facts, cmd=arm({"keyvault show": kv_doc(), "role assignment list": role_rows(("approval", "Key Vault Crypto User"), ("wf", "Key Vault Crypto Officer"))}))
    assert extra.status == "fail" and extra.evidence["other_signing_principals"] == 1
    assert sec.signing_key_roles(facts, cmd=arm({"keyvault show": kv_doc(), "role assignment list": []})).status == "fail"
    assert sec.signing_key_roles(sec.EstateFacts(), cmd=ok).reason.startswith("NEEDS_CONFIG")
    assert sec.signing_key_roles(facts, cmd=lambda c, t=0: (127, "", "")).reason.startswith("TOOL_NOT_INSTALLED")


def test_estate_facts_derive_the_resource_names_from_the_azd_environment():
    f = sec.EstateFacts.from_env_values({"KEY_VAULT_URI": "https://kv-cs22.vault.azure.net/", "SQL_SERVER_FQDN": "sql-cs22.database.windows.net", "ID_APPROVAL_SERVICE_PRINCIPAL_ID": "p1",
                                         "SIGNING_KEY_ID": "https://kv-cs22.vault.azure.net/keys/my-key/0123"})
    assert (f.key_vault_name, f.sql_server_name, f.approval_principal_id, f.signing_key_name) == ("kv-cs22", "sql-cs22", "p1", "my-key")
    assert sec.EstateFacts().signing_key_name == "tf-approval-signing" and sec.EstateFacts().key_vault_name == ""


# ---------------------------------------------------------------------------------------------------------------- 5. T10 log query
def _captured_log_run(rows):
    seen = {"calls": 0}

    def cmd(c, timeout=0):
        seen["calls"] += 1
        seen["args"] = list(c)
        path = c[c.index("--body") + 1]
        assert path.startswith("@")
        seen["path"] = path[1:]
        seen["raw"] = open(path[1:], "rb").read()
        seen["body"] = json.loads(seen["raw"].decode("utf-8"))
        return 0, json.dumps({"tables": [{"name": "PrimaryResult", "columns": [{"name": n} for n in ("SourceTable", "Scanned", "JwksLines", "Hits")], "rows": rows}]}), ""
    return cmd, seen


def test_the_request_body_is_plain_ascii_json_without_a_bom_with_the_regex_escaped_once():
    import codecs
    import os
    cmd, seen = _captured_log_run([["ContainerAppConsoleLogs", 5, 0, 0]])
    sec.log_query_no_tokens(sec.EstateFacts(log_analytics_workspace_id="11111111-2222"), cmd=cmd)
    raw = seen["raw"]
    assert not raw.startswith(codecs.BOM_UTF8) and not raw.startswith(codecs.BOM_UTF16_LE) and raw.decode("ascii")          # no byte-order mark, pure ASCII
    body = json.loads(raw)
    assert set(body) == {"query", "timespan"} and body["timespan"] == "P1D" and re.fullmatch(r"P(\d+D|T\d+H)", body["timespan"])
    assert "\\\\." in raw.decode("ascii") and "\\." in body["query"] and "\\\\." not in body["query"]                           # one JSON escape on the wire, a single backslash in the query
    assert body["query"] == sec.jwt_log_query(JWT_PREFIX) and "\n" not in body["query"]
    assert seen["args"][seen["args"].index("--headers") + 1] == "Content-Type=application/json" and seen["args"][seen["args"].index("--resource") + 1] == "https://api.loganalytics.io"
    assert not os.path.exists(seen["path"])                                                                                     # the temporary file is gone
    assert sec.la_request_body("x") == b'{"query": "x", "timespan": "P1D"}'
    assert sec.la_request_body("caf\u00e9") == b'{"query": "caf\\u00e9", "timespan": "P1D"}'                                      # non-ASCII is escaped, never encoded


BAD_ARGUMENT = 'ERROR: Bad Request({"error":{"message":"The request had some invalid properties","code":"BadArgumentError","innererror":{"code":"SemanticError","message":"A semantic error occurred.","innererror":{"code":"SEM0100","message":"Failed to resolve table"}}}})'


def test_a_refused_union_is_asked_again_table_by_table_and_the_inner_error_is_kept():
    queries = []

    def cmd(c, timeout=0):
        q = json.loads(open(c[c.index("--body") + 1][1:], "rb").read())["query"]
        queries.append(q)
        if q.startswith("union"):
            return 1, "", BAD_ARGUMENT
        table = q.split(" ")[0]
        if table == "ContainerAppConsoleLogs":
            return 0, json.dumps({"tables": [{"columns": [{"name": n} for n in ("Scanned", "JwksLines", "Hits")], "rows": [[40, 8, 0]]}]}), ""
        return 1, "", BAD_ARGUMENT                                                   # the workspace does not have the other tables
    res = sec.log_query_no_tokens(sec.EstateFacts(log_analytics_workspace_id="ws"), cmd=cmd)
    assert res.status == "pass" and res.evidence["mode"] == "per-table" and res.evidence["tables_with_rows"] == ["ContainerAppConsoleLogs"] and res.evidence["tables"]["AppTraces"]["absent"] is True
    assert res.evidence["union_error"]["codes"] == ["BadArgumentError", "SemanticError", "SEM0100"] and "Failed to resolve" in res.evidence["union_error"]["message"]
    assert len(queries) == 1 + len(sec.LOG_TABLES) and all("union" not in q for q in queries[1:]) and all(" by SourceTable" not in q for q in queries[1:])
    assert JWT_PREFIX not in json.dumps(res.to_json())


def test_a_hit_found_table_by_table_still_fails():
    def cmd(c, timeout=0):
        q = json.loads(open(c[c.index("--body") + 1][1:], "rb").read())["query"]
        if q.startswith("union"):
            return 1, "", BAD_ARGUMENT
        return (0, json.dumps({"tables": [{"columns": [{"name": n} for n in ("Scanned", "JwksLines", "Hits")], "rows": [[10, 0, 2 if q.startswith("AppTraces") else 0]]}]}), "")
    res = sec.log_query_no_tokens(sec.EstateFacts(log_analytics_workspace_id="ws"), cmd=cmd)
    assert res.status == "fail" and res.evidence["rows"] == 2 and res.evidence["mode"] == "per-table"


def test_an_error_that_is_not_the_querys_is_reported_with_its_codes_and_not_retried():
    calls = []
    forbidden = 'ERROR: Forbidden({"error":{"message":"The provided credentials have insufficient access","code":"InsufficientAccessError"}})'

    def cmd(c, timeout=0):
        calls.append(c)
        return 1, "", forbidden
    res = sec.log_query_no_tokens(sec.EstateFacts(log_analytics_workspace_id="ws"), cmd=cmd)
    assert res.status == "skip" and res.reason.startswith("INCONCLUSIVE") and "InsufficientAccessError" in res.reason and len(calls) == 1
    assert res.evidence["error"]["codes"] == ["InsufficientAccessError"] and "insufficient access" in res.evidence["error"]["message"]

    def per_table_fails(c, timeout=0):
        q = json.loads(open(c[c.index("--body") + 1][1:], "rb").read())["query"]
        return (1, "", BAD_ARGUMENT) if q.startswith("union") else (1, "", forbidden)
    again = sec.log_query_no_tokens(sec.EstateFacts(log_analytics_workspace_id="ws"), cmd=per_table_fails)
    assert again.status == "skip" and again.evidence["table_error"]["table"] == "ContainerAppConsoleLogs"


def test_the_log_query_goes_through_az_rest_to_the_workspace_with_real_table_names():
    cmd, seen = _captured_log_run([["ContainerAppConsoleLogs", 5, 0, 0]])
    res = sec.log_query_no_tokens(sec.EstateFacts(log_analytics_workspace_id="11111111-2222"), cmd=cmd)
    a = seen["args"]
    assert a[:4] == ["az", "rest", "--method", "post"] and "https://api.loganalytics.io/v1/workspaces/11111111-2222/query" in a and a[a.index("--resource") + 1] == "https://api.loganalytics.io"
    q = seen["body"]["query"]
    for table in ("ContainerAppConsoleLogs", "ContainerAppSystemLogs", "AppTraces", "FunctionAppLogs", "ApiManagementGatewayLogs"):
        assert re.search(rf"[ ,]{table}[ ,]", q), table
    assert "isfuzzy=true" in q and "matches regex" in q and "$table" in q and "ago(1d)" in q and "ContainerAppConsoleLogs, " in q          # ContainerAppConsoleLogs must be scanned
    assert not re.search(r'["%^]', q)                                       # safe through cmd.exe
    assert res.status == "pass" and res.evidence["tables_with_rows"] == ["ContainerAppConsoleLogs"] and res.evidence["mode"] == "union" and seen["calls"] == 1
    out = json.dumps(res.to_json())
    assert JWT_PREFIX not in out and "<JWT-PREFIX>" in res.evidence["query_shape"]                    # the recorded query never carries the prefix


def test_the_jwt_regex_is_case_sensitive_and_ignores_a_public_jwks_and_a_bare_prefix():
    regex = re.search(r"matches regex @'([^']*)'", sec.jwt_log_query(JWT_PREFIX)).group(1)
    header, payload = JWT_PREFIX + "hbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9", JWT_PREFIX + "zdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4ifQ"
    assert re.search(regex, f"Authorization: Bearer {header}.{payload}.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c")
    assert re.search(regex, f"{header}.{payload}.sig")
    assert not re.search(regex, JWT_PREFIX + "hbGciOiJSUzI1NiJ9 only a header")
    assert not re.search(regex, f"{JWT_PREFIX.lower()}abcdefghijklm.{JWT_PREFIX.lower()}abcdefghijklm.sig")             # case-sensitive: a lower-case look-alike is not a token
    jwks = 'OIDC Keys downloaded: {"keys":[{"kty":"RSA","use":"sig","kid":"abc","n":"0vx7agoebGcQSuuPiLJXZptN9nndrQmbXEps2aiAFbWhM78LhWx4cbbfAAtVT86zwu1RK7aPFFxuhDR1L6tSoc_BJECPebWKRXjBZCiFV4n3oknjhMstn64tZ_2W","e":"AQAB","x5c":["MIIDBTCCAe2gAwIBAgIQ"]}]}'
    assert not re.search(regex, jwks)


def test_a_hit_fails_and_a_scan_that_saw_nothing_is_inconclusive():
    facts = sec.EstateFacts(log_analytics_workspace_id="ws")
    cmd, _ = _captured_log_run([["ContainerAppConsoleLogs", 100, 8, 2], ["FunctionAppLogs", 10, 0, 0]])
    hit = sec.log_query_no_tokens(facts, cmd=cmd)
    assert hit.status == "fail" and hit.evidence["rows"] == 2 and hit.evidence["tables"]["ContainerAppConsoleLogs"] == {"scanned": 100, "hits": 2, "jwks_lines": 8}
    cmd, _ = _captured_log_run([])
    assert sec.log_query_no_tokens(facts, cmd=cmd).status == "skip"
    cmd, _ = _captured_log_run([["AppTraces", 50, 0, 0]])
    res = sec.log_query_no_tokens(facts, cmd=cmd)
    assert res.status == "skip" and "Container Apps console" in res.reason                           # no console rows: not a pass
    assert sec.log_query_no_tokens(facts, cmd=lambda c, t=0: (1, "", "ERROR: Authorization failed")).reason.startswith("INCONCLUSIVE")
    assert sec.log_query_no_tokens(facts, cmd=lambda c, t=0: (127, "", "")).reason.startswith("TOOL_NOT_INSTALLED")


# ---------------------------------------------------------------------------------------------------------------- 6. T10 live image digests
DIGEST = "@sha256:" + "a" * 64


def app(name, *images):
    return {"name": name, "properties": {"template": {"containers": [{"name": f"c{i}", "image": img} for i, img in enumerate(images)]}}}


def live_cmd(apps, jobs, *, app_exit=0):
    def cmd(c, timeout=0):
        if "job" in c:
            return 0, json.dumps(jobs), ""
        return (app_exit, json.dumps(apps) if app_exit == 0 else "", "" if app_exit == 0 else "ERROR")
    return cmd


FACTS_RG = sec.EstateFacts(resource_group="rg")


def test_live_images_are_read_from_the_container_apps_and_the_job_not_only_from_the_azd_env():
    env = {"SERVICE_WORKBENCH_IMAGE_NAME": "acr.io/wb" + DIGEST}                                   # the proxy says "pinned" ...
    cmd = live_cmd([app("ca-workbench", "acr.io/wb:azd-deploy-1795723833"), app("ca-docs", "acr.io/docs" + DIGEST, "clamav/clamav" + DIGEST)], [app("job-ops-runner", "acr.io/ops" + DIGEST)])
    res = sec.image_digests(env, FACTS_RG, cmd)
    assert res.status == "fail" and "1 live image" in res.reason                                   # ... but the live app runs a mutable tag
    assert res.evidence["live_unpinned"] == [{"resource": "app:ca-workbench", "image": "acr.io/wb:azd-deploy-1795723833"}] and res.evidence["live_images"] == 4 and res.evidence["live_resources"] == 3


def test_every_live_image_pinned_passes_and_a_job_or_sidecar_without_a_digest_fails():
    ok = sec.image_digests({}, FACTS_RG, live_cmd([app("ca-a", "r/a" + DIGEST)], [app("job-x", "r/o" + DIGEST)]))
    assert ok.status == "pass" and ok.evidence["live_checked"] is True and ok.evidence["live_unpinned_count"] == 0
    job = sec.image_digests({}, FACTS_RG, live_cmd([app("ca-a", "r/a" + DIGEST)], [app("job-x", "r/o:latest")]))
    assert job.status == "fail" and job.evidence["live_unpinned"][0]["resource"] == "job:job-x"
    side = sec.image_digests({}, FACTS_RG, live_cmd([app("ca-a", "r/a" + DIGEST, "clamav/clamav:1.4")], []))
    assert side.status == "fail"


def test_an_unreadable_live_estate_is_a_skip_not_a_pass_on_the_azd_proxy():
    env = {"SERVICE_A_IMAGE_NAME": "r/a" + DIGEST}
    assert sec.image_digests(env, FACTS_RG, live_cmd([], [], app_exit=1)).status == "skip"
    assert sec.image_digests(env, FACTS_RG, lambda c, t=0: (127, "", "")).reason.startswith("TOOL_NOT_INSTALLED")
    assert sec.image_digests(env, FACTS_RG, live_cmd([], [])).status == "skip"                      # nothing listed: nothing proven
    assert sec.image_digests({"SERVICE_A_IMAGE_NAME": "r/a:tag"}, FACTS_RG, live_cmd([], [], app_exit=1)).status == "fail"      # the proxy can still fail it
    no_rg = sec.image_digests(env)                                                                 # no resource group: azd env only, said so
    assert no_rg.status == "pass" and no_rg.evidence["live_checked"] is False and no_rg.evidence["live_note"].startswith("NEEDS_CONFIG")


# ---------------------------------------------------------------------------------------------------------------- 7. T8 reference plumbing, 8. deferred SKIP evidence
def test_the_cli_takes_ref_and_rm_ref_separately():
    a = build_parser().parse_args(["security", "--rm-ref", "PRS-20261126-AC241C", "--ref", "PRS-20261127-CD34EF"])
    assert (a.rm_ref, a.ref) == ("PRS-20261126-AC241C", "PRS-20261127-CD34EF")
    assert build_parser().parse_args(["security"]).ref is None


def test_the_suite_hands_ref_to_the_upload_test(world, monkeypatch):
    from tfe2e.suite import run_suite
    w = configure(world())
    seen = {}
    monkeypatch.setattr(sec, "upload_allow_list", lambda api, ref: seen.setdefault("ref", ref) and sec.skipped("T8-upload-allow-list", "t", "x"))
    run_suite(w.cfg, w.api, w.http, env_values={}, ref="PRS-20261127-CD34EF", include_slow=False, clock=w.clock, cmd=lambda c, t=0: (127, "", ""))
    assert seen["ref"] == "PRS-20261127-CD34EF"


def test_deferred_skips_cite_current_evidence_and_no_gate_freshness():
    rows = {r.id: r for r in sec.direct_service_tests("47d0be81")}
    assert set(rows) == {"T2-agent-mi", "T3-signer-history", "T4-verifier-sign", "T5-apim-policy-put"} and all(r.status == "skip" and r.reason.startswith("NO_DIRECT_SERVICE_ACCESS") for r in rows.values())
    assert "commit 47d0be81" in rows["T2-agent-mi"].reason and "common/tests/test_auth.py" in rows["T2-agent-mi"].reason and "approval-service/tests/test_signing.py" in rows["T2-agent-mi"].reason
    assert "sim-payment-hub/tests/test_checks.py" in rows["T3-signer-history"].reason
    assert "T4-key-roles" in rows["T4-verifier-sign"].reason and "T5-role-listing" in rows["T5-apim-policy-put"].reason
    assert not any("GS-06" in r.reason for r in rows.values())
    assert "on the current commit" in sec.direct_service_tests()[0].reason


def test_the_suite_runs_the_new_checks_and_keeps_every_test_id(world, tmp_path):
    from tfe2e.suite import run_suite
    w = configure(world())
    w.clock.sleep = lambda s: (FakeClock.sleep(w.clock, s), setattr(w.estate, "now", w.clock.t))
    ref = w.api.register("tradeops", {"credit_ref": "X", "presentation_date": "2026-11-20", "amount": "1", "currency": "USD", "scenario_id": "SC-1"}).data["presentation_ref"]
    results = run_suite(w.cfg, w.api, w.http, env_values={}, ref=None, rm_ref=None, clock=w.clock, include_slow=True, cmd=lambda c, t=0: (127, "", "not installed"))
    by = {r.id: r for r in results}
    assert {"T4-key-roles", "T8-upload-allow-list", "T13-keyvault", "T13-sql", "T13-blob", "T10-image-digests", "T10-log-jwt-prefix", "T2-stale-auth"} <= set(by)
    assert by["T8-upload-allow-list"].status == "pass" and by["T8-upload-allow-list"].evidence["ref_source"] == "auto-intake" and ref
    assert not [r for r in results if r.status == "fail"], [(r.id, r.reason) for r in results if r.status == "fail"]


# ---------------------------------------------------------------------------------------------------------------- follow-up 1: az role assignment list (T5, T6, T4-key-roles)
AZ_ALL_SCOPE = "ERROR: group or scope are not required when --all is used"


def az_role_strict(rows_by_assignee=None, apim_id="/subscriptions/s/resourceGroups/rg/providers/Microsoft.ApiManagement/service/apim"):
    """A fake ``az`` that refuses what the real one refuses: ``--all`` together with ``--scope`` or a group. ``calls`` records every ``role assignment list`` argument list."""
    calls = []

    def cmd(c, timeout=0):
        if c[:3] == ["az", "apim", "show"]:
            return 0, apim_id + "\n", ""
        if c[:4] == ["az", "role", "assignment", "list"]:
            calls.append(list(c))
            if "--all" in c and ("--scope" in c or "-g" in c or "--resource-group" in c):
                return 2, "", AZ_ALL_SCOPE
            who = c[c.index("--assignee") + 1] if "--assignee" in c else None
            return 0, json.dumps((rows_by_assignee or {}).get(who, [])), ""
        return 1, "", "ERROR"
    cmd.calls = calls
    return cmd


def test_the_workbench_role_listing_never_combines_all_with_scope():
    facts = sec.EstateFacts(resource_group="rg", apim_name="apim", workbench_principal_id="wb-oid")
    cmd = az_role_strict()
    res = sec.role_listing_workbench(facts, cmd=cmd)
    assert res.status == "pass" and res.evidence == {"scope_checked": True}
    assert len(cmd.calls) == 1 and "--all" not in cmd.calls[0] and cmd.calls[0][cmd.calls[0].index("--scope") + 1].endswith("/service/apim") and cmd.calls[0][cmd.calls[0].index("--assignee") + 1] == "wb-oid"
    bad = sec.role_listing_workbench(facts, cmd=az_role_strict({"wb-oid": [{"roleDefinitionName": "Contributor"}]}))
    assert bad.status == "fail" and bad.evidence["count"] == 1


def test_a_real_read_error_still_fails_and_carries_the_exit_code_and_stderr():
    facts = sec.EstateFacts(resource_group="rg", apim_name="apim", workbench_principal_id="wb-oid")
    denied = lambda c, t=0: (0, "/subscriptions/s/apim", "") if c[:3] == ["az", "apim", "show"] else (1, "", "ERROR: (AuthorizationFailed) does not have authorization to perform action")          # noqa: E731
    res = sec.role_listing_workbench(facts, cmd=denied)
    assert res.status == "fail" and res.evidence["exit_code"] == 1 and "AuthorizationFailed" in res.evidence["stderr"]
    garbage = sec.role_listing_workbench(facts, cmd=lambda c, t=0: (0, "/s/apim", "") if c[:3] == ["az", "apim", "show"] else (0, "not json", ""))
    assert garbage.status == "fail"
    apim = sec.role_listing_workbench(facts, cmd=lambda c, t=0: (3, "", "ERROR: ResourceNotFound"))
    assert apim.status == "fail" and apim.evidence["exit_code"] == 3 and "ResourceNotFound" in apim.evidence["stderr"]


def test_no_az_role_assignment_call_of_the_suite_combines_all_with_a_scope_or_group():
    facts = sec.EstateFacts(resource_group="rg", apim_name="apim", workbench_principal_id="wb", approval_principal_id="ap", upn_domain="example.test", key_vault_uri="https://kv-demo.vault.azure.net/")
    cmd = az_role_strict({"ap": [{"principalId": "ap", "roleDefinitionName": "Key Vault Crypto User"}]})

    def both(c, t=0):
        if c[:3] == ["az", "keyvault", "show"]:
            return 0, json.dumps(kv_doc()), ""
        return cmd(c, t)
    assert sec.role_listing_users(facts, cmd=both).status == "pass"
    assert sec.role_listing_workbench(facts, cmd=both).status == "pass"
    sec.signing_key_roles(facts, cmd=both)
    assert len(cmd.calls) == 11 + 1 + 1
    assert not [c for c in cmd.calls if "--all" in c and ("--scope" in c or "-g" in c)]
    users = [c for c in cmd.calls if "--all" in c]
    assert len(users) == 11 and all("--scope" not in c for c in users)                  # the user listing is subscription-wide by design


def test_an_unreadable_user_listing_names_the_exit_code_and_stderr():
    facts = sec.EstateFacts(upn_domain="example.test")
    res = sec.role_listing_users(facts, personas=["auditor"], cmd=lambda c, t=0: (2, "", "ERROR: Insufficient privileges to complete the operation"))
    row = res.evidence["with_assignments_or_unreadable"][0]
    assert res.status == "fail" and row["assignments"] == -1 and row["exit_code"] == 2 and "Insufficient privileges" in row["stderr"]


# ---------------------------------------------------------------------------------------------------------------- follow-up 2: pip-audit per lock file
def lock_files(base, n=3):
    out = []
    for i in range(n):
        d = base / "src" / f"svc{i}"
        d.mkdir(parents=True)
        (d / "requirements.lock").write_text("# lock\n", encoding="utf-8")
        out.append(d / "requirements.lock")
    return out


VULN_JSON = json.dumps({"dependencies": [{"name": "urllib3", "version": "1.26.0", "vulns": [{"id": "GHSA-aaaa-bbbb", "aliases": ["CVE-2099-0001"], "fix_versions": ["1.26.5"], "description": "x"}]},
                                          {"name": "ok", "version": "1", "vulns": []}], "fixes": []})
CLEAN_JSON = '{"dependencies": [{"name": "ok", "version": "1", "vulns": []}], "fixes": []}'


def test_pip_audit_runs_once_per_lock_with_a_realistic_timeout_and_flags_that_avoid_building_environments(tmp_path, monkeypatch):
    monkeypatch.delenv("TF_PIP_AUDIT_TIMEOUT_S", raising=False)
    locks = lock_files(tmp_path)
    calls = []

    def cmd(c, timeout=0):
        calls.append((list(c), timeout))
        return 0, CLEAN_JSON, ""
    res = sec.pip_audit_locks(cmd, locks=locks)
    assert res.status == "pass" and len(calls) == 3 and res.evidence["locks"] == 3 and res.evidence["timeout_s"] == 300.0
    argv, timeout = calls[0]
    assert timeout == 300.0 and argv[1:3] == ["-m", "pip_audit"]
    for flag in ("--require-hashes", "--no-deps", "--disable-pip", "--cache-dir"):
        assert flag in argv
    assert argv[argv.index("--progress-spinner") + 1] == "off" and argv[argv.index("--format") + 1] == "json" and argv[argv.index("--timeout") + 1] == "30"
    assert argv[argv.index("-r") + 1] == str(locks[0]) and argv[argv.index("--cache-dir") + 1].replace("\\", "/").endswith("Demo/.build/pip-audit-cache")
    assert [f["result"] for f in res.evidence["files"]] == ["clean"] * 3 and all("seconds" in f and f["exit"] == 0 for f in res.evidence["files"])


def test_the_timeout_is_configurable_by_argument_and_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("TF_PIP_AUDIT_TIMEOUT_S", raising=False)
    seen = []
    cmd = lambda c, t=0: (seen.append(t), (0, CLEAN_JSON, ""))[1]          # noqa: E731
    sec.pip_audit_locks(cmd, timeout=45, locks=lock_files(tmp_path / "a", 1))
    monkeypatch.setenv("TF_PIP_AUDIT_TIMEOUT_S", "600")
    sec.pip_audit_locks(cmd, locks=lock_files(tmp_path / "b", 1))
    monkeypatch.setenv("TF_PIP_AUDIT_TIMEOUT_S", "nonsense")
    assert sec.pip_audit_timeout() == 300.0 and seen == [45, 600.0]


def test_a_timeout_names_the_file_and_the_other_files_are_still_audited(tmp_path):
    locks = lock_files(tmp_path)
    calls = []

    def cmd(c, timeout=0):
        calls.append(c[c.index("-r") + 1])
        return (124, "", "timed out") if "svc1" in c[c.index("-r") + 1] else (0, CLEAN_JSON, "")
    res = sec.pip_audit_locks(cmd, locks=locks)
    assert res.status == "skip" and res.reason.startswith("TOOL_TIMEOUT") and "svc1" in res.reason and "svc0" not in res.reason and len(calls) == 3
    assert [f["result"] for f in res.evidence["files"]] == ["clean", "timeout", "clean"]


def test_a_finding_wins_over_a_timeout_and_lists_the_ids_without_claiming_a_severity(tmp_path):
    locks = lock_files(tmp_path)
    cmd = lambda c, t=0: (124, "", "") if "svc0" in c[c.index("-r") + 1] else ((1, VULN_JSON, "") if "svc1" in c[c.index("-r") + 1] else (0, CLEAN_JSON, ""))          # noqa: E731
    res = sec.pip_audit_locks(cmd, locks=locks)
    assert res.status == "fail" and "GHSA-aaaa-bbbb" in res.reason and "no severity" in res.reason
    assert res.evidence["vulnerability_ids"] == ["GHSA-aaaa-bbbb"]
    assert res.evidence["vulnerabilities"][0] == {"package": "urllib3", "version": "1.26.0", "id": "GHSA-aaaa-bbbb", "aliases": ["CVE-2099-0001"], "fix_versions": ["1.26.5"], "lock": str(locks[1])}
    assert [f["result"] for f in res.evidence["files"]] == ["timeout", "vulnerable", "clean"]


def test_exit_1_without_findings_is_an_error_not_a_finding_and_a_missing_tool_is_not_a_pass(tmp_path):
    locks = lock_files(tmp_path, 1)
    res = sec.pip_audit_locks(lambda c, t=0: (1, "", "ERROR:pip_audit._cli:invalid requirements input"), locks=locks)
    assert res.status == "skip" and res.reason.startswith("TOOL_FAILED") and "invalid requirements input" in res.evidence["files"][0]["error"]
    assert sec.pip_audit_locks(lambda c, t=0: (2, "", "no route to host"), locks=locks).reason.startswith("TOOL_FAILED")
    assert sec.pip_audit_locks(lambda c, t=0: (0, "", ""), locks=locks).reason.startswith("TOOL_FAILED")            # exit 0 with no JSON proves nothing
    assert sec.pip_audit_locks(lambda c, t=0: (127, "", ""), locks=locks).reason.startswith("TOOL_NOT_INSTALLED")
    assert sec.pip_audit_locks(lambda c, t=0: (1, "", "No module named pip_audit"), locks=locks).reason.startswith("TOOL_NOT_INSTALLED")
    assert sec.pip_audit_locks(lambda c, t=0: (0, "", ""), locks=[]).reason.startswith("NEEDS_CONFIG")


def test_the_per_file_duration_comes_from_the_clock(tmp_path):
    clock = FakeClock()

    def cmd(c, timeout=0):
        clock.sleep(42)
        return 0, CLEAN_JSON, ""
    res = sec.pip_audit_locks(cmd, clock=clock, locks=lock_files(tmp_path, 2))
    assert [round(f["seconds"]) for f in res.evidence["files"]] == [42, 42] and round(res.evidence["seconds_total"]) == 84


def test_pip_audit_vulns_parse_and_the_repository_has_the_locks_the_audit_covers():
    assert sec.pip_audit_vulns(VULN_JSON)[0]["id"] == "GHSA-aaaa-bbbb" and sec.pip_audit_vulns(CLEAN_JSON) == [] and sec.pip_audit_vulns("Traceback") is None
    assert sec.pip_audit_vulns(json.dumps([{"name": "a", "version": "1", "vulns": [{"id": "PYSEC-1"}]}]))[0]["id"] == "PYSEC-1"       # the older list-shaped output
    assert len(sorted((sec.DEMO_ROOT / "src").glob("*/requirements.lock"))) >= 9


@pytest.mark.skipif(__import__("importlib.util", fromlist=["find_spec"]).find_spec("pip_audit") is None, reason="pip-audit is not installed in this environment")
def test_the_real_pip_audit_accepts_the_flag_combination_offline(tmp_path):
    lock = tmp_path / "requirements.lock"
    lock.write_text("# no packages: nothing is sent to the advisory service\n", encoding="utf-8")
    res = sec.pip_audit_locks(sec.run_cmd, timeout=120, locks=[lock])
    assert res.status == "pass" and res.evidence["files"][0]["exit"] == 0
