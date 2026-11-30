"""Writes the journal fixture shared by the browser test (``web/src/__fixtures__/journal-chain.json``) and the Python test that keeps it current.

    python tools/make_journal_fixture.py

The chain is built with ``tfdemo_common.journal`` (the writer of the real journal), fixed instants, a non-ASCII actor and a null and a non-null ``foundry_run_id``, so the browser's
canonical JSON and SHA-256 are checked against the Python implementation on the same bytes.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "common"))

from tfdemo_common.journal import build_entry, format_at, verify_chain  # noqa: E402

TARGET = HERE.parent / "web" / "src" / "__fixtures__" / "journal-chain.json"


def build() -> dict:
    t0 = datetime(2026, 11, 20, 9, 0, 0, 123456, tzinfo=timezone.utc)
    events = [
        ("state_changed", "workflow", {"from": "", "to": "RECEIVED"}, None),
        ("agent_step_started", "11111111-2222-4333-8444-555555555555", {"agent": "extraction"}, "run_01"),
        ("gate_decided", "مستخدم-اختبار", {"gate": "G2", "decision": "approve"}, None),
        ("sealed", "workflow", {}, None),
    ]
    previous, entries, objects = None, [], []
    for i, (event_type, actor, payload, run) in enumerate(events):
        previous = build_entry(previous, presentation_ref="PRS-FIXTURE", event_type=event_type, actor=actor, payload=payload, at=t0.replace(second=i), foundry_run_id=run)
        objects.append(previous)
        entries.append({"presentation_ref": previous.presentation_ref, "seq": previous.seq, "event_type": previous.event_type, "actor": previous.actor, "payload_hash": previous.payload_hash,
                        "prev_hash": previous.prev_hash, "entry_hash": previous.entry_hash, "at": format_at(previous.at), "foundry_run_id": previous.foundry_run_id})
    assert verify_chain(objects).ok
    return {"rows": entries}


if __name__ == "__main__":
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {TARGET}")
