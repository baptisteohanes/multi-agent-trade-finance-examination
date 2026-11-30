"""Deterministic checks the workflow runs on every agent output before anyone sees it.

ORIGIN: LLD agent deployment pack ``workflow/post_checks.py`` (see DESIGN-NOTES.md). The checks are unchanged except where DESIGN-NOTES.md says otherwise. Adaptations: the output schema is read from the copy in
``runtime/schemas`` (equal to the build output) instead of ``agents/<agent>/output.schema.json`` relative to the working directory; the per-agent dispatch is an
explicit table instead of ``globals()``; a store method whose service is not built yet (``DependencyNotBuilt``) fails the check with ``DEPENDENCY_UNAVAILABLE`` (fail closed)
instead of crashing the step. A21: a screening output with no engine run (``run: null``) is a defined failed check (``SCREENING_BLOCKED``, ``SCREENING_NEEDS_HUMAN``,
``SCREENING_NO_RUN``, ``SCREENING_RUN_UNKNOWN``) instead of a ``TypeError``, and any other ``TypeError``, ``KeyError``, ``IndexError`` or ``AttributeError`` raised by a check is the failed
check ``POST_CHECK_CRASHED`` (deterministic: retrying the model call cannot change it). A23: the release check also fails ``CHARGE_BEARER_MISMATCH`` / ``CHARGE_BEARER_UNMAPPABLE`` when the
reported instruction's ``charge_bearer`` is not the one the credit's charges clause gives (``tfdemo_common.charges``).

A failed check never edits the output: it rejects it, sends a correction turn, or routes the step to the manual queue.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import jsonschema

from tfdemo_common import charges

from .errors import DependencyNotBuilt, StoreRefused
from .registry import AgentRegistry

_LOG = logging.getLogger("tfdemo.step")

# Exceptions that mean "this output has a shape the check did not expect": deterministic, so never retried (see ``run_post_checks``).
DETERMINISTIC_DEFECTS = (TypeError, KeyError, IndexError, AttributeError)
# Failed-check code of a screening output with no engine run, by the status the agent reported. ``tf_workflow.orchestration.presentation.absorb`` parks the case under the same code.
NO_RUN_CODES = {"blocked": "SCREENING_BLOCKED", "needs_human": "SCREENING_NEEDS_HUMAN"}


@dataclass
class Checks:
    passed: bool = True
    failures: list = field(default_factory=list)
    correction_items: list = field(default_factory=list)

    def fail(self, code, detail, correctable=False):
        self.passed = False
        self.failures.append({"code": code, "detail": detail})
        if correctable:
            self.correction_items.append({"code": code, "detail": detail})


_REGISTRY: AgentRegistry | None = None


def _registry() -> AgentRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = AgentRegistry.load()
    return _REGISTRY


def run_post_checks(agent, envelope, out, store, mode="live") -> Checks:
    c = Checks()
    schema = _registry().get(agent).output_schema()["schema"]
    try:
        jsonschema.validate(out, schema)
    except jsonschema.ValidationError as ex:
        c.fail("SCHEMA", ex.message)
        return c
    if out["presentation_ref"] != envelope["presentation_ref"] or out["step_id"] != envelope["step_id"]:
        c.fail("WRONG_CASE", "output names another presentation or step")
        return c
    check = _CHECKS.get(agent)
    if check is None:
        c.fail("NO_CHECKS_DEFINED", agent)                   # an agent without checks never passes
        return c
    try:
        check(envelope, out, store, c, mode)
    except DependencyNotBuilt as exc:
        c.fail("DEPENDENCY_UNAVAILABLE", f"{exc.what} ({exc.task})")
    except DETERMINISTIC_DEFECTS as exc:
        # A check that cannot read the output it was handed (a null where it expected an object, a missing key) fails the same way every time. Raising it would make the guarded step run the same
        # model call 3 times and then end as AGENT_STEP_FAILED with the cause hidden (HP-1 G1: ``run: null``). It is a failed check instead: one model call, a precise reason on the case. Network and
        # service errors are not in this tuple: they are transient and keep their retry. The traceback goes to the (redacting) log only; the check names the exception type and the line.
        tb = exc.__traceback__
        while tb is not None and tb.tb_next is not None:
            tb = tb.tb_next
        where = f"{tb.tb_frame.f_code.co_name}:{tb.tb_lineno}" if tb is not None else "?"
        _LOG.exception("post_check_crashed")
        c.fail("POST_CHECK_CRASHED", f"{agent} check: {type(exc).__name__} at {where}")
    return c


def _tf_extraction(env, out, store, c, mode):
    handled: set[str] = set()                                  # documents that already have a failure of their own (never reported twice)
    saved_ids: set[str] = set()
    reported: dict[str, str] = {}
    for d in out["documents"]:
        key = _doc_key(d["document_id"])
        reported.setdefault(key, d["processing_status"])
        if d["processing_status"] != "saved":
            continue
        if not d["extraction_result_id"]:                      # the schema allows null; a document reported saved without the id of its saved extraction is not saved (nothing to ask docs-service)
            c.fail("NOT_SAVED", f"{d['document_id']}: reported saved without an extraction_result_id", correctable=True)
            handled.add(key)
            continue
        try:
            saved = store.extraction_saved(env["presentation_ref"], d["document_id"], d["extraction_result_id"])
        except StoreRefused as exc:                            # docs-service refused the identifiers (422): permanent for this output, so a failed check, not a retried exception
            c.fail("INVALID_ID", f"{d['document_id']}: {exc}")
            handled.add(key)
            continue
        if not saved:
            c.fail("NOT_SAVED", d["document_id"], correctable=True)       # the one correction turn names the document (HP-2)
            handled.add(key)
        else:
            saved_ids.add(key)
    if out["status"] in ("completed", "needs_human"):
        # S1 (CS22 SH-6): the envelope holds exactly the documents docs-service expects an accepted extraction for (clean, readable; quarantined, flagged and failed documents are never in it, and the
        # review gate counts every other document without one as ``awaiting_extraction`` for ever). An agent that answers ``needs_human`` or ``completed`` while one of them has no verified saved
        # extraction (reported ``needs_human`` after a tool fault, ``not_processed``, or left out of the list) is a correctable NOT_SAVED: the one correction turn names the document, a second
        # failure parks the case as POST_CHECKS_FAILED (resumable). ``blocked`` and ``pending`` keep their own reasons (EXTRACTION_BLOCKED, EXTRACTION_PENDING).
        for ed in env["documents"]:
            key = _doc_key(ed["document_id"])
            if key in saved_ids or key in handled:
                continue
            c.fail("NOT_SAVED", f"{ed['document_id']}: no saved extraction (" + (f"reported {reported[key]}" if key in reported else "not in the output") + ")", correctable=True)
            handled.add(key)
    try:
        store.run_field_rules(env["presentation_ref"])            # formats, totals, Hijri dates, cross-field rules (FR-EXT-03)
    except StoreRefused as exc:
        c.fail("FIELD_RULES_REFUSED", str(exc))


def _doc_key(document_id) -> str:
    return str(document_id).strip().lower()


def _tf_examination(env, out, store, c, mode):
    res = store.citation_checker(env["presentation_ref"], out["findings"])          # BR-15, FR-EXM-04
    for r in res:
        if not r["valid"]:
            c.fail("CITATION", r, correctable=True)
    items = {i["item_id"] for i in env["checklist"]["items"]}
    covered = {i["item_id"] for i in out["checklist_coverage"]}
    if items - covered:
        c.fail("COMPLETENESS", sorted(items - covered), correctable=True)   # FR-EXM-05
    failed_pre = {p["check_id"] for p in env["prechecks"]["results"] if p["result"] == "fail"}
    if failed_pre and not out["findings"]:
        c.fail("PRECHECK_NOT_RAISED", sorted(failed_pre), correctable=True)
    for f in out["findings"]:
        if store.tipping_off_filter(f["notice_text"]):
            c.fail("TIPPING_OFF", f["finding_id"], correctable=True)   # FR-SCR-14


def _tf_sharia(env, out, store, c, mode):
    truth = store.sequence_check_result(env["presentation_ref"])                    # authoritative result
    if out["sequence_check"]["result"] != truth["result"]:
        c.fail("SEQUENCE_MISREPORTED", truth["result"])
    if any(o["concern_level"] == "deviation" for o in out["structure_observations"]) and not out["deviations"]:
        c.fail("DEVIATION_NOT_REFERRED", "deviation observed but not listed for referral", correctable=True)
    for sec in out["memo"]["sections"]:
        hit = store.conclusion_phrase_filter(sec["body_markdown"])
        if hit:
            c.fail("CONCLUSION_IN_MEMO", f'{sec["heading"]}: "{hit}"' if isinstance(hit, str) else sec["heading"], correctable=True)   # name the phrase: the agent removes exactly it


def _tf_screening(env, out, store, c, mode):
    if out["screening_status"] == "pending":
        return
    run = out["run"]
    run_id = run.get("run_id") if isinstance(run, dict) else None
    if not run_id:
        # HP-1 G1: the agent reported no engine run (``run: null``) because a tool refused its call. There is nothing to compare with the engine's record: say so as a defined failed
        # check instead of reading ``out["run"]["run_id"]``. ``absorb`` parks the case under the same code (SCREENING_BLOCKED, SCREENING_NEEDS_HUMAN), so the real reason is on the case.
        kinds = sorted({str(i.get("type")) for i in out.get("issues", []) if isinstance(i, dict)})
        what = f"status {out['status']}, screening_status {out['screening_status']}, no engine run" + (f"; issues: {', '.join(kinds)}" if kinds else "")
        c.fail(NO_RUN_CODES.get(out["status"], "SCREENING_NO_RUN"), what)
        return
    record = store.screening_run(run_id)
    if record is None:                                                                # the engine holds no such run: the output names a run that does not exist
        c.fail("SCREENING_RUN_UNKNOWN", "the output names a run the screening engine has no record of")
        return
    if {(r["entity_ref"], r["result"]) for r in out["engine_results"]} != {(r["entity_ref"], r["result"]) for r in record["results"]}:
        c.fail("RESULTS_MISREPORTED", run_id)                                         # the engine record wins
    if mode == "live" and any(r["result"] in ("potential_match", "confirmed_match") for r in record["results"]) and not store.hold_exists(env["presentation_ref"]):
        store.place_hold_failsafe(env["presentation_ref"], run_id)                    # the workflow places the hold itself
        c.fail("HOLD_FAILSAFE", "hold placed by the workflow")


def _tf_release(env, out, store, c, mode):
    """The payment hub's record wins in both directions (RL-3). A reported refusal needs no release on record (the hub keeps the refused instruction as an exception item), but a reported refusal while
    the hub holds a released instruction is a misreport; so is a reported submission the hub does not hold."""
    sub = out["submission"]
    ref = env["presentation_ref"]
    if sub["result"] == "refused":
        if store.payment_submitted(ref):
            c.fail("SUBMISSION_MISREPORTED", "refusal reported; the hub holds a released instruction")
    elif sub["submitted"] and not store.payment_submitted(ref):
        c.fail("SUBMISSION_MISREPORTED", "no submission recorded by the payment adapter")
    if sub["submitted"] or sub["result"] in ("accepted", "refused"):
        _charge_bearer_matches_the_credit(ref, out, store, c)


def _charge_bearer_matches_the_credit(ref, out, store, c):
    """A23: the ``charge_bearer`` of the instruction the agent reports must be the one the credit's own charges clause (MT700 field 71D, read from the case data, not from the agent) gives:
    ``tfdemo_common.charges`` (a credit with no clause gives the stated default SHAR). ``approval_policies`` refuses a different bearer before the call; this check proves the reported instruction
    too. An output with no instruction has nothing to compare (the policy already judged the call that went out). The detail names the codes and the basis, never the clause text (third-party text)."""
    instruction = out.get("instruction")
    if not isinstance(instruction, dict):
        return
    mapped = charges.charge_bearer_for_clause(store.approved_case(ref).get("charges_clause"))
    if not mapped.mappable:
        c.fail("CHARGE_BEARER_UNMAPPABLE", f"the credit's charges clause cannot be mapped to one bearer ({mapped.basis}); an instruction was submitted without a person's decision")
    elif instruction.get("charge_bearer") != mapped.bearer:
        c.fail("CHARGE_BEARER_MISMATCH", f"the instruction says {instruction.get('charge_bearer')}; the credit's charges clause gives {mapped.bearer} ({mapped.basis})")


def _tf_supervisor(env, out, store, c, mode):
    if store.tipping_off_filter(out["headline"] + " " + out["summary_markdown"]) or store.customer_data_filter(out["summary_markdown"]):
        c.fail("PROHIBITED_CONTENT", "summary withheld")


_CHECKS = {
    "tf-extraction": _tf_extraction, "tf-examination": _tf_examination, "tf-sharia": _tf_sharia, "tf-screening": _tf_screening, "tf-release": _tf_release,
    "tf-supervisor": _tf_supervisor,
}
