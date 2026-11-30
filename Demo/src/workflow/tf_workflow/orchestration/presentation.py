"""Presentation orchestrator: the whole state machine of one presentation, with the clocks running in the same orchestration.

One orchestration instance per presentation, instance id = ``presentation_ref``. The orchestrator is deterministic: it does no I/O; every read and write is an activity
(``tf_workflow/activities``) and its only clock is ``context.current_utc_datetime``. The Durable context is a parameter of every generator so a test drives the flow with a simulated context
(``tests/durable_sim.py``). Agents only propose; deterministic code and signed human decisions drive every transition.

Flow::

    start         catch-up: every clock instant already past fires now (caught_up: true), later instants get chained timers (clocks.py)
    RECEIVED      AWAITING_DOCUMENTS (still the state RECEIVED): the documents are registered after the presentation, so the flow waits for ``intake_complete`` (the workbench raises it when TradeOps
                  submits for examination after the uploads, and automatically after a register-from-pack). The five-banking-day clock runs from registration and is NOT paused by intake. The wait is
                  bounded by the next clock instant: when it comes first the case goes to the manual queue (``INTAKE_NOT_COMPLETED``, the escalation notice fires with it) and still waits for
                  ``intake_complete`` (or a ``manual_resume`` of area ``intake``)
    RECEIVED      analyse_documents, extraction step                                        -> EXTRACTED
    EXTRACTED     wait fields_review_complete (every field reviewed, no bulk confirm)       -> UNDER_EXAMINATION
    analysis      fan-out: examination || Sharia (Murabaha only) || screening, fan-in; one correction turn per step for a correctable post-check failure
                                                                                            -> AWAITING_DECISIONS
    decisions     human tracks in any order, all with the clocks running:
                  G1  examiner decisions per finding, then the gate: compliant sign-off, or the refusal path (REFUSED)
                  G2  Sharia board: approve, or refer_to_HSA (AWAITING_HSA_RULING parked; hsa_ruling endorsed resumes, rejected closes the Murabaha leg: CLOSED_NO_RELEASE)
                  G3  a hold (potential match): HOLD overlay, freeze and EOCN clocks live from the match; released only by Compliance (g3_release)
                  list_changed: a screening list changed: re-screen the open case (a new hold may appear)
    CLEARED       every applicable approval is in and no hold is open
    G4            above the USD limit: the second approver signs against a fee quote; when the quote runs out first the orchestrator fetches a fresh quote and RE-OPENS G4 (a new gate
                  instance, the old one is cancelled and its token is unusable, SecondApprover is told; at most ``G4_MAX_REOPENS`` times, then the manual queue), then
    RELEASED      the release agent submits the payment (the hub verifies tokens, hold, quote and re-screens) -> SEALED
    REFUSED       the refusal package goes to the refusal intake once; the officer records the issuance (handoff_target_by, issue_by clocks)   -> SEALED
    SEALED        the decision record is written to the evidence container with its hash, then the model conversations are deleted

Every failure ends in the MANUAL_QUEUE overlay (never a silent stop and never a guess); the state and the clocks stay intact.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Generator

from runtime import envelope as envelopes

from ..activities import names
from .clocks import RETRY, WAKE, CaseGone, ClockInstant, ClockTracker, EventHub, InvalidEventPayload, run_clocks_only, utc_now

EXTRACTION_AGENT = "tf-extraction"
G4_MAX_REOPENS = 3                    # the DEFAULT of TF_G4_MAX_REOPENS: the limit itself is applied by the ``reopen_g4`` activity (it reads the setting; the orchestrator stays free of I/O and of configuration)
RESUME_STEP_BASE = 50                 # step numbers of a manual resume (STEP-EXM-51 and on): never collide with the first run (1), re-screens (2 and on) or supervisor runs, and always open a fresh conversation
EXAM, SHARIA, SCREENING, RELEASE, SUPERVISOR = "tf-examination", "tf-sharia", "tf-screening", "tf-release", "tf-supervisor"
STEP_PREFIX = {EXAM: "EXM", SHARIA: "SHA", SCREENING: "SCR", RELEASE: "REL", SUPERVISOR: "SUP"}
TRACK = {EXAM: "exam", SHARIA: "sharia", SCREENING: "screening"}
CORRECTABLE = {EXAM: frozenset({"CITATION", "COMPLETENESS", "PRECHECK_NOT_RAISED", "TIPPING_OFF"}), SHARIA: frozenset({"DEVIATION_NOT_REFERRED", "CONCLUSION_IN_MEMO"})}
NO_RUN_REASONS = frozenset({"SCREENING_BLOCKED", "SCREENING_NEEDS_HUMAN"})      # failed checks of a screening output with no engine run (runtime/post_checks.py): the manual-queue reason is the same code
FINAL = ("RELEASED", "REFUSED", "CLOSED_NO_RELEASE")
EVENT_PAYLOAD_INVALID = "EVENT_PAYLOAD_INVALID"      # manual-queue reason: an external event arrived without the data its decision needs (not decodable, no token, unknown outcome): never defaulted, never acted on
ISSUANCE_EVENT = "refusal_issuance_recorded"
ISSUANCE_NOT_RECORDED = "ISSUANCE_NOT_RECORDED"      # manual-queue reason prefix: the officer's issuance record reached the workflow but the downstream call or the write failed
REPEAT_LIMIT = 3                                     # the same failing delivery of one event this many times in a row: the flow stops listening to that event until a ``manual_resume`` (a bad payload cannot loop)
GATE_EVENT_AREA = {"g1_decision": "G1", "g2_decision": "G2", "hsa_ruling": "HSA", "g3_release": "G3", "g4_decision": "G4"}
G2_OUTCOMES = ("approve", "refer_to_HSA")
HSA_RULINGS = ("endorsed", "rejected")


def payload_problem(name: str, payload: dict[str, Any]) -> str | None:
    """What an event's payload lacks for the decision it carries (the NAME of the missing field, never a value), or ``None`` when it is usable. Fail closed: the five gate events need the signed
    token and, for G2 and the HSA ruling, a known outcome; the issuance record needs its data; a ``manual_resume`` whose data could not be decoded is refused rather than read as 'retry everything'."""
    if name in GATE_EVENT_AREA:
        token = payload.get("token_id")
        if not isinstance(token, str) or not token.strip():
            return "token_id"
        if name == "g2_decision" and payload.get("outcome") not in G2_OUTCOMES:
            return "outcome"
        if name == "hsa_ruling" and payload.get("ruling") not in HSA_RULINGS:
            return "ruling"
    elif name == "refusal_issuance_recorded":
        if not payload.get("cannot_issue") and not (payload.get("issued_at") and payload.get("bank_ref")):
            return "issued_at,bank_ref"
    elif name == "manual_resume" and isinstance(payload, InvalidEventPayload):
        return "payload"
    return None


def to_manual_queue(ctx: Any, ref: str, reason: str, **detail: Any) -> Generator[Any, Any, None]:
    """Overlay MANUAL_QUEUE on (the state and the clocks are intact) with its event and journal entry."""
    yield ctx.call_activity_with_retry(names.SET_OVERLAY, RETRY, {"presentation_ref": ref, "overlay": "manual_queue", "on": True, "reason": reason, "event_type": "manual_queue_entered", "detail": detail})


INTAKE_AREA = "intake"
INTAKE_DEADLINE = "intake_deadline"
INTAKE_REASON = "INTAKE_NOT_COMPLETED"
EXTRACTED_REVIEW_CLEARS = "extracted_needs_review"      # ``phase_extraction`` result: EXTRACTED with the EXTRACTION_NEEDS_HUMAN overlay on, which the completed field review takes off
EXTRACTION_REVIEWED = "EXTRACTION_REVIEWED"             # journal reason of that clearing


def phase_intake(ctx: Any, hub: EventHub, clocks: ClockTracker, ref: str) -> Generator[Any, Any, None]:
    """RECEIVED, AWAITING_DOCUMENTS: wait for ``intake_complete`` before the documents are analysed (they are registered after the presentation; analysing at once finds none).

    The wait is bounded by the clock plan, not by a new setting: the intake deadline is the next not yet fired escalation or breach instant (the five-banking-day clock started at registration and
    keeps running). When it comes first the case enters the manual queue (``INTAKE_NOT_COMPLETED``; the escalation notice and supervisor run belong to the clock itself) and the flow keeps waiting,
    for ``intake_complete`` or for a ``manual_resume`` of area ``intake`` (the person decides to go on with what is registered). Either clears the overlay and is journaled."""
    now = utc_now(ctx)
    bound = next((c for c in clocks.pending if c.kind in ("escalation", "breach") and c.due_at > now), None)
    if bound is not None:
        clocks.add(INTAKE_DEADLINE, INTAKE_DEADLINE, bound.due_at)
    escalated, resume_no = False, None
    while True:
        name, payload = yield from hub.wait_any(["intake_complete"] + (["manual_resume"] if escalated else []))
        if name == "intake_complete":
            break
        if name == WAKE:
            if not escalated and bound is not None:
                escalated = True
                yield from to_manual_queue(ctx, ref, INTAKE_REASON, area=INTAKE_AREA, deadline=bound.due_at.isoformat())
            continue
        if name == "manual_resume":
            if payload_problem(name, payload):                       # data that could not be read is not "resume anything": refuse and journal
                yield from record_resume_for(ctx, ref, "", "refused", reason=EVENT_PAYLOAD_INVALID)
                continue
            payload = payload if isinstance(payload, dict) else {}
            number = int(payload.get("resume_no") or 0) or None
            if payload.get("area") not in (None, "", INTAKE_AREA):
                yield from record_resume_for(ctx, ref, str(payload["area"]), "refused", reason="NOTHING_TO_RESUME", resume_no=number)
                continue
            resume_no = number
            break
    clocks.drop(INTAKE_DEADLINE)
    if escalated:
        yield from record_resume_for(ctx, ref, INTAKE_AREA, "resumed", resume_no=resume_no, clear_overlay=True)


def record_resume_for(ctx: Any, ref: str, area: str, outcome: str, *, reason: str | None = None, resume_no: int | None = None, clear_overlay: bool = False) -> Generator[Any, Any, None]:
    yield ctx.call_activity_with_retry(names.RECORD_MANUAL_RESUME, RETRY, {"presentation_ref": ref, "area": area, "outcome": outcome, "reason": reason, "resume_no": resume_no, "clear_overlay": clear_overlay})


def unsaved_only(result: dict[str, Any]) -> bool:
    """True when every failed post-check of an extraction step is ``NOT_SAVED`` (a model error the one correction turn can fix, unlike ``INVALID_ID`` or a field-rule refusal)."""
    failed = set(result.get("failed_checks", []))
    return failed == {"NOT_SAVED"}


def phase_extraction(ctx: Any, ref: str, versions: dict[str, str], attempt: int = 1) -> Generator[Any, Any, str]:
    """RECEIVED to EXTRACTED. Returns ``extracted`` or ``manual_queue`` (the flow then parks until a manual resume). ``attempt`` numbers the extraction step (a manual resume uses a new one, so
    the agent starts a fresh conversation)."""
    try:
        analysed = yield ctx.call_activity_with_retry(names.ANALYSE_DOCUMENTS, RETRY, {"presentation_ref": ref})
    except Exception as exc:                                    # the activity retries first; this is the final failure
        yield from to_manual_queue(ctx, ref, "DOCUMENT_ANALYSIS_FAILED", area="extraction", error=type(exc).__name__, error_detail=str(exc)[:200])
        return "manual_queue"

    documents = analysed.get("documents", [])
    if not documents:
        yield from to_manual_queue(ctx, ref, "NO_DOCUMENTS", area="extraction")
        return "manual_queue"
    if analysed.get("route_to_examiner"):
        # quarantined (malware), flagged (Prompt Shields) or failed documents are routed to the examiner and not auto-processed
        yield from to_manual_queue(ctx, ref, "DOCUMENTS_ROUTED_TO_EXAMINER", documents=len(analysed["route_to_examiner"]))
    if not envelopes.processable(documents):
        return "manual_queue"

    step_id = envelopes.step_id_for("EXT", attempt)
    pin = versions.get(EXTRACTION_AGENT, "")
    envelope = envelopes.extraction_envelope(ref, step_id, documents, agent_version_expected=pin)
    request = {"agent_name": EXTRACTION_AGENT, "agent_version": pin, "mode": "live", "envelope": envelope, "instance_id": ctx.instance_id}
    try:
        result = yield ctx.call_activity_with_retry(names.RUN_AGENT_STEP, RETRY, request)
    except Exception as exc:
        yield from to_manual_queue(ctx, ref, "AGENT_STEP_FAILED", area="extraction", agent=EXTRACTION_AGENT, error=type(exc).__name__, error_detail=str(exc)[:200])
        return "manual_queue"

    if result["outcome"] == "proposal" and not result["checks_passed"] and unsaved_only(result):
        # HP-2: the agent reported a document saved that it never saved (the extraction result id is shared by the documents of a step). ONE correction turn in the same conversation (same step
        # id) names the documents; the post-checks run again on the new output and a second failure parks the case. A function of the first activity result only: replay-deterministic.
        items = [{"code": i["code"], "detail": i["detail"]} for i in result.get("correction_needed", [])] or [{"code": "NOT_SAVED", "detail": "a document reported saved has no saved extraction"}]
        again = envelopes.extraction_envelope(ref, step_id, documents, agent_version_expected=pin, correction={"attempt": 1, "failed_checks": items})
        try:
            result = yield ctx.call_activity_with_retry(names.RUN_AGENT_STEP, RETRY, {**request, "envelope": again})
        except Exception as exc:
            yield from to_manual_queue(ctx, ref, "AGENT_STEP_FAILED", area="extraction", agent=EXTRACTION_AGENT, error=type(exc).__name__, error_detail=str(exc)[:200])
            return "manual_queue"

    if result["outcome"] == "manual_queue":                       # kill switch layer 1 (agent stopped) or too many approval rounds
        yield from to_manual_queue(ctx, ref, result["reason"][:100], area="extraction", agent=EXTRACTION_AGENT)
        return "manual_queue"
    if not result["checks_passed"]:
        yield from to_manual_queue(ctx, ref, "POST_CHECKS_FAILED", area="extraction", agent=EXTRACTION_AGENT, checks=result["failed_checks"])
        return "manual_queue"
    if result["status"] not in ("completed", "needs_human"):
        yield from to_manual_queue(ctx, ref, "EXTRACTION_" + str(result["status"]).upper(), area="extraction", agent=EXTRACTION_AGENT)
        return "manual_queue"
    review_clears_overlay = False
    if result["status"] == "needs_human":                         # fields were saved, some documents were not: the examiner reviews, the case moves on
        yield from to_manual_queue(ctx, ref, "EXTRACTION_NEEDS_HUMAN", agent=EXTRACTION_AGENT)
        # The escalation asks for an examiner's eyes on the extraction, and the field review IS that: at L2 the examiner confirms, edits or rejects every field before UNDER_EXAMINATION. So the
        # overlay is taken off when that review is complete (``presentation_flow``), unless documents were also routed to the examiner (quarantined, flagged or failed documents: no field
        # review answers that, their overlay stays until a person acts).
        review_clears_overlay = not analysed.get("route_to_examiner")
    yield ctx.call_activity_with_retry(names.RECORD_TRANSITION, RETRY, {"presentation_ref": ref, "to_state": "EXTRACTED", "expect_from": "RECEIVED", "reason": "extraction completed", "run_id": result.get("run_id")})
    return EXTRACTED_REVIEW_CLEARS if review_clears_overlay else "extracted"


# ====================================================================================================================== the case after EXTRACTED
class Case:
    """What the orchestrator knows about the case. Rebuilt identically on replay: a function of the input and of the activity results."""

    def __init__(self, ref: str, versions: dict[str, str], clocks: ClockTracker, ctx: Any) -> None:
        self.ref, self.versions, self.clocks, self.ctx = ref, versions, clocks, ctx
        self.state = "EXTRACTED"
        self.murabaha = False
        self.handoff_target_by: str | None = None
        self.exam = "pending"             # pending | done | manual
        self.findings = 0
        self.findings_decided = False
        self.sharia = "n/a"               # n/a | pending | done | manual
        self.screening = "pending"        # pending | done | manual
        self.g1 = "wait"                  # wait | open | compliant | refused | manual
        self.g1_outcome: str | None = None
        self.g1_token: str | None = None
        self.g2 = "n/a"                   # n/a | wait | open | approved | referred | endorsed | rejected | manual
        self.hsa_open = False
        self.holds: dict[str, str] = {}   # hold id -> gate: open | released | manual
        self.need_sync = False
        self.g4 = "n/a"                   # n/a | wait | open | signed | manual
        self.g4_deadline: datetime | None = None   # the fee quote's expiry behind the open G4 gate (the gate and the token end there)
        self.g4_reopens = 0
        self.release: str | None = None   # None | cleared | done | manual | manual_payment
        self.release_attempt = 1          # step number of the release agent step: 1 first, RESUME_STEP_BASE + resume number after each manual resume (a fresh conversation every attempt)
        self.refusal: str | None = None   # None | submitted | manual | issued
        self.rescreens = 0
        self.supervisor_enabled = False
        self.supervisor_runs = 0
        self.finished = False
        self.outcome: str | None = None
        self.failures: list[dict[str, Any]] = []   # what sent the case to the manual queue and a person may ask to retry: ``{area, reason, ...}`` (see ``resume``); a function of the activity results, so replay rebuilds it
        self.resumes = 0                           # manual_resume requests handled
        self.repeats: dict[str, tuple[str, int]] = {}   # event name -> (the payload that last failed, how many times in a row): a function of the events and results, so replay rebuilds it
        self.blocked: set[str] = set()             # events the flow no longer listens to until a ``manual_resume`` (``REPEAT_LIMIT`` identical failures in a row)

    def note_repeat(self, event: str, payload: dict[str, Any]) -> bool:
        """A delivery of ``event`` failed (its data was unusable, or the downstream record failed). Count identical failures in a row; at ``REPEAT_LIMIT`` stop listening to the event until a
        ``manual_resume``. Returns True when the event is now blocked. Normally the first failure parks the case once and the flow waits for a NEW delivery; this is the second line of defence
        (an SDK that keeps re-delivering an old event) so that one bad payload can never loop."""
        key = json.dumps(payload, sort_keys=True, default=str)
        last = self.repeats.get(event)
        self.repeats[event] = (key, last[1] + 1 if last and last[0] == key else 1)
        if self.repeats[event][1] >= REPEAT_LIMIT:
            self.blocked.add(event)
        return event in self.blocked

    def settle(self, event: str | None) -> None:
        if event:
            self.repeats.pop(event, None)
            self.blocked.discard(event)

    def open_holds(self) -> list[str]:
        return [h for h, g in self.holds.items() if g != "released"]

    def arm_g4(self, deadline: str | None) -> None:
        """Remember when the quote behind the open G4 gate runs out and start the internal instant that wakes the flow then (the previous one, if any, is dropped)."""
        self.clocks.drop_prefix("g4_quote:")
        due = None if not deadline else datetime.fromisoformat(str(deadline).replace("Z", "+00:00"))
        self.g4_deadline = due if due is None or due.tzinfo else due.replace(tzinfo=timezone.utc)
        if self.g4_deadline is not None:
            self.clocks.add(f"g4_quote:{self.g4_reopens}", "g4_quote", self.g4_deadline)

    def disarm_g4(self) -> None:
        self.clocks.drop_prefix("g4_quote:")
        self.g4_deadline = None

    def step(self, agent: str, attempt: int) -> str:
        return envelopes.step_id_for(STEP_PREFIX[agent], attempt)

    def request(self, agent: str, envelope: dict[str, Any]) -> dict[str, Any]:
        return {"agent_name": agent, "agent_version": self.versions.get(agent, ""), "mode": "live", "envelope": envelope, "instance_id": self.ctx.instance_id}

    def fail(self, area: str, reason: str, *, moment: str | None = None, info: dict[str, Any] | None = None, **detail: Any) -> Generator[Any, Any, None]:
        """Send the case to the manual queue and remember what failed so that a person can ask to retry it (``manual_resume``). ``moment`` and ``info`` are for the retry only: they are not
        journaled (the journal gets ``area``, the reason and ``detail``)."""
        self.failures = [f for f in self.failures if not (f["area"] == area and f.get("hold_id") == detail.get("hold_id"))]       # a newer failure of the same area replaces the older one
        self.failures.append({"area": area, "reason": reason[:100], "moment": moment, "hold_id": detail.get("hold_id"), **(info or {})})
        yield from to_manual_queue(self.ctx, self.ref, reason[:100], area=area, **detail)

    def expected_events(self, *, include_blocked: bool = False) -> list[str]:
        out = ["list_changed"]
        if self.failures:
            out.append("manual_resume")
        if self.exam == "done" and self.g1 == "wait" and self.findings and not self.findings_decided:
            out.append("findings_decided")
        if self.g1 == "open":
            out.append("g1_decision")
        if self.g2 == "open":
            out.append("g2_decision")
        if self.g2 == "referred" and self.hsa_open:
            out.append("hsa_ruling")
        if any(g == "open" for g in self.holds.values()):
            out.append("g3_release")
        if self.g4 == "open":
            out.append("g4_decision")
        if self.refusal in ("submitted", "manual"):
            out.append(ISSUANCE_EVENT)
        if self.release == "manual_payment":
            out.append("payment_manually_released")
        return out if include_blocked else [e for e in out if e not in self.blocked]


def set_state(ctx: Any, case: Case, state: str, reason: str) -> Generator[Any, Any, None]:
    if case.state != state:
        yield ctx.call_activity_with_retry(names.RECORD_TRANSITION, RETRY, {"presentation_ref": case.ref, "to_state": state, "reason": reason})
        case.state = state


def refresh_state(ctx: Any, case: Case) -> Generator[Any, Any, None]:
    """The displayed state while the human tracks run: parked at AWAITING_HSA_RULING after a referral, AWAITING_DECISIONS otherwise (the explicit states are set where they happen)."""
    if case.finished or case.g1 == "refused" or case.release is not None or case.state in FINAL or case.state in ("EXTRACTED", "UNDER_EXAMINATION", "CLEARED", "SEAL_PENDING"):
        return
    target = "AWAITING_HSA_RULING" if case.g2 == "referred" else "AWAITING_DECISIONS"
    yield from set_state(ctx, case, target, "decisions pending" if target == "AWAITING_DECISIONS" else "referred to the Higher Sharia Authority")


# ------------------------------------------------------------------------------------------------ notices and the supervisor after clocks fire
def clock_hook(case: Case):
    def hook(ctx: Any, fired: list[ClockInstant], caught_up: bool) -> Generator[Any, Any, None]:
        for c in fired:
            yield ctx.call_activity_with_retry(names.NOTIFY_CLOCK, RETRY, {"presentation_ref": case.ref, "clock": c.name, "due_at": c.due_at.isoformat()})
        if case.supervisor_enabled and any(c.kind in ("escalation", "breach") for c in fired):
            case.supervisor_runs += 1
            built = yield ctx.call_activity_with_retry(names.BUILD_ENVELOPE, RETRY, {"presentation_ref": case.ref, "agent": SUPERVISOR, "step_id": case.step(SUPERVISOR, case.supervisor_runs)})
            if "envelope" in built:                                # advisory: a failed or stopped supervisor never changes the case
                yield ctx.call_activity_with_retry(names.RUN_AGENT_STEP_GUARDED, RETRY, case.request(SUPERVISOR, built["envelope"]))
    return hook


# ------------------------------------------------------------------------------------------------ the analysis fan-out
def run_step(ctx: Any, case: Case, agent: str, envelope: dict[str, Any]) -> Generator[Any, Any, dict[str, Any]]:
    return (yield ctx.call_activity_with_retry(names.RUN_AGENT_STEP_GUARDED, RETRY, case.request(agent, envelope)))


def correctable(agent: str, result: dict[str, Any]) -> bool:
    failed = set(result.get("failed_checks", []))
    return bool(result.get("correction_needed")) and bool(failed) and failed <= CORRECTABLE.get(agent, frozenset())


def absorb(ctx: Any, case: Case, agent: str, step_id: str, result: dict[str, Any], *, moment: str = "presentation", corrected: bool = False) -> Generator[Any, Any, None]:
    """Interpret one agent step: record the outcome on the case, run the one correction turn a correctable failure earns, or send the case to the manual queue."""
    track = TRACK[agent]

    def manual(reason: str, **detail: Any) -> Generator[Any, Any, None]:
        setattr(case, track, "manual")
        yield from case.fail(agent, reason, moment=moment, **detail)

    outcome = result.get("outcome")
    if outcome == "failed":
        yield from manual("AGENT_STEP_FAILED", error=result.get("error"), error_detail=result.get("error_detail"), error_code=result.get("error_code"))
        return
    if outcome == "manual_queue":                                   # kill switch layer 1 (agent stopped) or too many approval rounds
        yield from manual(str(result.get("reason", "AGENT_STOPPED")))
        return
    failed = list(result.get("failed_checks", []))
    if not result.get("checks_passed"):
        if agent == SCREENING and failed == ["HOLD_FAILSAFE"]:      # the workflow placed the hold itself: the check records it, the case goes on
            pass
        elif agent == SCREENING and failed and failed[0] in NO_RUN_REASONS and len(failed) == 1:
            yield from manual(failed[0], checks=failed)             # the agent reported no engine run (a tool refused its call): the case parks under that reason, not as a generic check failure
        elif not corrected and correctable(agent, result):
            built = yield ctx.call_activity_with_retry(names.BUILD_ENVELOPE, RETRY, {
                "presentation_ref": case.ref, "agent": agent, "step_id": step_id, "moment": moment,
                "correction": {"attempt": 1, "failed_checks": [{"code": i["code"], "detail": i["detail"]} for i in result["correction_needed"]]}})
            if "envelope" not in built:
                yield from manual("ENVELOPE_" + str(built.get("unavailable")))
                return
            again = yield from run_step(ctx, case, agent, built["envelope"])
            yield from absorb(ctx, case, agent, step_id, again, moment=moment, corrected=True)      # at most one correction turn per step; a second failure goes to the manual queue
            return
        else:
            yield from manual("POST_CHECKS_FAILED", checks=failed)
            return
    status, summary = result.get("status"), result.get("summary", {})
    if agent == EXAM:
        if status != "completed":
            yield from manual("EXAMINATION_" + str(status).upper())
            return
        case.exam, case.findings = "done", int(summary.get("findings", 0))
    elif agent == SHARIA:
        if status != "completed":
            yield from manual("SHARIA_" + str(status).upper())
            return
        case.sharia = "done"
        case.g2 = "wait"
    else:
        if status != "completed" or summary.get("screening_status") != "complete":
            yield from manual("SCREENING_PENDING" if summary.get("screening_status") == "pending" else "SCREENING_" + str(status).upper())     # never CLEARED or RELEASED on a pending run
            return
        case.screening = "done"
        case.need_sync = True


def analysis_groups(agents: list[str], murabaha: bool) -> list[list[str]]:
    """The order the analysis agents run in, as groups: the agents of one group run in parallel, a group starts when the one before it has finished.

    A Murabaha case runs screening FIRST and the examination and the Sharia agent after it. The Sharia agent reads the shared goods classification (``get_goods_classification``), and that
    classification is created by the screening agent's ``classify_goods`` call: run side by side, the Sharia agent always saw it ``pending`` (CS22 runs 1 and 2: 5 of 5 Sharia steps) and could not
    state whether any goods are Sharia-prohibited, which the domain makes part of the Sharia assessment of the sale. The examination does not depend on it, so it runs with the Sharia agent
    (it starts after screening and is about as long as the examination, so the Murabaha analysis takes one screening step longer than before, about 40 s). Screening, the examination and the Sharia agent
    keep their own gates (G3, G1, G2): nothing here changes which gate waits for which result. A case without a Murabaha leg has no Sharia agent and keeps the single parallel group."""
    if not murabaha:
        return [agents]
    return [[a for a in agents if a == SCREENING], [a for a in agents if a != SCREENING]]


def phase_analysis(ctx: Any, case: Case) -> Generator[Any, Any, None]:
    agents = [EXAM] + ([SHARIA] if case.murabaha else []) + [SCREENING]
    if case.murabaha:
        case.sharia = "pending"
    built = yield ctx.task_all([ctx.call_activity_with_retry(names.BUILD_ENVELOPE, RETRY, {"presentation_ref": case.ref, "agent": a, "step_id": case.step(a, 1), "moment": "presentation"}) for a in agents])
    envelopes_by_agent = dict(zip(agents, built))
    results_by_agent: dict[str, dict[str, Any]] = {}
    for agent in agents:                                            # an agent whose envelope is unavailable goes to the manual queue and does not run
        b = envelopes_by_agent[agent]
        if "envelope" not in b:
            setattr(case, TRACK[agent], "manual")
            yield from case.fail(agent, "ENVELOPE_" + str(b.get("unavailable")), moment="presentation")
    for group in analysis_groups(agents, case.murabaha):
        runnable = [a for a in group if "envelope" in envelopes_by_agent[a]]
        if not runnable:
            continue
        group_results = yield ctx.task_all([ctx.call_activity_with_retry(names.RUN_AGENT_STEP_GUARDED, RETRY, case.request(a, envelopes_by_agent[a]["envelope"])) for a in runnable])
        results_by_agent.update(zip(runnable, group_results))
    for agent in agents:                                            # the outcomes are absorbed in the fixed agent order, whatever the groups were
        if agent in results_by_agent:
            yield from absorb(ctx, case, agent, case.step(agent, 1), results_by_agent[agent])
    case.supervisor_enabled = True


# ------------------------------------------------------------------------------------------------ gates, holds, refusal, release (advance) and the events
def open_gate(ctx: Any, case: Case, gate: str, **extra: Any) -> Generator[Any, Any, dict[str, Any]]:
    return (yield ctx.call_activity_with_retry(names.OPEN_GATE, RETRY, {"presentation_ref": case.ref, "gate": gate, **extra}))


def seal(ctx: Any, case: Case, outcome: str) -> Generator[Any, Any, None]:
    """Decision record to the evidence container (with its hash), SEALED, then the model conversations are deleted. A seal that cannot be written is a manual-queue case, not a lost one."""
    try:
        yield ctx.call_activity_with_retry(names.SEAL, RETRY, {"presentation_ref": case.ref, "outcome": outcome})
    except Exception as exc:
        yield from case.fail("seal", "SEAL_FAILED", info={"outcome": outcome}, error=type(exc).__name__, error_detail=str(exc)[:200])
        case.state = "SEAL_PENDING"
        return
    case.state = "SEALED"
    try:
        yield ctx.call_activity_with_retry(names.DELETE_CONVERSATIONS, RETRY, {"presentation_ref": case.ref})
    except Exception as exc:                                         # the record is sealed; deleting conversations is retried by an operator, it must not undo the seal
        yield from case.fail("conversations", "CONVERSATION_DELETE_FAILED", error=type(exc).__name__)
    case.finished, case.outcome = True, outcome
    case.clocks.pending.clear()


def advance(ctx: Any, case: Case) -> Generator[Any, Any, bool]:
    """Do the next thing that needs no human, if any. Returns True when something was done (the caller looks again before it waits)."""
    ref = case.ref
    if case.need_sync:                                                 # holds: placed by the screening agent (or the fail-safe), by a re-screen, or released since
        case.need_sync = False
        synced = yield ctx.call_activity_with_retry(names.SYNC_HOLDS, RETRY, {"presentation_ref": ref})
        for h in synced["open"]:
            if h["hold_id"] in case.holds:
                continue
            case.holds[h["hold_id"]] = "open"
            for c in h["clocks"]:
                case.clocks.add(c["name"], c["kind"], datetime.fromisoformat(c["due_at"]))
            gate = yield from open_gate(ctx, case, "G3", hold_id=h["hold_id"])
            if gate["status"] != "opened":
                case.holds[h["hold_id"]] = "manual"
                yield from case.fail("G3", "G3_NOT_OPENED:" + str(gate.get("error")), hold_id=h["hold_id"])
        yield from case.clocks.fire_due(ctx, caught_up=True)           # a clock already past when the hold was found fires now
        return True

    if case.exam == "done" and case.g1 == "wait" and (case.findings == 0 or case.findings_decided):
        gate = yield from open_gate(ctx, case, "G1")
        if gate["status"] == "opened":
            case.g1, case.g1_outcome = "open", gate["outcome"]
        else:
            case.g1 = "manual"
            yield from case.fail("G1", "G1_NOT_OPENED:" + str(gate.get("error")))
        return True

    if case.sharia == "done" and case.g2 == "wait":
        gate = yield from open_gate(ctx, case, "G2")
        if gate["status"] == "opened":
            case.g2 = "open"
        else:
            case.g2 = "manual"
            yield from case.fail("G2", "G2_NOT_OPENED:" + str(gate.get("error")))
        return True

    if case.g2 == "referred" and not case.hsa_open:
        gate = yield from open_gate(ctx, case, "HSA")
        if gate["status"] == "opened":
            case.hsa_open = True
        else:
            case.g2 = "manual"
            yield from case.fail("HSA", "HSA_NOT_OPENED:" + str(gate.get("error")))
        return True

    # ---- the refusal path
    if case.g1 == "refused" and case.refusal is None:
        yield from set_state(ctx, case, "REFUSED", "examiner sign-off: discrepancies")
        yield from submit_refusal(ctx, case)
        return True
    if case.g1 == "refused" and case.refusal == "issued" and not case.open_holds() and case.g2 not in ("open", "wait", "referred"):
        yield from seal(ctx, case, "REFUSED")
        return True

    # ---- the Murabaha leg rejected by the Higher Sharia Authority: nothing is paid
    if case.g1 == "compliant" and case.g2 == "rejected" and not case.open_holds() and case.screening != "pending":
        yield from set_state(ctx, case, "CLOSED_NO_RELEASE", "the Higher Sharia Authority rejected the Murabaha leg")
        yield from seal(ctx, case, "CLOSED_NO_RELEASE")
        return True

    # ---- clearance and release
    ready = (case.g1 == "compliant" and case.g2 in ("n/a", "approved", "endorsed") and case.sharia in ("n/a", "done") and case.screening == "done"
             and not case.open_holds() and not case.need_sync)
    if ready and case.release is None:
        record = yield ctx.call_activity_with_retry(names.CREATE_APPROVED_CASE, RETRY, {"presentation_ref": case.ref})
        if record.get("status") not in ("created", "exists"):             # no record, no release step: the officer completes the case by hand
            case.release = "manual"
            yield from case.fail("RELEASE", "APPROVED_CASE_NOT_RECORDED:" + str(record.get("error")))
            return True
        yield from set_state(ctx, case, "CLEARED", "every applicable approval is in and no hold is open")
        case.release = "cleared"
        return True
    if case.release == "cleared" and not case.open_holds():
        if case.g4 == "wait":
            gate = yield from open_gate(ctx, case, "G4")
            if gate["status"] == "opened":
                case.g4 = "open"
                case.arm_g4(gate.get("deadline"))
            else:
                case.g4 = "manual"
                case.release = "manual"
                yield from case.fail("G4", "G4_NOT_OPENED:" + str(gate.get("error")))
            return True
        if case.g4 == "open" and case.g4_deadline is not None and utc_now(ctx) >= case.g4_deadline:
            yield from reopen_g4(ctx, case)                           # the fee quote behind the open gate ran out before the second approver signed
            return True
        if case.g4 in ("n/a", "signed"):
            yield from release(ctx, case)
            return True
    return False


def reopen_g4(ctx: Any, case: Case) -> Generator[Any, Any, None]:
    """The G4 gate outlived its fee quote (the token ``exp`` never exceeds the quote's expiry): fetch a fresh quote and open a NEW gate instance. The old gate is cancelled in the activity, so a
    token signed on it can no longer be accepted; SecondApprover gets a notice; the activity journals the re-open. Bounded: the activity refuses re-open number ``TF_G4_MAX_REOPENS + 1``
    (``limit``) and the case goes to the manual queue, as does any error (fail closed: nothing is paid without a valid G4)."""
    case.g4_reopens += 1
    result = yield ctx.call_activity_with_retry(names.REOPEN_G4, RETRY, {"presentation_ref": case.ref, "reopen_no": case.g4_reopens})
    if result["status"] == "opened":
        case.arm_g4(result.get("deadline"))
        return
    if result["status"] == "decided":                                 # signed and accepted just before the quote ran out: its event is on the way, nothing to re-open
        case.g4_reopens -= 1
        case.disarm_g4()
        return
    if result["status"] == "limit":
        case.g4_reopens -= 1
        case.disarm_g4()
        case.g4, case.release = "manual", "manual"
        yield from case.fail("G4", "G4_QUOTE_EXPIRED_REOPEN_LIMIT", reopens=case.g4_reopens)
        return
    case.disarm_g4()
    case.g4, case.release = "manual", "manual"
    yield from case.fail("G4", "G4_REOPEN_FAILED:" + str(result.get("error")), reopens=case.g4_reopens)


def export_refusal(ctx: Any, case: Case, token: str | None, reason: str) -> Generator[Any, Any, str | None]:
    """The signed export for the officer's manual handoff. Returns ``None`` when it was written, else the exception name: a failing export must not kill the orchestration (the case is
    parked in the manual queue by the caller, with the failure in its journal entry)."""
    try:
        yield ctx.call_activity_with_retry(names.EXPORT_REFUSAL, RETRY, {"presentation_ref": case.ref, "token_id": token, "reason": reason})
    except Exception as exc:
        return type(exc).__name__
    return None


def submit_refusal(ctx: Any, case: Case) -> Generator[Any, Any, None]:
    token = case.g1_token
    try:
        result = yield ctx.call_activity_with_retry(names.SUBMIT_REFUSAL, RETRY, {"presentation_ref": case.ref, "token_id": token})
    except Exception as exc:                                         # persistent failure of the intake: a signed export for the manual handoff
        case.refusal = "manual"
        export_failed = yield from export_refusal(ctx, case, token, "intake unavailable")
        if export_failed:                                            # neither the intake nor the export worked: one entry, retryable (``manual_resume`` submits again)
            yield from case.fail("refusal", "REFUSAL_EXPORT_FAILED", error=type(exc).__name__, error_detail=str(exc)[:200], export_error=export_failed)
        else:
            yield from case.fail("refusal", "REFUSAL_HANDOFF_FAILED", error=type(exc).__name__, error_detail=str(exc)[:200])
        return
    if result["status"] == "accepted":
        case.refusal = "submitted"
        case.clocks.drop("handoff_target")                           # handed over before the target
        return
    case.refusal = "manual"
    reason = {"blocked": "REFUSAL_RESTRICTED_CONTENT", "rejected": "REFUSAL_REJECTED"}.get(result["status"], "REFUSAL_NOT_SUBMITTED")
    detail: dict[str, Any] = {"error": result.get("error")}
    if result["status"] == "rejected":                               # nothing leaves on a blocked package; a rejected one is exported for the officer
        export_failed = yield from export_refusal(ctx, case, token, str(result.get("error")))
        if export_failed:
            detail["export_error"] = export_failed
    yield from case.fail("refusal", reason, **detail)


def release(ctx: Any, case: Case) -> Generator[Any, Any, None]:
    # the step id of every attempt is a function of the orchestration state (``release_attempt``: 1, then RESUME_STEP_BASE + the resume number set by ``retry_failure``), never of the clock or of chance,
    # so a replay builds the same id and a manual resume opens a FRESH conversation: the model does not see its earlier ``needs_human`` answer (A23, HP-1 ``RELEASE_NOT_SUBMITTED``)
    built = yield ctx.call_activity_with_retry(names.BUILD_ENVELOPE, RETRY, {"presentation_ref": case.ref, "agent": RELEASE, "step_id": case.step(RELEASE, case.release_attempt)})
    if "envelope" not in built:
        case.release = "manual"
        yield from case.fail("release", "ENVELOPE_" + str(built.get("unavailable")))
        return
    result = yield from run_step(ctx, case, RELEASE, built["envelope"])
    if result.get("outcome") == "failed":
        case.release = "manual"
        yield from case.fail(RELEASE, "AGENT_STEP_FAILED", error=result.get("error"), error_detail=result.get("error_detail"))
        return
    if result.get("outcome") == "manual_queue":
        case.release = "manual"
        yield from case.fail(RELEASE, str(result.get("reason", "AGENT_STOPPED")))
        return
    summary = result.get("summary", {})
    if not result.get("checks_passed"):
        case.release = "manual"
        yield from case.fail(RELEASE, "POST_CHECKS_FAILED", checks=result.get("failed_checks", []))
        return
    if result.get("status") == "completed" and summary.get("submitted") and summary.get("submission_result") == "accepted":
        yield ctx.call_activity_with_retry(names.RECORD_RELEASE, RETRY, {"presentation_ref": case.ref, "submission_ref": summary.get("submission_ref"), "run_id": result.get("run_id")})
        case.state, case.release = "RELEASED", "done"
        yield from seal(ctx, case, "RELEASED")
        return
    # the hub refused (an exception item for payments operations) or the agent could not submit: the case waits for a person; a manual release by payments operations is raised as an event
    case.release = "manual_payment" if summary.get("submission_result") == "refused" else "manual"
    yield from case.fail(RELEASE, "RELEASE_" + str(summary.get("submission_result") or result.get("status")).upper(), reason_code=summary.get("refusal_reason_code"))


def release_hold(ctx: Any, case: Case, token: str | None) -> Generator[Any, Any, None]:
    """G3: hand the signed release to core banking (the ``release_hold`` activity). An activity that keeps failing parks the case in the manual queue (``HOLD_RELEASE_FAILED``, retryable with the same
    token through ``manual_resume``) instead of failing the orchestration; a refusal by the hub is ``HOLD_RELEASE_REFUSED``."""
    try:
        released = yield ctx.call_activity_with_retry(names.RELEASE_HOLD, RETRY, {"presentation_ref": case.ref, "token_id": token})
    except Exception as exc:
        yield from case.fail("G3", "HOLD_RELEASE_FAILED", info={"token_id": token}, error=type(exc).__name__, error_detail=str(exc)[:200])
        return
    if released["status"] == "released":
        case.holds[released["hold_id"]] = "released"
        case.clocks.drop_prefix("freeze:" + released["hold_id"])
        case.clocks.drop_prefix("eocn:" + released["hold_id"])
        case.need_sync = True
    else:
        yield from case.fail("G3", "HOLD_RELEASE_REFUSED:" + str(released.get("error")), hold_id=released.get("hold_id"))


def on_event(ctx: Any, case: Case, name: str, payload: dict[str, Any]) -> Generator[Any, Any, None]:
    problem = payload_problem(name, payload)
    if problem is not None and name == "manual_resume":              # data that could not be read is not "resume anything": refused and journaled
        yield from record_resume(ctx, case, "", "refused", reason=EVENT_PAYLOAD_INVALID)
        return
    if problem is not None:
        # fail closed: an event that lost the data of its decision is NOT read as a default (approve, rejected, ...). The track stays where it was (a gate stays open), the case goes to the manual
        # queue with a stable reason, and the signer's client sends the same decision again (the workflow API answers ``duplicate`` and raises the event again; a token that never decoded
        # was never marked handled). The flow then waits for a NEW delivery (the SDK copy of this one was removed by ``EventHub``); ``REPEAT_LIMIT`` identical failures in a row stop the
        # listening until a ``manual_resume``, so one bad payload can never loop.
        blocked = case.note_repeat(name, payload)
        extra: dict[str, Any] = {"repeat_blocked": True} if blocked else {}
        yield from case.fail(GATE_EVENT_AREA.get(name, "refusal"), EVENT_PAYLOAD_INVALID, info={"event": name}, event=name, field=problem, **extra)
        return
    if name != ISSUANCE_EVENT:                                          # the issuance record is settled below, when it is recorded (a valid payload can still fail downstream)
        case.settle(name)
    cleared = [f for f in case.failures if f["reason"] == EVENT_PAYLOAD_INVALID and f.get("event") == name]
    if cleared:                                                         # the decision came again, complete: the earlier park is over
        case.failures = [f for f in case.failures if f not in cleared]
        yield from record_resume(ctx, case, cleared[0]["area"], "resumed", clear_overlay=not case.failures)
    token = payload.get("token_id")
    if name == "findings_decided":
        case.findings_decided = True
    elif name == "g1_decision":
        case.g1 = "compliant" if case.g1_outcome == "compliant" else "refused"
        case.g1_token = token
        if case.g1 == "refused" and case.handoff_target_by:
            case.clocks.add("handoff_target", "handoff", datetime.fromisoformat(case.handoff_target_by))
    elif name == "g2_decision":
        case.g2 = "referred" if payload["outcome"] == "refer_to_HSA" else "approved"
    elif name == "hsa_ruling":
        case.g2 = "endorsed" if payload["ruling"] == "endorsed" else "rejected"
    elif name == "g3_release":
        yield from release_hold(ctx, case, token)
    elif name == "g4_decision":
        case.g4 = "signed"
        case.disarm_g4()
    elif name == ISSUANCE_EVENT:
        sent = {k: v for k, v in payload.items() if k in ("issued_at", "bank_ref", "cannot_issue")}
        recorded = yield ctx.call_activity_with_retry(names.RECORD_ISSUANCE, RETRY, {"presentation_ref": case.ref, **sent})
        if recorded["status"] == "recorded":
            case.refusal = "issued"
            case.settle(name)
            pending = [f for f in case.failures if str(f["reason"]).startswith(ISSUANCE_NOT_RECORDED)]
            if pending:                                                 # a valid re-send after a failed record: the earlier park is over
                case.failures = [f for f in case.failures if f not in pending]
                yield from record_resume(ctx, case, pending[0]["area"], "resumed", clear_overlay=not case.failures)
        else:
            # park ONCE and wait for a NEW record (or a manual_resume): never straight back into the same delivery. ``REPEAT_LIMIT`` identical failures in a row stop the listening until a resume.
            blocked = case.note_repeat(name, sent)
            extra = {"repeat_blocked": True} if blocked else {}
            yield from case.fail("refusal", ISSUANCE_NOT_RECORDED + ":" + str(recorded.get("error")), info={"event": name}, **extra)
    elif name == "payment_manually_released":
        state = yield ctx.call_activity_with_retry(names.PAYMENT_STATE, RETRY, {"presentation_ref": case.ref})
        if state["released"]:
            yield ctx.call_activity_with_retry(names.RECORD_RELEASE, RETRY, {"presentation_ref": case.ref, "submission_ref": state.get("submission_ref"), "manual": True})
            case.state, case.release = "RELEASED", "done"
            yield from seal(ctx, case, "RELEASED")
    elif name == "manual_resume":
        yield from resume(ctx, case, payload)
    elif name == "list_changed":
        if case.state in FINAL or case.screening == "pending" or case.release == "done":
            return
        case.rescreens += 1
        step_id = case.step(SCREENING, 1 + case.rescreens)
        built = yield ctx.call_activity_with_retry(names.BUILD_ENVELOPE, RETRY, {"presentation_ref": case.ref, "agent": SCREENING, "step_id": step_id, "moment": "list_change"})
        if "envelope" not in built:
            yield from case.fail(SCREENING, "ENVELOPE_" + str(built.get("unavailable")), moment="list_change")
            return
        result = yield from run_step(ctx, case, SCREENING, built["envelope"])
        yield from absorb(ctx, case, SCREENING, step_id, result, moment="list_change")      # a re-screen that cannot complete sets the track to manual: release stays blocked (never a pass)


def case_loop(ctx: Any, hub: EventHub, case: Case) -> Generator[Any, Any, None]:
    while not case.finished:
        yield from refresh_state(ctx, case)
        if (yield from advance(ctx, case)):
            continue
        if case.state == "SEAL_PENDING" and not case.failures:
            return
        name, payload = yield from hub.wait_any(case.expected_events())
        yield from on_event(ctx, case, name, payload if isinstance(payload, dict) else {})


# ------------------------------------------------------------------------------------------------ manual resume (a person asks, from the manual queue, to run what failed again)
RETRYABLE_REFUSAL = ("REFUSAL_HANDOFF_FAILED", "REFUSAL_NOT_SUBMITTED", "REFUSAL_EXPORT_FAILED")


def record_resume(ctx: Any, case: Case, area: str, outcome: str, *, reason: str | None = None, resume_no: int | None = None, clear_overlay: bool = False) -> Generator[Any, Any, None]:
    yield ctx.call_activity_with_retry(names.RECORD_MANUAL_RESUME, RETRY, {"presentation_ref": case.ref, "area": area, "outcome": outcome, "reason": reason, "resume_no": resume_no,
                                                                          "clear_overlay": clear_overlay})


def resume_refusal(case: Case, f: dict[str, Any]) -> str | None:
    """``None`` when this failure may be run again now; otherwise the stable code the journal gets. Gate states are respected: a gate that is open or decided is never opened a second time,
    a signature that was refused is not retried by the workflow (the person signs again), a payment the hub refused is for payments operations, not for a retry."""
    area, reason = f["area"], f["reason"]
    if reason == EVENT_PAYLOAD_INVALID:                  # nothing to run again: the decision has to be sent again; the park ends when a complete one arrives (``on_event``)
        return None if f.get("event") in case.expected_events(include_blocked=True) else "STATE_CHANGED"
    if reason.startswith(ISSUANCE_NOT_RECORDED):         # nothing to run again either: the officer's record is sent again; a resume lets the flow listen to it again after a repeat block
        return None if case.refusal in ("submitted", "manual") else "STATE_CHANGED"
    if reason == "HOLD_RELEASE_FAILED":
        return None if case.open_holds() else "STATE_CHANGED"
    if area in TRACK:
        return None if f.get("moment") == "list_change" or getattr(case, TRACK[area]) == "manual" else "STATE_CHANGED"
    if area == "G1":
        return None if case.g1 == "manual" else "STATE_CHANGED"
    if area in ("G2", "HSA"):
        return None if case.g2 == "manual" else "STATE_CHANGED"
    if area == "G3":
        if not reason.startswith("G3_NOT_OPENED"):
            return "NOT_RESUMABLE"
        return None if case.holds.get(f.get("hold_id")) == "manual" else "STATE_CHANGED"
    if area == "G4":
        return None if case.g4 == "manual" else "STATE_CHANGED"
    if area in (RELEASE, "release", "RELEASE"):
        return None if case.release == "manual" else "NOT_RESUMABLE"                     # manual_payment: the hub refused; payments operations decide
    if area == "refusal":
        return None if reason in RETRYABLE_REFUSAL and case.refusal == "manual" else "NOT_RESUMABLE"
    if area == "seal":
        return None if case.state == "SEAL_PENDING" else "STATE_CHANGED"
    return "NOT_RESUMABLE"


def resume(ctx: Any, case: Case, payload: dict[str, Any]) -> Generator[Any, Any, None]:
    """``manual_resume``: the workflow API accepted a request of HeadTradeOps or ExamTeamLead (role and step-up verified, bounded per presentation, journaled). Run what failed again, from the
    case's own checkpoint: the failed step only, never what already completed (extraction, reviewed fields, the other tracks, signed gates). An agent step gets a NEW step id and so a fresh
    conversation; the kill switch is checked by the step itself (a stopped agent sends it straight back to the manual queue), gates are only re-opened when the failure was that they could
    not be opened. ``area`` (optional) selects one failure; without it every failure that can be retried is. Every outcome, including a refusal, is journaled."""
    area = payload.get("area") or None
    resume_no = int(payload.get("resume_no") or case.resumes + 1)
    case.resumes += 1
    targets = [f for f in case.failures if area in (None, f["area"])]
    if not targets:
        yield from record_resume(ctx, case, area or "", "refused", reason="NOTHING_TO_RESUME", resume_no=resume_no)
        return
    for f in targets:
        why = resume_refusal(case, f)
        if why is not None:
            yield from record_resume(ctx, case, f["area"], "refused", reason=why, resume_no=resume_no)
            if why == "STATE_CHANGED":                                              # the case moved on since: nothing left to retry
                case.failures.remove(f)
                case.settle(f.get("event"))
            continue
        case.failures.remove(f)
        yield from record_resume(ctx, case, f["area"], "resumed", resume_no=resume_no, clear_overlay=not case.failures)
        yield from retry_failure(ctx, case, f, resume_no)


def retry_failure(ctx: Any, case: Case, f: dict[str, Any], resume_no: int) -> Generator[Any, Any, None]:
    area, reason = f["area"], f["reason"]
    if reason == EVENT_PAYLOAD_INVALID or reason.startswith(ISSUANCE_NOT_RECORDED):
        case.settle(f.get("event"))                       # nothing to run: listen to the event again (the decision / record is sent again and ``on_event`` ends the park)
        return
    if reason == "HOLD_RELEASE_FAILED":
        yield from release_hold(ctx, case, f.get("token_id"))
        return
    if area in TRACK:
        moment = f.get("moment") or "presentation"
        step_id = case.step(area, RESUME_STEP_BASE + resume_no)
        built = yield ctx.call_activity_with_retry(names.BUILD_ENVELOPE, RETRY, {"presentation_ref": case.ref, "agent": area, "step_id": step_id, "moment": moment})
        if "envelope" not in built:
            setattr(case, TRACK[area], "manual")
            yield from case.fail(area, "ENVELOPE_" + str(built.get("unavailable")), moment=moment)
            return
        result = yield from run_step(ctx, case, area, built["envelope"])
        yield from absorb(ctx, case, area, step_id, result, moment=moment)         # a second failure is a new manual-queue entry: the person decides again
    elif area == "G1":
        case.g1 = "wait"                                                          # advance opens it again (findings decided, examination done)
    elif area == "G2":
        case.g2 = "wait"
    elif area == "HSA":
        case.g2, case.hsa_open = "referred", False
    elif area == "G3":
        gate = yield from open_gate(ctx, case, "G3", hold_id=f["hold_id"])
        if gate["status"] == "opened":
            case.holds[f["hold_id"]] = "open"
        else:
            yield from case.fail("G3", "G3_NOT_OPENED:" + str(gate.get("error")), hold_id=f["hold_id"])
    elif area == "G4":
        if reason.startswith("G4_NOT_OPENED"):
            case.g4, case.release = "wait", "cleared"                             # advance opens the gate against a fresh quote
            return
        result = yield ctx.call_activity_with_retry(names.REOPEN_G4, RETRY, {"presentation_ref": case.ref, "reopen_no": case.g4_reopens + 1, "manual_resume": True})
        if result["status"] in ("opened", "decided"):
            case.g4, case.release = "open", "cleared"
            if result["status"] == "opened":
                case.g4_reopens += 1
                case.arm_g4(result.get("deadline"))
            return
        yield from case.fail("G4", "G4_REOPEN_FAILED:" + str(result.get("error")), reopens=case.g4_reopens)
    elif area in (RELEASE, "release", "RELEASE"):
        case.release_attempt = RESUME_STEP_BASE + resume_no                          # the next release step runs under a new step id, so the agent starts a fresh conversation
        if reason.startswith("APPROVED_CASE_NOT_RECORDED"):
            case.release = None
            return
        state = yield ctx.call_activity_with_retry(names.PAYMENT_STATE, RETRY, {"presentation_ref": case.ref})
        if state["released"]:                                                     # the payment went out before the step failed: record it, never submit a second time
            yield ctx.call_activity_with_retry(names.RECORD_RELEASE, RETRY, {"presentation_ref": case.ref, "submission_ref": state.get("submission_ref"), "manual": True})
            case.state, case.release = "RELEASED", "done"
            yield from seal(ctx, case, "RELEASED")
        else:
            case.release = "cleared"
    elif area == "refusal":
        case.refusal = None
    elif area == "seal":
        yield from seal(ctx, case, f["outcome"])


def park_until_resume(ctx: Any, hub: EventHub, case: Case, area: str, reason: str) -> Generator[Any, Any, int]:
    """Before the case loop exists (extraction, the case facts): the flow waits, with the clocks running, for a ``manual_resume`` that addresses ``area``. Returns the resume number."""
    case.failures = [{"area": area, "reason": reason, "moment": None, "hold_id": None}]
    while True:
        name, payload = yield from hub.wait_any(["manual_resume"])
        if name != "manual_resume":
            continue
        if payload_problem(name, payload):
            yield from record_resume(ctx, case, "", "refused", reason=EVENT_PAYLOAD_INVALID)
            continue
        payload = payload if isinstance(payload, dict) else {}
        resume_no = int(payload.get("resume_no") or case.resumes + 1)
        case.resumes += 1
        if payload.get("area") not in (None, "", area):
            yield from record_resume(ctx, case, str(payload["area"]), "refused", reason="NOTHING_TO_RESUME", resume_no=resume_no)
            continue
        case.failures = []
        yield from record_resume(ctx, case, area, "resumed", resume_no=resume_no, clear_overlay=True)
        return resume_no


def presentation_orchestrator(ctx: Any) -> Generator[Any, Any, dict[str, Any]]:
    """Entry point registered with Durable Functions (see ``function_app.py``). Input: ``{presentation_ref, clocks: [{name, kind, due_at, fired?}], agent_versions?}``."""
    inp = ctx.get_input()
    ref = inp["presentation_ref"]
    versions = inp.get("agent_versions", {})
    clocks = ClockTracker(ref, inp.get("clocks", []))
    case = Case(ref, versions, clocks, ctx)
    clocks.hook = clock_hook(case)
    hub = EventHub(ctx, clocks)
    try:
        return (yield from presentation_flow(ctx, ref, versions, clocks, case, hub))
    except CaseGone:                                              # the case was deleted under this instance (Reset-Demo, a partial purge): end it as Completed, not Failed. Only a NEW activity result
        return {"presentation_ref": ref, "phase_outcome": "orphaned", "outcome": None, "state": None}   # value (``orphaned``) leads here, so no existing history changes its actions on replay


def presentation_flow(ctx: Any, ref: str, versions: dict[str, str], clocks: ClockTracker, case: Case, hub: EventHub) -> Generator[Any, Any, dict[str, Any]]:
    """The flow of one presentation from the start-up clock catch-up to the seal (the body of ``presentation_orchestrator``, which only adds the ``CaseGone`` exit)."""
    yield from clocks.fire_due(ctx, caught_up=True)               # catch-up on start (WF-1, WF-1b)
    yield from phase_intake(ctx, hub, clocks, ref)                # the documents follow the registration: nothing is analysed before TradeOps (or the pack registration) says intake is complete
    attempt = 1
    while True:
        outcome = yield from phase_extraction(ctx, ref, versions, attempt)
        if outcome in ("extracted", EXTRACTED_REVIEW_CLEARS):
            break
        # every failure ends in the manual queue; the flow parks (the clocks keep running) until a person asks to run the extraction again (manual_resume), at most as often as the API allows
        attempt = RESUME_STEP_BASE + (yield from park_until_resume(ctx, hub, case, "extraction", "EXTRACTION_NOT_COMPLETED"))

    # EXTRACTED: the examiner reviews every extracted field (no bulk confirm); the clocks run meanwhile
    yield from hub.wait_any(["fields_review_complete"])
    if outcome == EXTRACTED_REVIEW_CLEARS:                         # the review the EXTRACTION_NEEDS_HUMAN escalation asked for is done: the case leaves the manual queue (journaled, once)
        yield from record_resume_for(ctx, ref, "extraction", "resumed", reason=EXTRACTION_REVIEWED, clear_overlay=True)
    yield from set_state(ctx, case, "UNDER_EXAMINATION", "every extracted field has been reviewed")
    while True:
        facts = yield ctx.call_activity_with_retry(names.CASE_FACTS, RETRY, {"presentation_ref": ref})
        if "error" not in facts:
            break
        yield from to_manual_queue(ctx, ref, "CASE_FACTS_" + str(facts["error"]), area="case_facts")
        yield from park_until_resume(ctx, hub, case, "case_facts", "CASE_FACTS_" + str(facts["error"]))
    case.murabaha = bool(facts["murabaha"])
    case.handoff_target_by = facts.get("handoff_target_by")
    case.g4 = "wait" if facts["g4_required"] else "n/a"
    yield from phase_analysis(ctx, case)
    yield from set_state(ctx, case, "AWAITING_DECISIONS", "analysis complete")
    yield from case_loop(ctx, hub, case)
    return {"presentation_ref": ref, "phase_outcome": "sealed" if case.finished else "parked", "outcome": case.outcome, "state": case.state}
