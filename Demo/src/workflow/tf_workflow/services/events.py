"""Workflow events and the hash-chained journal: every transition writes both, in the caller's transaction (interfaces section 16).

``wf.workflow_event`` is the event log behind replay; ``wf.journal`` is the append-only, hash-chained ledger (``tfdemo_common.journal``). Both carry the Foundry run id
where an agent step is involved, so replay can correlate Foundry traces with the Durable instance (the instance id travels in the event detail). Details hold references
and counts only: never document text, tokens or names (the journal writer refuses sensitive keys).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from tfdemo_common.journal import JournalWriter

SYSTEM_REF = "SYS-KILLSWITCH"        # journal chain of control actions that belong to no presentation (stop and re-arm); see the change record


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


class EventRecorder:
    def __init__(self, actor: str, *, clock: Callable[[], datetime] | None = None, journal: JournalWriter | None = None) -> None:
        self._actor = actor[:64]
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._journal = journal or JournalWriter(clock=self._clock)

    @property
    def actor(self) -> str:
        return self._actor

    def chain(self, cur: Any, presentation_ref: str) -> dict[str, Any]:
        """The journal chain of a presentation as sealing reports it: entry count, head hash and whether the hash chain verifies."""
        entries = self._journal.read_chain(cur, presentation_ref)
        check = self._journal.verify(cur, presentation_ref)
        return {"entries": len(entries), "head_hash": entries[-1].entry_hash if entries else None, "verified": check.ok}

    def record(
        self, cur: Any, presentation_ref: str, event_type: str, *, actor: str | None = None, caught_up: bool | None = None, foundry_run_id: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        who = (actor or self._actor)[:64]
        cur.execute(
            "INSERT INTO wf.workflow_event (presentation_ref, event_type, occurred_at, actor, caught_up, foundry_run_id, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (presentation_ref, event_type, _stamp(self._clock()), who, None if caught_up is None else int(caught_up), foundry_run_id,
             json.dumps(dict(detail), ensure_ascii=False, separators=(",", ":")) if detail else None),
        )
        self._journal.append(cur, presentation_ref, event_type, who, dict(detail) if detail else None, foundry_run_id=foundry_run_id)
