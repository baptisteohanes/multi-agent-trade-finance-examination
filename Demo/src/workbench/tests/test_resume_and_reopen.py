"""The three things the workbench shows or sends for the workflow's later contracts: the locked field review (409 ``FIELDS_LOCKED``), the re-opened G4 gate (journal ``gate_opened`` with ``reopened``)
and the manual-queue resume (``POST /api/presentations/{ref}/manual-resume``)."""

from __future__ import annotations

import json
import uuid

import pytest

import support
from test_field_review_intake import DOC, docs_listing, seed_fields
from workbench_api import roles as R
from workbench_api.backends import UpstreamError

G4_OLD = "aaaaaaaa-0000-4000-8000-000000000001"
G4_NEW = "bbbbbbbb-0000-4000-8000-000000000002"


def auth(env, *roles, **kw):
    return support.bearer(env.tokens.user(*roles, **kw))


# ---------------------------------------------------------------------- FIELDS_LOCKED
def test_a_locked_field_review_is_relayed_as_a_stable_code_and_nothing_else(env):
    rows = seed_fields(env)
    env.backends.fail["docs_review"] = UpstreamError(409, "FIELDS_LOCKED", "the workflow accepted the review as complete; the examination input is frozen")
    response = env.client.put(f"/api/presentations/PRS-1/fields/{rows['ok']}/review", headers=auth(env, R.EXAMINER), json={"action": "confirm"})
    assert response.status_code == 409 and response.json()["error"] == "FIELDS_LOCKED"
    assert "token" not in response.text.lower()


def test_the_field_list_says_when_the_document_service_reports_the_review_as_locked(env):
    rows = seed_fields(env)
    listing, status = docs_listing(rows, status={"complete": True, "fields_total": 3, "fields_pending": 0, "fields_locked": True, "awaiting_extraction": [], "not_processed": []})
    env.backends.responses["docs_review_fields"], env.backends.responses["docs_review_status"] = listing, status
    assert env.client.get("/api/presentations/PRS-1/fields", headers=auth(env, R.EXAMINER)).json()["summary"]["locked"] is True
    listing["fields_locked"], status["fields_locked"] = True, False                                  # either answer is enough
    assert env.client.get("/api/presentations/PRS-1/fields", headers=auth(env, R.EXAMINER)).json()["summary"]["locked"] is True
    listing.pop("fields_locked")
    assert env.client.get("/api/presentations/PRS-1/fields", headers=auth(env, R.EXAMINER)).json()["summary"]["locked"] is False


# ---------------------------------------------------------------------- the re-opened G4 gate
def seed_reopened_g4(env, ref: str = "PRS-9") -> None:
    env.db.case(ref, "CLEARED", amount="250000.00")
    env.db.put("apr.approval_gate", gate_id=G4_OLD, presentation_ref=ref, gate="G4", opened_at="2026-11-19 09:00:00.000", evidence_hash="a" * 64, required_role=R.APPROVER2,
               deadline="2026-11-19 10:00:00.000", status="expired", closed_at="2026-11-19 10:00:00.000")
    env.db.put("apr.approval_gate", gate_id=G4_NEW, presentation_ref=ref, gate="G4", opened_at="2026-11-19 10:00:02.000", evidence_hash="c" * 64, required_role=R.APPROVER2,
               deadline="2026-11-19 11:00:02.000", status="open", closed_at=None)
    events = [(1, {"gate": "G4", "gate_id": G4_OLD, "outcome": None, "deadline_at": "2026-11-19T10:00:00+00:00"}),
              (2, {"gate": "G4", "gate_id": G4_NEW, "outcome": None, "deadline_at": "2026-11-19T11:00:02+00:00", "reopened": True, "reason": "fee_quote_expired", "previous_gate_id": G4_OLD, "reopen_no": 1})]
    for n, detail in events:
        env.db.put("wf.workflow_event", event_id=n, presentation_ref=ref, event_type="gate_opened", occurred_at=f"2026-11-19 {9 + (n - 1):02d}:00:0{n}.000", actor="wf", caught_up=None, foundry_run_id=None, detail_json=json.dumps(detail))


def test_the_second_approver_sees_the_re_opened_gate_with_its_number_reason_and_the_expired_one(env):
    seed_reopened_g4(env)
    body = env.client.get("/api/presentations/PRS-9", headers=auth(env, R.APPROVER2)).json()
    (gate,) = body["open_gates"]
    assert gate["gate_id"] == G4_NEW and gate["can_sign"] is True and gate["deadline"] == "2026-11-19T11:00:02.000Z"
    assert gate["reopen"] == {"gate": "G4", "reopen_no": 1, "reason": "fee_quote_expired", "reopened_at": "2026-11-19T10:00:02.000Z", "previous_gate_id": G4_OLD, "previous_status": "expired",
                              "previous_deadline": "2026-11-19T10:00:00.000Z", "previous_closed_at": "2026-11-19T10:00:00.000Z"}


def test_a_gate_that_was_never_re_opened_has_no_reopen_block_and_a_missing_previous_gate_does_not_break_the_view(env):
    env.db.case("PRS-8", "AWAITING_DECISIONS")
    env.db.gate("PRS-8", "G1")
    assert env.client.get("/api/presentations/PRS-8", headers=auth(env, R.EXAMINER)).json()["open_gates"][0]["reopen"] is None
    seed_reopened_g4(env)
    env.db.conn.execute("DELETE FROM apr.approval_gate WHERE gate_id = ?", (G4_OLD,))
    gate = env.client.get("/api/presentations/PRS-9", headers=auth(env, R.APPROVER2)).json()["open_gates"][0]
    assert gate["reopen"]["previous_gate_id"] == G4_OLD and gate["reopen"]["previous_status"] is None


def test_replay_marks_the_re_open_in_the_timeline_and_links_the_two_gates(env):
    seed_reopened_g4(env)
    body = env.client.get("/api/replay/PRS-9", headers=auth(env, R.AUDITOR)).json()
    opened = [t for t in body["timeline"] if t["kind"] == "event" and t["title"].startswith("gate_opened")]
    assert [t["title"] for t in opened] == ["gate_opened", "gate_opened (G4 re-opened, no. 1)"] and "reopen" not in opened[0]
    assert opened[1]["reopen"]["previous_gate_id"] == G4_OLD and opened[1]["reopen"]["reason"] == "fee_quote_expired"
    gates = {g["gate_id"]: g for g in body["gates"]}
    assert gates[G4_OLD]["status"] == "expired" and gates[G4_OLD]["replaced_by"] == G4_NEW and gates[G4_OLD]["reopen"] is None
    assert gates[G4_NEW]["replaced_by"] is None and gates[G4_NEW]["reopen"]["reopen_no"] == 1


def test_the_notice_feed_carries_the_gate_reopened_kind_with_the_new_deadline(env):
    env.db.case("PRS-9", "CLEARED")
    me = support.oid_for(R.APPROVER2)
    env.db.notice(me, "PRS-9", R.APPROVER2, kind="gate_opened", gate="G4")
    env.db.notice(me, "PRS-9", R.APPROVER2, kind="gate_reopened", gate="G4", subject="Action needed again: case PRS-9", body="Case PRS-9: gate G4 was re-opened with a new fee quote and is due by 2026-11-24.")
    feed = env.client.get("/api/notices", headers=auth(env, R.APPROVER2)).json()["notices"]
    assert sorted(n["kind"] for n in feed) == ["gate_opened", "gate_reopened"]
    again = next(n for n in feed if n["kind"] == "gate_reopened")
    assert again["gate"] == "G4" and again["deadline_at"] == "2026-11-24T09:00:00.000Z" and again["deep_link"] == "/#/cases/PRS-9"


# ---------------------------------------------------------------------- manual resume
def seed_manual_queue(env, ref: str = "PRS-7") -> None:
    env.db.case(ref, "AWAITING_DECISIONS", manual=1)
    rows = [(1, {"reason": "AGENT_STEP_FAILED", "area": "tf-examination", "error": "RuntimeError"}, "2026-11-19 09:00:00.000"),
            (2, {"stage": "resume_requested", "area": "tf-examination", "resume_no": 1}, "2026-11-19 10:00:00.000"),
            (3, {"stage": "resumed", "area": "tf-examination", "resume_no": 1}, "2026-11-19 10:00:01.000"),
            (4, {"reason": "agent stopped", "area": "tf-examination"}, "2026-11-19 10:00:05.000"),
            (5, {"stage": "resume_requested", "area": "", "resume_no": 2}, "2026-11-19 11:00:00.000"),
            (6, {"stage": "resume_refused", "area": "tf-examination", "reason": "STATE_CHANGED", "resume_no": 2}, "2026-11-19 11:00:01.000")]
    for n, detail, at in rows:
        env.db.put("wf.workflow_event", event_id=n, presentation_ref=ref, event_type="manual_queue_entered", occurred_at=at, actor="wf", caught_up=None, foundry_run_id=None, detail_json=json.dumps(detail))


def test_the_queue_says_why_a_case_is_in_the_manual_queue_and_what_became_of_the_resume_requests(env):
    seed_manual_queue(env)
    env.db.case("PRS-6", "UNDER_EXAMINATION")
    items = {r["presentation_ref"]: r for r in env.client.get("/api/queue", headers=auth(env, R.TEAM_LEAD)).json()["items"]}
    assert "manual_queue" not in items["PRS-6"]
    assert items["PRS-7"]["manual_queue"] == {"reason": "agent stopped", "area": "tf-examination", "entered_at": "2026-11-19T10:00:05.000Z", "resume_requests": 2,
                                              "last_resume": {"stage": "resume_refused", "reason": "STATE_CHANGED", "area": "tf-examination", "at": "2026-11-19T11:00:01.000Z"}}


def test_a_case_that_never_got_a_resume_has_no_last_resume(env):
    env.db.case("PRS-5", "AWAITING_DECISIONS", manual=1)
    env.db.put("wf.workflow_event", event_id=1, presentation_ref="PRS-5", event_type="manual_queue_entered", occurred_at="2026-11-19 09:00:00.000", actor="wf", caught_up=None, foundry_run_id=None,
               detail_json=json.dumps({"reason": "POST_CHECKS_FAILED", "area": "tf-sharia", "checks": ["SEQUENCE_MISREPORTED"]}))
    item = next(r for r in env.client.get("/api/queue", headers=auth(env, R.HEAD)).json()["items"] if r["presentation_ref"] == "PRS-5")
    assert item["manual_queue"]["last_resume"] is None and item["manual_queue"]["resume_requests"] == 0 and item["manual_queue"]["area"] == "tf-sharia"


@pytest.mark.parametrize("role", [R.TEAM_LEAD, R.HEAD])
def test_the_head_and_the_team_lead_ask_the_workflow_with_their_own_token(env, role):
    seed_manual_queue(env)
    token = env.tokens.user(role)
    response = env.client.post("/api/presentations/PRS-7/manual-resume", headers=support.bearer(token), json={"area": "tf-examination", "note": "model deployment is back"})
    assert response.status_code == 200 and response.json() == {"status": "accepted", "event": "manual_resume", "resume_no": 1, "remaining": 2}
    (args, kwargs), = env.backends.named("workflow_manual_resume")
    assert args == ("PRS-7", {"area": "tf-examination", "note": "model deployment is back"}) and kwargs == {"user_token": token}


def test_without_an_area_or_a_note_the_body_is_empty_and_no_identity_is_ever_in_it(env):
    seed_manual_queue(env)
    assert env.client.post("/api/presentations/PRS-7/manual-resume", headers=auth(env, R.HEAD), json={}).status_code == 200
    assert env.backends.named("workflow_manual_resume")[0][0] == ("PRS-7", {})
    for body in ({"oid": "x"}, {"area": "bad area"}, {"area": "x" * 33}, {"note": ""}, {"note": "n" * 201}, {"cases": ["PRS-7", "PRS-6"]}, {"all": True}):
        assert env.client.post("/api/presentations/PRS-7/manual-resume", headers=auth(env, R.HEAD), json=body).status_code == 422, body
    assert len(env.backends.named("workflow_manual_resume")) == 1


def test_a_case_that_is_not_in_the_manual_queue_or_does_not_exist_never_reaches_the_workflow(env):
    env.db.case("PRS-4", "AWAITING_DECISIONS")
    assert env.client.post("/api/presentations/PRS-4/manual-resume", headers=auth(env, R.HEAD), json={}).json() == {"error": "NOT_IN_MANUAL_QUEUE"}
    assert env.client.post("/api/presentations/PRS-404/manual-resume", headers=auth(env, R.HEAD), json={}).status_code == 404
    assert env.client.post("/api/presentations/not%20a%20ref/manual-resume", headers=auth(env, R.HEAD), json={}).status_code in (403, 404)
    assert env.backends.calls == []


def test_only_the_head_and_the_team_lead_with_a_fresh_sign_in_may_ask(env):
    seed_manual_queue(env)
    for role in R.ALL_PERSONAS:
        if role in (R.HEAD, R.TEAM_LEAD):
            continue
        assert env.client.post("/api/presentations/PRS-7/manual-resume", headers=auth(env, role), json={}).status_code == 403, role
    for ago in (400, None):
        assert env.client.post("/api/presentations/PRS-7/manual-resume", headers=auth(env, R.HEAD, auth_time_ago=ago), json={}).json() == {"error": "STALE_AUTH"}
    assert env.backends.calls == []


@pytest.mark.parametrize("status, code", [(409, "MANUAL_RESUME_LIMIT"), (409, "AGENT_STOPPED"), (409, "CASE_CLOSED"), (403, "ROLE_NOT_ALLOWED"), (403, "STALE_AUTH"), (422, "VALIDATION")])
def test_the_workflows_refusals_are_relayed_with_their_codes(env, status, code):
    seed_manual_queue(env)
    env.backends.fail["workflow_manual_resume"] = UpstreamError(status, code, "short inert text")
    response = env.client.post("/api/presentations/PRS-7/manual-resume", headers=auth(env, R.HEAD), json={"area": "tf-examination"})
    assert response.status_code == status and response.json()["error"] == code


def test_the_workbench_never_writes_the_queue_itself(env):
    seed_manual_queue(env)
    before = env.db.conn.execute("SELECT count(*) FROM wf.workflow_event").fetchone()
    env.client.post("/api/presentations/PRS-7/manual-resume", headers=auth(env, R.HEAD), json={})
    assert env.db.conn.execute("SELECT count(*) FROM wf.workflow_event").fetchone() == before and env.db.conn.execute("SELECT manual_queue_overlay FROM wf.workflow_state WHERE presentation_ref = 'PRS-7'").fetchone() == (1,)


def test_the_resume_route_is_in_the_registry_for_the_lead_and_head_with_step_up():
    from workbench_api.routes import ROUTES

    spec = next(s for s in ROUTES if s.path == "/api/presentations/{ref}/manual-resume")
    assert spec.method == "POST" and spec.roles == (R.TEAM_LEAD, R.HEAD) and spec.step_up_seconds == 300
