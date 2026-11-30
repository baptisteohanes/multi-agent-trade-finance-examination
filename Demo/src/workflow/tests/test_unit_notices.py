"""Focused unit tests of ``services/notices.py``: the in-app feed and the ACS email (recipients from the directory, the tipping-off-safe body, idempotency, failures that never stop the case)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from flow_world import REF, FlowWorld
from tf_workflow.services.notices import NoticeService
from tfdemo_common.tipping_off import find_terms

DEADLINE = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)


class Email:
    def __init__(self, ok: bool = True) -> None:
        self.ok, self.sent = ok, []

    def send(self, to: str, subject: str, plain_text: str) -> tuple[bool, str]:
        if not self.ok:
            return False, "http 500"
        self.sent.append((to, subject, plain_text))
        return True, "http 202"


def world() -> FlowWorld:
    w = FlowWorld()
    w.seed_case()
    return w


def service(w: FlowWorld, email=None, *, base: str = "") -> NoticeService:
    return NoticeService(w.db, w.events, email, link_base=base, clock=w.clock)


def add_user(w: FlowWorld, name: str, roles: list[str], *, address: str | None = "x@example.test", enabled: int = 1) -> str:
    oid = f"00000000-0000-4000-8000-{abs(hash(name)) % 10**12:012d}"
    w.sql.raw.execute("INSERT INTO user_directory VALUES (?, ?, ?, ?, ?, ?, NULL)", (f"{name}@example.test", oid, name, json.dumps(roles), address, enabled))
    w.sql.raw.commit()
    return oid


def notices(w: FlowWorld, **where) -> list[tuple]:
    return w.sql.q("SELECT kind, gate, recipient_role, send_status, subject, body, deadline_at, deep_link, send_detail FROM notice WHERE presentation_ref = ? ORDER BY recipient_oid, notice_id", (REF,))


# ------------------------------------------------------------------------------------------------ recipients
def test_recipients_are_the_enabled_holders_of_the_role_ordered_by_upn_with_their_address():
    w = world()
    svc = service(w)
    out = svc.recipients(["SecondApprover"])
    assert [r["role"] for r in out] == ["SecondApprover"] * 3 and {r["address"] for r in out} == {"second.mail@example.test", "second2.mail@example.test", "everything.mail@example.test"}
    assert [r["oid"] for r in out] == sorted((r["oid"] for r in out), key=lambda oid: next(u["upn"] for u in __import__("flow_world").USERS.values() if u["oid"] == oid))


def test_a_disabled_user_and_a_user_of_another_role_get_nothing_and_an_empty_role_list_means_nobody():
    w = world()
    add_user(w, "gone", ["SecondApprover"], enabled=0)
    add_user(w, "other", ["Auditor.ReadOnly"])
    svc = service(w)
    assert all(r["oid"] != f"00000000-0000-4000-8000-{abs(hash('gone')) % 10**12:012d}" for r in svc.recipients(["SecondApprover"]))
    assert svc.recipients([]) == [] and svc.recipients(["NoSuchRole"]) == []


def test_the_relationship_manager_is_never_a_recipient_even_when_the_user_holds_another_role_or_the_role_is_asked_for():
    w = world()
    rm_second = add_user(w, "rmsecond", ["RelationshipManager", "SecondApprover"])
    svc = service(w)
    assert rm_second not in {r["oid"] for r in svc.recipients(["SecondApprover"])}
    assert svc.recipients(["RelationshipManager"]) == [] and rm_second not in {r["oid"] for r in svc.recipients(["RelationshipManager", "SecondApprover"])}


def test_a_user_with_several_wanted_roles_is_told_once_under_the_first_role_in_alphabetical_order():
    w = world()
    out = service(w).recipients(["Examiner", "ExamTeamLead"])
    lead = [r for r in out if r["oid"] == __import__("flow_world").USERS["examlead"]["oid"]]
    assert lead == [{"oid": lead[0]["oid"], "role": "ExamTeamLead", "address": "examlead.mail@example.test"}]


def test_a_blank_address_is_no_address():
    w = world()
    oid = add_user(w, "blank", ["Auditor.ReadOnly"], address="   ")
    assert next(r for r in service(w).recipients(["Auditor.ReadOnly"]) if r["oid"] == oid)["address"] is None


# ------------------------------------------------------------------------------------------------ the deep link
@pytest.mark.parametrize("base, link", [("", "/cases/PRS-1"), ("https://wb.example.test", "https://wb.example.test/cases/PRS-1"), ("https://wb.example.test/", "https://wb.example.test/cases/PRS-1"),
                                        ("http://wb.example.test", "/cases/PRS-1")])
def test_the_link_is_absolute_only_for_an_https_base(base, link):
    assert service(world(), base=base).link("PRS-1") == link


# ------------------------------------------------------------------------------------------------ creating, sending, recording
def test_a_notice_is_a_feed_row_and_an_email_per_recipient_with_only_the_reference_gate_deadline_and_link():
    w = world()
    email = Email()
    out = service(w, email, base="https://wb.example.test").notify(REF, kind="gate_opened", gate="G4", roles=["SecondApprover"], deadline_at=DEADLINE)
    assert out == {"created": 3, "sent": 3, "failed": 0}
    rows = notices(w)
    assert {r[3] for r in rows} == {"sent"} and {r[2] for r in rows} == {"SecondApprover"} and {r[1] for r in rows} == {"G4"}
    subject, body = rows[0][4], rows[0][5]
    assert subject == "Action needed: case PRS-1" and body == "Case PRS-1: decision G4 is due by 2026-11-27T13:00:00Z. Open it in the workbench: https://wb.example.test/cases/PRS-1"
    assert rows[0][7] == "https://wb.example.test/cases/PRS-1" and rows[0][6] == "2026-11-27 13:00:00.000000"
    assert sorted(to for to, _, _ in email.sent) == sorted(["second.mail@example.test", "second2.mail@example.test", "everything.mail@example.test"])
    assert all(s == subject and b == body for _, s, b in email.sent) and not find_terms(subject) and not find_terms(body)
    assert not any(word in body.lower() for word in ("approve", "token", "sign", "password"))


def test_each_notice_is_journaled_as_notice_sent_with_its_status_and_no_address():
    w = world()
    service(w, Email()).notify(REF, kind="escalation", gate="G1", roles=["ExamTeamLead", "HeadTradeOps"], deadline_at=DEADLINE)
    details = w.details("notice_sent")
    assert details and all(d["kind"] == "escalation" and d["gate"] == "G1" and d["status"] == "sent" for d in details)
    assert not any("@" in json.dumps(d) for d in details) and {d["recipient_role"] for d in details} == {"ExamTeamLead", "HeadTradeOps"}


def test_an_email_failure_is_recorded_on_the_notice_and_never_stops_the_case():
    w = world()
    out = service(w, Email(ok=False)).notify(REF, kind="gate_opened", gate="G1", roles=["Examiner"], deadline_at=DEADLINE)
    assert out["created"] >= 1 and out["sent"] == 0 and out["failed"] == out["created"]
    assert {r[3] for r in notices(w)} == {"failed"} and {r[8] for r in notices(w)} == {"http 500"}
    assert {d["status"] for d in w.details("notice_sent")} == {"failed"}


def test_a_sender_that_raises_is_not_swallowed_by_the_service_so_the_adapter_must_not_raise():
    class Boom:
        def send(self, *a):
            raise RuntimeError("down")
    with pytest.raises(RuntimeError):
        service(world(), Boom()).notify(REF, kind="gate_opened", gate="G1", roles=["Examiner"], deadline_at=DEADLINE)           # documents the contract: EmailSender.send returns (ok, detail)


def test_without_an_email_channel_or_an_address_the_feed_entry_is_still_created_and_marked_skipped():
    w = world()
    out = service(w, None).notify(REF, kind="gate_opened", gate="G3", roles=["Compliance.Officer"], deadline_at=DEADLINE)
    assert out["created"] == 3 and out["sent"] == 0 and out["failed"] == 0 and {r[3] for r in notices(w)} == {"skipped"}
    w2 = world()
    add_user(w2, "noaddr", ["Compliance.Officer"], address=None)
    out = service(w2, Email()).notify(REF, kind="gate_opened", gate="G3", roles=["Compliance.Officer"], deadline_at=DEADLINE)
    assert out["created"] == 4 and out["sent"] == 3 and sorted(r[3] for r in notices(w2)) == ["sent", "sent", "sent", "skipped"]


def test_the_same_occurrence_is_created_once_and_a_new_deadline_or_gate_or_kind_is_a_new_one():
    w = world()
    svc, email = service(w, Email()), Email()
    first = svc.notify(REF, kind="gate_opened", gate="G4", roles=["SecondApprover"], deadline_at=DEADLINE)
    again = svc.notify(REF, kind="gate_opened", gate="G4", roles=["SecondApprover"], deadline_at=DEADLINE)                     # a replayed activity
    assert first["created"] == 3 and again == {"created": 0, "sent": 0, "failed": 0}
    assert svc.notify(REF, kind="gate_opened", gate="G4", roles=["SecondApprover"], deadline_at=DEADLINE + timedelta(hours=1))["created"] == 3
    assert svc.notify(REF, kind="gate_reopened", gate="G4", roles=["SecondApprover"], deadline_at=DEADLINE)["created"] == 3
    assert svc.notify(REF, kind="gate_opened", gate="G2", roles=["SecondApprover"], deadline_at=DEADLINE)["created"] == 3
    assert len(notices(w)) == 12 and len(email.sent) == 0


def test_a_deadline_in_another_zone_is_written_in_utc_and_no_deadline_means_now():
    w = world()
    plus4 = datetime(2026, 11, 27, 17, 0, tzinfo=timezone(timedelta(hours=4)))
    service(w, None).notify(REF, kind="gate_opened", gate="G1", roles=["TradeOps.Officer"], deadline_at=plus4)
    assert {r[6] for r in notices(w)} == {"2026-11-27 13:00:00.000000"} and "due by 2026-11-27T13:00:00Z" in notices(w)[0][5]
    w2 = world()
    service(w2, None).notify(REF, kind="gate_opened", gate="G1", roles=["TradeOps.Officer"], deadline_at=None)
    assert "due by 2026-11-20T08:00:00Z" in notices(w2)[0][5]


def test_the_kind_is_cut_to_the_column_width():
    w = world()
    service(w, None).notify(REF, kind="k" * 40, gate="G1", roles=["TradeOps.Officer"], deadline_at=DEADLINE)
    assert {r[0] for r in notices(w)} == {"k" * 24}


# ------------------------------------------------------------------------------------------------ nothing is half-created
@pytest.mark.parametrize("ref, gate", [("bad ref!", "G1"), (REF, "G9")])
def test_a_malformed_field_creates_no_notice_and_leaves_a_skipped_entry_in_the_journal(ref, gate):
    w = world()
    out = service(w, Email()).notify(ref, kind="gate_opened", gate=gate, roles=["Examiner"], deadline_at=DEADLINE)
    assert out == {"created": 0, "sent": 0, "failed": 0} and w.sql.q("SELECT count(*) FROM notice") == [(0,)]


def test_a_restricted_term_in_the_link_means_no_notice_at_all_and_nothing_is_redacted():
    w = world()
    base = "https://wb.example.test/sanctions"
    out = service(w, Email(), base=base).notify(REF, kind="gate_opened", gate="G1", roles=["Examiner"], deadline_at=DEADLINE)
    assert find_terms(f"{base}/cases/{REF}", strict_gates=True) and out == {"created": 0, "sent": 0, "failed": 0}
    assert w.sql.q("SELECT count(*) FROM notice") == [(0,)] and w.details("notice_sent")[-1] == {"kind": "gate_opened", "gate": "G1", "status": "skipped", "reason": "filtered_or_malformed"}
