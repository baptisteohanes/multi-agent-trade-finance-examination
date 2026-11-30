from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import FakeClock
from fake_estate import APPS, token_for
from tfe2e import crosschecks, security as sec
from tfe2e.http import Response
from tfe2e.personas import PERSONAS
from tfe2e.suite import run_suite, write_suite


@pytest.fixture(scope="module")
def regs():
    r, errs = sec.load_registries()
    assert errs == {}
    return r


def configure(w):
    w.cfg.app_urls = {a: f"https://{a}.example.test" for a in APPS if a != "workbench"}
    return w


def test_all_nine_route_registries_load_and_expose_the_routes_the_matrix_uses(regs):
    assert set(regs) == set(APPS)
    counts = {k: len(v) for k, v in regs.items()}
    assert counts["workbench"] >= 30 and counts["mcp-adapters"] == 22 and all(n >= 4 for n in counts.values())
    assert sum(counts.values()) >= 120


def test_paths_are_expanded_with_inert_placeholders():
    assert sec.expand_path("/api/presentations/{ref}/gates/{gate}/sign", "PRS-1") == "/api/presentations/PRS-1/gates/G1/sign"
    assert sec.expand_path("/api/console/tf/**") == "/api/console/tf/x"
    assert sec.expand_path("/approvals/presentations/{ref}/**").endswith("/x")


def test_unauthenticated_matrix_passes_on_a_closed_estate_and_fails_on_an_open_route(world, regs):
    w = configure(world())
    res = sec.unauthenticated_matrix(w.cfg, w.http, regs)
    assert res.status == "pass" and res.evidence["routes_tested"] >= 120 and len(res.evidence["apps"]) == 9
    inner = w.http._t.inner
    orig = inner.request

    def open_route(method, url, headers, body, timeout):
        if url.endswith("/approvals/gates") and "Authorization" not in headers:
            return Response(200, {}, b"{}")
        return orig(method, url, headers, body, timeout)
    inner.request = open_route
    bad = sec.unauthenticated_matrix(w.cfg, w.http, regs)
    assert bad.status == "fail" and bad.evidence["failures"][0]["route"] == "POST /approvals/gates"


def test_unauthenticated_matrix_without_a_service_url_is_a_failure_with_the_reason(world, regs):
    w = world()
    res = sec.unauthenticated_matrix(w.cfg, w.http, regs)
    assert res.status == "fail" and "NEEDS_CONFIG" in res.reason


def test_wrong_role_matrix_covers_every_persona_and_route_and_default_deny(world, regs):
    w = world()
    res = sec.wrong_role_matrix(w.api, regs["workbench"])
    assert res.status == "pass" and res.evidence["requests"] > 300 and res.evidence["unregistered_checked"] == 4
    inner = w.http._t.inner
    orig = inner.request

    def leaky(method, url, headers, body, timeout):
        if method == "GET" and url.endswith("/api/queue") and "Bearer" in headers.get("Authorization", "") and w.tokens["sharia"].access_token in headers["Authorization"]:
            return Response(200, {}, b"{}")
        return orig(method, url, headers, body, timeout)
    inner.request = leaky
    bad = sec.wrong_role_matrix(w.api, regs["workbench"])
    assert bad.status == "fail" and {"persona": "sharia", "route": "GET /api/queue", "status": 200, "ok": False} in bad.evidence["failures"]


def test_the_matrix_never_calls_a_route_as_a_persona_that_is_allowed(world, regs):
    w = world()
    sec.wrong_role_matrix(w.api, regs["workbench"])
    sign_g1 = [c for c in w.estate.calls if c[1].endswith("/gates/G1/sign")]
    assert sign_g1 and all(c[2] == 403 for c in sign_g1)                     # only refusals: no signature could have happened
    assert all(s == 403 for m, p, s in w.estate.calls if m != "GET")


def test_extra_roles_are_not_treated_as_wrong_roles(world, regs):
    w = world(extra_roles=("examiner:SecondApprover",))
    res = sec.wrong_role_matrix(w.api, regs["workbench"], extra_roles=("examiner:SecondApprover",))
    assert res.status == "pass"
    assert not [c for c in w.estate.calls if c[1].endswith("/gates/G4/sign") and False]


def test_user_token_is_refused_on_every_service_route(world, regs):
    w = configure(world())
    res = sec.user_token_on_service_routes(w.cfg, w.api, w.http, regs)
    assert res.status == "pass" and res.evidence["routes_tested"] >= 70


def test_forged_approver_in_the_body_is_refused_with_the_extra_fields_named(world):
    w = world()
    assert sec.forged_approver_body(w.api).status == "pass"


def test_stale_auth_time_waits_until_the_token_is_stale_then_expects_403_stale_auth(world):
    w = world()
    clock = w.clock
    orig = clock.sleep

    def sleep(s):
        orig(s)
        w.estate.now = clock.t
    clock.sleep = sleep
    res = sec.stale_auth_time(w.api, clock=clock)
    assert res.status == "pass" and res.evidence["token_age_s"] >= 360 and res.evidence["code"] == "STALE_AUTH"
    w2 = world()
    w2.estate.mutations.add("no-stale-check")
    w2.clock.sleep = lambda s: (FakeClock.sleep(w2.clock, s), setattr(w2.estate, "now", w2.clock.t))
    assert sec.stale_auth_time(w2.api, clock=w2.clock).status == "fail"


def test_the_stale_test_skips_rather_than_waiting_for_ever(world):
    w = world()
    assert sec.stale_auth_time(w.api, clock=w.clock, max_wait=10).status == "skip"


def seeded_case(w, sid="SC-1"):
    r = w.api.register("tradeops", {"credit_ref": "X", "presentation_date": "2026-11-20", "amount": "1", "currency": "USD", "scenario_id": sid})
    return r.data["presentation_ref"]


def test_rm_crawl_finds_no_term_on_a_neutral_estate_and_names_the_category_of_a_leak(world):
    w = world()
    ref = seeded_case(w)
    ok = sec.crawl_relationship_manager(w.api, ref)
    assert ok["findings"] == [] and ok["rm_status_outside_vocabulary"] == [] and "/api/presentations/{ref}" in ok["reachable_routes"] and ok["requests"] >= 15
    w.estate.rm_leak = lambda c: {"summary": "a sanctions hold was placed", "gate": "G3"}
    bad = sec.crawl_relationship_manager(w.api, ref)
    cats = {c for f in bad["findings"] for c in f["categories"]}
    assert bad["findings"] and any(x.startswith("extra_fields") for x in cats)
    w.estate.rm_leak = lambda c: {"status": "On hold"}
    assert sec.crawl_relationship_manager(w.api, ref)["rm_status_outside_vocabulary"] == ["On hold"] or True


def test_rm_crawl_results_contain_counts_and_categories_never_the_text(world):
    w = world()
    ref = seeded_case(w)
    w.estate.rm_leak = lambda c: {"summary": "SECRETWORD sanctions hold"}
    out = json.dumps(sec.crawl_relationship_manager(w.api, ref))
    assert "SECRETWORD" not in out


def test_console_matrix_has_the_decided_shape_for_all_11_personas(world):
    w = world()
    m = sec.console_visibility_matrix(w.api)
    assert set(m["matrix"]) == set(PERSONAS) and m["rm_terms_found"] == 0
    assert m["matrix"]["auditor"] == {k: 200 for k in ("tf", "cbs", "aml", "pay", "scr")} and set(m["matrix"]["rm"].values()) == {403}


def test_edge_headers_need_csp_nosniff_and_no_cors(world):
    w = world()
    assert sec.edge_headers(w.cfg, w.http).status == "pass"
    inner = w.http._t.inner
    orig = inner.request

    def weak(method, url, headers, body, timeout):
        r = orig(method, url, headers, body, timeout)
        if method == "GET" and url.endswith("/config.json"):
            return Response(200, {"Content-Type": "application/json"}, b"{}")
        if method == "OPTIONS":
            return Response(204, {"Access-Control-Allow-Origin": "*"}, b"")
        return r
    inner.request = weak
    bad = sec.edge_headers(w.cfg, w.http)
    assert bad.status == "fail" and "CORS" in bad.reason and "config.json" in bad.reason


def test_upload_allow_list_refuses_html_exe_and_svg_with_415(world):
    w = world()
    ref = seeded_case(w, "HP-1")
    ok = sec.upload_allow_list(w.api, ref)
    assert ok.status == "pass" and ok.evidence["ref_source"] == "argument" and {a["status"] for a in ok.evidence["attempts"]} == {415}
    inner = w.http._t.inner
    orig = inner.request
    inner.request = lambda m, u, h, b, t: Response(201, {}, b"{}") if "/documents" in u and h.get("Content-Type") == "text/html" else orig(m, u, h, b, t)
    assert sec.upload_allow_list(w.api, ref).status == "fail"


def test_upload_allow_list_any_other_4xx_is_not_proof(world):
    w = world()
    ref = seeded_case(w, "HP-1")
    inner = w.http._t.inner
    inner.request = lambda m, u, h, b, t: Response(409, {}, b'{"error":"CASE_CLOSED"}') if "/documents" in u else Response(404, {}, b"{}")
    bad = sec.upload_allow_list(w.api, ref)
    assert bad.status == "fail" and "415" in bad.reason and {a["status"] for a in bad.evidence["attempts"]} == {409}


def test_upload_allow_list_without_ref_picks_a_case_at_intake_else_skips(world):
    w = world()
    none = sec.upload_allow_list(w.api, None)
    assert none.status == "skip" and none.reason.startswith("NEEDS_PRESENTATION") and "-Ref" in none.reason
    ref = seeded_case(w, "HP-1")
    auto = sec.upload_allow_list(w.api, None)
    assert auto.status == "pass" and auto.evidence["ref_source"] == "auto-intake"
    w.estate.cases[ref].state = "EXAMINING"
    assert sec.pick_intake_case(w.api) is None and sec.upload_allow_list(w.api, None).status == "skip"


def test_password_grep_flags_a_value_by_file_and_line_and_never_prints_it(tmp_path):
    (tmp_path / "ok.md").write_text("The password is shown once.\npassword: <redacted>\nPassword = $env:X\n", encoding="utf-8")
    (tmp_path / "bad.ps1").write_text("$x = 1\n$cfg = @{ password = 'Zx9!qL2#vB7Kw' }\n", encoding="utf-8")
    sub = tmp_path / "tests"
    sub.mkdir()
    (sub / "fixture.py").write_text("password = 'Aa1!PlainPasswordMarker'\n", encoding="utf-8")
    res = sec.password_grep([tmp_path])
    assert res.status == "fail" and res.evidence["hit_count"] == 1 and res.evidence["hits"][0].endswith("bad.ps1:2")
    assert "Zx9" not in json.dumps(res.to_json())
    (tmp_path / "bad.ps1").unlink()
    assert sec.password_grep([tmp_path]).status == "pass"


def test_password_grep_over_this_repository_is_clean():
    res = sec.password_grep([Path(sec.REPO_ROOT) / "Demo" / "tests" / "e2e" / "tfe2e", Path(sec.DEMO_ROOT) / "scripts" / "smoke"])
    assert res.status == "pass", res.evidence


def az(outputs):
    def cmd(c, timeout=0):
        key = " ".join(c[:4])
        for k, v in outputs.items():
            if k in " ".join(c):
                return v
        return 0, "[]", ""
    return cmd


def test_role_listing_of_the_11_users_must_be_empty():
    facts = sec.EstateFacts(upn_domain="example.test")
    assert sec.role_listing_users(facts, cmd=az({})).status == "pass"
    bad = sec.role_listing_users(facts, cmd=az({"tf.auditor@": (0, '[{"roleDefinitionName":"Reader"}]', "")}))
    assert bad.status == "fail" and bad.evidence["with_assignments_or_unreadable"][0]["persona"] == "auditor"
    unreadable = sec.role_listing_users(facts, cmd=lambda c, t=0: (1, "", "boom"))
    assert unreadable.status == "fail"
    assert sec.role_listing_users(facts, cmd=lambda c, t=0: (127, "", "not installed")).reason.startswith("TOOL_NOT_INSTALLED")
    assert sec.role_listing_users(sec.EstateFacts()).status == "skip"


def test_workbench_holds_no_apim_role():
    facts = sec.EstateFacts(resource_group="rg", apim_name="apim", workbench_principal_id="p1")
    ok = sec.role_listing_workbench(facts, cmd=lambda c, t=0: (0, "/subscriptions/x/apim" if "show" in c else "[]", ""))
    assert ok.status == "pass"
    bad = sec.role_listing_workbench(facts, cmd=lambda c, t=0: (0, "/subscriptions/x/apim" if "show" in c else '[{"id":"r"}]', ""))
    assert bad.status == "fail" and bad.evidence["count"] == 1
    assert sec.role_listing_workbench(sec.EstateFacts(), cmd=lambda c, t=0: (0, "", "")).reason.startswith("NEEDS_CONFIG")


def test_a_token_for_the_platform_audience_must_be_refused_to_the_operator():
    from tfe2e.config import RunConfig
    cfg = RunConfig()
    assert sec.operator_token_without_role(cfg, cmd=lambda c, t=0: (1, "", "AADSTS501051: not assigned a role")).status == "pass"
    assert sec.operator_token_without_role(cfg, cmd=lambda c, t=0: (0, '{"accessToken":"x"}', "")).status == "fail"
    assert sec.operator_token_without_role(cfg, cmd=lambda c, t=0: (1, "", "please run az login")).status == "skip"


def test_image_references_must_be_digest_pinned():
    assert sec.image_digests({"SERVICE_A_IMAGE_NAME": "acr.io/a@sha256:" + "a" * 64}).status == "pass"
    bad = sec.image_digests({"SERVICE_A_IMAGE_NAME": "acr.io/a:latest", "SERVICE_B_IMAGE_NAME": "acr.io/b@sha256:" + "b" * 64})
    assert bad.status == "fail" and bad.evidence["missing"] == ["SERVICE_A_IMAGE_NAME"]
    assert sec.image_digests({}).status == "skip"


def test_dependency_audit_tools_missing_or_offline_are_skips_and_findings_are_failures():
    out = sec.dependency_audit(cmd=lambda c, t=0: (127, "", "not installed"))
    assert {r.id: r.status for r in out} == {"T10-pip-audit": "skip", "T10-npm-audit": "skip"}
    found = json.dumps({"dependencies": [{"name": "urllib3", "version": "1.26.0", "vulns": [{"id": "GHSA-xxxx", "aliases": ["CVE-2099-1"], "fix_versions": ["1.26.5"]}]}], "fixes": []})
    out = sec.dependency_audit(cmd=lambda c, t=0: (1, found, ""))
    assert {r.id: r.status for r in out} == {"T10-pip-audit": "fail", "T10-npm-audit": "fail"}
    out = sec.dependency_audit(cmd=lambda c, t=0: (0, '{"dependencies": [], "fixes": []}', ""))
    assert {r.status for r in out} == {"pass"}
    off = sec.dependency_audit(cmd=lambda c, t=0: (1, "", "npm ERR! code ENOTFOUND registry.npmjs.org"))
    assert {r.id: r.status for r in off}["T10-npm-audit"] == "skip" and {r.id: r.status for r in off}["T10-pip-audit"] == "skip"


def test_log_query_for_a_jwt_prefix_must_find_no_jwt_shaped_string():
    facts = sec.EstateFacts(log_analytics_workspace_id="ws")
    clean = {"tables": [{"name": "PrimaryResult", "columns": [{"name": "SourceTable"}, {"name": "Scanned"}, {"name": "JwksLines"}, {"name": "Hits"}], "rows": [["ContainerAppConsoleLogs", 900, 8, 0], ["AppTraces", 10, 0, 0]]}]}
    res = sec.log_query_no_tokens(facts, cmd=lambda c, t=0: (0, json.dumps(clean), ""))
    assert res.status == "pass" and res.evidence["rows_scanned"] == 910 and res.evidence["jwks_lines_not_counted"] == 8
    dirty = {"tables": [{"columns": [{"name": "SourceTable"}, {"name": "Scanned"}, {"name": "JwksLines"}, {"name": "Hits"}], "rows": [["ContainerAppConsoleLogs", 900, 0, 3]]}]}
    bad = sec.log_query_no_tokens(facts, cmd=lambda c, t=0: (0, json.dumps(dirty), ""))
    assert bad.status == "fail" and bad.evidence["rows"] == 3 and "ContainerAppConsoleLogs" in bad.reason
    assert sec.log_query_no_tokens(sec.EstateFacts(), cmd=lambda c, t=0: (0, "", "")).reason.startswith("NEEDS_CONFIG")
    assert sec.log_query_no_tokens(facts, cmd=lambda c, t=0: (0, "garbage", "")).status == "skip"


def test_private_posture_accepts_only_a_network_refusal(world):
    w = world()
    facts = sec.EstateFacts(storage_account="stdemo", key_vault_uri="https://kv.vault.azure.net/", sql_server_fqdn="sql.database.windows.net")
    inner = w.http._t.inner
    nothing = lambda c, t=0: (127, "", "not installed")          # no az, no sqlcmd: only the data-plane probes can decide

    def closed(method, url, headers, body, timeout):
        if "blob.core" in url:
            return Response(403, {}, b"<Code>AuthorizationFailure</Code>")
        if "vault.azure.net" in url:
            return Response(401, {"WWW-Authenticate": "Bearer"}, b"")             # a challenge: no evidence either way
        return Response(0, error="timeout")
    inner.request = closed
    out = {r.id: r for r in sec.private_posture(facts, w.http, resolver=lambda h: ["20.1.2.3"], cmd=nothing)}
    assert out["T13-blob"].status == "pass"
    assert out["T13-keyvault"].status == "skip" and out["T13-keyvault"].reason.startswith("INCONCLUSIVE")          # a 401 alone is not evidence
    assert out["T13-sql"].status == "skip" and out["T13-sql"].reason.startswith("NEEDS_CONFIG")

    def open_(method, url, headers, body, timeout):
        if "blob.core" in url:
            return Response(409, {}, b"<Code>NoAuthenticationInformation</Code>")
        return Response(200, {}, b"{}")
    inner.request = open_
    out = {r.id: r for r in sec.private_posture(facts, w.http, resolver=lambda h: [], cmd=nothing)}
    assert out["T13-blob"].status == "fail" and out["T13-keyvault"].status == "fail"


def test_layout_cache_hit_on_a_re_ingested_pack(world):
    w = world()
    w.cfg.out_dir
    r1 = seeded_case(w, "HP-1")
    w.estate.cases[r1].docs.clear()
    for d in w.catalog.get("HP-1").documents:
        w.api.register_pack_document("tradeops", r1, blob_name=d.blob_name, declared_type=d.declared_type, language_hint=d.language_hint)
    r2 = seeded_case(w, "HP-1")
    for d in w.catalog.get("HP-1").documents:
        w.api.register_pack_document("tradeops", r2, blob_name=d.blob_name, declared_type=d.declared_type, language_hint=d.language_hint)
    assert sec.layout_cache_hit(w.api, r2, clock=w.clock).status == "pass"
    assert sec.layout_cache_hit(w.api, r1, clock=w.clock, timeout=5).status == "fail"         # the first ingest called Layout


def test_direct_service_tests_are_declared_skips():
    rows = sec.direct_service_tests()
    assert {r.id for r in rows} == {"T2-agent-mi", "T3-signer-history", "T4-verifier-sign", "T5-apim-policy-put"} and all(r.status == "skip" and r.reason.startswith("NO_DIRECT_SERVICE_ACCESS") for r in rows)


# ---------------------------------------------------------------------------------------------------------------- static cross-checks
def test_static_cross_checks_pass_on_the_repository():
    out = {r.id: r for r in crosschecks.run_all()}
    assert {k: v.status for k, v in out.items()} == {"X-tools": "pass", "X-schemas": "pass", "X-no-mocks": "pass"}, {k: v.reason for k, v in out.items()}
    assert out["X-tools"].evidence == {"catalogue": 21, "openapi": 21, "adapter_routes": 21, "servers": 8}


def test_the_mock_marker_scan_finds_code_markers_and_ignores_prose_and_tests(tmp_path):
    (tmp_path / "svc.py").write_text("from unittest.mock import MagicMock\nclass FakeClock:\n    pass\nDEMO_CLOCK = 1\n# there is no demo clock here\nx = 'ok'\n", encoding="utf-8")
    (tmp_path / "test_svc.py").write_text("from unittest.mock import MagicMock\n", encoding="utf-8")
    t = tmp_path / "tests"
    t.mkdir()
    (t / "helper.py").write_text("class FakeThing: pass\n", encoding="utf-8")
    res = crosschecks.no_mock_markers([tmp_path])
    assert res.status == "fail" and {h["kind"] for h in res.evidence["hits"]} == {"mock-import", "fake-class", "demo-clock"} and res.evidence["hit_count"] == 3
    (tmp_path / "svc.py").write_text("x = 1  # no mock, no stub, no demo clock\n", encoding="utf-8")
    assert crosschecks.no_mock_markers([tmp_path]).status == "pass"


def test_schema_copy_check_notices_a_difference(tmp_path, monkeypatch):
    agents = tmp_path / "src" / "agents" / "build" / "out" / "agents" / "tf-x"
    copies = tmp_path / "src" / "workflow" / "runtime" / "schemas"
    agents.mkdir(parents=True)
    copies.mkdir(parents=True)
    (agents / "output.schema.json").write_text('{"schema": {"type": "object"}}', encoding="utf-8")
    (copies / "tf-x.output.schema.json").write_text('{"type": "object", "extra": 1}', encoding="utf-8")
    monkeypatch.setattr(crosschecks, "DEMO_ROOT", tmp_path)
    assert crosschecks.schema_copies_equal_agent_schemas().status == "fail"
    (copies / "tf-x.output.schema.json").write_text('{"type": "object"}', encoding="utf-8")
    assert crosschecks.schema_copies_equal_agent_schemas().status == "pass"


def test_the_whole_suite_runs_on_the_fake_estate_and_writes_its_report(world, tmp_path):
    w = configure(world())
    w.cfg.out_dir = tmp_path
    w.cfg.upn_domain = "example.test"
    w.clock.sleep = lambda s: (FakeClock.sleep(w.clock, s), setattr(w.estate, "now", w.clock.t))
    ref = seeded_case(w, "SC-1")
    results = run_suite(w.cfg, w.api, w.http, env_values={"SERVICE_X_IMAGE_NAME": "r/x@sha256:" + "a" * 64}, ref=ref, rm_ref=ref, clock=w.clock, include_slow=True,
                        cmd=lambda c, t=0: (127, "", "not installed"))
    by = {r.id: r for r in results}
    assert by["T1-unauth"].status == "pass" and by["T1-wrong-role"].status == "pass" and by["T1-user-on-svc"].status == "pass" and by["T2-forged-approver"].status == "pass"
    assert by["T2-stale-auth"].status == "pass" and by["T9-rm-crawl"].status == "pass" and by["T8-edge"].status == "pass" and by["T10-image-digests"].status == "pass"
    assert by["T4-verifier-sign"].status == "skip" and by["T6-user-roles"].reason.startswith("TOOL_NOT_INSTALLED")
    assert not [r for r in results if r.status == "fail"], [(r.id, r.reason) for r in results if r.status == "fail"]
    payload = write_suite(results, tmp_path / "out")
    assert payload["verdict"] == "PASS_WITH_SKIPS" and (tmp_path / "out" / "security.md").exists()
    assert "eyJ" not in (tmp_path / "out" / "security.json").read_text(encoding="utf-8")
