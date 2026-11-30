from __future__ import annotations

import hashlib
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

import support
from conftest import World
from runtime.approval_policies import decide_approval
from runtime.envelope import extraction_envelope, processable, step_id_for
from runtime.errors import DependencyNotBuilt, FoundryStepError
from runtime.foundry import ProjectFoundryGateway
from runtime.invoke_agent import AgentStepRunner
from runtime.post_checks import run_post_checks
from support import approval_request, doc, message, sdk_response

REF, DOC = "PRS-1", "11111111-0000-4000-8000-000000000001"


def envelope(world: World | None = None):
    return extraction_envelope(REF, step_id_for("EXT"), [doc(DOC)])


def good_output(**kw):
    out = {"schema_version": "tf-extraction-output/1.0", "agent": "tf-extraction", "presentation_ref": REF, "step_id": "STEP-EXT-01", "status": "completed", "catalogue_version": "fields-v1",
           "documents": [{"document_id": DOC, "declared_type": "commercial_invoice", "detected_type": "commercial_invoice", "languages": ["en"], "page_count": 2, "processing_status": "saved",
                          "extraction_result_id": "ext-1", "fields_total": 3, "fields_absent": 0, "fields_below_threshold": 0, "unreadable_pages": [], "notes": ""}],
           "cross_document_observations": [], "injection_signals": [], "issues": []}
    out.update(kw)
    return out


def usage(i=1000, o=500, cached=200):
    return SimpleNamespace(input_tokens=i, output_tokens=o, total_tokens=i + o, input_tokens_details=SimpleNamespace(cached_tokens=cached))


def request(world, **kw):
    req = {"agent_name": "tf-extraction", "mode": "live", "envelope": envelope(), "instance_id": "inst-1"}
    req.update(kw)
    return req


def types(world):
    return [e[1] for e in world.emitted]


# ---------------------------------------------------------------------------------------------- the step
def test_a_completed_step_saves_the_proposal_with_usage_and_records_the_run_id_and_instance(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()), rid="resp_42", usage=usage(), agent_version="3")]
    out = world.runner.run(request(world))
    assert out["outcome"] == "proposal" and out["checks_passed"] is True and out["status"] == "completed" and out["run_id"] == "resp_42"
    call = world.gateway.calls[0]
    assert call["agent"] == "extraction" and call["agent_reference"] == {"agent_reference": {"name": "tf-extraction", "type": "agent_reference"}}
    sent = json.loads(call["items"][0]["content"][0]["text"])
    assert sent["task"] == "extract_presentation" and sent["documents"][0]["document_id"] == DOC
    row = world.sql.q("SELECT agent_version, input_tokens, cached_input_tokens, output_tokens, instructions_sha256 FROM agent_proposal")[0]
    assert row[:4] == ("3", 1000, 200, 500) and row[4] == world.registry.get("tf-extraction").instructions_sha256
    assert types(world) == ["agent_step_started", "agent_step_completed"]
    started, completed = world.emitted
    assert started[3]["instance_id"] == "inst-1" and completed[2] == "resp_42"
    assert completed[3]["max_output_tokens"] == 34000 and completed[3]["reasoning_effort"] == "low" and completed[3]["output_tokens"] == 500 and completed[3]["output_cap_reached"] is False
    assert world.sql.q("SELECT closed_at IS NOT NULL FROM step_lease") == [(1,)]                # the lease is closed after the step


def test_the_lease_is_open_during_the_call_with_the_pack_agent_name_and_closed_on_failure(world):
    seen = {}

    class Spy(support.FakeGateway):
        def create_response(self, *a, **k):
            seen["lease"] = world.sql.q("SELECT agent_name, step_id, mode, closed_at FROM step_lease")
            return super().create_response(*a, **k)

    world.runner._gateway = Spy([FoundryStepError("Foundry call failed (HTTP 424)", status=424)])
    with pytest.raises(FoundryStepError):
        world.runner.run(request(world))
    assert seen["lease"] == [("tf-extraction", "STEP-EXT-01", "live", None)]
    assert world.sql.q("SELECT closed_at IS NOT NULL FROM step_lease") == [(1,)]
    failed = [e for e in world.emitted if e[1] == "agent_step_failed"]
    assert len(failed) == 1 and failed[0][3]["http_status"] == 424


def test_a_stopped_agent_goes_to_manual_queue_without_a_lease_or_a_model_call(world):
    world.sql.raw.execute("UPDATE agent_switch SET enabled = 0 WHERE agent_name = 'extraction'")
    out = world.runner.run(request(world))
    assert out == {"outcome": "manual_queue", "reason": "agent stopped"}
    assert world.gateway.calls == [] and world.sql.q("SELECT COUNT(*) FROM step_lease") == [(0,)] and world.emitted == []


def test_a_missing_switch_row_is_treated_as_stopped(world):
    world.sql.raw.execute("DELETE FROM agent_switch WHERE agent_name = 'extraction'")
    assert world.store.agent_enabled("tf-extraction") is False


def test_an_unreleased_mode_is_refused(world):
    world.runner._registry = world.registry
    assert world.store.registry_entry("tf-unknown", "1") is None
    out = world.runner.run(request(world, mode="draft"))
    assert out["outcome"] == "manual_queue" and "not released" in out["reason"]


def test_retrying_a_step_reuses_its_conversation_and_reopens_the_same_lease(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [FoundryStepError("boom"), sdk_response(output=[message()], text=json.dumps(good_output()))]
    with pytest.raises(FoundryStepError):
        world.runner.run(request(world))
    assert world.runner.run(request(world))["outcome"] == "proposal"
    assert world.gateway.conversations == ["conv_1"]                                           # one conversation per agent step
    assert world.sql.q("SELECT COUNT(*) FROM step_lease") == [(1,)]


# ---------------------------------------------------------------------------------------------- H1: a lease belongs to the run that opened it (CS22 HP-2, duplicate delivery of one work item)
LEASE_OPEN = "SELECT opened_at FROM step_lease WHERE presentation_ref = 'PRS-1' AND step_id = 'STEP-EXT-01' AND agent_name = 'tf-extraction' AND closed_at IS NULL AND expires_at > ?"


def open_leases(world):
    from runtime.runtime_store import _stamp
    return [r[0] for r in world.sql.q(LEASE_OPEN, (_stamp(world.now),))]               # what the adapters ask before they accept a tool call


def open_step_lease(world):
    return world.store.open_lease(REF, "STEP-EXT-01", "tf-extraction", "3", "live", pins={}, minutes=45)


def test_every_open_of_a_step_lease_returns_its_own_token_even_when_the_clock_does_not_move(world):
    first, second, third = open_step_lease(world), open_step_lease(world), open_step_lease(world)         # the world's clock is frozen
    assert len({first, second, third}) == 3 and first < second < third
    assert open_leases(world) == [third] and world.sql.q("SELECT COUNT(*) FROM step_lease") == [(1,)]


def test_a_run_cannot_close_the_lease_of_the_run_that_replaced_it(world):
    run1, run2 = open_step_lease(world), open_step_lease(world)                                         # a duplicate delivery: run 2's open replaces run 1's row
    world.store.close_lease(REF, "STEP-EXT-01", "tf-extraction", run1)                                  # run 1 finishes first
    assert open_leases(world) == [run2]                                                                 # run 2's lease is still open: its saves are not refused
    world.store.close_lease(REF, "STEP-EXT-01", "tf-extraction", run1)
    assert open_leases(world) == [run2]
    world.store.close_lease(REF, "STEP-EXT-01", "tf-extraction", run2)                                  # only its owner closes it
    assert open_leases(world) == [] and world.sql.q("SELECT closed_at IS NOT NULL FROM step_lease") == [(1,)]


def test_a_close_without_a_token_still_closes_the_open_lease(world):
    open_step_lease(world)
    world.store.close_lease(REF, "STEP-EXT-01", "tf-extraction")
    assert open_leases(world) == []


def test_a_first_run_that_completes_while_its_duplicate_is_still_running_leaves_the_duplicates_lease_open(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    seen = {}

    class Duplicate(support.FakeGateway):
        def create_response(self, *a, **k):
            seen["run2"] = open_step_lease(world)                                                       # run 2 starts on another instance while run 1 is inside its model call
            seen["during"] = open_leases(world)
            return super().create_response(*a, **k)

    world.runner._gateway = Duplicate([sdk_response(output=[message()], text=json.dumps(good_output()))])
    out = world.runner.run(request(world))                                                              # run 1 completes and runs its cleanup
    assert out["outcome"] == "proposal" and out["checks_passed"] is True
    assert seen["during"] == [seen["run2"]]
    assert open_leases(world) == [seen["run2"]]                                                         # run 1's cleanup did not close run 2's lease: run 2's later saves still succeed
    assert world.sql.q("SELECT COUNT(*) FROM step_lease WHERE closed_at IS NULL") == [(1,)]


def test_two_overlapping_runs_of_one_step_each_close_only_their_own_lease(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    inner: dict = {}

    class Nested(support.FakeGateway):
        def create_response(self, *a, **k):
            if "out" not in inner:                                                                      # run 1's call: run 2 starts and finishes inside it
                inner["out"] = None
                inner["out"] = world.runner.run(request(world))
                inner["after_run2"] = open_leases(world)
            return super().create_response(*a, **k)

    world.runner._gateway = Nested([sdk_response(output=[message()], text=json.dumps(good_output()), rid="resp_a"), sdk_response(output=[message()], text=json.dumps(good_output()), rid="resp_b")])
    out = world.runner.run(request(world))
    assert inner["out"]["outcome"] == "proposal" and out["outcome"] == "proposal"
    assert inner["after_run2"] == []                                                                    # run 2 closed the lease it holds
    assert open_leases(world) == [] and world.sql.q("SELECT COUNT(*) FROM step_lease") == [(1,)]       # run 1's own close is a no-op on the closed row


def test_a_single_run_opens_and_closes_its_lease_as_before(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    seen = {}

    class Spy(support.FakeGateway):
        def create_response(self, *a, **k):
            seen["during"] = open_leases(world)
            return super().create_response(*a, **k)

    world.runner._gateway = Spy([sdk_response(output=[message()], text=json.dumps(good_output()))])
    assert world.runner.run(request(world))["outcome"] == "proposal"
    assert len(seen["during"]) == 1 and open_leases(world) == []
    assert world.sql.q("SELECT closed_at IS NOT NULL FROM step_lease") == [(1,)]


# ---------------------------------------------------------------------------------------------- S1: an unsaved clean document is a correctable NOT_SAVED, never a dead end (CS22 SH-6)
def test_s1_needs_human_with_an_unsaved_clean_document_reports_not_saved_for_the_correction_turn(world):
    out = good_output(status="needs_human")
    out["documents"][0].update(processing_status="needs_human", extraction_result_id=None, notes="save_extraction_result BACKEND_UNAVAILABLE")
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(out))]
    result = world.runner.run(request(world))
    assert result["outcome"] == "proposal" and result["status"] == "needs_human" and result["checks_passed"] is False and result["failed_checks"] == ["NOT_SAVED"]
    assert [i["code"] for i in result["correction_needed"]] == ["NOT_SAVED"] and DOC in result["correction_needed"][0]["detail"]      # the correction turn names the document


def test_s1_needs_human_with_every_clean_document_saved_passes_as_before(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output(status="needs_human")))]
    result = world.runner.run(request(world))
    assert result["status"] == "needs_human" and result["checks_passed"] is True and result["failed_checks"] == [] and result["correction_needed"] == []


def test_s1_a_blocked_output_keeps_its_own_outcome_and_a_withheld_document_is_not_counted(world):
    blocked = good_output(status="blocked")
    blocked["documents"][0].update(processing_status="needs_human", extraction_result_id=None)
    assert run_post_checks("tf-extraction", envelope(), blocked, world.store).passed is True            # EXTRACTION_BLOCKED stays the reason the case shows
    withheld = "33333333-0000-4000-8000-000000000003"
    env = extraction_envelope(REF, step_id_for("EXT"), [doc(DOC), doc(withheld, shields="flagged"), doc("44444444-0000-4000-8000-000000000004", malware="infected"), doc("55555555-0000-4000-8000-000000000005", layout="failed")])
    assert [d["document_id"] for d in env["documents"]] == [DOC]
    world.docs.saved.add((REF, DOC, "ext-1"))
    out = good_output(status="needs_human")
    out["documents"].append({**out["documents"][0], "document_id": withheld, "processing_status": "not_processed", "extraction_result_id": None})
    assert run_post_checks("tf-extraction", env, out, world.store).passed is True


# ---------------------------------------------------------------------------------------------- MCP approvals
def test_approval_requests_are_decided_by_the_deny_by_default_policy_and_logged(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    args = json.dumps({"presentation_ref": REF, "run_id": "r1"})
    world.gateway.responses = [sdk_response(output=[approval_request("apr_1", "place_hold", args)], rid="r_a"),
                               sdk_response(output=[message()], text=json.dumps(good_output()), rid="r_b")]
    out = world.runner.run(request(world))
    assert out["outcome"] == "proposal"
    second = world.gateway.calls[1]["items"]
    assert second == [{"type": "mcp_approval_response", "approval_request_id": "apr_1", "approve": False}]       # no approval policy for tf-extraction/place_hold
    log = world.sql.q("SELECT approval_request_id, tool_name, approved, reason, arguments_sha256 FROM tool_approval_log")[0]
    assert log[:3] == ("apr_1", "place_hold", 0) and "no approval policy" in log[3]
    assert log[4] == hashlib.sha256(json.dumps(json.loads(args), sort_keys=True).encode()).hexdigest()
    assert "tool_approval_decided" in types(world)
    assert "r1" not in json.dumps([e[3] for e in world.emitted])                                    # arguments themselves never go to the events


def test_more_than_five_approval_rounds_goes_to_manual_queue(world):
    reqs = [sdk_response(output=[approval_request(f"apr_{i}", "place_hold", json.dumps({"presentation_ref": REF}))]) for i in range(8)]
    world.gateway.responses = reqs
    out = world.runner.run(request(world))
    assert out["outcome"] == "manual_queue" and out["reason"] == "too many approval rounds" and len(world.gateway.calls) == 6          # first call + five approval rounds
    assert [e[1] for e in world.emitted][-1] == "agent_step_failed"


def test_shadow_mode_never_approves_an_action(world):
    class Store:
        def screening_run(self, rid): raise AssertionError("not consulted in shadow mode")
    d = decide_approval(Store(), "shadow", "tf-screening", REF, "place_hold", {"presentation_ref": REF, "run_id": "r1"})
    assert d.approve is False and "shadow" in d.reason
    assert decide_approval(Store(), "live", "tf-screening", REF, "place_hold", {"presentation_ref": "OTHER"}).approve is False


def test_place_hold_policy_reads_the_run_record_not_the_agent_claim(world):
    class Store:
        def screening_run(self, rid): return {"run_id": rid, "presentation_ref": REF, "results": [{"entity_ref": "E1", "result": "potential_match"}]}
        def hold_exists(self, ref): return False
    ok = decide_approval(Store(), "live", "tf-screening", REF, "place_hold", {"presentation_ref": REF, "run_id": "r1", "entity_refs": ["E1"]})
    assert ok.approve is True
    assert decide_approval(Store(), "live", "tf-screening", REF, "place_hold", {"presentation_ref": REF, "run_id": "r1", "entity_refs": ["E2"]}).approve is False


# ---------------------------------------------------------------------------------------------- failures are exceptions, never guesses
def test_a_response_that_did_not_complete_raises_for_the_retry_policy(world):
    world.gateway.responses = [sdk_response(output=[], status="incomplete", rid="r_x")]
    with pytest.raises(FoundryStepError) as e:
        world.runner.run(request(world))
    assert e.value.run_id == "r_x" and "incomplete" in str(e.value)


def test_output_that_is_not_json_raises(world):
    world.gateway.responses = [sdk_response(output=[message()], text="not json")]
    with pytest.raises(FoundryStepError):
        world.runner.run(request(world))


def test_failed_post_checks_are_reported_and_the_proposal_is_still_saved_for_the_record(world):
    # the agent says "saved" but docs-service has no such saved extraction: NOT_SAVED
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()))]
    out = world.runner.run(request(world))
    assert out["checks_passed"] is False and out["failed_checks"] == ["NOT_SAVED"]
    saved = json.loads(world.sql.q("SELECT post_checks_json FROM agent_proposal")[0][0])
    assert saved["passed"] is False and saved["failures"][0]["code"] == "NOT_SAVED"
    assert out["correction_needed"] == [{"code": "NOT_SAVED", "detail": DOC}]            # HP-2: the correction turn names the document the agent did not save

def test_output_that_breaks_the_strict_schema_or_names_another_case_fails_the_checks(world):
    store = world.store
    bad = good_output()
    bad.pop("documents")
    assert run_post_checks("tf-extraction", envelope(), bad, store).failures[0]["code"] == "SCHEMA"
    wrong = run_post_checks("tf-extraction", envelope(), good_output(presentation_ref="PRS-OTHER"), store)
    assert wrong.failures[0]["code"] == "WRONG_CASE"
    extra = good_output()
    extra["unexpected"] = 1
    assert run_post_checks("tf-extraction", envelope(), extra, store).failures[0]["code"] == "SCHEMA"


def test_output_cap_reached_is_flagged_with_the_agent_cap(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [sdk_response(output=[message()],     text=json.dumps(good_output()), usage=usage(o=36000))]
    out = world.runner.run(request(world))
    assert out["output_cap_reached"] is True


def with_reasoning(i=1000, o=500, reasoning=120):
    u = usage(i, o)
    u.output_tokens_details = SimpleNamespace(reasoning_tokens=reasoning)
    return u


USAGE_FIELDS = ("agent", "agent_version", "step_id", "response_id", "input_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "duration_ms", "status", "incomplete_reason")


def usage_lines(caplog):
    return [r for r in caplog.records if r.getMessage().startswith("agent_usage")]


def ticking(world, *seconds):
    ticks = iter(seconds)
    world.runner._call_clock = lambda: next(ticks)                                                 # the clock of the Foundry call: its first and last reading


def test_agent_usage_of_a_completed_step_carries_every_field_as_a_top_level_attribute_and_in_the_message(world, caplog):
    import logging

    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()), rid="resp_42", usage=with_reasoning(), agent_version="3")]
    ticking(world, 10.0, 10.25)
    with caplog.at_level(logging.INFO, logger="tfdemo.step"):
        world.runner.run(request(world))
    (line,) = usage_lines(caplog)
    got = {k: getattr(line, k, None) for k in USAGE_FIELDS}
    assert got == {"agent": "tf-extraction", "agent_version": "3", "step_id": "STEP-EXT-01", "response_id": "resp_42", "input_tokens": 1000, "output_tokens": 500, "reasoning_tokens": 120,
                   "total_tokens": 1500, "duration_ms": 250, "status": "completed", "incomplete_reason": None}
    assert (line.max_output_tokens, line.reasoning_effort, line.output_cap_reached, line.run_id) == (34000, "low", False, "resp_42")
    assert not hasattr(line, "fields")                                                             # a nested dict is not a valid attribute: the Azure Monitor exporter drops it
    text = line.getMessage()                                                                       # the Functions host path forwards the message only: the values are in it, as key=value
    assert text.startswith("agent_usage ") and all(f"{k}={v}" in text for k, v in (("agent", "tf-extraction"), ("response_id", "resp_42"), ("input_tokens", 1000), ("output_tokens", 500),
                                                                                  ("reasoning_tokens", 120), ("total_tokens", 1500), ("duration_ms", 250), ("status", "completed")))
    assert "incomplete_reason" not in text and DOC not in text and "input_text" not in text and "None" not in text      # absent values are left out; never a prompt or an output


def test_agent_usage_of_an_incomplete_response_is_logged_with_its_reason_before_the_step_fails(world, caplog):
    import logging

    resp = sdk_response(output=[], status="incomplete", rid="resp_inc", usage=with_reasoning(o=36000, reasoning=33000), agent_version="3")
    resp.incomplete_details = SimpleNamespace(reason="max_output_tokens")
    world.gateway.responses = [resp]
    ticking(world, 0.0, 120.5)
    with caplog.at_level(logging.INFO, logger="tfdemo.step"), pytest.raises(FoundryStepError):
        world.runner.run(request(world))
    (line,) = usage_lines(caplog)
    assert (line.status, line.incomplete_reason, line.response_id, line.output_tokens, line.reasoning_tokens, line.duration_ms, line.output_cap_reached) == ("incomplete", "max_output_tokens", "resp_inc", 36000, 33000, 120500, True)
    assert "incomplete_reason=max_output_tokens" in line.getMessage()


def test_agent_usage_of_a_failed_response_is_logged_without_invented_token_values(world, caplog):
    import logging

    world.gateway.responses = [sdk_response(output=[], status="failed", rid="resp_fail", usage=None)]
    with caplog.at_level(logging.INFO, logger="tfdemo.step"), pytest.raises(FoundryStepError):
        world.runner.run(request(world))
    (line,) = usage_lines(caplog)
    assert (line.status, line.response_id, line.agent, line.step_id) == ("failed", "resp_fail", "tf-extraction", "STEP-EXT-01")
    assert not any(hasattr(line, k) for k in ("input_tokens", "output_tokens", "reasoning_tokens", "total_tokens", "incomplete_reason")) and not {"input_tokens", "output_tokens", "reasoning_tokens", "total_tokens"} & {w.split("=")[0] for w in line.getMessage().split()}


def test_agent_usage_reads_the_final_response_of_the_stream_not_the_created_event(world, caplog):
    import logging

    world.docs.saved.add((REF, DOC, "ext-1"))
    created = SimpleNamespace(id="resp_s", usage=SimpleNamespace(input_tokens=1, output_tokens=1, total_tokens=2, output_tokens_details=SimpleNamespace(reasoning_tokens=1)))
    last = final(json.dumps(good_output()), rid="resp_s")
    last.usage = with_reasoning(i=7000, o=9000, reasoning=4000)
    client = StreamClient([[ev("response.created", response=created), ev("response.output_text.delta", delta="x"), ev("response.completed", response=last)]])
    world.gateway = streaming_gateway(client)
    with caplog.at_level(logging.INFO, logger="tfdemo.step"):
        runner_with(world, []).run(request(world))
    (line,) = usage_lines(caplog)
    assert (line.response_id, line.input_tokens, line.output_tokens, line.reasoning_tokens, line.total_tokens, line.agent_version, line.status) == ("resp_s", 7000, 9000, 4000, 16000, "3", "completed")


def test_agent_usage_of_a_streamed_incomplete_response_keeps_its_reason(world, caplog):
    import logging

    last = final(rid="resp_si", status="incomplete")
    last.incomplete_details = SimpleNamespace(reason="max_output_tokens")
    last.usage = with_reasoning(o=36000, reasoning=1)
    world.gateway = streaming_gateway(StreamClient([[ev("response.incomplete", response=last)]]))
    with caplog.at_level(logging.INFO, logger="tfdemo.step"), pytest.raises(FoundryStepError):
        runner_with(world, []).run(request(world))
    (line,) = usage_lines(caplog)
    assert (line.status, line.incomplete_reason, line.output_tokens, line.reasoning_tokens) == ("incomplete", "max_output_tokens", 36000, 1)


def test_delete_conversations_removes_them_in_each_agents_project_and_marks_them(world):
    world.store.save_conversation(REF, "STEP-EXT-01", "tf-extraction", "conv_a")
    world.store.save_conversation(REF, "STEP-EXA-01", "tf-examination", "conv_b")
    assert world.runner.delete_conversations(REF) == 2
    assert sorted(world.gateway.deleted) == [("examination", "conv_b"), ("extraction", "conv_a")] and world.store.conversations_of(REF) == []


# ---------------------------------------------------------------------------------------------- fail closed for what is not built yet
def sample(schema, overrides=None):
    """A minimal instance of a strict JSON schema (first enum value, empty arrays, zero, empty strings)."""
    t = schema.get("type")
    t = t[0] if isinstance(t, list) else t
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        return {k: sample(v) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        return []
    if t == "integer":
        return 0
    if t == "number":
        return 0.0
    if t == "boolean":
        return False
    return ""


def valid_output(world, agent, **override):
    out = sample(world.registry.get(agent).output_schema()["schema"])
    out.update(presentation_ref=REF, step_id="STEP-X-01", **override)
    return out


def test_checks_that_need_unbuilt_services_fail_closed_with_dependency_unavailable(world):
    env = {"presentation_ref": REF, "step_id": "STEP-X-01", "checklist": {"items": []}, "prechecks": {"results": []}}
    screening = valid_output(world, "tf-screening", screening_status=world.registry.get("tf-screening").output_schema()["schema"]["properties"]["screening_status"]["enum"][-1])
    screening["run"]["run_id"] = "RUN-1"                                          # a run id is what sends the check to the engine record (no run id is its own failed check, see test_screening_postcheck.py)
    cases = {
        "tf-examination": valid_output(world, "tf-examination"),
        "tf-sharia": valid_output(world, "tf-sharia"),
        "tf-screening": screening,
        "tf-supervisor": valid_output(world, "tf-supervisor"),
    }
    for agent, out in cases.items():
        checks = run_post_checks(agent, env, out, world.store)
        assert checks.passed is False, agent
        assert [f["code"] for f in checks.failures][-1] in ("DEPENDENCY_UNAVAILABLE", "SCHEMA"), (agent, checks.failures)
    exam = run_post_checks("tf-examination", env, cases["tf-examination"], world.store)
    assert exam.failures[0]["code"] == "DEPENDENCY_UNAVAILABLE" and "the case facts" in exam.failures[0]["detail"]


@pytest.mark.parametrize("result, submitted, hub_released, expected", [
    ("refused", True, False, []),                                                                                          # a refusal is not a release: the hub holds none
    ("refused", True, True, ["SUBMISSION_MISREPORTED"]),                                                                    # refusal reported, the hub released: the hub wins
    ("refused", False, True, ["SUBMISSION_MISREPORTED"]),
    ("accepted", True, True, []),
    ("accepted", True, False, ["SUBMISSION_MISREPORTED"]),                                                                  # submission reported, the hub holds none
    ("not_submitted", False, False, []),
])
def test_the_release_post_check_compares_the_reported_submission_with_the_hub_in_both_directions(world, result, submitted, hub_released, expected):
    env = {"presentation_ref": REF, "step_id": "STEP-X-01"}
    out = valid_output(world, "tf-release")
    out["submission"] = {"submitted": submitted, "submission_ref": None, "result": result, "refusal_reason_code": "OPEN_HOLD" if result == "refused" else None}
    store = SimpleNamespace(payment_submitted=lambda ref: hub_released and ref == REF, approved_case=lambda ref: {"charges_clause": None})
    checks = run_post_checks("tf-release", env, out, store)
    assert [f["code"] for f in checks.failures] == expected and checks.passed is (not expected)


@pytest.mark.parametrize("method, args", [("citation_checker", (REF, [])), ("sequence_check_result", (REF,)), ("conclusion_phrase_filter", ("x",)), ("customer_data_filter", ("x",)),
                                          ("screening_run", ("r",)), ("hold_exists", (REF,)), ("place_hold_failsafe", (REF, "r")), ("alert_exists", (REF, "r", "SANCTIONS")),
                                          ("goods_with_class", (REF, "dual_use")), ("core_banking_hold_status", (REF,)), ("approved_case", (REF,)), ("token_valid", ("t", REF)),
                                          ("fee_quote", ("q",)), ("payment_submitted", (REF,))])
def test_store_methods_with_no_backing_service_raise_instead_of_answering(world, method, args):
    """A store built without the case facts (a unit test of the extraction path) answers none of the other systems' questions: it raises, so a check fails closed."""
    with pytest.raises(DependencyNotBuilt) as e:
        getattr(world.store, method)(*args)
    assert e.value.task == "the case facts"


def test_the_store_implements_every_method_the_pack_imports(world):
    pack = ["agent_enabled", "registry_entry", "open_lease", "close_lease", "conversation_for", "save_conversation", "conversations_of", "mark_conversation_deleted", "log_approval", "save_proposal",
            "extraction_saved", "run_field_rules", "citation_checker", "tipping_off_filter", "sequence_check_result", "conclusion_phrase_filter", "screening_run", "hold_exists",
            "place_hold_failsafe", "alert_exists", "goods_with_class", "approved_case", "token_valid", "core_banking_hold_status", "fee_quote", "payment_submitted", "customer_data_filter"]
    assert [m for m in pack if not callable(getattr(world.store, m, None))] == []


def test_the_tipping_off_filter_is_the_shared_multilingual_filter(world):
    assert world.store.tipping_off_filter("the account is under investigation") is True
    assert world.store.tipping_off_filter("the invoice total differs from the credit amount") is False


# ---------------------------------------------------------------------------------------------- envelope and Foundry gateway
def test_envelope_takes_only_processable_documents_from_stored_data():
    docs = [doc("a"), doc("b", malware="infected"), doc("c", shields="flagged"), doc("d", layout="failed")]
    assert [d["document_id"] for d in processable(docs)] == ["a"]
    assert extraction_envelope(REF, "STEP-EXT-01", docs)["documents"] == [{"document_id": "a", "declared_type": "commercial_invoice"}]
    with pytest.raises(ValueError):
        extraction_envelope(REF, "STEP-EXT-01", [doc("b", malware="infected")])
    assert step_id_for("EXT", 2) == "STEP-EXT-02"


def test_the_gateway_uses_the_agents_own_project_and_wraps_failures():
    created = []

    class Conversations:
        def create(self): return SimpleNamespace(id="c1")
        def delete(self, cid): raise RuntimeError("nope")

    class Responses:
        def create(self, **kw):
            err = RuntimeError("masked tool error")
            err.status_code = 400
            raise err

    def factory(endpoint):
        created.append(endpoint)
        return SimpleNamespace(conversations=Conversations(), responses=Responses())

    gw = ProjectFoundryGateway({"extraction": "https://p-ext.invalid"}, client_id="cid", client_factory=factory)
    assert gw.create_conversation("extraction") == "c1" and created == ["https://p-ext.invalid"]
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c1", [], {})
    assert e.value.status == 400 and "HTTP 400" in str(e.value)
    with pytest.raises(FoundryStepError):
        gw.create_conversation("sharia")                                                       # no endpoint configured for that agent
    with pytest.raises(FoundryStepError):
        gw.delete_conversation("extraction", "c1")


def test_registry_and_schema_copies_equal_the_p08_build_output():
    from pathlib import Path
    import json as j

    here = Path(__file__).resolve().parents[1]
    out = here.parent / "agents" / "build" / "out"
    manifest = j.loads((out / "manifest.json").read_text(encoding="utf-8"))
    for agent in manifest["agents"]:
        src = (out / "agents" / agent["name"] / "output.schema.json").read_bytes().replace(b"\r\n", b"\n")
        copy = (here / "runtime" / "schemas" / f"{agent['name']}.output.schema.json").read_bytes().replace(b"\r\n", b"\n")
        assert src == copy and hashlib.sha256(j.dumps(j.loads(src), sort_keys=True).encode("utf-8")).hexdigest() == agent["output_schema_sha256"]      # the manifest hashes the sorted-key JSON
    from runtime.registry import AgentRegistry

    reg = AgentRegistry.load()
    ext = reg.get("extraction")
    assert (ext.name, ext.short, ext.max_output_tokens, ext.reasoning_effort) == ("tf-extraction", "extraction", 34000, "low") and reg.get("tf-extraction") is ext
    assert reg.shorts() == ["examination", "extraction", "release", "screening", "sharia", "supervisor"]

# ---------------------------------------------------------------------------------------------- 429: ONE back-off path, same conversation (RC-2) and Foundry error causes (GS3-05)
def rate_limited(retry_after=None):
    return FoundryStepError("Foundry call failed (RateLimitError, HTTP 429, rate_limit_exceeded)", status=429, code="rate_limit_exceeded", detail="Too many tokens", retry_after=retry_after)


class SimTime:
    """Simulated monotonic time: it advances by every sleep (and by ``advance``, for a slow call)."""

    def __init__(self, on_sleep=None) -> None:
        self.sleeps: list[float] = []
        self.extra = 0.0
        self.on_sleep = on_sleep

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if self.on_sleep:
            self.on_sleep(len(self.sleeps))

    def monotonic(self) -> float:
        return sum(self.sleeps) + self.extra


def runner_with(world, sleeps, *, rand=lambda: 0.0, **kw):
    """A step runner with simulated time. ``sleeps`` is a list (or a :class:`SimTime`) that records every wait; ``rand`` is the jitter source (0.0 = the low end of every jitter)."""
    from runtime.invoke_agent import AgentStepRunner as Runner

    clock = sleeps if isinstance(sleeps, SimTime) else None
    sleep = clock.sleep if clock else sleeps.append
    mono = clock.monotonic if clock else (lambda: sum(sleeps))
    return Runner(world.store, world.gateway, world.registry, world.runner._emit, sleep=sleep, monotonic=mono, rand=rand, **kw)


def test_a_429_backs_off_honouring_retry_after_and_retries_in_the_same_conversation(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [rate_limited(retry_after=17), rate_limited(), sdk_response(output=[message()], text=json.dumps(good_output()))]
    sleeps: list[float] = []
    out = runner_with(world, sleeps).run(request(world))
    assert out["outcome"] == "proposal" and out["rate_limit_retries"] == 2
    assert sleeps == [17.0, 5.0]                                                                 # retry-after (17 s) wins over the jittered 2.5 s; then 5 s * 2 * 0.5 (jitter low end)
    assert world.gateway.conversations == ["conv_1"]                                             # NO new conversation per 429
    assert [c["conversation"] for c in world.gateway.calls] == ["conv_1", "conv_1", "conv_1"]
    assert world.gateway.deleted == []                                                           # nothing is dropped while the step still runs
    assert world.store.conversations_of(REF) == ["conv_1"]
    items = [c["items"] for c in world.gateway.calls]
    assert items[0] == items[1] == items[2]                                                      # the same input is sent again
    done = [e for e in world.emitted if e[1] == "agent_step_completed"][0]
    assert done[3]["rate_limit_retries"] == 2


def test_retry_after_is_honoured_in_full_and_the_jitter_only_adds_to_it(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [rate_limited(retry_after=40), sdk_response(output=[message()], text=json.dumps(good_output()))]
    sleeps: list[float] = []
    runner_with(world, sleeps, rand=lambda: 1.0, rate_limit_cap_s=10).run(request(world))
    assert sleeps == [44.0]                                                                      # 40 s * (1 + 0.1 * 1.0): above the 10 s exponential cap, because the server asked for it


def test_the_exponential_back_off_is_jittered_between_half_and_full_and_capped(world):
    world.gateway.responses = [rate_limited() for _ in range(5)]
    low: list[float] = []
    with pytest.raises(FoundryStepError):
        runner_with(world, low, rand=lambda: 0.0, max_rate_limit_retries=4, rate_limit_cap_s=12, rate_limit_budget_s=500).run(request(world))
    assert low == [2.5, 5.0, 6.0, 6.0]                                                           # 50 % of 5, 10, then the 12 s cap (6, 6)
    world.gateway.responses = [rate_limited() for _ in range(5)]
    high: list[float] = []
    with pytest.raises(FoundryStepError):
        runner_with(world, high, rand=lambda: 1.0, max_rate_limit_retries=4, rate_limit_cap_s=12, rate_limit_budget_s=500).run(request(world, envelope=extraction_envelope(REF, "STEP-EXT-02", [doc(DOC)])))
    assert high == [5.0, 10.0, 12.0, 12.0]


def test_a_429_in_a_later_approval_round_repeats_that_round_in_the_same_conversation(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    args = json.dumps({"presentation_ref": REF, "run_id": "r1"})
    world.gateway.responses = [sdk_response(output=[approval_request("apr_1", "place_hold", args)]), rate_limited(), sdk_response(output=[message()], text=json.dumps(good_output()))]
    sleeps: list[float] = []
    assert runner_with(world, sleeps).run(request(world))["outcome"] == "proposal"
    approval = [{"type": "mcp_approval_response", "approval_request_id": "apr_1", "approve": False}]
    assert [c["conversation"] for c in world.gateway.calls] == ["conv_1"] * 3 and world.gateway.conversations == ["conv_1"]
    assert world.gateway.calls[1]["items"] == approval and world.gateway.calls[2]["items"] == approval         # the refused round is repeated, not the whole step
    assert world.sql.q("SELECT COUNT(*) FROM tool_approval_log") == [(1,)]                                      # decided and logged once


def test_the_429_retries_are_bounded_and_the_give_up_is_one_terminal_failure_with_its_cause(world):
    from runtime.errors import RATE_LIMIT_EXHAUSTED, StepThrottled

    world.gateway.responses = [rate_limited() for _ in range(3)]
    sleeps: list[float] = []
    with pytest.raises(StepThrottled) as e:
        runner_with(world, sleeps, max_rate_limit_retries=2).run(request(world))
    assert e.value.status == 429 and e.value.reason_code == RATE_LIMIT_EXHAUSTED and len(world.gateway.calls) == 3 and sleeps == [2.5, 5.0]
    failed = [x for x in world.emitted if x[1] == "agent_step_failed"][0][3]
    assert failed["http_status"] == 429 and failed["error_code"] == "rate_limit_exceeded" and failed["error_detail"] == "Too many tokens" and failed["rate_limit_retries"] == 2
    assert failed["throttle"] == RATE_LIMIT_EXHAUSTED
    assert world.gateway.deleted == [("extraction", "conv_1")]                                    # gave up: the conversation is dropped once, so a manual resume starts fresh
    assert world.store.conversation_for(REF, "STEP-EXT-01", "tf-extraction") is None
    assert world.sql.q("SELECT closed_at IS NOT NULL FROM step_lease") == [(1,)]


def test_the_total_time_budget_counts_calls_and_waits_and_a_retry_after_that_does_not_fit_ends_the_step_at_once(world):
    from runtime.errors import StepThrottled

    world.gateway.responses = [rate_limited(retry_after=500)]
    sleeps: list[float] = []
    with pytest.raises(StepThrottled):
        runner_with(world, sleeps, max_rate_limit_retries=5, rate_limit_cap_s=60, rate_limit_budget_s=100).run(request(world))
    assert sleeps == [] and len(world.gateway.calls) == 1                                          # 500 s asked for, 100 s of budget: no pointless sleep, no further call

    clock = SimTime()
    world.sql.raw.execute("DELETE FROM step_lease")
    world.gateway.calls.clear()
    world.gateway.responses = [rate_limited(retry_after=30) for _ in range(6)]
    with pytest.raises(StepThrottled) as e:
        runner_with(world, clock, max_rate_limit_retries=10, rate_limit_budget_s=100).run(request(world, envelope=extraction_envelope(REF, "STEP-EXT-02", [doc(DOC)])))
    assert clock.sleeps == [30.0, 30.0, 30.0] and len(world.gateway.calls) == 4                    # 90 s waited, the 4th 429 leaves 10 s: the next 30 s wait does not fit
    assert sum(clock.sleeps) <= 100 and e.value.retries == 3


def test_a_slow_call_between_two_429s_uses_the_same_time_budget(world):
    from runtime.errors import StepThrottled

    clock = SimTime()

    class Slow(support.FakeGateway):
        def create_response(self, *a, **k):
            clock.extra += 70                                                                          # every refused call took 70 s (GS3-04: 61 to 69 s)
            return super().create_response(*a, **k)

    world.gateway = Slow([rate_limited() for _ in range(5)])
    with pytest.raises(StepThrottled):
        runner_with(world, clock, max_rate_limit_retries=10, rate_limit_budget_s=100).run(request(world))
    assert clock.sleeps == [2.5, 5.0] and len(world.gateway.calls) == 3                                # 1st 429 opens the budget at t=70; the 3rd, 145 s later, finds it used up


# ---------------------------------------------------------------------------------------------- no retry multiplication: a give-up is data, not an exception Durable would retry
def activities_with(world, runner):
    from tf_workflow.activities.handlers import WorkflowActivities

    napped: list[float] = []
    return WorkflowActivities(runner, world.docs, world.repo, sleep=napped.append), napped


def test_a_429_give_up_of_the_extraction_step_is_manual_queue_data_so_durable_has_nothing_to_retry(world):
    from runtime.errors import RATE_LIMIT_EXHAUSTED

    world.gateway.responses = [rate_limited(retry_after=1) for _ in range(20)]
    sleeps: list[float] = []
    acts, napped = activities_with(world, runner_with(world, sleeps, max_rate_limit_retries=3))
    out = acts.run_agent_step(request(world))                                                          # returns, does not raise: Durable's RetryOptions never sees a failure
    assert out["outcome"] == "manual_queue" and out["reason"] == RATE_LIMIT_EXHAUSTED and out["error_code"] == "rate_limit_exceeded" and out["http_status"] == 429
    assert len(world.gateway.calls) == 4 and len(sleeps) == 3 and napped == []                         # 1 call + 3 retries, ONCE: not 3 attempts x 4
    assert len(world.gateway.conversations) == 1


def test_a_429_give_up_of_a_fan_out_step_is_a_failure_at_once_without_the_three_guarded_attempts(world):
    world.gateway.responses = [rate_limited(retry_after=1) for _ in range(20)]
    sleeps: list[float] = []
    acts, napped = activities_with(world, runner_with(world, sleeps, max_rate_limit_retries=3))
    out = acts.run_agent_step_guarded(request(world))
    assert out["outcome"] == "failed" and out["error"] == "StepThrottled" and out["error_code"] == "MODEL_RATE_LIMITED" and out["error_detail"] == "Too many tokens"
    assert len(world.gateway.calls) == 4 and napped == []                                              # no guarded back-off of 2 s and 6 s, no second and third pass


def test_other_failures_of_a_fan_out_step_still_get_the_three_guarded_attempts(world):
    world.gateway.responses = [FoundryStepError("Foundry call failed (HTTP 500)", status=500) for _ in range(5)]
    acts, napped = activities_with(world, runner_with(world, []))
    out = acts.run_agent_step_guarded(request(world))
    assert out["outcome"] == "failed" and len(world.gateway.calls) == 3 and napped == [2.0, 6.0]


def test_other_failures_of_the_extraction_step_still_raise_for_durable_to_retry(world):
    world.gateway.responses = [FoundryStepError("Foundry call failed (HTTP 500)", status=500)]
    acts, _ = activities_with(world, runner_with(world, []))
    with pytest.raises(FoundryStepError):
        acts.run_agent_step(request(world))


def test_the_gateway_leaves_the_429_retry_to_the_runner_by_turning_the_sdk_retries_off():
    seen = {}

    class Client:
        conversations = SimpleNamespace(create=lambda: SimpleNamespace(id="c0"))

        def with_options(self, **kw):
            seen.update(kw)
            return SimpleNamespace(conversations=SimpleNamespace(create=lambda: SimpleNamespace(id="c1")))

    gw = ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: Client())
    assert gw.create_conversation("extraction") == "c1" and seen == {"max_retries": 0}
    seen.clear()
    ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: Client(), sdk_max_retries=None).create_conversation("extraction")
    assert seen == {}


# ---------------------------------------------------------------------------------------------- concurrency cap per model deployment (TF_AGENT_STEP_MAX_CONCURRENCY)
def occupy(world, ref, *, agent="tf-extraction", minutes=45):
    world.store.open_lease(ref, "STEP-EXT-01", agent, "1", "live", pins={}, minutes=minutes)


def test_a_step_waits_for_a_slot_while_the_cap_is_reached_and_runs_when_one_is_freed(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    occupy(world, "PRS-0A")
    occupy(world, "PRS-0B")                                                                             # cap 2: both slots busy (they sort before PRS-1 on the equal lease time)
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()))]
    freed = []

    def free(n):
        if n == 2:                                                                                      # the second poll: the first step finished
            world.store.close_lease("PRS-0A", "STEP-EXT-01", "tf-extraction")
            freed.append(n)

    clock = SimTime(on_sleep=free)
    out = runner_with(world, clock, max_concurrency=2, slot_poll_s=3.0).run(request(world))
    assert out["outcome"] == "proposal" and freed == [2]
    assert clock.sleeps == [1.5, 1.5]                                                                   # slot_poll_s * (0.5 + rand 0.0)
    assert len(world.gateway.calls) == 1 and world.gateway.calls[0]["items"][0]["role"] == "user"       # the model is called only after the slot is held


def test_a_step_does_not_wait_below_the_cap_and_other_deployments_do_not_count(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    occupy(world, "PRS-0A")                                                                             # one extraction step in flight: cap 2 leaves a slot
    occupy(world, "PRS-0B", agent="tf-examination")                                                     # tf-examination runs on gpt-51-exam: another quota, not counted
    occupy(world, "PRS-0C", agent="tf-sharia")                                                          # tf-sharia shares gpt-51-general with tf-extraction: counted (2 busy + this step = 3 <= cap 3)
    assert world.registry.get("tf-extraction").deployment == "gpt-51-general" and world.registry.get("tf-examination").deployment == "gpt-51-exam"
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()))]
    clock = SimTime()
    runner_with(world, clock, max_concurrency=3).run(request(world))
    assert clock.sleeps == []


def test_the_cap_is_shared_by_every_agent_on_the_same_deployment(world):
    from runtime.errors import SLOT_WAIT_EXHAUSTED, StepThrottled

    sharia = world.registry.get("tf-sharia")
    assert sharia.deployment == world.registry.get("tf-extraction").deployment
    occupy(world, "PRS-0A", agent="tf-sharia")
    occupy(world, "PRS-0B", agent="tf-screening")
    clock = SimTime()
    with pytest.raises(StepThrottled) as e:
        runner_with(world, clock, max_concurrency=2, slot_wait_s=20.0, slot_poll_s=4.0).run(request(world))
    assert e.value.reason_code == SLOT_WAIT_EXHAUSTED and world.gateway.calls == [] and world.gateway.conversations == []
    assert sum(clock.sleeps) == 20.0
    failed = [x for x in world.emitted if x[1] == "agent_step_failed"][0][3]
    assert failed["throttle"] == SLOT_WAIT_EXHAUSTED
    mine = world.sql.q("SELECT closed_at IS NOT NULL FROM step_lease WHERE presentation_ref = ?", (REF,))
    assert mine == [(1,)]                                                                               # the waiting step's lease is closed again: it never held a slot


def test_a_slot_timeout_is_manual_queue_data_for_the_extraction_step(world):
    from runtime.errors import SLOT_WAIT_EXHAUSTED

    occupy(world, "PRS-0A")
    acts, napped = activities_with(world, runner_with(world, SimTime(), max_concurrency=1, slot_wait_s=5.0))
    out = acts.run_agent_step(request(world))
    assert out["outcome"] == "manual_queue" and out["reason"] == SLOT_WAIT_EXHAUSTED and napped == []


def test_an_expired_lease_of_a_crashed_step_does_not_hold_a_slot_and_a_zero_cap_disables_the_limit(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    occupy(world, "PRS-0A", minutes=-1)                                                                 # a crashed activity's lease, expired a minute ago
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()))]
    clock = SimTime()
    assert runner_with(world, clock, max_concurrency=1).run(request(world))["outcome"] == "proposal" and clock.sleeps == []
    world.sql.raw.execute("DELETE FROM step_lease")
    occupy(world, "PRS-0A")
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()))]
    assert runner_with(world, clock, max_concurrency=0).run(request(world))["outcome"] == "proposal" and clock.sleeps == []


def test_the_concurrency_and_budget_settings_come_from_the_environment():
    from tf_workflow.config import WorkflowConfig
    from tfdemo_common.config import ConfigError

    from test_container import ENV

    base = dict(ENV)
    cfg = WorkflowConfig.from_env(base)
    assert (cfg.agent_step_max_concurrency, cfg.agent_step_rate_limit_budget_s, cfg.agent_step_slot_wait_s) == (2, 180, 180)
    cfg = WorkflowConfig.from_env({**base, "TF_AGENT_STEP_MAX_CONCURRENCY": "1", "TF_AGENT_STEP_RATE_LIMIT_BUDGET_S": "240", "TF_AGENT_STEP_SLOT_WAIT_S": "60"})
    assert (cfg.agent_step_max_concurrency, cfg.agent_step_rate_limit_budget_s, cfg.agent_step_slot_wait_s) == (1, 240, 60)
    with pytest.raises(ConfigError):
        WorkflowConfig.from_env({**base, "TF_AGENT_STEP_MAX_CONCURRENCY": "99"})

def test_other_errors_are_not_retried_and_carry_code_and_detail(world):
    world.gateway.responses = [FoundryStepError("Foundry call failed (PermissionDeniedError, HTTP 403, AgentIdentityDisabled)", status=403, code="AgentIdentityDisabled", detail="This agent's identity is disabled")]
    sleeps: list[float] = []
    with pytest.raises(FoundryStepError):
        runner_with(world, sleeps).run(request(world))
    assert sleeps == [] and len(world.gateway.calls) == 1
    failed = [x for x in world.emitted if x[1] == "agent_step_failed"][0][3]
    assert failed["error_code"] == "AgentIdentityDisabled" and failed["http_status"] == 403 and "disabled" in failed["error_detail"]
    journal = world.sql.q("SELECT detail_json FROM workflow_event WHERE event_type = 'agent_step_failed'")
    assert "AgentIdentityDisabled" in journal[0][0]


def test_the_gateway_keeps_the_foundry_error_code_message_and_retry_after():
    class Err(Exception):
        status_code = 429
        body = {"error": {"code": "rate_limit_exceeded", "message": "Requests to the Responses_Create Operation have exceeded token rate limit.\nTry later"}}
        response = SimpleNamespace(headers={"retry-after": "23"})

    class Responses:
        def create(self, **kw):
            raise Err("429")

    gw = ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: SimpleNamespace(responses=Responses()))
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c1", [], {})
    exc = e.value
    assert exc.status == 429 and exc.code == "rate_limit_exceeded" and exc.retry_after == 23.0 and exc.detail.startswith("Requests to the Responses_Create") and "\n" not in exc.detail
    assert "rate_limit_exceeded" in str(exc) and "HTTP 429" in str(exc)

    class Disabled(Exception):
        status_code = 403
        code = "AgentIdentityDisabled"
        message = "This agent's identity is disabled in Entra ID" + "x" * 400
        body = None

    class R2:
        def create(self, **kw):
            raise Disabled()

    gw = ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: SimpleNamespace(responses=R2()))
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c1", [], {})
    assert e.value.code == "AgentIdentityDisabled" and len(e.value.detail) == 200 and e.value.retry_after is None


# ---------------------------------------------------------------------------------------------- RJ-9: the Responses call is streamed (a request idle for ~4 minutes is cut on the network path)
class FakeStream:
    """What ``responses.create(stream=True)`` returns: an iterator of events (an event may be an exception to raise at that point) with ``close``."""

    def __init__(self, events):
        self.events, self.closed = list(events), False

    def __iter__(self):
        for e in self.events:
            if isinstance(e, Exception):
                raise e
            yield e

    def close(self):
        self.closed = True


def ev(kind, **kw):
    return SimpleNamespace(type=kind, **kw)


class StreamClient:
    """A fake OpenAI client. ``script`` pops one item per ``responses.create``: a list of events (streamed), a plain response (when ``stream`` is not asked for), or an exception."""

    def __init__(self, script):
        self.script, self.calls, self.streams = list(script), [], []
        self.conversations = SimpleNamespace(create=lambda: SimpleNamespace(id="conv_s"), delete=lambda cid: None)
        self.responses = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        nxt = self.script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        if not kw.get("stream"):
            return nxt
        stream = FakeStream(nxt)
        self.streams.append(stream)
        return stream


def streaming_gateway(client):
    return ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: client)


def final(text="{}", rid="resp_s1", status="completed", error=None):
    resp = sdk_response(output=[message()], text=text, rid=rid, status=status, usage=usage(), agent_version="3")
    resp.error = error
    return resp


def test_a_streamed_call_returns_the_final_response_object_a_plain_call_returns():
    resp = final()
    client = StreamClient([[ev("response.created", response=SimpleNamespace(id="resp_s1")), ev("response.output_item.done", item=SimpleNamespace(type="mcp_call")),
                            ev("response.output_text.delta", delta="x"), ev("response.completed", response=resp)]])
    got = streaming_gateway(client).create_response("extraction", "conv_s", [{"role": "user"}], {"agent_reference": {"name": "tf-extraction", "type": "agent_reference"}})
    assert got is resp                                                                           # the same object, the same fields: id, output, status, output_text, usage, agent
    assert (got.id, got.status, got.output_text, got.agent.version, got.usage.output_tokens) == ("resp_s1", "completed", "{}", "3", 500)
    sent = dict(client.calls[0])
    timeout = sent.pop("timeout")                                                                # the read timeout equals the stream deadline (SC-10), not the SDK's 600 s
    assert getattr(timeout, "read", timeout) == 480.0
    assert sent == {"conversation": "conv_s", "input": [{"role": "user"}], "extra_body": {"agent_reference": {"name": "tf-extraction", "type": "agent_reference"}}, "stream": True}      # no cap unless asked
    assert client.streams[0].closed is True                                                      # the connection is released
    plain = StreamClient([resp])                                                                 # the non-streamed call of before returns that very object too
    assert plain.responses.create(conversation="c", input=[], extra_body={}) is got


def test_a_step_runs_through_a_streamed_call_with_the_same_outcome_ids_usage_and_agent_version(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    client = StreamClient([[ev("response.completed", response=final(json.dumps(good_output()), rid="resp_42"))]])
    world.gateway = streaming_gateway(client)
    out = runner_with(world, []).run(request(world))
    assert out["outcome"] == "proposal" and out["checks_passed"] is True and out["run_id"] == "resp_42"
    row = world.sql.q("SELECT agent_version, input_tokens, output_tokens FROM agent_proposal")[0]
    assert row == ("3", 1000, 500)
    assert client.calls[0]["stream"] is True and client.calls[0]["conversation"] == "conv_s"


def test_a_streamed_incomplete_or_failed_response_is_returned_so_the_runner_decides_as_before(world):
    for kind, status in (("response.incomplete", "incomplete"), ("response.failed", "failed")):
        client = StreamClient([[ev(kind, response=final(rid="resp_x", status=status))]])
        world.gateway = streaming_gateway(client)
        with pytest.raises(FoundryStepError) as e:
            runner_with(world, []).run(request(world, envelope=extraction_envelope(REF, f"STEP-EXT-0{1 if status == 'failed' else 2}", [doc(DOC)])))
        assert f"response status {status}" in str(e.value) and e.value.run_id == "resp_x"
        assert e.value.status is None                                                           # not a 429: not retried inside the call


def test_an_http_429_before_the_stream_starts_keeps_its_retry_after_and_is_retried_in_the_same_conversation(world):
    world.docs.saved.add((REF, DOC, "ext-1"))

    class Err(Exception):
        status_code = 429
        body = {"error": {"code": "rate_limit_exceeded", "message": "Too many tokens"}}
        response = SimpleNamespace(headers={"retry-after": "17"})

    client = StreamClient([Err("429"), [ev("response.completed", response=final(json.dumps(good_output())))]])
    world.gateway = streaming_gateway(client)
    sleeps: list[float] = []
    out = runner_with(world, sleeps).run(request(world))
    assert out["outcome"] == "proposal" and out["rate_limit_retries"] == 1 and sleeps == [17.0]
    assert [c["conversation"] for c in client.calls] == ["conv_s", "conv_s"]


def test_a_429_that_arrives_inside_the_stream_takes_the_same_single_429_path(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    limited = SimpleNamespace(code="rate_limit_exceeded", message="Requests have exceeded token rate limit.\nTry later")
    client = StreamClient([[ev("response.failed", response=final(rid="resp_429", status="failed", error=limited))],
                           [ev("error", code="rate_limit_exceeded", message="again")],
                           [ev("response.completed", response=final(json.dumps(good_output())))]])
    world.gateway = streaming_gateway(client)
    sleeps: list[float] = []
    out = runner_with(world, sleeps).run(request(world))
    assert out["outcome"] == "proposal" and out["rate_limit_retries"] == 2 and sleeps == [2.5, 5.0]         # the runner's jittered back-off (no Retry-After in a stream), same conversation
    assert [c["conversation"] for c in client.calls] == ["conv_s"] * 3
    gw = streaming_gateway(StreamClient([[ev("response.failed", response=final(rid="resp_429", status="failed", error=limited))]]))
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {})
    assert e.value.status == 429 and e.value.code == "rate_limit_exceeded" and e.value.run_id == "resp_429" and "\n" not in e.value.detail


def test_a_stream_error_event_is_a_foundry_step_error_with_the_code_and_the_response_id():
    gw = streaming_gateway(StreamClient([[ev("response.created", response=SimpleNamespace(id="resp_e")), ev("error", code="server_error", message="boom")]]))
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {})
    assert e.value.code == "server_error" and e.value.detail == "boom" and e.value.status is None and e.value.run_id == "resp_e"


def test_an_interrupted_stream_is_a_retryable_connection_error_and_the_guarded_step_retries_it(world):
    from runtime.errors import StepThrottled

    class APIConnectionError(Exception):
        pass

    world.docs.saved.add((REF, DOC, "ext-1"))
    client = StreamClient([[ev("response.created", response=SimpleNamespace(id="resp_cut")), APIConnectionError("Connection error.")],      # cut mid-stream
                           [ev("response.created", response=SimpleNamespace(id="resp_cut2"))],                                               # closed without a terminal event
                           [ev("response.completed", response=final(json.dumps(good_output()), rid="resp_ok"))]])
    world.gateway = streaming_gateway(client)
    gw_err = None
    try:
        streaming_gateway(StreamClient([[APIConnectionError("Connection error.")]])).create_response("extraction", "c", [], {})
    except FoundryStepError as exc:
        gw_err = exc
    assert gw_err is not None and not isinstance(gw_err, StepThrottled) and gw_err.status is None and "APIConnectionError" in str(gw_err) and "while streaming" in str(gw_err)
    from tf_workflow.activities.handlers import WorkflowActivities

    napped: list[float] = []
    acts = WorkflowActivities(runner_with(world, []), world.docs, world.repo, SimpleNamespace(proposal_summary=lambda agent, ref: {}), sleep=napped.append)
    out = acts.run_agent_step_guarded(request(world))
    assert out["outcome"] == "proposal" and out["run_id"] == "resp_ok" and napped == [2.0, 6.0]                         # two failed attempts, the third ran
    assert [c["conversation"] for c in client.calls] == ["conv_s"] * 3 and all(s.closed for s in client.streams)
    ended = streaming_gateway(StreamClient([[ev("response.created", response=SimpleNamespace(id="resp_cut2"))]]))
    with pytest.raises(FoundryStepError) as e:
        ended.create_response("extraction", "c", [], {})
    assert "without a terminal event" in str(e.value) and e.value.run_id == "resp_cut2"


def test_the_installed_openai_sdk_streams_the_agent_reference_call_and_yields_the_final_response_object():
    """Real SDK, fake network: ``responses.create(stream=True, extra_body={agent_reference})`` posts ``stream: true`` plus the agent reference and parses the SSE events into typed events whose
    terminal ``response.completed`` carries the same ``Response`` type a non-streamed call returns."""
    import httpx2
    import openai

    seen = {}
    body = {"id": "resp_sdk", "object": "response", "created_at": 1.0, "model": "gpt-51-general", "status": "completed", "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "output": [{"id": "msg_1", "type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "{\"a\": 1}", "annotations": []}]}],
            "usage": {"input_tokens": 5, "output_tokens": 7, "total_tokens": 12, "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
            "agent": {"name": "tf-extraction", "type": "agent_id", "version": "3"}}
    created = dict(body, status="in_progress", output=[], usage=None)

    def sse(kind, n, **data):
        return f"event: {kind}\ndata: {json.dumps({'type': kind, 'sequence_number': n, **data})}\n\n"

    def handler(request):
        seen["body"] = json.loads(request.content)
        text = sse("response.created", 0, response=created) + sse("response.output_text.delta", 1, item_id="msg_1", output_index=0, content_index=0, delta="{", logprobs=[]) + sse("response.completed", 2, response=body)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=text.encode())

    client = openai.OpenAI(api_key="k", base_url="https://p.invalid/openai/v1", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)), max_retries=0)
    gw = streaming_gateway(client)
    ref = {"agent_reference": {"name": "tf-extraction", "type": "agent_reference", "version": "3"}}
    got = gw.create_response("extraction", "conv_1", [{"role": "user", "content": [{"type": "input_text", "text": "{}"}]}], ref)
    assert seen["body"]["stream"] is True and seen["body"]["conversation"] == "conv_1" and seen["body"]["agent_reference"] == ref["agent_reference"]
    assert type(got).__name__ == "Response" and (got.id, got.status, got.output_text, got.usage.output_tokens) == ("resp_sdk", "completed", '{"a": 1}', 7)
    assert [o.type for o in got.output] == ["message"] and got.agent["version"] == "3"                    # the agent block is an extra field, a plain dict, exactly as in a non-streamed Response


def test_the_http_client_keeps_idle_connections_alive_with_tcp_keepalive_options():
    import socket

    options = ProjectFoundryGateway.keepalive_socket_options()
    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1) in options
    for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 30), ("TCP_KEEPCNT", 4)):
        if hasattr(socket, name):
            assert (socket.IPPROTO_TCP, getattr(socket, name), value) in options
    kwargs = ProjectFoundryGateway._http_client_kwargs()
    import httpx2

    assert set(kwargs) == {"http_client"} and isinstance(kwargs["http_client"], httpx2.Client)


def test_a_failed_attempt_logs_agent_step_failed_with_agent_attempt_type_and_message_but_no_payload(world, caplog):
    import logging

    world.gateway.responses = [FoundryStepError("Foundry call failed (APIConnectionError): Connection error.") for _ in range(3)]
    acts, _ = activities_with(world, runner_with(world, []))
    with caplog.at_level(logging.WARNING, logger="tfdemo.step"):
        out = acts.run_agent_step_guarded(request(world))
    assert out["outcome"] == "failed"
    logged = [r for r in caplog.records if r.getMessage() == "agent_step_failed"]
    assert [r.fields["attempt"] for r in logged] == [1, 2, 3]
    first = logged[0].fields
    assert first["agent"] == "tf-extraction" and first["error"] == "FoundryStepError" and "Connection error" in first["error_message"] and first["step_id"] == "STEP-EXT-01"
    assert DOC not in json.dumps(first, default=str) and "input_text" not in json.dumps(first, default=str)     # identifiers of the step only: no envelope, prompt or output


def test_the_extraction_step_logs_agent_step_failed_without_an_attempt_number(world, caplog):
    import logging

    world.gateway.responses = [FoundryStepError("Foundry call failed (HTTP 500)", status=500)]
    with caplog.at_level(logging.WARNING, logger="tfdemo.step"), pytest.raises(FoundryStepError):
        runner_with(world, []).run(request(world))
    fields = [r.fields for r in caplog.records if r.getMessage() == "agent_step_failed"][0]
    assert fields["attempt"] is None and fields["http_status"] == 500


# ---------------------------------------------------------------------------------------------- SC-10: a bounded stream, a fresh conversation after a bad response, the per-request output cap
class TickStream(FakeStream):
    """A stream whose clock advances by ``step`` seconds with every event it yields (a slow model); ``close`` is recorded."""

    def __init__(self, events, clock, step):
        super().__init__(events)
        self.clock, self.step = clock, step

    def __iter__(self):
        for e in self.events:
            self.clock["now"] += self.step
            if isinstance(e, Exception):
                raise e
            yield e


def clocked_gateway(events, *, step=1.0, deadline=480.0):
    clock = {"now": 1000.0}
    stream = TickStream(events, clock, step)
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: stream), conversations=SimpleNamespace(create=lambda: SimpleNamespace(id="c"), delete=lambda cid: None))
    gw = ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: client, stream_deadline_s=deadline, monotonic=lambda: clock["now"])
    return gw, stream


def deltas(n, size=10):
    return [ev("response.output_text.delta", delta="x" * size) for _ in range(n)]


def test_a_stream_past_the_deadline_is_cut_with_a_retryable_stream_deadline_error_and_closed():
    gw, stream = clocked_gateway([ev("response.created", response=SimpleNamespace(id="resp_slow"))] + deltas(20), step=30.0, deadline=480.0)      # 30 s per event: 480 s is not past, 510 s is
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {})
    err = e.value
    assert err.code == "STREAM_DEADLINE" and err.discard_conversation is True and err.status is None and err.run_id == "resp_slow" and "480 s deadline" in str(err)
    assert stream.closed is True
    assert stream.clock["now"] == 1000.0 + 17 * 30.0                                          # cut at the first event past 480 s (the 17th), not earlier and not at the end


def test_a_response_that_completes_is_never_thrown_away_even_when_its_last_event_is_late():
    resp = final()
    gw, stream = clocked_gateway([ev("response.created", response=SimpleNamespace(id="resp_s1")), ev("response.completed", response=resp)], step=400.0, deadline=480.0)
    assert gw.create_response("extraction", "c", [], {}) is resp and stream.closed is True    # the second event is 800 s in, but it is the terminal one


def test_a_silent_stream_is_bounded_by_the_http_read_timeout_which_equals_the_deadline():
    class APITimeoutError(Exception):
        pass

    gw, stream = clocked_gateway([ev("response.created", response=SimpleNamespace(id="resp_quiet")), APITimeoutError("Request timed out.")], step=1.0, deadline=90.0)
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {})
    assert e.value.code == "STREAM_DEADLINE" and e.value.discard_conversation is True and e.value.run_id == "resp_quiet" and "while streaming" in str(e.value) and stream.closed is True
    seen = {}
    client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kw: seen.update(kw) or FakeStream([ev("response.completed", response=final())])))
    ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: client, stream_deadline_s=90.0).create_response("extraction", "c", [], {})
    assert getattr(seen["timeout"], "read", seen["timeout"]) == 90.0 and getattr(seen["timeout"], "connect", 5.0) == 5.0
    seen.clear()
    ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: client, stream_deadline_s=None).create_response("extraction", "c", [], {})
    assert "timeout" not in seen                                                               # no deadline: the SDK's own timeout


def test_a_call_that_times_out_before_the_first_event_is_the_same_retryable_deadline_error():
    class APITimeoutError(Exception):
        pass

    def boom(**kw):
        raise APITimeoutError("Request timed out.")

    client = SimpleNamespace(responses=SimpleNamespace(create=boom))
    gw = ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: client, stream_deadline_s=60.0)
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {})
    assert e.value.code == "STREAM_DEADLINE" and e.value.discard_conversation is True


def test_the_registry_carries_the_measured_output_caps_and_the_runaway_volume_stays_far_above_healthy_output():
    from runtime.foundry import output_char_budget
    from runtime.registry import AgentRegistry

    caps = {"tf-extraction": 34000, "tf-examination": 36000, "tf-sharia": 29000, "tf-screening": 12000, "tf-release": 4000, "tf-supervisor": 4000}      # A25 caps, restored by A34 (fallback to GPT-5.1)
    reg = AgentRegistry.load()
    assert {n: reg.get(n).max_output_tokens for n in caps} == caps and reg.get("tf-examination").reasoning_effort == "medium" and reg.get("tf-sharia").reasoning_effort == "medium"
    assert {n: reg.get(n).model for n in caps} == {n: "gpt-5.1" for n in caps} and {reg.get(n).model_version for n in caps} == {"2025-11-13"}
    assert {n: reg.get(n).deployment for n in caps} == {**{n: "gpt-51-general" for n in caps}, "tf-examination": "gpt-51-exam"}
    assert output_char_budget(34000) == 544_000 and output_char_budget(36000) == 576_000          # 4 x cap x 4 characters
    healthy_max_tokens = {"tf-extraction": 17873, "tf-examination": 18619, "tf-sharia": 14255, "tf-screening": 5676, "tf-release": 1790}      # GPT-5.1 A25 maxima (2026-11-27, 322 healthy calls)
    for name, tokens in healthy_max_tokens.items():                                               # at most ~4 characters a token
        assert output_char_budget(caps[name]) > 4 * tokens * 4


def test_a_stream_that_far_exceeds_the_output_cap_is_cut_as_a_runaway_and_closed():
    from runtime.foundry import output_char_budget

    assert output_char_budget(8000) == 128_000 and output_char_budget(4000) == 64_000 and output_char_budget(None) == 256_000 and output_char_budget(0) == 256_000
    budget = output_char_budget(100)                                                          # 1,600 characters for a cap of 100 tokens
    gw, stream = clocked_gateway([ev("response.created", response=SimpleNamespace(id="resp_run"))] + deltas(200, 10), step=0.01)
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {}, max_output_tokens=100)
    err = e.value
    assert err.code == "OUTPUT_RUNAWAY" and err.discard_conversation is True and err.status is None and err.run_id == "resp_run" and str(budget) in str(err)
    assert stream.closed is True and stream.clock["now"] == pytest.approx(1000.0 + 0.01 * (1 + 161))        # cut at the 161st delta (1,610 characters), not at the end of the 200


def test_a_stream_exactly_at_the_volume_bound_and_every_normal_stream_is_unaffected():
    resp = final()
    gw, stream = clocked_gateway([ev("response.created", response=SimpleNamespace(id="r"))] + deltas(160, 10) + [ev("response.completed", response=resp)], step=0.01)
    assert gw.create_response("extraction", "c", [], {}, max_output_tokens=100) is resp      # 1,600 characters on a 1,600 bound: allowed
    gw, stream = clocked_gateway([ev("response.created", response=SimpleNamespace(id="r")), ev("response.output_item.done", item=SimpleNamespace(type="mcp_call"))] + deltas(50, 10)
                                 + [ev("response.refusal.delta", delta=""), ev("response.completed", response=resp)], step=5.0)
    assert gw.create_response("extraction", "c", [], {}) is resp and stream.closed is True


def test_tool_argument_and_reasoning_deltas_count_toward_the_volume_bound_and_non_text_deltas_do_not_break_it():
    gw, _ = clocked_gateway([ev("response.reasoning_summary_text.delta", delta="y" * 1700)], step=0.01)
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {}, max_output_tokens=100)
    assert e.value.code == "OUTPUT_RUNAWAY"
    resp = final()
    gw, _ = clocked_gateway([ev("response.audio.delta", delta=b"\x00" * 5000), ev("response.output_text.delta"), ev("response.completed", response=resp)], step=0.01)
    assert gw.create_response("extraction", "c", [], {}, max_output_tokens=100) is resp      # a delta that is not a string (or absent) is not counted


def bad_response(status, reason=None):
    resp = sdk_response(output=[message()], text="{", status=status, rid="resp_bad")
    if reason:
        resp.incomplete_details = SimpleNamespace(reason=reason)
    return resp


def step_request(world, n):
    return request(world, envelope=extraction_envelope(REF, f"STEP-EXT-0{n}", [doc(DOC)]))


@pytest.mark.parametrize("status,reason", [("incomplete", "max_output_tokens"), ("failed", None), ("cancelled", None)])
def test_a_bad_response_discards_the_conversation_so_the_retry_starts_fresh(world, status, reason):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [bad_response(status, reason), sdk_response(output=[message()], text=json.dumps(good_output()), rid="resp_ok")]
    req = request(world)
    with pytest.raises(FoundryStepError) as e:
        runner_with(world, []).run(req)
    assert f"response status {status}" in str(e.value) and (reason is None or reason in str(e.value)) and e.value.discard_conversation is True and e.value.run_id == "resp_bad"
    assert world.gateway.deleted == [("extraction", "conv_1")]                                 # the poisoned conversation is deleted in Foundry (best effort)
    assert world.store.conversation_for(REF, "STEP-EXT-01", "tf-extraction") is None           # and forgotten
    out = runner_with(world, []).run(req)                                                     # the retry (Durable retry, same step id)
    assert out["outcome"] == "proposal"
    assert world.gateway.conversations == ["conv_1", "conv_2"] and [c["conversation"] for c in world.gateway.calls] == ["conv_1", "conv_2"]


def test_a_stream_cut_a_deadline_and_a_runaway_discard_the_conversation_but_a_plain_http_error_keeps_it(world):
    cut = FoundryStepError("the response stream ended without a terminal event", code=None, discard_conversation=True)
    deadline = FoundryStepError("ran past the deadline", code="STREAM_DEADLINE", discard_conversation=True)
    runaway = FoundryStepError("runaway output", code="OUTPUT_RUNAWAY", discard_conversation=True)
    for i, exc in enumerate((cut, deadline, runaway), start=1):
        world.gateway.responses = [exc]
        with pytest.raises(FoundryStepError):
            runner_with(world, []).run(step_request(world, i))
        failed = [x for x in world.emitted if x[1] == "agent_step_failed"][-1][3]
        assert failed.get("error_code") == exc.code
        assert world.store.conversation_for(REF, f"STEP-EXT-0{i}", "tf-extraction") is None
    assert len(world.gateway.deleted) == 3
    world.gateway.deleted.clear()
    world.gateway.responses = [FoundryStepError("Foundry call failed (HTTP 500)", status=500)]
    with pytest.raises(FoundryStepError):
        runner_with(world, []).run(step_request(world, 4))
    assert world.gateway.deleted == [] and world.store.conversation_for(REF, "STEP-EXT-04", "tf-extraction") is not None      # an error before any answer leaves the conversation alone


def test_a_429_still_keeps_its_conversation_and_the_guarded_fan_out_retries_in_a_fresh_one_after_a_bad_response(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [rate_limited(), sdk_response(output=[message()], text=json.dumps(good_output()))]
    runner_with(world, []).run(request(world))
    assert world.gateway.conversations == ["conv_1"] and world.gateway.deleted == []           # RC-2 unchanged: a 429 retries in the SAME conversation
    world.gateway.responses = [bad_response("incomplete", "max_output_tokens"), sdk_response(output=[message()], text=json.dumps(good_output(step_id="STEP-EXT-02")))]
    from tf_workflow.activities.handlers import WorkflowActivities

    acts = WorkflowActivities(runner_with(world, []), world.docs, world.repo, SimpleNamespace(proposal_summary=lambda agent, ref: {}), sleep=lambda s: None)
    out = acts.run_agent_step_guarded(step_request(world, 2)) and world.gateway.conversations == ["conv_1", "conv_2", "conv_3"]


def test_the_agents_output_cap_is_sent_with_every_call_and_the_flag_turns_it_off(world):
    world.docs.saved.add((REF, DOC, "ext-1"))
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output()))]
    runner_with(world, []).run(request(world))
    assert world.gateway.calls[0]["max_output_tokens"] == 34000 and world.gateway.calls[0]["volume_cap_tokens"] == 34000       # the extraction agent's configured cap, from the registry
    world.gateway.responses = [sdk_response(output=[message()], text=json.dumps(good_output(step_id="STEP-EXT-02")))]
    runner_with(world, [], send_max_output_tokens=False).run(step_request(world, 2))
    assert world.gateway.calls[1]["max_output_tokens"] is None                                 # TF_AGENT_SEND_MAX_OUTPUT_TOKENS=false: the request carries no cap ...
    assert world.gateway.calls[1]["volume_cap_tokens"] == 34000                                # ... and the runaway volume bound still uses the agent's configured cap


def test_without_a_sent_cap_the_runaway_volume_bound_still_uses_the_agents_configured_cap():
    """Gateway level, A26: ``max_output_tokens`` absent from the request, ``volume_cap_tokens`` sizes the stream bound; without either the 256,000-character default applies."""
    from runtime.foundry import output_char_budget

    resp = final()
    gw, stream = clocked_gateway([ev("response.created", response=SimpleNamespace(id="resp_run"))] + deltas(200, 10), step=0.01)
    with pytest.raises(FoundryStepError) as e:
        gw.create_response("extraction", "c", [], {}, volume_cap_tokens=100)                  # no max_output_tokens: 1,600 characters is the bound of a 100-token cap
    assert e.value.code == "OUTPUT_RUNAWAY" and e.value.discard_conversation is True and str(output_char_budget(100)) in str(e.value) and stream.closed is True
    gw, _ = clocked_gateway([ev("response.created", response=SimpleNamespace(id="r"))] + deltas(160, 10) + [ev("response.completed", response=resp)], step=0.01)
    assert gw.create_response("extraction", "c", [], {}, volume_cap_tokens=100) is resp      # exactly on the bound: allowed
    gw, _ = clocked_gateway([ev("response.created", response=SimpleNamespace(id="r"))] + deltas(200, 10) + [ev("response.completed", response=resp)], step=0.01)
    assert gw.create_response("extraction", "c", [], {}) is resp                              # neither given: the 256,000-character default (2,000 characters are far below it)


def test_the_installed_openai_sdk_serialises_max_output_tokens_next_to_the_agent_reference():
    """Real SDK, fake network: ``max_output_tokens`` is a declared parameter of ``Responses.create`` (openai 3.56.0) and lands in the JSON body beside the ``extra_body`` agent reference and the
    ``stream`` flag; it is absent when the gateway is not given one (flag off); the per-request timeout reaches the HTTP request."""
    import inspect

    import httpx2
    import openai
    from openai.resources.responses.responses import Responses

    assert "max_output_tokens" in inspect.signature(Responses.create).parameters
    seen = []
    body = {"id": "resp_sdk", "object": "response", "created_at": 1.0, "model": "gpt-51-general", "status": "completed", "parallel_tool_calls": True, "tool_choice": "auto", "tools": [], "output": []}

    def handler(request):
        seen.append((json.loads(request.content), request.extensions.get("timeout")))
        text = f"event: response.completed\ndata: {json.dumps({'type': 'response.completed', 'sequence_number': 0, 'response': body})}\n\n"
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=text.encode())

    client = openai.OpenAI(api_key="k", base_url="https://p.invalid/openai/v1", http_client=httpx2.Client(transport=httpx2.MockTransport(handler)), max_retries=0)
    gw = ProjectFoundryGateway({"extraction": "https://p.invalid"}, client_id="cid", client_factory=lambda endpoint: client, stream_deadline_s=300.0)
    ref = {"agent_reference": {"name": "tf-extraction", "type": "agent_reference", "version": "3"}}
    assert gw.create_response("extraction", "conv_1", [], ref, max_output_tokens=8000).id == "resp_sdk"
    gw.create_response("extraction", "conv_1", [], ref)
    gw.create_response("extraction", "conv_1", [], ref, volume_cap_tokens=36000)               # A26: the volume bound is not a request parameter
    with_cap, without_cap, volume_only = seen[0][0], seen[1][0], seen[2][0]
    assert with_cap["max_output_tokens"] == 8000 and with_cap["stream"] is True and with_cap["conversation"] == "conv_1" and with_cap["agent_reference"] == ref["agent_reference"]
    assert "max_output_tokens" not in without_cap and without_cap["agent_reference"] == ref["agent_reference"]
    assert "max_output_tokens" not in volume_only and "volume_cap_tokens" not in volume_only and volume_only["stream"] is True
    assert seen[0][1]["read"] == 300.0 and seen[0][1]["connect"] == 5.0                        # the read timeout is the deadline, not the SDK's 600 s


def test_the_stream_settings_come_from_the_environment_and_reach_the_runner_and_the_gateway():
    from tf_workflow.config import WorkflowConfig
    from tf_workflow.container import build_container
    from tfdemo_common.config import ConfigError

    from test_container import ENV

    cfg = WorkflowConfig.from_env(dict(ENV))
    assert (cfg.agent_stream_deadline_s, cfg.agent_send_max_output_tokens) == (480, True)
    cfg = WorkflowConfig.from_env({**ENV, "TF_AGENT_STREAM_DEADLINE_S": "60", "TF_AGENT_SEND_MAX_OUTPUT_TOKENS": "false"})
    assert (cfg.agent_stream_deadline_s, cfg.agent_send_max_output_tokens) == (60, False)
    assert WorkflowConfig.from_env({**ENV, "TF_AGENT_STREAM_DEADLINE_S": "1500", "TF_AGENT_SEND_MAX_OUTPUT_TOKENS": "TRUE"}).agent_stream_deadline_s == 1500
    for bad in ({"TF_AGENT_STREAM_DEADLINE_S": "59"}, {"TF_AGENT_STREAM_DEADLINE_S": "1501"}, {"TF_AGENT_STREAM_DEADLINE_S": "soon"}, {"TF_AGENT_SEND_MAX_OUTPUT_TOKENS": "maybe"}):
        with pytest.raises(ConfigError):
            WorkflowConfig.from_env({**ENV, **bad})
    wired = build_container({**ENV, "TF_AGENT_STREAM_DEADLINE_S": "200", "TF_AGENT_SEND_MAX_OUTPUT_TOKENS": "false"}).activities._runner
    assert wired._send_max_output_tokens is False and wired._gateway._stream_deadline_s == 200.0
    default = build_container(dict(ENV)).activities._runner
    assert default._send_max_output_tokens is True and default._gateway._stream_deadline_s == 480.0
