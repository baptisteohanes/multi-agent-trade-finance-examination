"""Journal chain integrity (interfaces section 16)."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from tfdemo_common.journal import EVENT_TYPES, GENESIS_HASH, JournalError, JournalWriter, build_entry, verify_chain

T0 = datetime(2026, 11, 20, 9, 0, 0, 123456, tzinfo=timezone.utc)


def chain(n=5, ref="TF-1"):
    entries, prev = [], None
    for i in range(n):
        prev = build_entry(prev, presentation_ref=ref, event_type="state_changed", actor="actor-1", payload={"i": i}, at=T0 + timedelta(seconds=i))
        entries.append(prev)
    return entries


# ------------------------------------------------------------------ pure chain
def test_chain_is_linked_and_verifies():
    entries = chain()
    assert entries[0].prev_hash == GENESIS_HASH and [e.seq for e in entries] == [1, 2, 3, 4, 5]
    assert all(entries[i].prev_hash == entries[i - 1].entry_hash for i in range(1, 5))
    result = verify_chain(entries)
    assert result.ok and result.count == 5 and result.broken_seq is None
    assert verify_chain([]).ok


def test_entry_hash_is_deterministic_and_content_sensitive():
    a, b = chain(2), chain(2)
    assert a == b
    c = build_entry(None, presentation_ref="TF-1", event_type="state_changed", actor="actor-1", payload={"i": 0}, at=T0, foundry_run_id="run-1")
    assert c.entry_hash != a[0].entry_hash


@pytest.mark.parametrize(
    "tamper, reason_part",
    [
        (lambda es: es[:2] + [replace(es[2], event_type="sealed")] + es[3:], "entry_hash"),
        (lambda es: es[:2] + [replace(es[2], actor="someone-else")] + es[3:], "entry_hash"),
        (lambda es: es[:2] + [replace(es[2], payload_hash="1" * 64)] + es[3:], "entry_hash"),
        (lambda es: es[:2] + [replace(es[2], at=es[2].at + timedelta(microseconds=1))] + es[3:], "entry_hash"),
        (lambda es: es[:2] + [replace(es[2], foundry_run_id="run-x")] + es[3:], "entry_hash"),
        (lambda es: es[:2] + es[3:], "sequence"),                                       # an entry deleted
        (lambda es: es[:1] + [es[2], es[1]] + es[3:], "sequence"),                      # reordered
        (lambda es: es + [replace(es[-1], seq=5)], "sequence"),                         # duplicate seq
        (lambda es: es[:2] + [replace(es[2], prev_hash="2" * 64)] + es[3:], "prev_hash"),
        (lambda es: [replace(es[0], prev_hash="3" * 64)] + es[1:], "prev_hash"),
        (lambda es: es[:2] + [replace(es[2], entry_hash="zz")] + es[3:], "malformed"),
        (lambda es: es[:2] + [replace(es[2], presentation_ref="TF-2")] + es[3:], "mixed"),
    ],
)
def test_tampering_is_detected(tamper, reason_part):
    result = verify_chain(tamper(chain()))
    assert not result.ok and reason_part in result.reason


def test_rewriting_one_entry_and_recomputing_only_its_hash_breaks_the_next_link():
    entries = chain()
    forged = build_entry(entries[1], presentation_ref="TF-1", event_type="sealed", actor="actor-1", payload={"i": 2}, at=T0 + timedelta(seconds=2))
    result = verify_chain(entries[:2] + [forged] + entries[3:])
    assert not result.ok and result.broken_seq == 4


# ------------------------------------------------------------------ writer (sqlite stands in for SQL Server: same ? parameters and column list)
@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.execute("ATTACH DATABASE ':memory:' AS wf")
    conn.execute(
        "CREATE TABLE wf.journal (presentation_ref TEXT NOT NULL, seq INTEGER NOT NULL, event_type TEXT NOT NULL, actor TEXT NOT NULL, payload_hash TEXT NOT NULL, "
        "prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL UNIQUE, at TEXT NOT NULL, foundry_run_id TEXT NULL, PRIMARY KEY (presentation_ref, seq))"
    )
    return conn


def ticking_clock():
    state = {"t": T0}

    def clock():
        state["t"] += timedelta(microseconds=7)
        return state["t"]

    return clock


def test_writer_appends_a_verifiable_chain_per_presentation(db):
    writer = JournalWriter(clock=ticking_clock())
    cur = db.cursor()
    for i in range(3):
        writer.append(cur, "TF-1", "state_changed", "oid-1", {"to": f"S{i}"})
    writer.append(cur, "TF-2", "gate_opened", "oid-2", {"gate": "G1"}, foundry_run_id="run-9")
    chain1 = writer.read_chain(cur, "TF-1")
    assert [e.seq for e in chain1] == [1, 2, 3] and chain1[0].prev_hash == GENESIS_HASH
    assert writer.verify(cur, "TF-1").ok and writer.verify(cur, "TF-2").ok
    other = writer.read_chain(cur, "TF-2")
    assert other[0].seq == 1 and other[0].prev_hash == GENESIS_HASH and other[0].foundry_run_id == "run-9"
    assert chain1[0].at.tzinfo is not None and chain1[0].at.microsecond != 0       # microsecond precision survives the round trip


def test_stored_tampering_is_caught_on_read(db):
    writer = JournalWriter(clock=ticking_clock())
    cur = db.cursor()
    for _ in range(3):
        writer.append(cur, "TF-1", "state_changed", "oid-1", {})
    db.execute("UPDATE wf.journal SET actor = 'mallory' WHERE seq = 2")
    result = writer.verify(cur, "TF-1")
    assert not result.ok and result.broken_seq == 2
    db.execute("UPDATE wf.journal SET actor = 'oid-1' WHERE seq = 2")
    db.execute("DELETE FROM wf.journal WHERE seq = 2")
    assert not writer.verify(cur, "TF-1").ok


class RacyCursor:
    """Lets a competing writer take the next sequence number between this writer's read and its insert."""

    def __init__(self, cursor, rival):
        self._cursor, self._rival, self.raced = cursor, rival, False

    def execute(self, sql, params=()):
        if sql.startswith("INSERT") and not self.raced:
            self.raced = True
            self._rival()
        return self._cursor.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._cursor, name)


def test_concurrent_writer_never_forks_the_chain(db):
    clock = ticking_clock()
    writer = JournalWriter(clock=clock)
    cur = db.cursor()
    writer.append(cur, "TF-1", "state_changed", "oid-1", {})
    racy = RacyCursor(cur, lambda: writer.append(db.cursor(), "TF-1", "gate_opened", "oid-2", {}))
    entry = writer.append(racy, "TF-1", "state_changed", "oid-1", {"after": "race"})
    assert racy.raced and entry.seq == 3
    entries = writer.read_chain(cur, "TF-1")
    assert [e.event_type for e in entries] == ["state_changed", "gate_opened", "state_changed"]
    assert writer.verify(cur, "TF-1").ok


def test_writer_gives_up_when_it_keeps_losing(db):
    writer = JournalWriter(clock=ticking_clock(), max_retries=2)
    cur = db.cursor()

    class AlwaysLoses(RacyCursor):
        def execute(self, sql, params=()):
            if sql.startswith("INSERT"):
                self._rival()
            return self._cursor.execute(sql, params)

    losing = AlwaysLoses(cur, lambda: writer.append(db.cursor(), "TF-1", "gate_opened", "oid-2", {}))
    with pytest.raises(JournalError):
        writer.append(losing, "TF-1", "state_changed", "oid-1", {})


def test_writer_validates_input(db):
    writer, cur = JournalWriter(clock=ticking_clock()), db.cursor()
    with pytest.raises(ValueError):
        writer.append(cur, "TF-1", "invented_event", "oid-1")
    with pytest.raises(ValueError):
        writer.append(cur, "", "state_changed", "oid-1")
    with pytest.raises(ValueError):
        writer.append(cur, "TF-1", "state_changed", "x" * 65)
    for forbidden in ({"password": "x"}, {"nested": {"text": "document words"}}, {"items": [{"Authorization": "Bearer x"}]}):
        with pytest.raises(ValueError):
            writer.append(cur, "TF-1", "state_changed", "oid-1", forbidden)
    assert db.execute("SELECT COUNT(*) FROM wf.journal").fetchone()[0] == 0
    with pytest.raises(ValueError):
        JournalWriter(table="wf.journal; DROP TABLE x")


def test_event_names_match_the_contract():
    assert {"escalation_fired", "breach_fired", "agent_stopped", "agent_rearmed", "sealed", "hold_released", "payment_submitted"} <= EVENT_TYPES
    assert len(EVENT_TYPES) == 18
