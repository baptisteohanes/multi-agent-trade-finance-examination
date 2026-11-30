"""Deadline queue, escalations, KPI, the in-app notice feed, the auditor's read-only replay and evidence export (journal verification, SYS-KILLSWITCH chain), and the auditor's refusal of every write."""

from __future__ import annotations

import hashlib
import json
import uuid

import support
from tfdemo_common.hashing import canonical_json
from tfdemo_common.journal import verify_chain
from workbench_api import roles as R
from workbench_api.routes import ROUTES

DOC = str(uuid.uuid4())


def auth(env, *roles, **kw):
    return support.bearer(env.tokens.user(*roles, **kw))


def seed_queue(env):
    env.db.case("PRS-A", "AWAITING_DECISIONS", received="2027-01-10 08:00:00.000", presentation_date="2027-01-10", issue_by="2027-01-18 13:00:00.000")
    env.db.case("PRS-B", "UNDER_EXAMINATION", received="2027-01-12 08:00:00.000", presentation_date="2027-01-12", issue_by="2027-01-20 13:00:00.000", risk="high")
    env.db.case("PRS-C", "SEALED", received="2027-01-05 08:00:00.000", presentation_date="2027-01-05", issue_by="2027-01-13 13:00:00.000")
    env.db.case("PRS-D", "RECEIVED", received="2027-01-14 08:00:00.000", presentation_date="2027-01-14", issue_by="2027-01-21 13:00:00.000")
    env.db.clock("PRS-A", "escalation_2", "2027-01-12 05:00:00.000", "2027-01-12 05:00:03.000")
    env.db.clock("PRS-A", "escalation_3", "2027-01-17 05:00:00.000")                  # next unfired clock of A: after now (2027-01-15)
    env.db.clock("PRS-B", "escalation_2", "2027-01-14 05:00:00.000")                  # unfired and already due: overdue
    env.db.clock("PRS-B", "handoff_target", "2027-01-13 09:00:00.000")               # never a deadline of its own
    env.db.gate("PRS-A", "G2")


def test_queue_is_ordered_by_the_real_deadline_with_banking_day_counts(env):
    seed_queue(env)
    body = env.client.get("/api/queue", headers=auth(env, R.TEAM_LEAD)).json()
    assert body["as_of"] == "2027-01-15T08:00:00.000Z"
    rows = body["items"]
    assert [r["presentation_ref"] for r in rows] == ["PRS-B", "PRS-A", "PRS-D"]       # sealed cases are not queued; B is due first, D has no clock row so its issue_by orders it last
    b, a, d = rows
    assert b["overdue"] is True and b["deadline_kind"] == "escalation_2" and b["supervisor_risk"] == "high"
    assert a["overdue"] is False and a["deadline"] == "2027-01-17T05:00:00.000Z" and a["open_gates"] == ["G2"]
    assert d["deadline_kind"] == "issue_by"
    assert a["banking_day"] == 5 and isinstance(b["banking_days_to_issue_by"], int)        # 2027-01-10 is a Sunday: banking days since are counted by the calendar, not by a demo clock


def test_queue_kpi_and_escalations_are_for_the_lead_and_head_only(env):
    seed_queue(env)
    for path in ("/api/queue", "/api/kpi", "/api/escalations"):
        for role in R.ALL_PERSONAS:
            expected = 200 if role in (R.TEAM_LEAD, R.HEAD) else 403
            assert env.client.get(path, headers=auth(env, role)).status_code == expected, (path, role)


def test_kpi_counts(env):
    seed_queue(env)
    kpi = env.client.get("/api/kpi", headers=auth(env, R.HEAD)).json()
    assert kpi["total"] == 4 and kpi["open"] == 3 and kpi["by_state"]["SEALED"] == 1 and kpi["open_gates"] == {"G2": 1} and kpi["high_risk"] == 1
    assert kpi["past_issue_by"] == 0 and kpi["average_age_days"] > 0


def test_escalation_inbox_lists_fired_events_and_overdue_unfired_clocks(env):
    seed_queue(env)
    env.db.put("wf.workflow_event", event_id=1, presentation_ref="PRS-A", event_type="escalation_fired", occurred_at="2027-01-12 05:00:03.000", actor="wf", caught_up=0, foundry_run_id=None, detail_json='{"day":2}')
    env.db.put("wf.workflow_event", event_id=2, presentation_ref="PRS-A", event_type="state_changed", occurred_at="2027-01-12 06:00:03.000", actor="wf", caught_up=None, foundry_run_id=None, detail_json=None)
    env.db.put("wf.workflow_event", event_id=3, presentation_ref="PRS-B", event_type="breach_fired", occurred_at="2027-01-14 17:00:00.000", actor="wf", caught_up=1, foundry_run_id=None, detail_json=None)
    body = env.client.get("/api/escalations", headers=auth(env, R.TEAM_LEAD)).json()
    assert [e["event_type"] for e in body["events"]] == ["breach_fired", "escalation_fired"] and body["events"][0]["caught_up"] is True
    assert [(d["presentation_ref"], d["clock_type"]) for d in body["overdue_unfired"]] == [("PRS-B", "escalation_2")]


def test_notice_feed_belongs_to_the_caller_and_links_stay_inside_the_app(env):
    env.db.case("PRS-1")
    me = support.oid_for(R.COMPLIANCE)
    env.db.notice(me, "PRS-1", R.COMPLIANCE, deep_link="/#/cases/PRS-1")
    env.db.notice(me, "PRS-1", R.COMPLIANCE, deep_link="https://evil.example/phish")
    env.db.notice(me, "PRS-1", R.COMPLIANCE, deep_link="//evil.example")
    env.db.notice(support.oid_for("someone-else"), "PRS-1", R.COMPLIANCE)
    feed = env.client.get("/api/notices", headers=auth(env, R.COMPLIANCE)).json()["notices"]
    assert len(feed) == 3 and sorted(n["deep_link"] or "" for n in feed) == ["", "", "/#/cases/PRS-1"]
    assert not any("wf" in n and "recipient_oid" in n for n in feed) and all("recipient_oid" not in n for n in feed)


# ---------------------------------------------------------------------- replay and export
def seed_case_history(env):
    env.db.case("PRS-1", "RELEASED")
    env.db.proposal("PRS-1", "tf-examination", {"status": "completed", "findings": [], "citation_check": {"runs": 2, "all_valid": True, "findings_removed": 0}})
    env.db.token("PRS-1", "G1", "examiner-a")
    env.db.finding_decision("PRS-1", "F1", "accept", "examiner-b")
    env.db.put("wf.workflow_event", event_id=1, presentation_ref="PRS-1", event_type="state_changed", occurred_at="2026-11-19 09:00:00.000", actor="wf", caught_up=None, foundry_run_id=None, detail_json='{"to":"EXTRACTED"}')
    env.db.put("wf.workflow_event", event_id=2, presentation_ref="PRS-1", event_type="escalation_fired", occurred_at="2026-11-20 05:00:00.000", actor="wf", caught_up=1, foundry_run_id=None, detail_json=None)
    env.db.put("tf.tool_approval_log", approval_request_id="r1", presentation_ref="PRS-1", step_id="s1", agent_name="tf-release", tool_name="submit_payment_instruction", arguments_sha256="c" * 64, approved=0, reason="no G4", decided_at="2026-11-19 11:00:00.000")
    env.db.journal("PRS-1", [("state_changed", "wf"), ("gate_decided", support.oid_for("examiner-a")), ("sealed", "wf")])


def test_replay_lists_everything_in_the_order_it_happened_and_is_read_only(env):
    seed_case_history(env)
    body = env.client.get("/api/replay/PRS-1", headers=auth(env, R.AUDITOR)).json()
    ats = [i["at"] for i in body["timeline"]]
    assert ats == sorted(ats) and {i["kind"] for i in body["timeline"]} >= {"event", "proposal", "decision", "finding_decision", "tool_approval"}
    proposal = next(i for i in body["timeline"] if i["kind"] == "proposal")
    assert proposal["citation_check"] == {"runs": 2, "all_valid": True, "findings_removed": 0}
    assert next(i for i in body["timeline"] if i["kind"] == "event" and i["title"] == "escalation_fired")["caught_up"] is True
    assert body["journal_verification"] == {"ok": True, "count": 3, "broken_seq": None, "reason": None}
    assert env.backends.calls == []                                                   # a read-only projection: no downstream call at all


def test_replay_journal_carries_every_field_of_the_hash_input_so_the_browser_can_recompute_it(env):
    seed_case_history(env)
    rows = env.client.get("/api/replay/PRS-1", headers=auth(env, R.AUDITOR)).json()["journal"]
    assert [r["seq"] for r in rows] == [1, 2, 3]
    for r in rows:
        recomputed = hashlib.sha256(canonical_json({k: r[k] for k in ("presentation_ref", "seq", "event_type", "actor", "payload_hash", "prev_hash", "at", "foundry_run_id")})).hexdigest()
        assert recomputed == r["entry_hash"], r
    assert rows[1]["prev_hash"] == rows[0]["entry_hash"] and rows[0]["prev_hash"] == "0" * 64 and rows[0]["at"].endswith("Z") and len(rows[0]["at"]) == 27


def test_tampering_with_the_journal_is_reported(env):
    seed_case_history(env)
    env.db.conn.execute("UPDATE wf.journal SET actor = 'attacker' WHERE seq = 2")
    verification = env.client.get("/api/replay/PRS-1", headers=auth(env, R.AUDITOR)).json()["journal_verification"]
    assert verification["ok"] is False and verification["broken_seq"] == 2


def test_only_the_auditor_replays_and_exports(env):
    seed_case_history(env)
    for path in ("/api/replay/PRS-1", "/api/exports/PRS-1"):
        for role in R.ALL_PERSONAS:
            assert env.client.get(path, headers=auth(env, role)).status_code == (200 if role == R.AUDITOR else 403), (path, role)
    assert env.client.get("/api/replay/PRS-404", headers=auth(env, R.AUDITOR)).status_code == 404


def test_the_auditor_cannot_write_anywhere(env):
    """WF-6: every route that is not a GET refuses the read-only auditor, with a valid and fresh token."""
    writes = [s for s in ROUTES if s.method != "GET"]
    assert writes
    for spec in writes:
        path = spec.path.replace("{", "").replace("}", "")
        response = env.client.request(spec.method, path, headers=auth(env, R.AUDITOR, auth_time_ago=1), json={})
        assert response.status_code == 403 and response.json() == {"error": "ROLE_NOT_ALLOWED"}, spec
    assert env.backends.calls == []


def test_export_bundles_records_hash_checked_and_the_killswitch_chain(env):
    seed_case_history(env)
    good = json.dumps({"decision": "release", "case": "PRS-1"}).encode()
    bad = b'{"tampered": true}'
    env.db.put("wf.decision_record", record_id=str(uuid.uuid4()), presentation_ref="PRS-1", record_type="decision_record", blob_container="evidence", blob_name="PRS-1/record.json", sha256=hashlib.sha256(good).hexdigest(), created_at="2026-11-20 10:00:00.000")
    env.db.put("wf.decision_record", record_id=str(uuid.uuid4()), presentation_ref="PRS-1", record_type="agent_trace", blob_container="evidence", blob_name="PRS-1/trace.json", sha256="d" * 64, created_at="2026-11-20 10:01:00.000")
    env.db.put("wf.decision_record", record_id=str(uuid.uuid4()), presentation_ref="PRS-1", record_type="missing", blob_container="evidence", blob_name="PRS-1/missing.json", sha256="e" * 64, created_at="2026-11-20 10:02:00.000")
    env.evidence.blobs[("evidence", "PRS-1/record.json")] = good
    env.evidence.blobs[("evidence", "PRS-1/trace.json")] = bad
    env.db.journal("SYS-KILLSWITCH", [("agent_stopped", support.oid_for(R.HEAD)), ("agent_rearmed", support.oid_for(R.HEAD))])
    response = env.client.get("/api/exports/PRS-1", headers=auth(env, R.AUDITOR))
    assert response.status_code == 200 and response.headers["content-disposition"] == 'attachment; filename="evidence-PRS-1.json"'
    body = response.json()
    records = {r["record_type"]: r for r in body["decision_records"]}
    assert records["decision_record"]["sha256_matches"] is True and records["decision_record"]["content"] == {"decision": "release", "case": "PRS-1"}
    assert records["agent_trace"]["sha256_matches"] is False and records["agent_trace"]["content"] is None
    assert records["missing"]["content_available"] is False
    ks = body["killswitch_journal"]
    assert ks["presentation_ref"] == "SYS-KILLSWITCH" and ks["verification"]["ok"] is True and [e["event_type"] for e in ks["journal"]] == ["agent_stopped", "agent_rearmed"]
    assert body["export"]["read_only"] is True and body["export"]["exported_by_oid"] == support.oid_for(R.AUDITOR) and body["journal_verification"]["ok"] is True


def test_the_killswitch_chain_can_be_replayed_by_its_reference(env):
    env.db.journal("SYS-KILLSWITCH", [("agent_stopped", support.oid_for(R.MODEL_OWNER))])
    body = env.client.get("/api/replay/SYS-KILLSWITCH", headers=auth(env, R.AUDITOR))
    assert body.status_code == 200 and body.json()["case"] is None and body.json()["journal_verification"]["ok"] is True
    assert verify_chain([]).ok
