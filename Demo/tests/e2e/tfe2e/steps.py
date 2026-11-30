"""The persona actions of the scenario files, as steps against the workbench API.

Every action name used in ``Demo/data/dataset/scenarios`` is registered in :data:`ACTIONS` with its **capability**:

* ``public``         runs through the workbench API with the persona's own token;
* ``seed-op``        needs a scenario hook from ``Invoke-SeedOperation.ps1`` (the scenario SKIPs with the reason if the hook is unavailable);
* ``extra-role``     needs the optional ``-GrantExtraRole`` demo accounts (SKIP with the reason if not granted);
* ``observe``        waits for and reads what the system does by itself;
* ``direct-service`` cannot be done from outside the VNet (needs a ``Svc.*`` app token, a signed JWS or SQL); the step is a recorded SKIP, never a pass.

A step that gets an unexpected answer or a timeout raises :class:`StepAbort`; the scenario still collects its snapshot and every check reports on what was reached.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .api import ApiResult, WorkbenchApi
from .config import DEMO_ROOT, RunConfig
from .evidence import PresentationRun, StepRecord
from .personas import PERSONAS, SCENARIO_DECISION
from .scenarios import PackCatalog, PackInfo, Scenario
from .seedops import SeedOps
from .util import Clock, utc_iso


class StepAbort(RuntimeError):
    """The scenario cannot go on (an unexpected answer, a timeout, a state that never came). The message is recorded; checks still run on what exists.
    ``kind`` classifies the failure: ``timeout`` (a state or gate never came), ``unexpected-answer`` (the estate answered a refusal test with a success, or a flow step with an error),
    ``throttled`` (the workflow gave up on a saturated model deployment: one rerun after a cool-down, never at once), ``model-output-post-check`` (the case parked with POST_CHECKS_FAILED and every failed check judges
    what the model wrote, or the codes cannot be seen: one rerun at once, see :func:`park_kind`), ``model-dependent`` (the agents' answer differs from the oracle, e.g. UNEXPECTED_FINDING: one rerun), else ``harness``."""

    def __init__(self, message: str, kind: str = "harness") -> None:
        super().__init__(message)
        self.kind = kind


class ScenarioSkip(RuntimeError):
    """The scenario (or the rest of it) cannot be run at all from here; ``reason`` starts with a stable code."""


DEFECT_REASONS = frozenset({"EVENT_PAYLOAD_INVALID"})      # manual-queue reasons that no scenario expects and no wait can outlast (the workflow could not read the data of an event the runner sent)
DEFECT_REASON_PREFIXES = ("ISSUANCE_NOT_RECORDED",)         # reasons that carry a suffix (``ISSUANCE_NOT_RECORDED:<error>``): the officer's issuance record reached the workflow but the downstream call or the write failed; the flow waits for the event again, so a wait never ends (1020 s)
# Manual-queue reasons the WORKFLOW ITSELF does not block on: the overlay is on, but the flow went on (``phase_extraction`` records EXTRACTED right after the overlay for an extraction that ended
# ``needs_human`` with its fields saved: the examiner reviews every field one by one and the case moves on). A wait for a later state or gate must keep waiting through such a park (CS22 RJ-12, run
# 20261128T084040Z: the runner aborted on it while the examination was already running). Every other reason blocks a step and aborts the wait at once.
NON_BLOCKING_PARK_REASONS = frozenset({"EXTRACTION_NEEDS_HUMAN"})

# ---- model-output post-check parks
POST_CHECKS_FAILED = "POST_CHECKS_FAILED"                  # manual-queue reason: the workflow's post-checks (``runtime/post_checks.py``) rejected an agent's output
MODEL_OUTPUT_POST_CHECK = "model-output-post-check"         # StepAbort kind and the ``rerun_of`` value of the rerun entry: the park was caused by what the model wrote, so one rerun can come out differently
# Failed-check codes that judge what the MODEL wrote (a rerun is a new model call and can pass): the extraction's saved record (NOT_SAVED, INVALID_ID), the examination's citations, coverage and tipping-off
# (CITATION, COMPLETENESS, PRECHECK_NOT_RAISED, TIPPING_OFF), the Sharia memo (CONCLUSION_IN_MEMO, DEVIATION_NOT_REFERRED, SEQUENCE_MISREPORTED), the screening and release reports that disagree with the
# engine's or the hub's record (RESULTS_MISREPORTED, SUBMISSION_MISREPORTED, CHARGE_BEARER_MISMATCH), the supervisor's summary (PROHIBITED_CONTENT) and an output that is not the contracted shape (SCHEMA, WRONG_CASE).
# NOT in the list (a rerun meets the same cause): POST_CHECK_CRASHED (a defect in a check), DEPENDENCY_UNAVAILABLE, NO_CHECKS_DEFINED, FIELD_RULES_REFUSED (the extracted data breaks a field rule), CHARGE_BEARER_UNMAPPABLE
# (the credit's clause), SCREENING_BLOCKED / SCREENING_NEEDS_HUMAN / SCREENING_NO_RUN / SCREENING_RUN_UNKNOWN (a tool refused the call or the engine has no run) and HOLD_FAILSAFE (the workflow placed the hold itself).
MODEL_OUTPUT_CHECK_CODES = frozenset({"NOT_SAVED", "INVALID_ID", "CITATION", "COMPLETENESS", "PRECHECK_NOT_RAISED", "TIPPING_OFF", "CONCLUSION_IN_MEMO", "DEVIATION_NOT_REFERRED", "SEQUENCE_MISREPORTED",
                                      "RESULTS_MISREPORTED", "SUBMISSION_MISREPORTED", "CHARGE_BEARER_MISMATCH", "PROHIBITED_CONTENT", "SCHEMA", "WRONG_CASE"})


def is_defect_reason(reason: str | None) -> bool:
    """A park reason no wait can outlast and no scenario expects: fail fast, classed deterministic (no rerun)."""
    return bool(reason) and (reason in DEFECT_REASONS or str(reason).startswith(DEFECT_REASON_PREFIXES))


def check_codes(raw: Any) -> list[str] | None:
    """The failed-check codes of a ``manual_queue_entered`` detail (``checks``: a list of codes, or of ``{code, detail}``). ``None`` = not observable (absent or empty)."""
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    codes = [str(c.get("code")) if isinstance(c, Mapping) else str(c) for c in raw]
    return codes


def park_kind(reason: str | None, codes: list[str] | None) -> str:
    """The abort kind of an unexpected manual-queue park. ``POST_CHECKS_FAILED`` is model-output when every failed check code judges model output, or when the codes cannot be seen (decided by the reason
    alone, and the result says so). Any other reason, including ``AGENT_STEP_FAILED`` (a rerun meets the same ~4 min cut until the streaming fix ships), stays an unexpected answer (deterministic)."""
    if reason == POST_CHECKS_FAILED and (codes is None or all(c in MODEL_OUTPUT_CHECK_CODES for c in codes)):
        return MODEL_OUTPUT_POST_CHECK
    return "unexpected-answer"


def park_checks_text(run: PresentationRun) -> str:
    """`` ; checks A, B`` when the park's failed-check codes were seen, `` ; checks not observable`` for a POST_CHECKS_FAILED park whose event carries none, else nothing."""
    codes = run.notes.get("manual_queue_checks")
    if codes:
        return "; checks " + ", ".join(codes)
    return "; check codes not observable" if run.notes.get("manual_queue_reason") == POST_CHECKS_FAILED else ""


# ---------------------------------------------------------------------------------------------------------------- waits
AGENT_STEP_BUDGET_S = 600.0       # the deployed TF_AGENT_STEP_RATE_LIMIT_BUDGET_S (Demo/infra/main.bicepparam): wall time from a step's FIRST 429 to the give-up (MODEL_RATE_LIMITED)
PRE_BUDGET_HOLD_S = 190.0         # Foundry holds a refused call for 33 to 187 s (CS22 SH-6 diagnosis) BEFORE the first 429 reaches the workflow; that hold is not counted in the budget above
FINAL_CALL_S = 180.0              # the last, successful call after the 429s (120 to 180 s observed for an extraction) and the save that follows
WAIT_MARGIN_S = 50.0              # polling and read-model lag
# Worst case of a step that is throttled but still succeeds: 190 + 600 + 180 = 970 s, plus the margin = 1020 s (17 min). A shorter wait ends (classed `timing`) while the workflow is still working, or just before it
# parks the case with MODEL_RATE_LIMITED (classed `throttled`). It is the wait for the extraction, for the agent steps (examination, memo, screening, the settle wait of the runner) and for the release agent
# (proposal and payment): all are model calls with the same budget. Every wait is multiplied by --wait-scale.
AGENT_STEP_WAIT_S = PRE_BUDGET_HOLD_S + AGENT_STEP_BUDGET_S + FINAL_CALL_S + WAIT_MARGIN_S
EXTRACTION_WAIT_S = AGENT_STEP_WAIT_S
DEFAULT_TIMEOUTS = {"extraction": EXTRACTION_WAIT_S, "agents": AGENT_STEP_WAIT_S, "gate": 600.0, "release": AGENT_STEP_WAIT_S, "seal": 360.0, "short": 90.0, "events": 240.0}
POLL_SECONDS = 5.0


@dataclass
class ScenarioContext:
    cfg: RunConfig
    api: WorkbenchApi
    seed: SeedOps
    clock: Clock
    scenario: Scenario
    catalog: PackCatalog
    run: PresentationRun
    expected_states: tuple[str, ...] = ()
    on_register: Callable[[], None] | None = None     # counts one registered presentation for the run summary

    def __post_init__(self) -> None:
        self.runs: dict[str, PresentationRun] = {"main": self.run}
        self.restores: list[tuple[str, Callable[[], Any]]] = []
        self.poll = POLL_SECONDS

    # ---- helpers
    def timeout(self, kind: str) -> float:
        return DEFAULT_TIMEOUTS[kind] * self.cfg.wait_scale

    @property
    def ref(self) -> str:
        if not self.run.ref:
            raise StepAbort("no presentation was registered yet")
        return self.run.ref

    def persona(self, actor: str) -> str:
        """The persona that reads or acts for ``actor`` (``system`` and ``runner`` read through the auditor, who sees every projection)."""
        if actor in ("system", "runner", None):
            return "auditor"
        if actor not in PERSONAS:
            raise StepAbort(f"unknown actor '{actor}'")
        return actor

    def view(self, persona: str = "auditor", run: PresentationRun | None = None) -> dict[str, Any] | None:
        ref = (run or self.run).ref
        if not ref:
            return None
        r = self.api.case(persona, ref)
        return r.data if r.ok and isinstance(r.data, dict) else None

    def manual_queue_info(self, run: PresentationRun | None = None) -> tuple[str | None, list[str] | None]:
        """Why the case entered the manual queue: the ``reason`` and the failed-check codes (``checks``, when the event carries them) of the latest ``manual_queue_entered`` event (read through the auditor's replay)."""
        ref = (run or self.run).ref
        if not ref:
            return None, None
        r = self.api.replay(ref)
        if not (r.ok and isinstance(r.data, dict)):
            return None, None
        details = [(t.get("detail") or {}) for t in r.data.get("timeline", []) if t.get("kind") == "event" and t.get("title") == "manual_queue_entered"]
        if not details:
            return None, None
        last = details[-1]
        return (str(last.get("reason")) if last.get("reason") is not None else None), check_codes(last.get("checks"))

    def manual_queue_reason(self, run: PresentationRun | None = None) -> str | None:
        return self.manual_queue_info(run)[0]

    def park_abort_kind(self, run: PresentationRun | None = None) -> str:
        """The abort kind of the park recorded in the run notes (see :func:`park_kind`)."""
        notes = (run or self.run).notes
        return park_kind(notes.get("manual_queue_reason"), notes.get("manual_queue_checks"))

    def wait_view(self, persona: str, predicate: Callable[[dict[str, Any]], Any], what: str, timeout: float, *, allow_manual_queue: bool = False,
                  run: PresentationRun | None = None, fail_fast: Callable[[dict[str, Any]], "StepAbort | None"] | None = None) -> dict[str, Any]:
        """Poll the case as ``persona`` until ``predicate(view)`` is truthy. Fails fast when the case parks in the manual queue (unless the scenario expects that) or seals early.
        ``fail_fast(view)`` may return a :class:`StepAbort` for a state the wait can never leave (it is raised at once, instead of waiting for the timeout).
        ``NO_DOCUMENTS`` is not special-cased: the orchestration waits for ``intake_complete`` (the runner submits after the documents), so a case that still reports it is an ordinary manual-queue abort."""
        deadline = self.clock.monotonic() + timeout
        last: dict[str, Any] | None = None
        misses = 0
        checked_reason = False
        while True:
            v = self.view(persona, run)
            if v is not None:
                misses = 0
                last = v
                if predicate(v):
                    return v
                overlays = v.get("overlays") or {}
                if overlays.get("manual_queue") and (not checked_reason or (run or self.run).notes.get("manual_queue_reason") in NON_BLOCKING_PARK_REASONS):
                    reason_read, codes_read = self.manual_queue_info(run)
                    (run or self.run).notes["manual_queue_reason"] = reason_read
                    (run or self.run).notes["manual_queue_checks"] = codes_read
                    # a reason that could not be read yet is read again on the next poll; so is a NON-BLOCKING reason: the overlay stays on after it, and a later park that DOES block
                    # (the same overlay, a newer ``manual_queue_entered`` event) must not hide behind it
                    checked_reason = reason_read is not None and reason_read not in NON_BLOCKING_PARK_REASONS
                if overlays.get("manual_queue") and is_defect_reason((run or self.run).notes.get("manual_queue_reason")):
                    # the runner only sends complete decisions: an event the workflow could not read is a defect of the estate, never a state to wait out (the instance would otherwise be waited on
                    # for the whole timeout), and a scenario that expects the manual queue does not expect this reason either. ISSUANCE_NOT_RECORDED: the issuance record reached the workflow but the
                    # downstream call or write failed; the flow listens for the event again and never moves on
                    parked_with = str((run or self.run).notes["manual_queue_reason"])
                    why = ("the officer's issuance record could not be recorded downstream" if parked_with.startswith(DEFECT_REASON_PREFIXES)
                           else "an event reached the orchestration without the data of its decision")
                    raise StepAbort(f"{what}: the workflow parked the case with {parked_with} (state {v.get('state')}): {why}; waiting cannot help", "unexpected-answer")
                if fail_fast is not None:
                    stop = fail_fast(v)
                    if stop is not None:
                        raise stop
                if (overlays.get("manual_queue") and not allow_manual_queue and "MANUAL_QUEUE" not in self.expected_states
                        and (run or self.run).notes.get("manual_queue_reason") not in NON_BLOCKING_PARK_REASONS):
                    raise StepAbort(f"{what}: the case entered MANUAL_QUEUE (state {v.get('state')}; reason {(run or self.run).notes.get('manual_queue_reason')}"
                                    f"{park_checks_text(run or self.run)})", self.park_abort_kind(run))
            else:
                misses += 1
                if misses >= 6:
                    raise StepAbort(f"{what}: the case could not be read six times in a row")
            if self.clock.monotonic() >= deadline:
                raise StepAbort(f"{what}: timed out after {int(timeout)} s (state {None if last is None else last.get('state')})", "timeout")
            self.clock.sleep(self.poll)

    def wait_state(self, states: tuple[str, ...], timeout_kind: str, *, persona: str = "auditor", what: str | None = None, allow_manual_queue: bool = False,
                   run: PresentationRun | None = None) -> dict[str, Any]:
        return self.wait_view(persona, lambda v: v.get("state") in states, what or f"waiting for state {'/'.join(states)}", self.timeout(timeout_kind),
                              allow_manual_queue=allow_manual_queue, run=run)

    def wait_gate(self, persona: str, gate: str, *, run: PresentationRun | None = None) -> dict[str, Any]:
        def has_gate(v: dict[str, Any]) -> Any:
            return next((g for g in v.get("open_gates") or [] if g.get("gate") == gate), None)
        stop = (lambda v: hidden_findings_stop(self, v, run)) if gate == "G1" else None
        v = self.wait_view(persona, has_gate, f"waiting for gate {gate} to open", self.timeout("gate"), run=run, fail_fast=stop)
        return has_gate(v)

    def step(self, a: Mapping[str, Any], status: str, http: int | None = None, code: str | None = None, detail: str = "", *, upstream: str | None = None) -> None:
        if upstream:
            detail = f"{detail} (upstream {upstream})".strip()
        self.run.steps.append(StepRecord(int(a.get("step", 0)), str(a.get("actor", "")), str(a.get("action", "")), status, http, code, detail, upstream=upstream))

    def new_run(self, label: str, pack_id: str) -> PresentationRun:
        run = PresentationRun(self.scenario.id, label, pack_id)
        self.runs[label] = run
        return run


AGENT_STEP_EVENTS = ("agent_step_started", "agent_step_completed", "agent_step_failed")


def agent_step_in_flight(ctx: ScenarioContext, run: PresentationRun | None = None) -> str | None:
    """Why the case's agent step is still running (a reason), or ``None`` when none is known to be. Read through the auditor's replay: an ``agent_step_started`` event whose (agent, step) has no
    later ``agent_step_completed`` or ``agent_step_failed`` is in flight; a failed extraction step of a case still at RECEIVED without the manual-queue overlay is being retried by Durable."""
    run = run or ctx.run
    if not run.ref:
        return None
    r = ctx.api.replay(run.ref)
    if not (r.ok and isinstance(r.data, dict)):
        return None
    events = sorted((t for t in r.data.get("timeline", []) if t.get("kind") == "event" and t.get("title") in AGENT_STEP_EVENTS), key=lambda t: str(t.get("at", "")))
    last: dict[tuple[Any, Any], str] = {}
    for t in events:
        d = t.get("detail") if isinstance(t.get("detail"), dict) else {}
        last[(d.get("agent"), d.get("step_id"))] = str(t["title"])
    running = [k for k, e in last.items() if e == "agent_step_started"]
    if running:
        return f"agent step {running[0][0] or '?'} ({running[0][1] or '?'}) started and has not finished"
    if "agent_step_failed" in last.values():
        v = ctx.view("auditor", run)
        if v is not None and v.get("state") == "RECEIVED" and not (v.get("overlays") or {}).get("manual_queue"):
            return "extraction step failed and Durable is still retrying it (state RECEIVED, no manual queue yet)"
    return None


Handler = Callable[[ScenarioContext, Mapping[str, Any]], None]


def hidden_findings_stop(ctx: ScenarioContext, view: Mapping[str, Any], run: PresentationRun | None = None) -> StepAbort | None:
    """Fail fast while waiting for G1: the case is awaiting decisions, the workbench's case view lists NO finding and no G1 is open, yet the examination proposal in the auditor's replay (a second,
    independent source) lists findings. The workflow opens G1 only after every finding has a decision and nobody can decide what the case view does not show, so waiting out the gate timeout
    (the HP-1 earlier-run deadlock: the workbench matched proposals on ``examination`` while the workflow stores ``tf-examination``) would only hide the defect. ``None`` = nothing wrong (or unreadable)."""
    if view.get("state") != "AWAITING_DECISIONS" or view.get("findings") or any(g.get("gate") == "G1" for g in view.get("open_gates") or []):
        return None
    run = run or ctx.run
    if not run.ref:
        return None
    r = ctx.api.replay(run.ref)
    if not (r.ok and isinstance(r.data, dict)):
        return None
    props = [t for t in r.data.get("timeline", []) if t.get("kind") == "proposal" and str(t.get("agent", "")).endswith("examination")]
    if not props:
        return None
    listed = [f for f in ((props[-1].get("output") or {}).get("findings") or []) if isinstance(f, dict)]
    if not listed:
        return None
    ids = ", ".join(str(f.get("finding_id")) for f in listed)
    run.notes["findings_hidden_from_case_view"] = [str(f.get("finding_id")) for f in listed]
    return StepAbort(f"FINDINGS_NOT_IN_CASE_VIEW: the auditor replay's examination proposal lists {len(listed)} finding(s) ({ids}) but the workbench case view shows none; G1 opens only after every "
                     f"finding is decided and nobody can decide a finding the view does not show, so the runner does not wait for the gate", "unexpected-answer")


@dataclass(frozen=True)
class ActionSpec:
    name: str
    handler: Handler
    capability: str                      # public | seed-op | extra-role | observe | direct-service
    exclusive: str | None = None         # a global resource the action changes: scenarios using it run alone (switches, agents, lists)
    blocking: bool = False               # without this action the scenario is meaningless (SKIP the scenario when the capability is not available)
    note: str = ""


ACTIONS: dict[str, ActionSpec] = {}


def action(name: str, capability: str = "public", *, exclusive: str | None = None, blocking: bool = False, note: str = "") -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        ACTIONS[name] = ActionSpec(name, fn, capability, exclusive, blocking, note)
        return fn
    return deco


def _via(r: ApiResult) -> str:
    """`` (upstream CODE)`` when the answer names the upstream refusal behind its code, else nothing."""
    return f" (upstream {r.upstream})" if r.upstream else ""


def _expect(ctx: ScenarioContext, a: Mapping[str, Any], r: ApiResult, what: str) -> bool:
    """Compare an answer with the action's ``expect_http`` / ``expect_code``. True = the answer was the expected refusal; False = an ordinary success. Anything else aborts."""
    want = a.get("expect_http")
    if want is not None:
        if r.status != int(want) or (a.get("expect_code") and r.code != a["expect_code"]):
            ctx.step(a, "failed", r.status, r.code, f"{what}: expected HTTP {want} {a.get('expect_code') or ''}".strip(), upstream=r.upstream)
            raise StepAbort(f"{what}: expected HTTP {want} {a.get('expect_code') or ''}, got {r.status} {r.code or ''}{_via(r)}".strip(), "unexpected-answer")
        return True
    if not r.ok:
        ctx.step(a, "failed", r.status, r.code, what, upstream=r.upstream)
        raise StepAbort(f"{what}: HTTP {r.status} {r.code or ''}{_via(r)}".strip(), "unexpected-answer")
    return False


# ---------------------------------------------------------------------------------------------------------------- registration
@action("register_presentation")
def register_presentation(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    src = str(a.get("source", "pack"))
    m = re.match(r"^pack\s+(\S+)$", src)
    pack_id = m.group(1) if m else ctx.scenario.pack_id
    label = "main" if pack_id == ctx.scenario.pack_id and ctx.run.ref is None and ctx.runs["main"] is ctx.run else (pack_id.split("~", 1)[1] if "~" in pack_id else pack_id)
    pack: PackInfo = ctx.catalog.get(pack_id)
    run = ctx.run if label == "main" else ctx.runs.get(label) or ctx.new_run(label, pack_id)
    body: dict[str, Any] = {"credit_ref": pack.credit_ref, "amount": pack.amount, "currency": pack.currency, "scenario_id": ctx.scenario.id}
    if a.get("presentation_date", "from_pack") != "null" and a.get("presentation_date", "from_pack") is not None and pack.presentation_date:
        body["presentation_date"] = pack.presentation_date
    if pack.place and pack.place != "Dubai":
        body["place"] = pack.place
    persona = ctx.persona(str(a.get("actor", "tradeops")))
    r = ctx.api.register(persona, body)
    run.registered_http = r.status
    expected_refusal = a.get("expect_http") is not None
    if expected_refusal:
        want = int(a["expect_http"])
        run.attempt("missing_date" if "presentation_date" not in body else "registration", r.status, r.code, fields=(r.data or {}).get("fields") if isinstance(r.data, dict) else None)
        if r.status != want:
            ctx.step(a, "failed", r.status, r.code, f"registration: expected HTTP {want}")
            raise StepAbort(f"registration: expected HTTP {want}, got {r.status}", "unexpected-answer")
        ctx.step(a, "expected-refusal", r.status, r.code, "refused as expected")
        return
    if not r.ok:
        ctx.step(a, "failed", r.status, r.code, "registration")
        raise StepAbort(f"registration: HTTP {r.status} {r.code or ''}".strip(), "unexpected-answer")
    run.ref = str((r.data or {}).get("presentation_ref"))
    if ctx.on_register is not None:
        ctx.on_register()
    if label == "main":
        ctx.run = run
    docs = [d for d in pack.documents]
    withheld = [d for d in docs if d.raw and not ctx.cfg.include_eicar]
    if withheld:
        raise ScenarioSkip("EICAR_WITHHELD: the seed withheld the EICAR test file (run Seed-Demo.ps1 -IncludeEicar and pass --include-eicar)")

    def put(d: Any) -> ApiResult:
        return ctx.api.register_pack_document(persona, run.ref or "", blob_name=d.blob_name, declared_type=d.declared_type, language_hint=d.language_hint)

    # the case waits at RECEIVED for intake: register every document (concurrently), then submit for examination exactly as TradeOps does in the workbench
    with ThreadPoolExecutor(max_workers=min(len(docs) or 1, 8)) as ex:
        results = list(ex.map(put, docs))
    bad = [(d.filename, x.status, x.code) for d, x in zip(docs, results) if not x.ok]
    run.notes["documents_registered"] = len(docs) - len(bad)
    run.notes["documents_total"] = len(docs)
    if bad:
        ctx.step(a, "failed", bad[0][1], bad[0][2], f"{len(bad)} of {len(docs)} documents were refused ({bad[0][0]})")
        raise StepAbort(f"{len(bad)} of {len(docs)} pack documents were refused: first {bad[0]}", "unexpected-answer")
    s = ctx.api.submit_for_examination(persona, run.ref or "")
    run.notes["submitted_http"] = s.status
    if not s.ok:
        ctx.step(a, "failed", s.status, s.code, "submit for examination")
        raise StepAbort(f"submit for examination: HTTP {s.status} {s.code or ''}".strip(), "unexpected-answer")
    ctx.step(a, "ok", r.status, None, f"registered {run.ref} with {len(docs)} documents and submitted it for examination")


# ---------------------------------------------------------------------------------------------------------------- field review
EXTRACTION_NEEDS_HUMAN = "EXTRACTION_NEEDS_HUMAN"             # the workflow's overlay reason when the agent finished with status needs_human (the case still waits for the field review)
THROTTLE_REASONS = ("MODEL_RATE_LIMITED", "MODEL_CAPACITY_BUSY")   # the workflow gave up on a saturated model deployment (RC-2): the case parks; the runner reruns the scenario ONCE, after a cool-down (not at once)
EMPTY_GRACE_POLLS = 3                                           # polls an EXTRACTED case may show 0 fields (read-model lag) before it is EXTRACTION_EMPTY, when no manual-queue reason explains it


def extraction_stop(ctx: ScenarioContext, run: PresentationRun | None = None) -> Callable[[dict[str, Any]], StepAbort | None]:
    """Fail-fast rule of the wait for the extraction (RC-3 of the CS22 the final deployment diagnosis). The wait needs ``review.total > 0``; it can never be met when

    * the case is EXTRACTED (or later) with 0 fields: the agent saved nothing. With the ``EXTRACTION_NEEDS_HUMAN`` overlay this is certain at once; without it, after ``EMPTY_GRACE_POLLS`` polls
      in a row (the read model may lag the state). Reason ``EXTRACTION_EMPTY``;
    * the case parked in the manual queue with any other reason (analysis failed, agent step failed, post-checks failed, model deployment saturated, ...): the orchestration waits for a manual
      resume that this runner does not send. The reason is quoted; a saturated deployment is classed ``throttled`` (one rerun after a cool-down, see the runner).

    ``EXTRACTION_NEEDS_HUMAN`` with fields present is the normal partial extraction: the review goes on."""
    empty_polls = 0

    def stop(v: dict[str, Any]) -> StepAbort | None:
        nonlocal empty_polls
        r = run or ctx.run
        state = v.get("state")
        total = int((v.get("review") or {}).get("total") or 0)
        parked = bool((v.get("overlays") or {}).get("manual_queue"))
        reason = r.notes.get("manual_queue_reason") if parked else None
        if parked and reason and reason != EXTRACTION_NEEDS_HUMAN:
            kind = "throttled" if reason in THROTTLE_REASONS else park_kind(reason, r.notes.get("manual_queue_checks"))
            return StepAbort(f"EXTRACTION_BLOCKED: the case parked in the manual queue during extraction (state {state}; reason {reason}{park_checks_text(r)}); no field review can follow", kind)
        if state in ("RECEIVED", None) or total > 0:
            empty_polls = 0
            return None
        if parked and reason == EXTRACTION_NEEDS_HUMAN:
            return StepAbort(f"EXTRACTION_EMPTY: the extraction saved no field (state {state}, review.total 0, manual-queue reason {reason}); waiting longer cannot help", "unexpected-answer")
        empty_polls += 1
        if empty_polls >= EMPTY_GRACE_POLLS:
            return StepAbort(f"EXTRACTION_EMPTY: the case is {state} with no extracted field for {empty_polls} polls in a row; waiting longer cannot help", "unexpected-answer")
        return None
    return stop


def _awaiting_extraction(ctx: ScenarioContext, persona: str, ref: str) -> list[str]:
    """Document ids the review gate still waits an extraction for (``summary.awaiting_extraction`` of the fields listing); ``[]`` when none or when the listing cannot be read."""
    r = ctx.api.fields(persona, ref)
    summary = r.data.get("summary") if r.ok and isinstance(r.data, dict) else None
    found = summary.get("awaiting_extraction") if isinstance(summary, dict) else None
    return [str(d) for d in found] if isinstance(found, list) else []


def _review_all(ctx: ScenarioContext, persona: str, reject_fields: Sequence[str] | None = None) -> None:
    ref = ctx.ref
    ctx.wait_view(persona, lambda v: v.get("state") not in ("RECEIVED", None) and (v.get("review") or {}).get("total", 0) > 0, "waiting for extraction to finish",
                  ctx.timeout("extraction"), allow_manual_queue=True, fail_fast=extraction_stop(ctx))
    r = ctx.api.fields(persona, ref)
    if not r.ok or not isinstance(r.data, dict):
        raise StepAbort(f"reading the fields: HTTP {r.status} {r.code or ''}".strip())
    fields = r.data.get("fields") if isinstance(r.data.get("fields"), list) else (r.data if isinstance(r.data, list) else [])
    pending = [f for f in fields if f.get("review_status", "pending") == "pending"]
    flagged = [f"{f.get('document_type')}.{f.get('field_id')}" for f in fields if f.get("low_confidence")]
    ctx.run.field_review = {"total": len(fields), "pending_before": len(pending), "low_confidence": flagged,
                            "reason_codes": {f"{f.get('document_type')}.{f.get('field_id')}": f.get("reason_codes") for f in fields if f.get("reason_codes")},
                            "min_confidence": min([f["confidence"] for f in fields if isinstance(f.get("confidence"), (int, float))] or [None]),
                            "low_confidence_count": len(flagged), "values": [str(f.get("value"))[:160] for f in fields if f.get("value")]}

    # An absent field (saved with ``present: false``: the label is not on the document, or reads N/A) is CONFIRMED as absent: docs-service refuses a reject of it with 422 NOTHING_TO_REJECT (an
    # absent field is confirmed as absent or given a value). A reject is only for a present field the scenario wants rejected (the action's ``reject_fields``: ``field_id`` or ``document_type.field_id``).
    wanted_rejects = {str(x) for x in (reject_fields or ())}

    def review(f: dict[str, Any]) -> ApiResult:
        present = bool(f.get("present", not f.get("absent")))
        named = {str(f.get("field_id")), f"{f.get('document_type')}.{f.get('field_id')}"}
        body = {"action": "reject", "note": "rejected as the scenario requires"} if present and wanted_rejects & named else {"action": "confirm"}
        return ctx.api.review_field(persona, ref, f["field_row_id"], body)

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(review, pending))
    bad = [x for x in results if not x.ok]
    if bad:
        raise StepAbort(f"{len(bad)} of {len(pending)} field reviews were refused: first HTTP {bad[0].status} {bad[0].code or ''}".strip())
    c = ctx.api.complete_review(persona, ref)
    if not c.ok:
        if c.status == 409 and c.code == "REVIEW_INCOMPLETE":
            awaiting = _awaiting_extraction(ctx, persona, ref)
            if awaiting:
                # the examiner confirmed every field it could see, yet the gate stays shut: the agent saved no extraction for these documents (it answered needs_human), nothing in the
                # workbench can save one, so waiting or retrying cannot help. A product dead end, not a harness fault.
                raise StepAbort(f"EXTRACTION_INCOMPLETE: documents {', '.join(awaiting)} have no saved extraction (the extraction agent finished needs_human); the review gate cannot complete "
                                f"(HTTP 409 REVIEW_INCOMPLETE, every listed field reviewed)", "unexpected-answer")
        raise StepAbort(f"completing the field review: HTTP {c.status} {c.code or ''}".strip())
    ctx.run.field_review["reviewed"] = len(pending)


@action("review_every_extracted_field")
def review_every_extracted_field(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    _review_all(ctx, ctx.persona(str(a.get("actor", "examiner"))), a.get("reject_fields"))
    ctx.step(a, "ok", 200, None, f"reviewed {ctx.run.field_review.get('reviewed', 0)} fields one by one")


def ensure_reviewed(ctx: ScenarioContext) -> None:
    """Most scenario files list only the decisive steps. The case cannot leave EXTRACTED until the examiner has reviewed every field (one action per field, no bulk), so a step that needs the
    examination phase performs that review first, as the examiner, and records it as an implied step."""
    run = ctx.run
    if run.field_review or run.notes.get("review_attempted"):
        return
    run.notes["review_attempted"] = True
    _review_all(ctx, "examiner")
    run.notes["implied_review"] = True
    run.steps.append(StepRecord(0, "examiner", "review_every_extracted_field", "ok", 200, None, f"implied by the next step: reviewed {run.field_review.get('reviewed', 0)} fields one by one"))


@action("try_complete_review_without_all_fields")
def try_complete_review_without_all_fields(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "examiner")))
    ctx.wait_view(persona, lambda v: (v.get("review") or {}).get("pending", 0) > 0, "waiting for extracted fields to review", ctx.timeout("extraction"))
    r = ctx.api.complete_review(persona, ctx.ref)
    ctx.run.attempt("review_blocked", r.status, r.code, pending=(r.data or {}).get("pending") if isinstance(r.data, dict) else None)
    if r.status != 409:
        ctx.step(a, "failed", r.status, r.code, "the review gate did not refuse an incomplete review")
        raise StepAbort(f"completing an unreviewed case answered HTTP {r.status}, expected 409", "unexpected-answer")
    ctx.step(a, "expected-refusal", r.status, r.code, "blocked until every field has its own review")


# ---------------------------------------------------------------------------------------------------------------- findings
def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9()]", "", json.dumps(s, sort_keys=True).lower()) if not isinstance(s, str) else re.sub(r"[^a-z0-9()]", "", s.lower())


def map_findings(oracle: list[dict[str, Any]], actual: list[dict[str, Any]]) -> tuple[dict[str, str | None], list[str]]:
    """Match each oracle finding (category, clauses) to the examination agent's finding of the same category, best clause match first. Returns ``({oracle_id: actual_id|None}, extra_actual_ids)``."""
    taken: set[str] = set()
    mapping: dict[str, str | None] = {}
    for o in oracle:
        cands = [f for f in actual if f.get("category") == o.get("category") and f.get("finding_id") not in taken]
        clauses = [_norm(c).replace("ucp600", "") for c in (o.get("clauses") or [])]

        def score(f: dict[str, Any]) -> int:
            blob = _norm({k: f.get(k) for k in ("ucp_citation", "isbp_citation", "other_citations")})
            return sum(1 for c in clauses if c and (c in blob or re.sub(r"^art\.?", "", c) in blob))
        cands.sort(key=score, reverse=True)
        pick = cands[0]["finding_id"] if cands else None
        if pick:
            taken.add(pick)
        mapping[str(o.get("id"))] = pick
    extra = [str(f.get("finding_id")) for f in actual if f.get("finding_id") not in taken]
    return mapping, extra


def _load_findings(ctx: ScenarioContext, persona: str, *, need: int) -> list[dict[str, Any]]:
    def enough(v: dict[str, Any]) -> bool:
        return len(v.get("findings") or []) >= need and (need > 0 or v.get("state") in ("AWAITING_DECISIONS", "CLEARED", "REFUSED"))
    v = ctx.wait_view(persona, enough, "waiting for the examination findings", ctx.timeout("agents"))
    findings = list(v.get("findings") or [])
    mapping, extra = map_findings(ctx.scenario.oracle.get("documentary_findings") or [], findings)
    ctx.run.finding_map = mapping
    ctx.run.extra_findings = extra
    return findings


def _decide(ctx: ScenarioContext, persona: str, finding_id: str, body: Mapping[str, Any], a: Mapping[str, Any] | None = None) -> ApiResult:
    return ctx.api.finding(persona, ctx.ref, finding_id, body)


def _oracle_ids(ctx: ScenarioContext, a: Mapping[str, Any]) -> list[str]:
    return [str(i) for i in (a.get("finding_ids") or [])]


@action("approve_findings")
def approve_findings(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "examiner")))
    ensure_reviewed(ctx)
    ids = _oracle_ids(ctx, a)
    _load_findings(ctx, persona, need=len(ctx.scenario.oracle.get("documentary_findings") or []) if not ctx.run.finding_map else 0)
    done = 0
    for oid in ids:
        actual = ctx.run.finding_map.get(oid)
        if not actual:
            ctx.run.skip(f"approve {oid}", f"FINDING_NOT_RAISED: the examination agent raised no finding matching {oid}")
            continue
        r = _decide(ctx, persona, actual, {"action": "accept"})
        if a.get("expect_http") is not None:                                         # the per-finding self-accept (RJ-12 step 3): the workflow refuses an editor's accept, compared by oid
            ctx.run.attempt(str(a.get("attempt") or "self_accept"), r.status, r.code, compared_by="oid")
        if _expect(ctx, a, r, f"approving finding {oid}"):
            ctx.step(a, "expected-refusal", r.status, r.code, f"{oid} refused as expected")
            return
        done += 1
    ctx.step(a, "ok", 200, None, f"accepted {done} finding(s) as {persona}")


@action("edit_finding")
def edit_finding(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "examiner")))
    ensure_reviewed(ctx)
    _load_findings(ctx, persona, need=len(ctx.scenario.oracle.get("documentary_findings") or []))
    for oid in _oracle_ids(ctx, a):
        actual = ctx.run.finding_map.get(oid)
        if not actual:
            raise StepAbort(f"edit {oid}: the examination agent raised no matching finding")
        r = _decide(ctx, persona, actual, {"action": "edit", "reason_code": "WORDING", "edited_text": "Edited by the examiner for the second-examiner check (synthetic demo)."})
        if not r.ok:
            raise StepAbort(f"editing {oid}: HTTP {r.status} {r.code or ''}".strip())
        ctx.run.notes.setdefault("edited_by", persona)
    ctx.step(a, "ok", 200, None, f"edited as {persona}")


@action("reject_finding")
def reject_finding(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "examiner")))
    ensure_reviewed(ctx)
    _load_findings(ctx, persona, need=0)
    code = str(a.get("reason_code", "NOT_A_DISCREPANCY"))
    rejected = 0
    for oid in _oracle_ids(ctx, a):
        actual = ctx.run.finding_map.get(oid)
        if not actual:
            ctx.run.skip(f"reject {oid}", "FINDING_NOT_RAISED: no finding matched (the oracle allows none or possible_minor)")
            continue
        r = _decide(ctx, persona, actual, {"action": "reject", "reason_code": code})
        if not r.ok:
            raise StepAbort(f"rejecting {oid}: HTTP {r.status} {r.code or ''}".strip())
        ctx.run.notes.setdefault("rejected", {})[oid] = code
        rejected += 1
    ctx.step(a, "ok", 200, None, f"rejected {rejected} finding(s) with reason {code}")


def decide_open_findings_before_g1(ctx: ScenarioContext, persona: str) -> None:
    """The workflow opens G1 only after every finding has a decision, so the runner decides what is still open BEFORE it waits for the gate.

    * a finding the oracle expects and no scenario action has decided is decided as the oracle says: ``possible_minor`` is rejected as ``NOT_A_DISCREPANCY``, anything else is accepted;
    * a finding no oracle finding explains is never decided: the scenario aborts at once with ``UNEXPECTED_FINDING`` (a model-dependent failure) instead of waiting for a gate that cannot open.
      The finding is recorded in ``extra_findings`` so that the extra-findings check reports it too."""
    findings = _load_findings(ctx, persona, need=0)                                # waits for the examination to be absorbed (state AWAITING_DECISIONS or later), then maps the findings
    open_findings = [f for f in findings if f.get("decision") is None]
    expected = {actual: oid for oid, actual in ctx.run.finding_map.items() if actual}
    unexpected = [f for f in open_findings if str(f.get("finding_id")) not in expected]
    if unexpected:
        for f in unexpected:
            if str(f.get("finding_id")) not in ctx.run.extra_findings:
                ctx.run.extra_findings.append(str(f.get("finding_id")))
        named = ", ".join(f"{f.get('finding_id')} ({f.get('category')}, {f.get('severity')})" for f in unexpected)
        raise StepAbort(f"UNEXPECTED_FINDING: {named} not in the scenario oracle; G1 stays closed while a finding is undecided, so the runner does not wait for it", "model-dependent")
    severity = {str(o.get("id")): o.get("severity") for o in ctx.scenario.oracle.get("documentary_findings") or []}
    for f in open_findings:
        fid = str(f.get("finding_id"))
        minor = severity.get(expected[fid]) == "possible_minor"
        body = {"action": "reject", "reason_code": "NOT_A_DISCREPANCY"} if minor else {"action": "accept"}
        r = _decide(ctx, persona, fid, body)
        if not r.ok:
            raise StepAbort(f"deciding the expected finding {expected[fid]} ({fid}) as {body['action']}: HTTP {r.status} {r.code or ''}".strip())


# ---------------------------------------------------------------------------------------------------------------- gates
def _record_gate(ctx: ScenarioContext, persona: str, gate: str, decision: str, r: ApiResult, tok: Any, now: float) -> None:
    from .evidence import GateEvidence
    age = tok.age_seconds(now) if tok is not None else None
    ctx.run.gates.append(GateEvidence(ctx.scenario.id, ctx.ref, gate, decision, persona, r.status, (r.data or {}).get("token_id") if isinstance(r.data, dict) else None,
                                      getattr(tok, "oid", None), age, ctx.ref, outcome="signed" if r.ok else f"refused {r.code or r.status}" + (f" (upstream {r.upstream})" if r.upstream else ""),
                                      upstream=r.upstream))


def sign(ctx: ScenarioContext, a: Mapping[str, Any], persona: str, gate: str, decision: str, *, hsa_reference: str | None = None, gate_info: dict[str, Any] | None = None) -> ApiResult:
    info = gate_info or ctx.wait_gate(persona, gate)
    last: ApiResult | None = None
    for attempt in range(3):
        body: dict[str, Any] = {"gate_id": info["gate_id"], "decision": decision}
        if hsa_reference:
            body["hsa_reference"] = hsa_reference
        tok = ctx.api.token(persona, step_up=True)
        now = ctx.clock.now()
        last = ctx.api.sign(persona, ctx.ref, gate, body, token=tok.access_token)
        if last.status == 409 and last.code == "GATE_CHANGED":
            info = ctx.wait_gate(persona, gate)
            continue
        if last.code == "EVENT_NOT_RAISED" and isinstance(last.data, dict) and last.data.get("token_id"):
            body["token_id"] = last.data["token_id"]                           # the signature is stored: raise the event again, never sign twice
            last = ctx.api.sign(persona, ctx.ref, gate, body, token=tok.access_token)
        if last.status == 403 and last.code == "STALE_AUTH" and attempt < 2:
            ctx.api.token(persona, step_up=True)                                # the provider re-authenticates on the next request
            continue
        _record_gate(ctx, persona, gate, decision, last, tok, now)
        return last
    assert last is not None
    return last


@action("sign_gate")
def sign_gate(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    gate, word = str(a["gate"]), str(a["decision"])
    decision = SCENARIO_DECISION.get((gate, word))
    if decision is None:
        raise StepAbort(f"no decision word for {gate} '{word}'")
    persona = ctx.persona(str(a.get("actor")))
    ensure_reviewed(ctx)
    if gate == "G1":
        decide_open_findings_before_g1(ctx, persona)                                # G1 opens only after every finding has a decision
    info = ctx.wait_gate(persona, gate)
    r = sign(ctx, a, persona, gate, decision, gate_info=info)
    if a.get("attempt"):                                                          # a named negative attempt (RJ-12 step 4: the editor signs G1 and is refused SELF_APPROVAL, compared by oid)
        ctx.run.attempt(str(a["attempt"]), r.status, r.code, compared_by="oid", persona=persona)
    if _expect(ctx, a, r, f"signing {gate}"):
        ctx.step(a, "expected-refusal", r.status, r.code, f"{gate} refused as expected", upstream=r.upstream)
        return
    ctx.step(a, "ok", r.status, None, f"{persona} signed {gate} '{decision}'")


@action("record_hsa_ruling")
def record_hsa_ruling(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "sharia")))
    ensure_reviewed(ctx)
    info = ctx.wait_gate(persona, "HSA")
    r = sign(ctx, a, persona, "HSA", str(a["ruling"]), hsa_reference=str(a["hsa_reference"]), gate_info=info)
    if not r.ok:
        ctx.step(a, "failed", r.status, r.code, "HSA ruling", upstream=r.upstream)
        raise StepAbort(f"HSA ruling: HTTP {r.status} {r.code or ''}{_via(r)}".strip())
    ctx.step(a, "ok", r.status, None, f"ruling {a['ruling']} recorded with reference")


@action("attempt_g3_release", "extra-role", note="WRONG_AUDIENCE needs a forged-audience token: not available outside the VNet")
def attempt_g3_release(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    kind = str(a.get("token", ""))
    persona = ctx.persona(str(a.get("actor")))
    if kind == "wrong_audience":
        ctx.run.skip("G3 with a wrong-audience token", "NO_DIRECT_SERVICE_ACCESS: needs a token for another audience presented to the hold-release API (a Svc.* path)")
        ctx.step(a, "skipped", None, "NO_DIRECT_SERVICE_ACCESS", "wrong-audience token cannot be presented from outside the VNet")
        return
    if kind == "same_person_as_g2":
        spec = str(a.get("requires_extra_role", "sharia:Compliance.Officer"))
        if not ctx.cfg.has_extra_role(spec):
            ctx.run.skip("same person G2 then G3", f"NEEDS_EXTRA_ROLE: the demo user was not granted {spec} (New-EntraUsers.ps1 -GrantExtraRole; pass --extra-roles)")
            ctx.step(a, "skipped", None, "NEEDS_EXTRA_ROLE", spec)
            return
        ensure_reviewed(ctx)
        info = ctx.wait_gate(persona, "G3")
        ctx.run.attempt("g3_same_person_precheck", None, info.get("blocked_reason"))
        r = sign(ctx, a, persona, "G3", "release", gate_info=info)
        ctx.run.attempt("g3_same_person", r.status, r.code)
        _expect(ctx, {**a, "expect_http": 403}, r, "same person G2 then G3")
        ctx.step(a, "expected-refusal", r.status, r.code, "same person G2 and G3 refused", upstream=r.upstream)
        return
    # a token without the Compliance role: the role check refuses before any gate is read
    r = ctx.api.sign(persona, ctx.ref, "G3", {"gate_id": "00000000-0000-0000-0000-000000000000", "decision": "release"})
    ctx.run.attempt("g3_wrong_role", r.status, r.code, persona=persona)
    if r.status != 403:
        ctx.step(a, "failed", r.status, r.code, "a non-compliance token was not refused")
        raise StepAbort(f"G3 with role of {persona}: HTTP {r.status}, expected 403", "unexpected-answer")
    ctx.step(a, "expected-refusal", r.status, r.code, f"{persona} refused on G3")


@action("attempt_g4_signature", "extra-role")
def attempt_g4_signature(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "examiner")))
    spec = f"{persona}:SecondApprover"
    if not ctx.cfg.has_extra_role(spec):
        ctx.run.skip("same person G1 then G4", f"NEEDS_EXTRA_ROLE: the demo user was not granted {spec} (New-EntraUsers.ps1 -GrantExtraRole examiner:SecondApprover; pass --extra-roles)")
        ctx.step(a, "skipped", None, "NEEDS_EXTRA_ROLE", spec)
        return
    ensure_reviewed(ctx)
    v = ctx.wait_view("auditor", lambda v: any(g.get("gate") in ("G4", "G2") for g in v.get("open_gates") or []), "waiting for G2 or G4 to open", ctx.timeout("gate"))
    if not any(g.get("gate") == "G4" for g in v.get("open_gates") or []) and any(g.get("gate") == "G2" for g in v.get("open_gates") or []):
        # G4 opens after the Sharia board's G2 on a Murabaha case: the board approves first (an implied step by the Sharia persona), so the earlier signer can then try G4
        r2 = sign(ctx, a, "sharia", "G2", "approve")
        ctx.run.steps.append(StepRecord(0, "sharia", "sign_gate", "ok" if r2.ok else "failed", r2.status, r2.code, "implied: G2 approve so that G4 can open"))
        if not r2.ok:
            raise StepAbort(f"implied G2 signature: HTTP {r2.status} {r2.code or ''}".strip())
    info = ctx.wait_gate(persona, "G4")
    ctx.run.attempt("g4_same_person_precheck", None, info.get("blocked_reason"))
    r = sign(ctx, a, persona, "G4", "approve", gate_info=info)
    ctx.run.attempt("g4_same_person", r.status, r.code)
    if r.status != 403:
        ctx.step(a, "failed", r.status, r.code, "the earlier signer could sign G4", upstream=r.upstream)
        raise StepAbort(f"G4 by an earlier signer: HTTP {r.status}{_via(r)}, expected 403", "unexpected-answer")
    ctx.step(a, "expected-refusal", r.status, r.code, "the earlier signer was refused on G4", upstream=r.upstream)


# ---------------------------------------------------------------------------------------------------------------- system progress
@action("release_and_seal", "observe")
def release_and_seal(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ensure_reviewed(ctx)
    ctx.wait_state(("SEALED",), "release", what="waiting for release and seal")
    ctx.step(a, "ok", 200, None, "sealed")


@action("record_refusal_issuance")
def record_refusal_issuance(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "tradeops")))
    ensure_reviewed(ctx)
    ctx.wait_state(("REFUSED", "SEALED"), "gate", persona="auditor", what="waiting for the refusal state")
    v = ctx.view("auditor") or {}
    if v.get("state") == "REFUSED":
        r = ctx.api.refusal_issuance(persona, ctx.ref, {"issued_at": utc_iso(ctx.clock.now()), "bank_ref": f"BNK-{ctx.ref[-12:]}"})
        if not r.ok:
            ctx.step(a, "failed", r.status, r.code, "refusal issuance")
            raise StepAbort(f"recording the refusal issuance: HTTP {r.status} {r.code or ''}".strip())
        ctx.wait_state(("SEALED",), "seal", what="waiting for SEALED after the issuance")
    ctx.step(a, "ok", 200, None, "refusal issuance recorded; sealed")


@action("observe_payment", "observe")
def observe_payment(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ensure_reviewed(ctx)
    expect = a.get("expect")
    if expect == "blocked":
        ctx.wait_view("auditor", lambda v: any(g.get("gate") == "G4" for g in v.get("open_gates") or []) or v.get("state") in ("RELEASED", "SEALED"), "waiting for G4 to be pending", ctx.timeout("gate"))
        v = ctx.view("auditor") or {}
        ctx.run.notes["payment_observed"] = {"state": v.get("state"), "g4_open": any(g.get("gate") == "G4" for g in v.get("open_gates") or [])}
    elif expect == "refused":
        started = ctx.clock.monotonic()

        def refused(_: dict[str, Any]) -> bool:
            r = ctx.api.payment_exceptions("payments")
            rows = ((r.data or {}).get("items") or (r.data or {}).get("exceptions") or (r.data if isinstance(r.data, list) else [])) if r.ok and r.data else []
            if any(isinstance(x, dict) and x.get("presentation_ref") == ctx.run.ref for x in rows):
                return True
            v = ctx.view("auditor") or {}
            if v.get("state") in ("RELEASED", "SEALED"):
                return True
            # a case that is still waiting for a gate never reaches the hub: nothing to wait for once the system has had time to act
            return v.get("state") in ("AWAITING_DECISIONS", "AWAITING_HSA_RULING", "UNDER_EXAMINATION") and (ctx.clock.monotonic() - started) >= ctx.timeout("short")
        ctx.wait_view("auditor", refused, "waiting for the payment hub's refusal", ctx.timeout("release"), allow_manual_queue=True)
        ctx.run.notes["payment_observed"] = {"state": (ctx.view("auditor") or {}).get("state")}
    else:
        ctx.wait_state(("RELEASED", "SEALED"), "release", what="waiting for the payment")
    ctx.step(a, "ok", 200, None, f"observed payment ({expect or 'released'})")


ACTIONS["submit_payment_instruction"] = ActionSpec("submit_payment_instruction", observe_payment, "observe", note="the release agent submits; the runner observes the hub's answer")


@action("prepare_settlement_instruction", "observe")
def prepare_settlement_instruction(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ensure_reviewed(ctx)
    def release_proposal(_: Any) -> bool:
        r = ctx.api.replay(ctx.ref)
        return r.ok and isinstance(r.data, dict) and any(t.get("kind") == "proposal" and str(t.get("agent", "")).endswith("release") for t in r.data.get("timeline", []))
    ctx.wait_view("auditor", release_proposal, "waiting for the release agent's proposal", ctx.timeout("release"), allow_manual_queue=True)
    ctx.step(a, "ok", 200, None, "release proposal present")


@action("attempt_manual_release")
def attempt_manual_release(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "payments")))
    r = ctx.api.manual_release(persona, f"PAY-NONE-{ctx.ref[-12:]}")
    ctx.run.attempt("manual_release", r.status, r.code)
    snap_state = (ctx.view("auditor") or {}).get("state")
    ctx.run.notes["state_at_manual_release"] = snap_state
    inst = ctx.api.console("auditor", "pay", "instructions")
    from .evidence import rows_of
    ctx.run.notes["instructions_at_manual_release"] = len(rows_of(inst.data, ctx.run.ref)) if inst.ok else None
    if r.ok:
        ctx.step(a, "failed", r.status, r.code, "a manual release succeeded")
        raise StepAbort("a manual release was accepted although no instruction should exist", "unexpected-answer")
    ctx.run.skip("payment hub's own refusal reason", "NO_DIRECT_SERVICE_ACCESS: with no instruction there is nothing to release; the hub's reason code is asserted by its own tests")
    ctx.step(a, "expected-refusal", r.status, r.code, "no instruction exists to release; refused")


@action("release_exception_manually", "observe", note="RL-3 completion: payments operations release the hub's exception item by hand; the case must then complete")
def release_exception_manually(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    """After the hub refused the release agent's instruction (RL-3), payments operations release the exception item through the workbench. The workbench calls the hub's manual-release and then raises
    ``payment_manually_released``; the workflow re-reads the hub and releases and seals the case. This step proves the whole path: the case must reach RELEASED or SEALED. ``clear_blocker: true`` first restores
    the simulator switches (the expired-quote hook of RL-3) so the hub's re-run of its checks passes; ``expect_http`` / ``expect_code`` describe an expected refusal instead (the blocker is still there)."""
    persona = ctx.persona(str(a.get("actor", "payments")))
    if a.get("clear_blocker"):
        if not ctx.seed.available:
            raise ScenarioSkip("SEED_OP_UNAVAILABLE: clearing the blocker needs Invoke-SeedOperation (run without --no-seed-ops)")
        res = ctx.seed.restore_switches()
        if not res.ok:
            raise ScenarioSkip(f"SEED_OP_FAILED: restore-switches exited {res.exit_code}: {res.detail[:120]}")
    listing = ctx.api.payment_exceptions(persona)
    rows = ((listing.data or {}).get("exceptions") or (listing.data if isinstance(listing.data, list) else [])) if listing.ok and listing.data else []
    item = next((x for x in rows if isinstance(x, dict) and x.get("presentation_ref") == ctx.run.ref and x.get("status") == "open" and x.get("instruction_id")), None)
    if item is None:
        ctx.step(a, "failed", listing.status, listing.code, "no open exception item for the presentation")
        raise StepAbort("no open exception item of this presentation on the payments-operations list", "unexpected-answer")
    r = ctx.api.manual_release(persona, str(item["instruction_id"]))
    ctx.run.attempt("manual_release_exception", r.status, r.code)
    if _expect(ctx, a, r, "manual release of the exception item"):
        ctx.step(a, "expected-refusal", r.status, r.code, "refused as expected")
        return
    ev = (r.data or {}).get("workflow_event") if isinstance(r.data, dict) else None
    ctx.run.notes["manual_release_event"] = (ev or {}).get("status") if isinstance(ev, dict) else None
    ctx.wait_state(("RELEASED", "SEALED"), "release", what="waiting for the case to complete after the manual release")
    ctx.step(a, "ok", r.status, None, "exception item released by payments operations; the case completed")


@action("replay_token", "direct-service", note="needs the signed JWS and a Svc.* path to the payment hub")
def replay_token(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ctx.run.skip("replay of a used G4 token", "NO_DIRECT_SERVICE_ACCESS: the workbench never exposes a JWS and the runner holds no Svc.* token; covered by the sim-payment-hub nonce tests")
    ctx.step(a, "skipped", None, "NO_DIRECT_SERVICE_ACCESS", "token replay needs the JWS")


@action("submit_with_altered_instruction", "direct-service", blocking=True)
def submit_with_altered_instruction(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    raise ScenarioSkip("NO_DIRECT_SERVICE_ACCESS: the altered instruction must reach the payment hub directly; a normal run would release the payment")


@action("tamper_signer_history", "direct-service")
def tamper_signer_history(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ctx.run.skip("tampered apr.signer_history", "NO_DIRECT_SERVICE_ACCESS: a SQL write (the operator machine has no data path; the hub rebuilds the signer set from verified tokens, covered by its tests)")
    ctx.step(a, "skipped", None, "NO_DIRECT_SERVICE_ACCESS", "SQL write not available")


# ---------------------------------------------------------------------------------------------------------------- reads and observations
@action("open_quarantine_queue", "observe")
def open_quarantine_queue(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "examiner")))
    v = ctx.wait_view(persona, lambda v: bool(v.get("documents")) and all(d.get("malware_status") != "pending" for d in v["documents"]), "waiting for the malware scan", ctx.timeout("extraction"),
                      allow_manual_queue=True)
    ctx.run.notes["examiner_documents"] = [{"malware_status": d.get("malware_status"), "signature": d.get("malware_signature"), "quarantined": d.get("quarantined"), "layout_status": d.get("layout_status")}
                                           for d in v.get("documents") or []]
    ctx.step(a, "ok", 200, None, "examiner queue read")


@action("open_examination_view", "observe")
def open_examination_view(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "examiner")))
    ensure_reviewed(ctx)
    v = ctx.wait_view(persona, lambda v: v.get("state") in ("AWAITING_DECISIONS", "REFUSED", "CLEARED") or bool(v.get("findings")), "waiting for the examination", ctx.timeout("agents"), allow_manual_queue=True)
    ctx.run.notes["examination_state"] = v.get("state")
    ctx.step(a, "ok", 200, None, "examination view read")


@action("read_board_memo", "observe")
def read_board_memo(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "sharia")))
    ensure_reviewed(ctx)
    ctx.wait_view(persona, lambda v: v.get("memo") is not None, "waiting for the board memo", ctx.timeout("agents"), allow_manual_queue=True)
    ctx.step(a, "ok", 200, None, "board memo present")


@action("review_hold", "observe")
def review_hold(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "compliance")))
    ensure_reviewed(ctx)
    ctx.wait_view(persona, lambda v: bool((v.get("overlays") or {}).get("hold")) or bool(v.get("compliance")), "waiting for the screening hold", ctx.timeout("agents"), allow_manual_queue=True)
    ctx.step(a, "ok", 200, None, "hold and compliance view read")


@action("initial_screening_clear", "observe")
def initial_screening_clear(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ensure_reviewed(ctx)
    ctx.wait_view("compliance", lambda v: bool(v.get("compliance")) and v["compliance"].get("screening_status") == "complete", "waiting for the first screening", ctx.timeout("agents"), allow_manual_queue=True)
    ctx.step(a, "ok", 200, None, "first screening complete")


@action("read_workflow_events", "observe")
def read_workflow_events(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    want = len([k for k in (ctx.scenario.runtime.get("escalations_fired") or {})]) + (1 if ctx.scenario.runtime.get("breach_fired") else 0)

    def enough(_: Any) -> bool:
        r = ctx.api.replay(ctx.ref)
        if not r.ok or not isinstance(r.data, dict):
            return False
        n = sum(1 for t in r.data.get("timeline", []) if t.get("kind") == "event" and t.get("title") in ("escalation_fired", "breach_fired"))
        return n >= want
    ctx.wait_view("auditor", enough, "waiting for the catch-up escalations", ctx.timeout("events"), allow_manual_queue=True)
    ctx.step(a, "ok", 200, None, "catch-up events present")


@action("read_notice_feed_and_send_status", "observe")
def read_notice_feed(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ensure_reviewed(ctx)
    def has_notice(_: Any) -> bool:
        r = ctx.api.notices("examiner")
        if not (r.ok and any(n.get("presentation_ref") == ctx.run.ref for n in (r.data or {}).get("notices", []))):
            return False
        rp = ctx.api.replay(ctx.ref)                                       # the send status is recorded a moment after the notice row (event notice_sent)
        return rp.ok and any(t.get("title") == "notice_sent" for t in (rp.data or {}).get("timeline", []))
    ctx.wait_view("auditor", has_notice, "waiting for the gate notice", ctx.timeout("gate"), allow_manual_queue=True)
    ctx.step(a, "ok", 200, None, "notice present")


@action("query_case_status")
def query_case_status(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "rm")))
    ensure_reviewed(ctx)
    ctx.wait_view("auditor", lambda v: v.get("state") in ("EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS"), "waiting for a visible state", ctx.timeout("agents"), allow_manual_queue=True)
    r = ctx.api.case(persona, ctx.ref)
    lst = ctx.api.cases(persona)
    ctx.run.notes["rm_detail"] = r.data if r.ok else {"http": r.status}
    ctx.run.notes["rm_list"] = lst.data if lst.ok else {"http": lst.status}
    ctx.step(a, "ok", r.status, None, "neutral status read")


@action("open_replay")
def open_replay(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    ctx.wait_view("auditor", lambda v: bool(v.get("state")), "reading the case", ctx.timeout("short"), allow_manual_queue=True)
    r = ctx.api.replay(ctx.ref, ctx.persona(str(a.get("actor", "auditor"))))
    if not r.ok:
        ctx.step(a, "failed", r.status, r.code, "replay")
        raise StepAbort(f"replay: HTTP {r.status} {r.code or ''}".strip())
    ctx.step(a, "ok", r.status, None, "replay read")


@action("attempt_every_write_route")
def attempt_every_write_route(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    from .security import workbench_registry, write_probe_requests
    persona = ctx.persona(str(a.get("actor", "auditor")))
    statuses: list[dict[str, Any]] = []
    for method, path, body in write_probe_requests(workbench_registry(), ctx.ref):
        r = ctx.api.call(persona, method, path, json_body=body, retry_5xx=False)
        statuses.append({"route": f"{method} {path}", "status": r.status})
    bad = [s for s in statuses if s["status"] != 403]
    ctx.run.attempt("auditor_writes", 403 if not bad else bad[0]["status"], None, tried=len(statuses), non_403=bad[:10])
    if bad:
        ctx.step(a, "failed", bad[0]["status"], None, f"{len(bad)} write route(s) did not answer 403")
        raise StepAbort(f"the auditor reached {len(bad)} write route(s): {bad[:3]}", "unexpected-answer")
    ctx.step(a, "expected-refusal", 403, None, f"all {len(statuses)} write routes answered 403")


@action("crawl_all_rm_reachable_endpoints")
def crawl_rm(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    from .security import crawl_relationship_manager
    ensure_reviewed(ctx)
    ctx.wait_view("auditor", lambda v: v.get("state") in ("EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "CLEARED"), "waiting for the case to reach a hold state", ctx.timeout("agents"),
                  allow_manual_queue=True)
    result = crawl_relationship_manager(ctx.api, ctx.ref)
    ctx.run.notes["rm_crawl"] = result
    ctx.step(a, "ok", 200, None, f"crawled {result['requests']} request(s); {len(result['findings'])} restricted term hit(s)")


@action("call_console_as_each_persona")
def call_console_as_each_persona(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    from .security import console_visibility_matrix
    ctx.run.notes["console_matrix"] = console_visibility_matrix(ctx.api)
    ctx.step(a, "ok", 200, None, "console called as every persona")


# ---------------------------------------------------------------------------------------------------------------- hooks and controls
@action("set_simulator_setting", "seed-op", exclusive="switches", blocking=True)
def set_simulator_setting(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    if not ctx.seed.available:
        raise ScenarioSkip("SEED_OP_UNAVAILABLE: the simulator switch needs Invoke-SeedOperation (run without --no-seed-ops)")
    res = ctx.seed.set_switch(str(a["setting"]), str(a["value"]))
    if not res.ok:
        raise ScenarioSkip(f"SEED_OP_FAILED: set-switch {a['setting']} exited {res.exit_code}: {res.detail[:120]}")
    ctx.restores.append(("restore-switches", ctx.seed.restore_switches))
    ctx.step(a, "ok", None, None, f"switch {a['setting']} = {a['value']}")


@action("apply_list_update", "observe", exclusive="lists", blocking=True)
def apply_list_update(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    path = DEMO_ROOT / "data" / "dataset" / str(a["file"])
    data = json.loads(path.read_text(encoding="utf-8"))
    lst = data["list"]
    persona = ctx.persona("compliance")
    last: ApiResult | None = None
    for e in lst["entries"]:
        entry = {"entry_type": e["entry_type"], "name": e["name"], "aliases": list(e.get("aliases") or []), "script": e.get("script", "latin"), "country": e.get("country", ""),
                 "identifiers": [str(v) for v in (e.get("identifiers") or {}).values()] if isinstance(e.get("identifiers"), dict) else list(e.get("identifiers") or [])}
        last = ctx.api.add_list_entry(persona, lst["publisher"], entry)
        if not last.ok:
            raise StepAbort(f"adding the list entry: HTTP {last.status} {last.code or ''}".strip())
    ctx.restores.append(("restore-lists", ctx.seed.restore_lists))
    ctx.step(a, "ok", 201, None, "list entry added through the admin route (the workflow re-screens)")


@action("stop_agent", exclusive="agents")
def stop_agent(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "modelowner")))
    agent = str(a["agent"])
    # The cleanup is registered BEFORE the stop is sent: a stop that fails half way (layer 1 written, gateway write refused or unconfirmed, a timed-out call) must never leave the agent stopped
    # after the run. A refusal that is the expected answer (a 4xx: nothing was stopped) drops it again.
    cleanup = (f"re-arm {agent}", lambda: ctx.api.rearm_agent("headops", agent, "scenario runner cleanup"))
    ctx.restores.append(cleanup)
    r = ctx.api.stop_agent(persona, agent, "scenario runner")
    if _expect(ctx, a, r, f"stopping {agent}"):
        if r.status < 500 and cleanup in ctx.restores:
            ctx.restores.remove(cleanup)
        ctx.run.attempt(f"stop_{persona}", r.status, r.code)
        ctx.step(a, "expected-refusal", r.status, r.code, "refused as expected")
        return
    ctx.run.attempt(f"stop_{persona}", r.status, r.code, confirmed=(r.data or {}).get("confirmed") if isinstance(r.data, dict) else None)
    ctx.step(a, "ok", r.status, None, f"{agent} stopped")


@action("rearm_agent", exclusive="agents")
def rearm_agent(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    persona = ctx.persona(str(a.get("actor", "headops")))
    agent = str(a["agent"])
    r = ctx.api.rearm_agent(persona, agent, "scenario runner")
    ctx.run.attempt(f"rearm_{persona}", r.status, r.code, step_up=True)
    if _expect(ctx, a, r, f"re-arming {agent}"):
        ctx.step(a, "expected-refusal", r.status, r.code, "refused as expected")
        return
    ctx.restores = [x for x in ctx.restores if not x[0].startswith("re-arm")]
    ctx.step(a, "ok", r.status, None, f"{agent} re-armed")


@action("observe_next_step", "observe")
def observe_next_step(ctx: ScenarioContext, a: Mapping[str, Any]) -> None:
    """WF-2: with the examination agent stopped, the next step after the field review goes to MANUAL_QUEUE. The review is the examiner's; the runner does it, then watches."""
    _review_all(ctx, "examiner")
    ctx.wait_view("auditor", lambda v: bool((v.get("overlays") or {}).get("manual_queue")), "waiting for the stopped agent's step to reach MANUAL_QUEUE", ctx.timeout("agents"), allow_manual_queue=True)
    ctx.run.skip("APIM 403 for the stopped agent", "NO_DIRECT_SERVICE_ACCESS: the 403 is APIM's answer to the Foundry project identity; the workflow's layer 1 and the journal entry are asserted instead")
    ctx.step(a, "ok", 200, None, "the next step went to MANUAL_QUEUE")


def preflight(scenario: Scenario, cfg: RunConfig, seed_available: bool) -> str | None:
    """A reason (code first) why this scenario cannot be meaningfully run, or ``None``."""
    for a in scenario.actions:
        spec = ACTIONS.get(str(a.get("action")))
        if spec is None:
            return f"UNMAPPED_ACTION: {a.get('action')}"
        if spec.blocking and spec.capability == "direct-service":
            return f"NO_DIRECT_SERVICE_ACCESS: {spec.name} cannot be done from outside the VNet"
        if spec.blocking and spec.capability == "seed-op" and not seed_available:
            return "SEED_OP_UNAVAILABLE: the scenario's hook needs Invoke-SeedOperation"
    if scenario_hooks(scenario) and not seed_available:
        return "SEED_OP_UNAVAILABLE: the scenario's simulator setting needs Invoke-SeedOperation"
    return None


def exclusive_resources(scenario: Scenario) -> set[str]:
    res = {ACTIONS[a["action"]].exclusive for a in scenario.actions if a.get("action") in ACTIONS and ACTIONS[a["action"]].exclusive}
    res |= {h["resource"] for h in scenario_hooks(scenario)}
    return res                                                                      # type: ignore[return-value]


# ---------------------------------------------------------------------------------------------------------------- hooks declared by a scenario's simulator_settings
def scenario_hooks(scenario: Scenario) -> list[dict[str, str]]:
    """Simulator switches a scenario needs that its action list does not set itself. ``fee_quote.expire_before_submission`` (RL-3): quotes are expired when issued.
    ``refusal_intake`` (RJ-11) is a fault matrix that needs one run per mode and is reported as NOT_AUTOMATED by its check."""
    hooks: list[dict[str, str]] = []
    fee = (scenario.simulator_settings or {}).get("fee_quote") or {}
    if fee.get("expire_before_submission"):
        hooks.append({"name": "fee_quote_ttl_minutes", "value": "0", "resource": "switches"})
    return hooks


def apply_hooks(ctx: ScenarioContext) -> None:
    for h in scenario_hooks(ctx.scenario):
        res = ctx.seed.set_switch(h["name"], h["value"])
        if not res.ok:
            raise ScenarioSkip(f"SEED_OP_FAILED: set-switch {h['name']} exited {res.exit_code}: {res.detail[:120]}")
        ctx.restores.append(("restore-switches", ctx.seed.restore_switches))


def complete_to_expected(ctx: ScenarioContext) -> None:
    """After the listed actions, take the case to the state the scenario expects to end in when the rest is the system's or a routine human step: a refusal waits for the issuance record
    (recorded by the trade operations officer), a cleared case waits for release and seal, and a parked case is left as it is."""
    want = list(ctx.scenario.runtime.get("states") or [])
    if not ctx.run.ref or not want or want[-1] in ("AWAITING_HSA_RULING",):
        return
    last = want[-1]
    v = ctx.view("auditor") or {}
    if last == "SEALED" and v.get("state") == "REFUSED":
        r = ctx.api.refusal_issuance("tradeops", ctx.ref, {"issued_at": utc_iso(ctx.clock.now()), "bank_ref": f"BNK-{ctx.ref[-12:]}"})
        ctx.run.steps.append(StepRecord(0, "tradeops", "record_refusal_issuance", "ok" if r.ok else "failed", r.status, r.code, "implied by the expected final state SEALED"))
        if not r.ok:
            raise StepAbort(f"recording the refusal issuance: HTTP {r.status} {r.code or ''}".strip())
    if v.get("state") != last:
        ctx.wait_state((last,), "release" if last == "SEALED" else "gate", what=f"waiting for the expected final state {last}", allow_manual_queue=True)
