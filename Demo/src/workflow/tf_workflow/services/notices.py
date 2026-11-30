"""Notices (interfaces section 15): the in-app feed (``wf.notice``) and ACS email.

* The body is built ONLY by ``tfdemo_common.tipping_off.build_notice``: case reference, gate, deadline and deep link, after the tipping-off filter; a malformed field or a restricted term
  anywhere in it means no notice is created at all (nothing is redacted into a half notice). Approval is never possible from the message.
* Recipients are the holders of the role the notice is for (``dir.user_directory.roles``), read from the directory, never from the request; a user who also holds the relationship-manager
  role is never a recipient (the RM audience sees neutral statuses only). The email goes to ``notify_address`` (the demo user's ``otherMails``); a user without an address still gets the feed entry.
* The send status is recorded on the notice row (``sent``, ``failed``, ``skipped``); a failed send never stops the case.
* Idempotent per occurrence: a replayed activity finds the notice it already created (same case, kind, gate, recipient and deadline) and creates nothing twice.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from tfdemo_common.sql import rows_as_dicts
from tfdemo_common.tipping_off import RM_ROLE, TippingOffError, build_notice

from .casedata import jloads
from .clients import EmailSender
from .db import Db
from .events import EventRecorder
from .gates import stamp


class NoticeService:
    def __init__(self, db: Db, events: EventRecorder, email: EmailSender | None, *, link_base: str = "", clock: Callable[[], datetime] | None = None) -> None:
        self._db, self._events, self._email = db, events, email
        self._base = link_base.rstrip("/")
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def recipients(self, roles: list[str]) -> list[dict[str, Any]]:
        wanted = set(roles) - {RM_ROLE}
        with self._db.tx() as cur:
            cur.execute("SELECT oid, upn, roles, notify_address FROM dir.user_directory WHERE enabled = 1 ORDER BY upn")
            users = rows_as_dicts(cur)
        out = []
        for u in users:
            held = set(jloads(u["roles"], []) or [])
            if RM_ROLE in held:
                continue                                                   # never the RM audience, whatever else the user holds
            match = sorted(held & wanted)
            if match:
                out.append({"oid": str(u["oid"]).lower(), "role": match[0], "address": (u["notify_address"] or "").strip() or None})
        return out

    def link(self, ref: str) -> str:
        return f"{self._base}/cases/{ref}" if self._base.startswith("https://") else f"/cases/{ref}"

    def notify(self, ref: str, *, kind: str, gate: str, roles: list[str], deadline_at: datetime | None) -> dict[str, Any]:
        deadline = (deadline_at or self._clock()).astimezone(timezone.utc)
        try:
            content = build_notice(ref, gate, deadline.strftime("%Y-%m-%dT%H:%M:%SZ"), self.link(ref))
        except (ValueError, TippingOffError):
            with self._db.tx() as cur:
                self._events.record(cur, ref, "notice_sent", detail={"kind": kind, "gate": gate, "status": "skipped", "reason": "filtered_or_malformed"})
            return {"created": 0, "sent": 0, "failed": 0}
        created = sent = failed = 0
        for r in self.recipients(roles):
            with self._db.tx() as cur:
                cur.execute("SELECT 1 FROM wf.notice WHERE presentation_ref = ? AND kind = ? AND gate = ? AND recipient_oid = ? AND deadline_at = ?", (ref, kind[:24], gate, r["oid"], stamp(deadline)))
                if cur.fetchone():
                    continue
                notice_id = str(uuid.uuid4())
                cur.execute("INSERT INTO wf.notice (notice_id, presentation_ref, kind, gate, recipient_oid, recipient_role, subject, body, deadline_at, deep_link, created_at, send_status) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
                            (notice_id, ref, kind[:24], gate, r["oid"], r["role"], content["subject"], content["body"], stamp(deadline), self.link(ref), stamp(self._clock())))
            created += 1
            status, detail = "skipped", "no email channel or address"
            if self._email is not None and r["address"]:
                ok, detail = self._email.send(r["address"], content["subject"], content["body"])
                status = "sent" if ok else "failed"
            sent += status == "sent"
            failed += status == "failed"
            with self._db.tx() as cur:
                cur.execute("UPDATE wf.notice SET send_status = ?, send_attempted_at = ?, send_detail = ? WHERE notice_id = ?", (status, stamp(self._clock()), detail[:200], notice_id))
                self._events.record(cur, ref, "notice_sent", detail={"kind": kind, "gate": gate, "recipient_role": r["role"], "status": status})
        return {"created": created, "sent": sent, "failed": failed}
