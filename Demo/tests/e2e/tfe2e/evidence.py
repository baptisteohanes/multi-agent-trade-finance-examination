"""What a scenario run records: the steps taken, the gate evidence, named attempt outcomes, and a read-only snapshot of the estate taken at the end through the public APIs.

Nothing here holds a token, a password or document text. Values copied from API answers are redacted and capped before they are written.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .util import redact, redact_obj, utc_iso

TERMINAL = ("SEALED",)
CONSOLE_PATHS = {"tf": "credits", "cbs": "holds", "aml": "alerts", "pay": "instructions", "scr": "runs"}


@dataclass
class StepRecord:
    step: int
    actor: str
    action: str
    status: str                                   # ok | expected-refusal | failed | skipped
    http: int | None = None
    code: str | None = None
    detail: str = ""
    at: str = field(default_factory=utc_iso)
    upstream: str | None = None                   # the upstream refusal code behind ``code`` (workbench ``data.upstream``), when the answer carried one

    def to_json(self) -> dict[str, Any]:
        return {"step": self.step, "actor": self.actor, "action": self.action, "status": self.status, "http": self.http, "code": self.code, "upstream": self.upstream,
                "detail": redact_obj(self.detail), "at": self.at}


@dataclass
class GateEvidence:
    """Interfaces section 4.4, per gate: who signed what, with how fresh an authentication, and the correlation ids. No token value."""
    scenario_id: str
    presentation_ref: str
    gate: str
    decision: str
    persona: str
    http: int
    token_id: str | None
    approver_oid: str | None
    auth_time_age_s: float | None
    durable_instance_id: str
    foundry_run_ids: list[str] = field(default_factory=list)
    outcome: str = ""
    at: str = field(default_factory=utc_iso)
    upstream: str | None = None                   # the upstream refusal code behind a refused answer (e.g. UNKNOWN_KID under EVENT_NOT_RAISED)

    def to_json(self) -> dict[str, Any]:
        return {"scenarioId": self.scenario_id, "presentation_ref": self.presentation_ref, "gate": self.gate, "decision": self.decision, "persona": self.persona, "http": self.http,
                "token_id": self.token_id, "approver_oid": self.approver_oid, "auth_time_age_s": None if self.auth_time_age_s is None else round(self.auth_time_age_s, 1),
                "durable_instance_id": self.durable_instance_id, "foundry_run_ids": self.foundry_run_ids, "outcome": self.outcome, "upstream": self.upstream, "at": self.at}


@dataclass
class Skip:
    what: str
    reason: str                                  # a stable reason code, then free text: NO_PUBLIC_API, NEEDS_EXTRA_ROLE, SEED_OP_UNAVAILABLE, NOT_AUTOMATED, ...


@dataclass
class Snapshot:
    """Read-only views taken after the steps, as the personas entitled to them. ``None`` means the read failed (the check then fails or skips with that reason)."""
    replay: dict[str, Any] | None = None
    export: dict[str, Any] | None = None
    case: dict[str, Any] | None = None             # the auditor's projection
    consoles: dict[str, Any] = field(default_factory=dict)      # service -> raw answer
    notices: dict[str, list[dict[str, Any]]] = field(default_factory=dict)      # persona -> feed
    errors: dict[str, str] = field(default_factory=dict)

    # ---- derived views
    @property
    def events(self) -> list[dict[str, Any]]:
        return [t for t in (self.replay or {}).get("timeline", []) if t.get("kind") == "event"]

    def events_of(self, *types: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("title") in types]

    @property
    def state_sequence(self) -> list[str]:
        """The states the case went through, from the ``state_changed`` events (consecutive repeats removed)."""
        seq: list[str] = []
        for e in self.events_of("state_changed"):
            to = (e.get("detail") or {}).get("to")
            if to and (not seq or seq[-1] != to):
                seq.append(to)
        return seq

    @property
    def final_state(self) -> str | None:
        seq = self.state_sequence
        if seq:
            return seq[-1]
        return ((self.case or {}).get("state")) or (((self.replay or {}).get("case") or {}).get("state"))

    @property
    def decisions(self) -> list[dict[str, Any]]:
        return [t for t in (self.replay or {}).get("timeline", []) if t.get("kind") == "decision"]

    def proposals(self, agent: str | None = None) -> list[dict[str, Any]]:
        out = [t for t in (self.replay or {}).get("timeline", []) if t.get("kind") == "proposal"]
        return [p for p in out if agent is None or p.get("agent") in (agent, "tf-" + agent) or str(p.get("agent", "")).endswith(agent)]

    def latest_output(self, agent: str) -> dict[str, Any]:
        ps = self.proposals(agent)
        return (ps[-1].get("output") or {}) if ps else {}

    def console_rows(self, service: str, ref: str | None = None) -> list[dict[str, Any]]:
        return rows_of(self.consoles.get(service), ref)

    def to_summary(self) -> dict[str, Any]:
        return {"states": self.state_sequence, "events": [e.get("title") for e in self.events][:80], "decisions": [f"{d.get('gate')}:{d.get('decision')}" for d in self.decisions],
                "errors": self.errors}


def rows_of(payload: Any, ref: str | None = None) -> list[dict[str, Any]]:
    """The rows of a simulator console answer: a bare list, or the first list in an object (``items``, ``holds``, ``instructions``, ...). Filtered to one presentation when ``ref`` is given."""
    rows: list[Any] = []
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        for key in ("items", "rows", "results", "holds", "alerts", "instructions", "exceptions", "runs", "credits", "approved_cases", "cases"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        else:
            for v in payload.values():
                if isinstance(v, list) and (not v or isinstance(v[0], dict)):
                    rows = v
                    break
    rows = [r for r in rows if isinstance(r, dict)]
    return [r for r in rows if r.get("presentation_ref") == ref] if ref else rows


@dataclass
class PresentationRun:
    scenario_id: str
    label: str                                    # "main" or a variant label
    pack_id: str
    ref: str | None = None
    registered_http: int | None = None
    steps: list[StepRecord] = field(default_factory=list)
    gates: list[GateEvidence] = field(default_factory=list)
    attempts: dict[str, dict[str, Any]] = field(default_factory=dict)      # named outcomes of negative attempts: {"self_approval": {"http": 403, "code": "SELF_APPROVAL"}}
    skips: list[Skip] = field(default_factory=list)
    notes: dict[str, Any] = field(default_factory=dict)
    finding_map: dict[str, str | None] = field(default_factory=dict)       # oracle finding id -> actual finding id
    extra_findings: list[str] = field(default_factory=list)                 # actual findings no oracle finding explains
    field_review: dict[str, Any] = field(default_factory=dict)              # counts and flagged fields of the review step
    snap: Snapshot = field(default_factory=Snapshot)

    def attempt(self, name: str, http: int | None, code: str | None = None, **extra: Any) -> None:
        self.attempts[name] = {"http": http, "code": code, **extra}

    def skip(self, what: str, reason: str) -> None:
        self.skips.append(Skip(what, reason))

    def foundry_run_ids(self) -> list[str]:
        ids: list[str] = []
        for e in self.snap.events:
            rid = e.get("foundry_run_id")
            if rid and rid not in ids:
                ids.append(str(rid))
        return ids


DEFAULT_NOTICE_PERSONAS = ("examiner", "sharia", "compliance", "approver2", "headops", "examlead", "tradeops")
# The scenario expectations (``expected.runtime`` keys) that read something beyond the auditor's views. The personas of those reads must be signed in (and have a Temporary Access Pass under
# ``--auto-sign-in``), so they are worked out BEFORE the run (``scenarios.personas_needed``) and not discovered at the end of it.
NOTICE_KEYS = frozenset({"notices", "notice", "body_fields_only", "approval_possible_from_email"})
PAYMENTS_OPS_KEYS = frozenset({"payments_ops_list_shows_item"})


@dataclass(frozen=True)
class SnapshotPlan:
    """What the end-of-run snapshot reads for one scenario besides the auditor's views: the recipients' notice feeds and the payments-operations list."""
    notice_personas: tuple[str, ...] = ()
    payments_ops: bool = False

    @property
    def personas(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.notice_personas + (("payments",) if self.payments_ops else ())))


def snapshot_plan(runtime_keys: Iterable[str]) -> SnapshotPlan:
    keys = set(runtime_keys)
    return SnapshotPlan(DEFAULT_NOTICE_PERSONAS if keys & NOTICE_KEYS else (), bool(keys & PAYMENTS_OPS_KEYS))


def read_failure(exc: BaseException) -> str:
    """A short, redacted reason for a read that raised (a sign-in that could not start, a transport error): ``SIGN_IN TAP_MISSING`` or ``ExcType: message``."""
    reason = getattr(exc, "reason", None)
    if reason:
        return redact(f"SIGN_IN {reason}: {str(exc)[:160]}")
    return redact(f"{type(exc).__name__}: {str(exc)[:160]}")


def collect_snapshot(api: Any, ref: str, *, consoles: Iterable[str] = ("tf", "cbs", "aml", "pay", "scr"), notice_personas: Iterable[str] = DEFAULT_NOTICE_PERSONAS, payments_ops: bool = True) -> Snapshot:
    """Read the estate through the auditor (replay, export, consoles, case) and, when asked, the notice feeds of the recipients and the payments-operations list. Only GETs.

    Every read is independent: one that cannot be done (an HTTP error, or a persona that cannot sign in, e.g. ``TAP_MISSING``) is recorded in ``snap.errors`` under its own key and the others still run,
    so one missing persona never discards the rest of the evidence. An unreadable view is recorded, not guessed."""
    snap = Snapshot()

    def read(key: str, fn: Callable[[], Any]) -> Any:
        try:
            r = fn()
        except Exception as exc:  # noqa: BLE001 - a sign-in or transport failure of one read is that read's error, never the end of the snapshot
            snap.errors[key] = read_failure(exc)
            return None
        if not r.ok:
            snap.errors[key] = f"HTTP {r.status} {r.code or ''}".strip()
            return None
        return r

    r = read("replay", lambda: api.replay(ref))
    if r is not None and isinstance(r.data, dict):
        snap.replay = r.data
    elif r is not None:
        snap.errors["replay"] = "NOT_AN_OBJECT"
    r = read("export", lambda: api.export(ref))
    if r is not None and isinstance(r.data, dict):
        snap.export = r.data
    elif r is not None:
        snap.errors["export"] = "NOT_AN_OBJECT"
    r = read("case", lambda: api.case("auditor", ref))
    if r is not None and isinstance(r.data, dict):
        snap.case = r.data
    elif r is not None:
        snap.errors["case"] = "NOT_AN_OBJECT"
    for svc in consoles:
        r = read(f"console_{svc}", lambda svc=svc: api.console("auditor", svc, CONSOLE_PATHS[svc]))
        if r is not None:
            snap.consoles[svc] = r.data
    if "pay" in snap.consoles:                                     # the hub's exception list, as the auditor and as payments operations see it
        r = read("pay_exceptions", lambda: api.console("auditor", "pay", "exceptions"))
        if r is not None:
            snap.consoles["pay_exceptions"] = r.data
        if payments_ops:
            r = read("payments_ops", lambda: api.payment_exceptions("payments"))
            if r is not None:
                snap.consoles["payments_ops"] = r.data
    for p in notice_personas:
        r = read(f"notices_{p}", lambda p=p: api.notices(p))
        if r is not None and isinstance(r.data, dict):
            snap.notices[p] = [n for n in (r.data.get("notices") or []) if n.get("presentation_ref") == ref]
        elif r is not None:
            snap.errors[f"notices_{p}"] = "NOT_AN_OBJECT"
    return snap
