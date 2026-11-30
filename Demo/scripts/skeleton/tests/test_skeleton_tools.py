"""Unit tests of the walking-skeleton Python tools. No Azure, no network, no SQL: every HTTP call, token, clock and SQL connection is a fake.

    python -B -m unittest discover -s Demo/scripts/skeleton/tests -p "test_*.py"        (standard library only; skeleton_foundry imports Demo/scripts/agents/deploy_agents.py)
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import json
import re
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

import make_hp1_pack as pack  # noqa: E402
import skeleton_client as sc  # noqa: E402
import skeleton_foundry as sf  # noqa: E402

APIM = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-cs22demo-sk-sdc/providers/Microsoft.ApiManagement/service/apim-cs22demo-sk-abc"
CFG = {"docsUrl": "https://docs.example.test", "workflowUrl": "https://wf.example.test", "platformScope": "api://tf-platform-demo/.default", "apimId": APIM,
       "signingKeyId": "https://kv-abc.vault.azure.net/keys/tf-approval-signing/0123456789abcdef",
       "identities": {"workbench": "11111111-1111-1111-1111-111111111111", "workflow": "22222222-2222-2222-2222-222222222222"}}


class FakeTok:
    def __init__(self, token: str, exp: float) -> None:
        self.token, self.expires_on = token, exp


class FakeCred:
    def __init__(self, cid: str) -> None:
        self.cid = cid

    def get_token(self, scope: str) -> FakeTok:
        return FakeTok(f"tok-{self.cid[:4]}-{abs(hash(scope)) % 999}", 9e12)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def make_env(send, *, sql=None, clock: Clock | None = None) -> sc.Env:
    clock = clock or Clock()
    return sc.Env(CFG, "00000000-0000-0000-0000-0000000000aa", send=send, tokens=sc.Tokens(FakeCred), sleep=clock.sleep, clock=clock,
                  now=lambda: dt.datetime(2026, 11, 21, 10, 0, tzinfo=dt.timezone.utc), sql=sql)


class FakeCursor:
    def __init__(self, script: dict[str, list[tuple]], log: list) -> None:
        self.script, self.log, self.rows = script, log, []

    def execute(self, sql: str, params=()) -> None:
        self.log.append((sql, params))
        self.rows = next((v for k, v in self.script.items() if k in sql), [])

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class FakeConn:
    def __init__(self, script: dict[str, list[tuple]]) -> None:
        self.script, self.log, self.closed = script, [], False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.script, self.log)

    def commit(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


class PackTests(unittest.TestCase):
    def test_pack_is_deterministic_ascii_pdf_with_five_catalogue_types(self) -> None:
        a, b = pack.build_pack(), pack.build_pack()
        self.assertEqual([d["sha256"] for d in a], [d["sha256"] for d in b])
        self.assertEqual([d["declared_type"] for d in a], ["commercial_invoice", "bill_of_lading", "certificate_of_origin", "insurance_document", "draft"])
        for d in a:
            self.assertTrue(d["data"].startswith(b"%PDF-"))
            self.assertTrue(d["data"].rstrip().endswith(b"%%EOF"))
            self.assertIn(b"SYNTHETIC SKELETON TEST DOCUMENT", d["data"])
            self.assertLess(d["bytes"], 3000)

    def test_xref_offsets_point_at_objects(self) -> None:
        data = pack.build_pack()[0]["data"]
        xref = int(re.search(rb"startxref\n(\d+)\n", data).group(1))
        self.assertTrue(data[xref:].startswith(b"xref\n0 6\n"))
        for i, m in enumerate(re.finditer(rb"(\d{10}) 00000 n \n", data[xref:]), 1):
            self.assertTrue(data[int(m.group(1)):].startswith(str(i).encode() + b" 0 obj"))

    def test_json_output_carries_base64_and_label(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(pack.main(["--json"]), 0)
        j = json.loads(buf.getvalue())
        self.assertIn("SKELETON-ONLY", j["label"])
        self.assertEqual(len(j["files"]), 5)
        self.assertTrue(base64.b64decode(j["files"][0]["b64"]).startswith(b"%PDF-"))

    def test_non_ascii_is_refused(self) -> None:
        with self.assertRaises(UnicodeEncodeError):
            pack.make_pdf("T", ["caf\u00e9"])


class ClientTests(unittest.TestCase):
    def test_redact_removes_tokens(self) -> None:
        jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl"
        self.assertNotIn("eyJ", sc.redact(f"x {jwt} y"))
        self.assertNotIn("abcdefghijklmnop", sc.redact("Bearer abcdefghijklmnop123"))

    def test_tokens_cached_until_five_minutes_before_expiry(self) -> None:
        calls = []

        def factory(cid):
            calls.append(cid)
            return FakeCred(cid)

        now = [1000.0]
        t = sc.Tokens(factory, clock=lambda: now[0])
        a = t.get("c1", "s")
        self.assertEqual(a, t.get("c1", "s"))
        self.assertEqual(len(calls), 1)

    def test_authmatrix_passes_on_expected_statuses_and_never_sends_a_token_for_none(self) -> None:
        seen = []

        def send(method, url, headers, body, timeout):
            seen.append((url, "Authorization" in (headers or {})))
            return {"https://a/none": 401, "https://a/wf": 403}[url], b""

        env = make_env(send)
        st, detail, counts = sc.op_authmatrix(env, {"cases": [{"name": "none", "identity": "none", "method": "POST", "url": "https://a/none", "expect": [401]},
                                                               {"name": "wf", "identity": "workflow", "method": "POST", "url": "https://a/wf", "expect": [403]}]})
        self.assertEqual(st, "ok")
        self.assertEqual(seen, [("https://a/none", False), ("https://a/wf", True)])
        st, detail, _ = sc.op_authmatrix(make_env(lambda *a: (200, b"")), {"cases": [{"name": "x", "identity": "none", "method": "GET", "url": "u", "expect": [401]}]})
        self.assertEqual((st, detail["failed"]), ("failed", ["x"]))

    def test_t5_uses_a_bogus_if_match_so_a_wrong_grant_cannot_change_anything(self) -> None:
        headers_seen = []

        def send(method, url, headers, body, timeout):
            headers_seen.append((method, headers["If-Match"]))
            return 403, b""

        st, detail, _ = sc.op_t5(make_env(send), {})
        self.assertEqual(st, "ok")
        self.assertEqual({h for _, h in headers_seen}, {sc.BOGUS_ETAG})
        self.assertEqual({m for m, _ in headers_seen}, {"PUT"})
        st, detail, _ = sc.op_t5(make_env(lambda *a: (412, b"")), {})
        self.assertEqual(st, "failed")
        self.assertEqual(len(detail["failed"]), 4)

    def test_t4_expects_403_on_sign_and_records_the_public_read(self) -> None:
        def send(method, url, headers, body, timeout):
            return (403, b"") if "/sign" in url else (200, b"{}")

        st, detail, _ = sc.op_t4(make_env(send), {})
        self.assertEqual((st, detail["signAsVerifier"], detail["publicKeyRead"]), ("ok", 403, 200))
        st, _, _ = sc.op_t4(make_env(lambda *a: (200, b"{}")), {})
        self.assertEqual(st, "failed")

    def test_ks_writes_only_the_kill_switch_value_and_polls_until_read_back(self) -> None:
        state = {"value": "running", "reads": 0}
        writes = []

        def send(method, url, headers, body, timeout):
            self.assertIn(f"namedValues/{sc.KS_NAMED_VALUE}", url)
            if method == "PUT":
                writes.append(json.loads(body)["properties"]["value"])
                return 202, b""
            state["reads"] += 1
            if state["reads"] >= 4 and writes:  # the read-back lags behind the asynchronous PUT (G0 D22)
                state["value"] = writes[-1]
            return 200, json.dumps({"properties": {"value": state["value"]}}).encode()

        clock = Clock()
        st, detail, _ = sc.op_ks(make_env(send, clock=clock), {"value": "stopped"})
        self.assertEqual((st, detail["before"], detail["after"], writes), ("ok", "running", "stopped", ["stopped"]))
        self.assertGreaterEqual(detail["confirmedSec"], 5)
        st, detail, _ = sc.op_ks(make_env(send, clock=Clock()), {})
        self.assertEqual((st, detail["before"]), ("ok", "stopped"))
        with self.assertRaises(ValueError):
            sc.op_ks(make_env(send), {"value": "off"})

    def test_ks_times_out_when_the_value_never_reads_back(self) -> None:
        def send(method, url, headers, body, timeout):
            return (202, b"") if method == "PUT" else (200, json.dumps({"properties": {"value": "running"}}).encode())

        st, detail, _ = sc.op_ks(make_env(send), {"value": "stopped", "timeoutSec": 20})
        self.assertEqual(st, "failed")
        self.assertIn("did not read back", detail["reason"])

    def test_register_uploads_then_starts_then_raises_intake_and_retries_cold_starts(self) -> None:
        calls = []
        cold = {"n": 0}

        def send(method, url, headers, body, timeout):
            calls.append((method, url.split("?")[0].replace("https://", ""), body))
            if "docs.example.test" in url and cold["n"] < 2:
                cold["n"] += 1
                return 503, b""
            if url.endswith("/events/intake_complete"):
                return 202, json.dumps({"status": "accepted", "event": "intake_complete"}).encode()
            return (201, json.dumps({"created": True, "state": "RECEIVED"}).encode())

        files = [{"declaredType": "commercial_invoice", "b64": base64.b64encode(b"%PDF-1").decode(), "filename": "a.pdf"}]
        st, detail, counts = sc.op_register(make_env(send), {"presentationRef": "GS-1", "creditRef": "LC-1", "presentationDate": "2026-11-21", "amount": "48250.00", "currency": "USD", "files": files})
        self.assertEqual(st, "ok")
        self.assertEqual(detail["uploads"][0]["attempts"], 3)
        # DEV-050: order upload (x3 with the cold-start retries) -> start -> intake_complete, the last call without a body
        self.assertEqual([(m, u) for m, u, _ in calls][-2:], [("POST", "wf.example.test/api/presentations"), ("POST", "wf.example.test/api/presentations/GS-1/events/intake_complete")])
        self.assertIn(calls[-1][2], (None, b""))
        self.assertEqual(detail["start"]["state"], "RECEIVED")
        self.assertEqual((detail["intake"]["status"], detail["intake"]["attempts"], counts["intakeStatus"]), (202, 1, 202))
        self.assertIn("stand-in", detail["actor"])
        st, detail, _ = sc.op_register(make_env(lambda *a: (422, json.dumps({"error": "CALENDAR_COVERAGE"}).encode())), {"presentationRef": "GS-1", "creditRef": "x", "presentationDate": "2026-11-21", "amount": "1", "currency": "USD", "files": files})
        self.assertEqual((st, detail["uploads"][0]["error"]), ("failed", "CALENDAR_COVERAGE"))
        self.assertNotIn("intake", detail)

    def test_register_fails_when_intake_is_not_accepted_and_skips_it_when_start_fails(self) -> None:
        files = [{"declaredType": "commercial_invoice", "b64": base64.b64encode(b"%PDF-1").decode(), "filename": "a.pdf"}]
        params = {"presentationRef": "GS-1", "creditRef": "LC-1", "presentationDate": "2026-11-21", "amount": "1", "currency": "USD", "files": files}
        for code, err in ((409, "NOT_AWAITING_INTAKE"), (422, "VALIDATION"), (200, None)):
            seen = []

            def send(method, url, headers, body, timeout, _c=code, _e=err):
                seen.append(url)
                if url.endswith("/events/intake_complete"):
                    return _c, json.dumps({"error": _e} if _e else {}).encode()
                return 201, json.dumps({"created": True, "state": "RECEIVED"}).encode()

            st, detail, counts = sc.op_register(make_env(send), params)
            self.assertEqual(st, "failed", code)
            self.assertEqual((detail["intake"]["status"], detail["intake"]["error"], counts["intakeStatus"]), (code, err, code))
        # a start that is refused never reaches intake
        seen = []

        def send_start_refused(method, url, headers, body, timeout):
            seen.append(url)
            return (200, b"{}") if "docs.example.test" in url else (422, json.dumps({"error": "CALENDAR_COVERAGE"}).encode())

        st, detail, _ = sc.op_register(make_env(send_start_refused), params)
        self.assertEqual(st, "failed")
        self.assertNotIn("intake", detail)
        self.assertFalse(any(u.endswith("/events/intake_complete") for u in seen))

    def test_poll_reports_transitions_and_stops_at_extracted(self) -> None:
        seq = iter(["RECEIVED", "RECEIVED", "EXTRACTED"])

        def send(method, url, headers, body, timeout):
            return 200, json.dumps({"state": next(seq), "overlays": {"manual_queue": False}}).encode()

        st, detail, _ = sc.op_poll(make_env(send), {"presentationRef": "GS-1"})
        self.assertEqual((st, detail["finalState"]), ("ok", "EXTRACTED"))
        self.assertEqual([t["state"] for t in detail["transitions"]], ["RECEIVED", "EXTRACTED"])

    def test_poll_fails_on_manual_queue_and_on_timeout(self) -> None:
        st, detail, _ = sc.op_poll(make_env(lambda *a: (200, json.dumps({"state": "RECEIVED", "overlays": {"manual_queue": True}}).encode())), {"presentationRef": "GS-1"})
        self.assertEqual((st, detail["reason"]), ("failed", "the presentation went to the manual queue"))
        st, detail, _ = sc.op_poll(make_env(lambda *a: (503, b"")), {"presentationRef": "GS-1", "timeoutSec": 30})
        self.assertEqual((st, detail["reason"]), ("failed", "timeout"))

    def test_poll_accept_needs_human_records_the_overlay_and_waits_for_extracted(self) -> None:
        """DEV-072: GS-05 (timing) accepts the designed needs_human outcome: manual-queue overlay, then EXTRACTED. GS-04 (no flag) still fails on the overlay (test above)."""
        seq = iter([("RECEIVED", False), ("EXTRACTING", True), ("EXTRACTED", True)])

        def send(method, url, headers, body, timeout):
            state, mq = next(seq)
            return 200, json.dumps({"state": state, "overlays": {"manual_queue": mq}}).encode()

        st, detail, _ = sc.op_poll(make_env(send), {"presentationRef": "GS-1", "acceptNeedsHuman": True})
        self.assertEqual((st, detail["finalState"], detail.get("needsHuman")), ("ok", "EXTRACTED", True))
        self.assertTrue(detail["overlays"]["manual_queue"])
        # the clean outcome carries no needsHuman marker
        seq = iter([("RECEIVED", False), ("EXTRACTED", False)])
        st, detail, _ = sc.op_poll(make_env(send), {"presentationRef": "GS-1", "acceptNeedsHuman": True})
        self.assertEqual((st, detail["finalState"], "needsHuman" in detail), ("ok", "EXTRACTED", False))
        # overlay and EXTRACTED in the same answer
        st, detail, _ = sc.op_poll(make_env(lambda *a: (200, json.dumps({"state": "EXTRACTED", "overlays": {"manual_queue": True}}).encode())), {"presentationRef": "GS-1", "acceptNeedsHuman": True})
        self.assertEqual((st, detail.get("needsHuman")), ("ok", True))

    def test_poll_accept_needs_human_still_fails_when_extracted_does_not_follow(self) -> None:
        st, detail, _ = sc.op_poll(make_env(lambda *a: (200, json.dumps({"state": "RECEIVED", "overlays": {"manual_queue": True}}).encode())),
                                   {"presentationRef": "GS-1", "acceptNeedsHuman": True, "needsHumanGraceSec": 30, "pollSec": 10})
        self.assertEqual((st, detail["needsHuman"]), ("failed", True))
        self.assertIn("did not reach EXTRACTED within 30 s", detail["reason"])

    def test_seed_calendar_is_one_idempotent_update_and_nothing_else(self) -> None:
        conn = FakeConn({"SELECT coverage_from": [(None, None)]})
        st, detail, counts = sc.op_seed_calendar(make_env(lambda *a: (0, b""), sql=lambda: conn), {"runDate": "2026-11-21"})
        self.assertEqual((st, detail["updated"], counts["updated"]), ("ok", True, 1))
        writes = [s for s, _ in conn.log if not s.lstrip().upper().startswith("SELECT")]
        self.assertEqual(len(writes), 1)
        self.assertTrue(writes[0].startswith("UPDATE dir.calendar_place SET coverage_from"))
        self.assertTrue(conn.closed)
        covered = FakeConn({"SELECT coverage_from": [(dt.date(2026, 1, 1), dt.date(2027, 12, 31))]})
        st, detail, _ = sc.op_seed_calendar(make_env(lambda *a: (0, b""), sql=lambda: covered), {"runDate": "2026-11-21"})
        self.assertEqual((st, detail["updated"]), ("ok", False))
        self.assertEqual([s for s, _ in covered.log if "UPDATE" in s], [])
        missing = FakeConn({})
        self.assertEqual(sc.op_seed_calendar(make_env(lambda *a: (0, b""), sql=lambda: missing), {"runDate": "2026-11-21"})[0], "failed")

    def test_report_is_read_only_counts(self) -> None:
        conn = FakeConn({
            "FROM doc.document": [("ready", "clean", "clean", 5, 5)],
            "FROM tf.agent_proposal": [("tf-extraction", "3", 12000, 3000, 2500)],
            "GROUP BY event_type": [("agent_step_completed", 1, 1, dt.datetime(2026, 11, 21, 10, 1), dt.datetime(2026, 11, 21, 10, 2))],
            "COUNT(DISTINCT foundry_run_id)": [(1,)],
            "FROM tf.step_lease": [("tf-extraction", "3", "live", dt.datetime(2026, 11, 21, 10, 1), None)],
            "FROM doc.extraction_result": [("saved", 1)],
            "FROM tf.tool_approval_log": [(0, None)],
        })
        st, detail, counts = sc.op_report(make_env(lambda *a: (0, b""), sql=lambda: conn), {"presentationRef": "GS-1"})
        self.assertEqual((st, counts), ("ok", {"pages": 5, "inputTokens": 12000, "outputTokens": 2500}))
        self.assertTrue(all(s.lstrip().upper().startswith("SELECT") for s, _ in conn.log))
        self.assertEqual(detail["events"][0]["first"], "2026-11-21T10:01:00.000Z")
        with self.assertRaises(ValueError):
            sc.op_report(make_env(lambda *a: (0, b"")), {"presentationRef": "bad ref;drop"})

    def test_report_carries_the_cause_of_a_failed_agent_step_as_codes_only(self) -> None:
        conn = FakeConn({
            "FROM doc.document": [("ready", "clean", "clean", 5, 5)],
            "agent_step_failed": [("429", "rate_limit_exceeded", "3"), (None, None, None), ("403", "AgentIdentityDisabled", None)],
            "COUNT(DISTINCT foundry_run_id)": [(0,)],
            "FROM tf.tool_approval_log": [(0, None)],
        })
        _, detail, _ = sc.op_report(make_env(lambda *a: (0, b""), sql=lambda: conn), {"presentationRef": "GS-1"})
        self.assertEqual(detail["failures"], [{"httpStatus": 429, "errorCode": "rate_limit_exceeded", "rateLimitRetries": 3}, {"httpStatus": None, "errorCode": None, "rateLimitRetries": None},
                                              {"httpStatus": 403, "errorCode": "AgentIdentityDisabled", "rateLimitRetries": None}])
        self.assertTrue(all(s.lstrip().upper().startswith("SELECT") for s, _ in conn.log))
        failing = [s for s, _ in conn.log if "agent_step_failed" in s][0]
        self.assertNotIn("message", failing.lower().replace("error_code", ""))   # codes and counts only: the message text is never read

    def test_egress_counts_any_http_answer_and_refuses_non_https(self) -> None:
        def send(method, url, headers, body, timeout):
            return (-1, b"URLError") if "down" in url else (404, b"")

        st, detail, _ = sc.op_egress(make_env(send), {"targets": [{"name": "entra", "url": "https://login.example.test/"}, {"name": "foundry", "url": "https://acct.example.test/x"}]})
        self.assertEqual((st, detail["failed"]), ("ok", []))
        st, detail, _ = sc.op_egress(make_env(send), {"targets": [{"name": "down", "url": "https://down.example.test/"}]})
        self.assertEqual((st, detail["failed"]), ("failed", ["down"]))
        with self.assertRaises(ValueError):
            sc.op_egress(make_env(send), {"targets": [{"name": "x", "url": "http://insecure.example.test/"}]})

    def test_run_emits_one_step_line_per_op_and_a_result_and_stops_after_failed_register(self) -> None:
        buf = io.StringIO()
        plan = {"config": CFG, "ops": [{"op": "t5", "label": "x"}, {"op": "register", "params": {"presentationRef": "GS-1", "creditRef": "x", "presentationDate": "2026-11-21", "amount": "1", "currency": "USD"}}, {"op": "poll", "params": {"presentationRef": "GS-1"}}],
                "files": [{"declared_type": "draft", "b64": base64.b64encode(b"%PDF-1").decode()}]}
        with redirect_stdout(buf):
            code = sc.run(plan, make_env(lambda *a: (500, b"")))
        lines = [json.loads(x) for x in buf.getvalue().splitlines()]
        self.assertEqual([l["mode"] for l in lines if l["ops"] == "step"], ["t5", "register"])
        self.assertEqual((lines[-1]["ops"], lines[-1]["status"], code), ("result", "failed", 1))
        self.assertTrue(all(l["runId"] == "00000000-0000-0000-0000-0000000000aa" for l in lines))

    def test_unknown_op_fails_by_type_name_only(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            sc.run({"config": CFG, "ops": [{"op": "nope"}]}, make_env(lambda *a: (0, b"")))
        self.assertEqual(json.loads(buf.getvalue().splitlines()[0])["detail"], {"error": "ValueError"})

    def test_source_never_prints_tokens_or_writes_files(self) -> None:
        src = (TOOLS / "skeleton_client.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"(?<![a-z])open\(|write_text|write_bytes|Path\(")
        self.assertEqual(len(re.findall(r"\bprint\(", src)), 2)   # `emit` (redacted) and the one fixed bad-run-id line


class FakeApi:
    def __init__(self, responder) -> None:
        self.responder, self.calls = responder, []

    def call(self, method, url, scope, body=None):
        self.calls.append((method, url, scope, body))
        return self.responder(method, url, body)

    def arm(self, method, path, api, body=None):
        self.calls.append((method, path, api, body))
        return self.responder(method, path, body)


B_CFG = {"accountId": "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/acct", "projectName": "proj-tf-examination",
         "endpoint": "https://acct.services.ai.azure.com/api/projects/proj-tf-examination", "deployment": "gpt-51-general", "serverUrl": "https://apim.example.test/mcp-tf-extraction/mcp",
         "connection": "conn-skeleton-b-extraction", "agent": "skeleton-agent-b", "toolsAudience": "api://tf-agent-tools-demo"}


class FoundryTests(unittest.TestCase):
    def test_b_definition_is_one_approval_gated_extraction_tool(self) -> None:
        d = sf.b_definition("gpt-51-general", B_CFG["serverUrl"], B_CFG["connection"])
        self.assertEqual(len(d["tools"]), 1)
        t = d["tools"][0]
        self.assertEqual((t["type"], t["allowed_tools"], t["require_approval"], t["project_connection_id"]), ("mcp", ["get_presentation_documents"], "always", "conn-skeleton-b-extraction"))
        self.assertTrue(sf.b_connection_body(B_CFG["serverUrl"], B_CFG["toolsAudience"])["properties"]["authType"] == "ProjectManagedIdentity")

    def test_config_must_point_at_the_extraction_endpoint_and_an_account(self) -> None:
        sf.validate_config(B_CFG)
        for bad in ({**B_CFG, "serverUrl": "https://x/mcp-tf-examination/mcp"}, {**B_CFG, "accountId": "x"}, {**B_CFG, "agent": "Bad Name"}, {**B_CFG, "endpoint": "http://x"}):
            with self.assertRaises(Exception):
                sf.validate_config(bad)

    def test_config_for_the_role_project_c_is_valid_too(self) -> None:
        # DEV-028: the second throwaway agent runs in project sharia (the Tools.Extraction role is granted BEFORE its first token); same tool, own project, connection and agent names
        c_cfg = {**B_CFG, "projectName": "proj-tf-sharia", "endpoint": "https://acct.services.ai.azure.com/api/projects/proj-tf-sharia", "connection": "conn-skeleton-c-extraction", "agent": "skeleton-agent-c"}
        sf.validate_config(c_cfg)
        d = sf.b_definition("gpt-51-general", c_cfg["serverUrl"], c_cfg["connection"])
        self.assertEqual(d["tools"][0]["project_connection_id"], "conn-skeleton-c-extraction")

    def test_invoke_approves_requests_and_counts_mcp_errors(self) -> None:
        replies = iter([
            (200, {"id": "r1", "status": "completed", "output": [{"type": "mcp_approval_request", "id": "a1"}]}),
            (200, {"id": "r2", "status": "completed", "output": [{"type": "mcp_call", "error": {"message": "A user error occurred while executing a tool call Bearer abcdefghijklmnop12"}}]}),
        ])
        api = FakeApi(lambda m, u, b: next(replies))
        out = sf.invoke(api, B_CFG["endpoint"], "skeleton-agent-b", "go", approve=True, max_rounds=4)
        self.assertEqual((out["rounds"], out["approvalRequests"], out["mcpCalls"], out["toolCallAttempted"]), (1, 1, 1, True))
        self.assertNotIn("abcdefghijklmnop12", json.dumps(out))
        self.assertEqual(api.calls[1][3]["previous_response_id"], "r1")
        self.assertEqual(api.calls[1][3]["input"], [{"type": "mcp_approval_response", "approval_request_id": "a1", "approve": True}])
        self.assertTrue(api.calls[0][1].endswith("/openai/v1/responses"))
        self.assertEqual(api.calls[0][3]["agent_reference"], {"type": "agent_reference", "name": "skeleton-agent-b"})

    def test_invoke_without_approve_stops_at_the_request_and_caps_rounds(self) -> None:
        api = FakeApi(lambda m, u, b: (200, {"id": "r", "status": "completed", "output": [{"type": "mcp_approval_request", "id": "a"}]}))
        self.assertEqual(sf.invoke(api, B_CFG["endpoint"], "x-agent", "go", approve=False, max_rounds=4)["rounds"], 0)
        self.assertEqual(sf.invoke(api, B_CFG["endpoint"], "x-agent", "go", approve=True, max_rounds=2)["rounds"], 2)

    def test_create_b_puts_the_connection_then_the_agent(self) -> None:
        api = FakeApi(lambda m, u, b: (201, {"version": "1"}))
        out = sf.create_b(api, B_CFG)
        self.assertEqual([c[0] for c in api.calls], ["PUT", "POST"])
        self.assertIn("/projects/proj-tf-examination/connections/conn-skeleton-b-extraction", api.calls[0][1])
        self.assertEqual((out["created"], out["version"]), (True, "1"))

    def test_remove_b_deletes_both_and_verifies_gone(self) -> None:
        gone = {"on": False}

        def responder(m, u, b):
            if m == "DELETE":
                gone["on"] = True
                return 204, None
            return (404, None) if gone["on"] else (200, {})

        out = sf.remove_b(FakeApi(responder), B_CFG)
        self.assertTrue(out["removed"])
        out = sf.remove_b(FakeApi(lambda m, u, b: (500, None) if m == "DELETE" else (200, {})), B_CFG)
        self.assertFalse(out["removed"])

    def test_main_prints_one_json_line_and_no_stack_trace(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = sf.main(["invoke", "--endpoint", "http://bad", "--agent", "x-agent", "--text", "t"], api=FakeApi(lambda *a: (200, {})))
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(buf.getvalue())["error"], "DeployError")


if __name__ == "__main__":
    unittest.main()
