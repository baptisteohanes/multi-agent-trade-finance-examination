"""Step lease reader (interfaces 9 and 10.3: the adapters read ``tf.step_lease`` directly, a labelled demo shortcut).

A tool call is refused (403 ``NO_LEASE``) unless the workflow holds an active lease for that presentation and agent. The lease is the runner's statement
"this agent is working on this presentation now": the model cannot widen it, because ``presentation_ref`` of the call must equal the leased one and the
agent comes from the verified header API Management sets, never from the arguments.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol


@dataclass(frozen=True)
class Lease:
    presentation_ref: str
    step_id: str
    agent_name: str
    agent_version: str
    mode: str
    corpus_snapshot: str | None = None       # the rulebook snapshot pinned for this step: the search tools use it and never a value sent by the model


class LeaseStore(Protocol):
    def active(self, presentation_ref: str, agent_name: str) -> Lease | None: ...


class SqlLeaseStore:
    """SELECT on ``tf.step_lease`` only (the adapters' contained user holds no other table in ``tf``). Portable SQL: the instant is a parameter."""

    def __init__(self, connect: Callable[..., Any], *, clock: Callable[[], datetime] | None = None, max_wait_seconds: float = 75.0) -> None:
        self._connect = connect
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._max_wait = max_wait_seconds            # below the 90 s tool deadline: a serverless resume that is slower becomes `pending`, not a hung call

    def active(self, presentation_ref: str, agent_name: str) -> Lease | None:
        stamp = self._clock().astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
        try:
            connection = self._connect(max_wait_seconds=self._max_wait)
        except TypeError:                            # test doubles without the keyword
            connection = self._connect()
        try:
            cursor = connection.cursor()
            try:
                cursor.execute(
                    "SELECT step_id, agent_version, mode, corpus_snapshot FROM tf.step_lease WHERE presentation_ref = ? AND agent_name = ? AND closed_at IS NULL AND expires_at > ? ORDER BY opened_at DESC",
                    (presentation_ref, agent_name, stamp),
                )
                row = cursor.fetchone()
            finally:
                cursor.close()
        finally:
            connection.close()
        return Lease(presentation_ref, row[0], agent_name, row[1], row[2], (str(row[3]).strip() or None) if row[3] is not None else None) if row else None
