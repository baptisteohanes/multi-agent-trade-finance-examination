"""Hash-chained journal writer and verifier (interfaces section 16; table ``wf.journal``, an append-only ledger table).

Each entry binds its predecessor: ``entry_hash = SHA-256(canonical JSON of {presentation_ref, seq, event_type, actor, payload_hash,
prev_hash, at, foundry_run_id})``, and ``prev_hash`` is the ``entry_hash`` of the previous entry **of the same presentation** (64 zeros for the
first). ``seq`` is 1-based per presentation. Only the hash of the payload is stored (the payload belongs in the decision record), so the journal
carries no personal data beyond the actor id (an oid or app id).

Concurrency: two writers can read the same last entry. The primary key ``(presentation_ref, seq)`` then rejects the second insert and
:meth:`JournalWriter.append` re-reads and retries, so the chain never forks. The writer uses portable ``?`` parameters and a column list, and
works on pyodbc and on sqlite3 (the unit tests).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .hashing import canonical_json, is_sha256_hex, sha256_hex
from .redact import SENSITIVE_KEYS
from .sql import is_integrity_error

GENESIS_HASH = "0" * 64

# interfaces section 16 (wf.workflow_event.event_type values)
EVENT_TYPES = frozenset(
    {
        "state_changed", "gate_opened", "gate_decided", "escalation_fired", "breach_fired", "agent_step_started",
        "agent_step_completed", "agent_step_failed", "tool_approval_decided", "hold_placed", "hold_released", "notice_sent",
        "agent_stopped", "agent_rearmed", "manual_queue_entered", "refusal_submitted", "payment_submitted", "sealed",
    }
)


class JournalError(RuntimeError):
    pass


@dataclass(frozen=True)
class JournalEntry:
    presentation_ref: str
    seq: int
    event_type: str
    actor: str
    payload_hash: str
    prev_hash: str
    entry_hash: str
    at: datetime                       # UTC, microsecond precision
    foundry_run_id: str | None = None


@dataclass(frozen=True)
class ChainVerification:
    ok: bool
    count: int
    broken_seq: int | None = None
    reason: str | None = None


def format_at(at: datetime) -> str:
    """Fixed-width UTC timestamp used in the hash: ``YYYY-MM-DDTHH:MM:SS.ffffffZ``."""
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_entry_hash(*, presentation_ref: str, seq: int, event_type: str, actor: str, payload_hash: str, prev_hash: str, at: datetime, foundry_run_id: str | None) -> str:
    return sha256_hex(
        canonical_json(
            {
                "presentation_ref": presentation_ref, "seq": seq, "event_type": event_type, "actor": actor,
                "payload_hash": payload_hash, "prev_hash": prev_hash, "at": format_at(at), "foundry_run_id": foundry_run_id,
            }
        )
    )


def payload_hash(payload: Mapping[str, Any] | None) -> str:
    return sha256_hex(canonical_json(dict(payload or {})))


def _check_payload(payload: Mapping[str, Any] | None) -> None:
    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for k, v in value.items():
                if str(k).lower().replace("-", "_") in SENSITIVE_KEYS:
                    raise ValueError(f"journal payload key {k!r} may carry a secret, a body or document text")
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)

    walk(payload or {})


def build_entry(
    previous: JournalEntry | None,
    *,
    presentation_ref: str,
    event_type: str,
    actor: str,
    payload: Mapping[str, Any] | None,
    at: datetime,
    foundry_run_id: str | None = None,
) -> JournalEntry:
    seq = 1 if previous is None else previous.seq + 1
    prev_hash = GENESIS_HASH if previous is None else previous.entry_hash
    p_hash = payload_hash(payload)
    at = at.astimezone(timezone.utc)
    return JournalEntry(
        presentation_ref, seq, event_type, actor, p_hash, prev_hash,
        compute_entry_hash(presentation_ref=presentation_ref, seq=seq, event_type=event_type, actor=actor, payload_hash=p_hash, prev_hash=prev_hash, at=at, foundry_run_id=foundry_run_id),
        at, foundry_run_id,
    )


def verify_chain(entries: Sequence[JournalEntry]) -> ChainVerification:
    """Check seq continuity, hash linkage and every ``entry_hash``. An empty chain is valid."""
    prev_hash = GENESIS_HASH
    ref = entries[0].presentation_ref if entries else None
    for index, e in enumerate(entries, start=1):
        if e.presentation_ref != ref:
            return ChainVerification(False, index - 1, e.seq, "mixed presentations")
        if e.seq != index:
            return ChainVerification(False, index - 1, e.seq, "sequence gap or reorder")
        if not (is_sha256_hex(e.payload_hash) and is_sha256_hex(e.prev_hash) and is_sha256_hex(e.entry_hash)):
            return ChainVerification(False, index - 1, e.seq, "malformed hash")
        if e.prev_hash != prev_hash:
            return ChainVerification(False, index - 1, e.seq, "prev_hash does not match the previous entry")
        expected = compute_entry_hash(
            presentation_ref=e.presentation_ref, seq=e.seq, event_type=e.event_type, actor=e.actor,
            payload_hash=e.payload_hash, prev_hash=e.prev_hash, at=e.at, foundry_run_id=e.foundry_run_id,
        )
        if e.entry_hash != expected:
            return ChainVerification(False, index - 1, e.seq, "entry_hash does not match the content")
        prev_hash = e.entry_hash
    return ChainVerification(True, len(entries))


def _parse_at(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    text = str(value).replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


class JournalWriter:
    def __init__(self, *, table: str = "wf.journal", clock: Callable[[], datetime] | None = None, max_retries: int = 8, strict_events: bool = True) -> None:
        if table not in ("wf.journal", "journal"):  # the second form is for the unit-test double
            raise ValueError("unexpected journal table")
        self._table = table
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._max_retries = max_retries
        self._strict = strict_events

    def read_chain(self, cursor: Any, presentation_ref: str) -> list[JournalEntry]:
        cursor.execute(
            f"SELECT seq, event_type, actor, payload_hash, prev_hash, entry_hash, at, foundry_run_id FROM {self._table} "
            "WHERE presentation_ref = ? ORDER BY seq",
            (presentation_ref,),
        )
        return [
            JournalEntry(presentation_ref, int(r[0]), r[1], r[2], str(r[3]).strip(), str(r[4]).strip(), str(r[5]).strip(), _parse_at(r[6]), r[7])
            for r in cursor.fetchall()
        ]

    def verify(self, cursor: Any, presentation_ref: str) -> ChainVerification:
        return verify_chain(self.read_chain(cursor, presentation_ref))

    def append(
        self,
        cursor: Any,
        presentation_ref: str,
        event_type: str,
        actor: str,
        payload: Mapping[str, Any] | None = None,
        *,
        foundry_run_id: str | None = None,
    ) -> JournalEntry:
        """Append one entry inside the caller's transaction (the caller commits). Returns the stored entry."""
        if self._strict and event_type not in EVENT_TYPES:
            raise ValueError(f"unknown journal event type {event_type!r}")
        if not presentation_ref or len(presentation_ref) > 32:
            raise ValueError("presentation_ref must be 1 to 32 characters")
        if not actor or len(actor) > 64:
            raise ValueError("actor must be 1 to 64 characters (an oid or an app id)")
        _check_payload(payload)

        last_error: Exception | None = None
        for _ in range(self._max_retries):
            cursor.execute(
                f"SELECT seq, entry_hash FROM {self._table} WHERE presentation_ref = ? ORDER BY seq DESC", (presentation_ref,)
            )
            row = cursor.fetchone()
            previous = None
            if row is not None:
                previous = JournalEntry(presentation_ref, int(row[0]), "", "", GENESIS_HASH, GENESIS_HASH, str(row[1]).strip(), self._clock())
            entry = build_entry(previous, presentation_ref=presentation_ref, event_type=event_type, actor=actor, payload=payload, at=self._clock(), foundry_run_id=foundry_run_id)
            try:
                cursor.execute(
                    f"INSERT INTO {self._table} (presentation_ref, seq, event_type, actor, payload_hash, prev_hash, entry_hash, at, foundry_run_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        entry.presentation_ref, entry.seq, entry.event_type, entry.actor, entry.payload_hash, entry.prev_hash, entry.entry_hash,
                        entry.at.strftime("%Y-%m-%d %H:%M:%S.%f"), entry.foundry_run_id,
                    ),
                )
                return entry
            except Exception as exc:
                if not is_integrity_error(exc):
                    raise
                last_error = exc
        raise JournalError("could not append: concurrent writers kept winning the sequence number") from last_error
