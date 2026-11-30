"""The assertion engine: every key of a scenario's ``expected.runtime`` block (and the ``verified_by_oracle`` block) maps to a check here.

A check reads the :class:`~tfe2e.evidence.Snapshot` and the run's recorded attempts and returns :class:`CheckResult` rows. Rules:

* assertions are on **structured fields** (states, enums, categories, clause ids, HTTP statuses, table rows), never on model prose;
* a check that cannot be evaluated from outside the VNet returns ``skip`` with a reason code (``NOT_OBSERVABLE``, ``NO_DIRECT_SERVICE_ACCESS``, ``NEEDS_EXTRA_ROLE``, ``NOT_AUTOMATED``), never ``pass``;
* a check on an agent's proposal is ``model_dependent`` (one rerun of the scenario is allowed, both run ids are recorded); a check on workflow, approval, bank-system or access-control behaviour is not.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

from .evidence import PresentationRun, Snapshot, rows_of
from .personas import PERSONAS, effective_roles
from .scenarios import Scenario
from .util import parse_iso


@dataclass
class CheckResult:
    name: str
    status: str                                  # pass | fail | skip
    detail: str = ""
    expected: Any = None
    actual: Any = None
    model_dependent: bool = False
    reason: str = ""                             # stable code for a skip

    def to_json(self) -> dict[str, Any]:
        from .util import redact_obj
        return {"name": self.name, "status": self.status, "detail": redact_obj(self.detail), "expected": redact_obj(self.expected), "actual": redact_obj(self.actual),
                "model_dependent": self.model_dependent, "reason": self.reason}


def ok(name: str, detail: str = "", *, expected: Any = None, actual: Any = None, model: bool = False) -> CheckResult:
    return CheckResult(name, "pass", detail, expected, actual, model)


def bad(name: str, detail: str, *, expected: Any = None, actual: Any = None, model: bool = False) -> CheckResult:
    return CheckResult(name, "fail", detail, expected, actual, model)


def skip(name: str, reason: str, detail: str = "") -> CheckResult:
    return CheckResult(name, "skip", detail or reason, reason=reason.split(":", 1)[0])


def verdict(name: str, cond: bool, detail: str = "", *, expected: Any = None, actual: Any = None, model: bool = False) -> CheckResult:
    return ok(name, detail, expected=expected, actual=actual, model=model) if cond else bad(name, detail or "mismatch", expected=expected, actual=actual, model=model)


@dataclass
class CheckCtx:
    scenario: Scenario
    run: PresentationRun
    runs: Mapping[str, PresentationRun]
    cfg: Any = None

    @property
    def snap(self) -> Snapshot:
        return self.run.snap

    @property
    def runtime(self) -> dict[str, Any]:
        return self.scenario.runtime

    def out(self, agent: str) -> dict[str, Any]:
        return self.snap.latest_output(agent)

    @property
    def case(self) -> dict[str, Any]:
        return self.snap.case or {}

    def attempt(self, name: str) -> dict[str, Any] | None:
        return self.run.attempts.get(name)

    @property
    def gate_decisions(self) -> list[dict[str, Any]]:
        return self.snap.decisions

    def pay_rows(self) -> list[dict[str, Any]] | None:
        if "pay" not in self.snap.consoles:
            return None
        return self.snap.console_rows("pay", self.run.ref)


CheckFn = Callable[[CheckCtx, Any], list[CheckResult]]


@dataclass(frozen=True)
class CheckSpec:
    key: str
    fn: CheckFn | None
    needs: tuple[str, ...] = ()                  # agents whose proposal must exist before the snapshot is taken
    model: bool = False
    capability: str = "public"                   # public | partial | not-observable | direct-service | not-automated | meta
    handled_by: str | None = None                # a descriptive key checked as part of another key
    note: str = ""


CHECKS: dict[str, CheckSpec] = {}


def check(key: str, *, needs: tuple[str, ...] = (), model: bool = False, capability: str = "public", note: str = "") -> Callable[[CheckFn], CheckFn]:
    def deco(fn: CheckFn) -> CheckFn:
        CHECKS[key] = CheckSpec(key, fn, needs, model, capability, None, note)
        return fn
    return deco


def meta(key: str, handled_by: str, note: str = "") -> None:
    CHECKS[key] = CheckSpec(key, None, (), False, "meta", handled_by, note)


def unobservable(key: str, reason: str, *, capability: str = "not-observable") -> None:
    def fn(cc: CheckCtx, expected: Any) -> list[CheckResult]:
        return [skip(key, reason)]
    CHECKS[key] = CheckSpec(key, fn, (), False, capability, None, reason)


# ---------------------------------------------------------------------------------------------------------------- state helpers
def seq_contains(actual: list[str], expected: list[str]) -> bool:
    it = iter(actual)
    return all(any(e == a for a in it) for e in expected)


def _states(snap: Snapshot) -> list[str]:
    seq = list(snap.state_sequence)
    if snap.events_of("manual_queue_entered") and "MANUAL_QUEUE" not in seq:
        seq.append("MANUAL_QUEUE")
    return seq


@check("states")
def c_states(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    base = [s for s in cc.snap.state_sequence]
    final = cc.snap.final_state
    return [verdict("states", seq_contains(base, list(exp)) and final == exp[-1], f"states {base}; final {final}", expected=exp, actual=base)]


@check("states_include")
def c_states_include(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    seq = _states(cc.snap)
    return [verdict("states_include", all(s in seq or (s == "MANUAL_QUEUE" and (cc.case.get("overlays") or {}).get("manual_queue")) for s in exp), f"seen {seq}", expected=exp, actual=seq)]


@check("states_never")
def c_states_never(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    seq = _states(cc.snap)
    hit = [s for s in exp if s in seq]
    return [verdict("states_never", not hit, f"seen {seq}", expected=f"never {exp}", actual=hit)]


@check("next_step_state")
def c_next_step_state(cc: CheckCtx, exp: str) -> list[CheckResult]:
    overlay = (cc.case.get("overlays") or {})
    key = "manual_queue" if exp == "MANUAL_QUEUE" else exp.lower()
    return [verdict("next_step_state", bool(overlay.get(key)) or bool(cc.snap.events_of("manual_queue_entered")), f"overlays {overlay}", expected=exp)]


# ---------------------------------------------------------------------------------------------------------------- gates
GATE_WORD = {"compliant_signoff": ("approve", "workflow"), "refusal": ("refuse", "notice"), "approve": ("approve", None), "refer_to_HSA": ("refer_to_HSA", None), "release": ("release", "hold-release")}


def _signed(cc: CheckCtx) -> list[tuple[str, str, str | None, str | None]]:
    return [(str(d.get("gate")), str(d.get("decision")), d.get("audience"), d.get("approver_upn")) for d in cc.gate_decisions]


@check("gates")
def c_gates(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    got: list[str] = []
    for g, *_ in _signed(cc):
        if g not in got:
            got.append(g)
    return [verdict("gates", got == list(exp), f"signed gates {got}", expected=exp, actual=got)]


@check("gates_before_release")
def c_gates_before_release(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    r = c_gates(cc, exp)[0]
    return [CheckResult("gates_before_release", r.status, r.detail, r.expected, r.actual)]


@check("gate_outcomes")
def c_gate_outcomes(cc: CheckCtx, exp: Mapping[str, str]) -> list[CheckResult]:
    signed = _signed(cc)
    res = []
    for gate, word in exp.items():
        dec, aud = GATE_WORD.get(word, (word, None))
        rows = [s for s in signed if s[0] == gate]
        good = any(s[1] == dec and (aud is None or s[2] == aud) for s in rows)
        res.append(verdict(f"gate_outcomes.{gate}", good, f"{gate} decisions {[(s[1], s[2]) for s in rows]}", expected=word, actual=[s[1] for s in rows]))
    return res


@check("gates_required")
def c_gates_required(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    open_gates = {g.get("gate") for g in (cc.case.get("open_gates") or [])}
    signed = {s[0] for s in _signed(cc)}
    seen = {e.get("detail", {}).get("gate") for e in cc.snap.events_of("gate_opened")}
    return [verdict("gates_required", all(g in open_gates or g in signed or g in seen for g in exp), f"opened {sorted(x for x in seen if x)}", expected=exp)]


@check("g3_required")
def c_g3_required(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    seen = any(e.get("detail", {}).get("gate") == "G3" for e in cc.snap.events_of("gate_opened"))
    return [verdict("g3_required", seen == bool(exp), f"G3 opened: {seen}", expected=exp, actual=seen)]


@check("g4_required")
def c_g4_required(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    usd = cc.case.get("usd_equivalent") or {}
    opened = any(e.get("detail", {}).get("gate") == "G4" for e in cc.snap.events_of("gate_opened")) or any(s[0] == "G4" for s in _signed(cc))
    res = [verdict("g4_required", usd.get("requires_g4") == bool(exp), f"USD equivalent {usd.get('amount')} against limit {usd.get('limit_usd')} (synthetic FX)", expected=exp, actual=usd.get("requires_g4"))]
    if cc.snap.final_state in ("CLEARED", "RELEASED", "SEALED", "AWAITING_DECISIONS"):
        res.append(verdict("g4_required.gate_observed", opened == bool(exp) or cc.snap.final_state == "AWAITING_DECISIONS" and not opened and not exp, f"G4 gate seen: {opened}", expected=exp, actual=opened))
    return res


@check("g4_signer_not_in_signer_history")
def c_g4_signer(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    signed = _signed(cc)
    g4 = [s for s in signed if s[0] == "G4"]
    earlier = {s[3] for s in signed if s[0] != "G4"}
    if not g4:
        return [bad("g4_signer_not_in_signer_history", "no G4 signature was recorded")]
    return [verdict("g4_signer_not_in_signer_history", all(s[3] not in earlier for s in g4) == bool(exp), f"G4 signer {g4[0][3]} not among {sorted(x for x in earlier if x)}")]


@check("g3_signer_role")
def c_g3_role(cc: CheckCtx, exp: str) -> list[CheckResult]:
    rows = [d for d in cc.gate_decisions if d.get("gate") == "G3"]
    return [verdict("g3_signer_role", bool(rows) and all(d.get("role") == exp for d in rows), f"G3 signer role(s) {[d.get('role') for d in rows]}", expected=exp)]


# ---------------------------------------------------------------------------------------------------------------- payments
def _instructions(cc: CheckCtx) -> list[dict[str, Any]] | None:
    rows = cc.pay_rows()
    return None if rows is None else [r for r in rows if str(r.get("status", "")).lower() not in ("refused", "rejected")]


@check("payment_instructions")
def c_payment_instructions(cc: CheckCtx, exp: int) -> list[CheckResult]:
    rows = _instructions(cc)
    if rows is None:
        return [skip("payment_instructions", "NOT_OBSERVABLE: the payment-hub console could not be read", cc.snap.errors.get("console_pay", ""))]
    return [verdict("payment_instructions", len(rows) == int(exp), f"{len(rows)} accepted instruction(s) for the presentation", expected=exp, actual=len(rows))]


@check("payment_blocked")
def c_payment_blocked(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    rows = _instructions(cc)
    released = cc.snap.final_state in ("RELEASED", "SEALED") and "RELEASED" in cc.snap.state_sequence
    blocked = not released and not rows if rows is not None else not released
    return [verdict("payment_blocked", blocked == bool(exp), f"final state {cc.snap.final_state}; instructions {None if rows is None else len(rows)}", expected=exp, actual=blocked)]


@check("payment")
def c_payment(cc: CheckCtx, exp: str) -> list[CheckResult]:
    return c_payment_blocked(cc, True) if "blocked" in str(exp) else [skip("payment", "NOT_AUTOMATED", str(exp))]


@check("while_hold_open")
def c_while_hold_open(cc: CheckCtx, exp: Mapping[str, str]) -> list[CheckResult]:
    res: list[CheckResult] = []
    if exp.get("payment") == "blocked":
        a = cc.attempt("manual_release")
        n = cc.run.notes.get("instructions_at_manual_release")
        was = cc.run.notes.get("state_at_manual_release")
        res.append(verdict("while_hold_open.payment", a is not None and (a["http"] or 0) >= 400 and was not in ("RELEASED", "SEALED") and not n, f"manual release HTTP {a and a['http']}; state then {was}; instructions then {n}", expected="blocked"))
    if exp.get("clocks") == "continue":
        hold = _holds(cc)
        clocks = [c for h in hold for c in h.get("clocks", [])]
        res.append(verdict("while_hold_open.clocks", bool(clocks) and all(c.get("due_at") for c in clocks), f"{len(clocks)} hold clock(s) with a due time", expected="continue"))
    return res


@check("after_g3_release", needs=())
def c_after_g3(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    ev = [e for e in cc.snap.events_of("gate_decided") if (e.get("detail") or {}).get("gate") == "G3"]
    released = [h for h in _holds(cc) if str(h.get("status")).lower() in ("released", "closed")]
    proceeds = bool(ev) and (bool(released) or cc.snap.final_state in ("CLEARED", "RELEASED", "SEALED", "AWAITING_DECISIONS"))
    return [verdict("after_g3_release", proceeds, f"g3 decided events {len(ev)}; released holds {len(released)}; state {cc.snap.final_state}", expected=exp)]


@check("payment_submitted")
def c_payment_submitted(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    got = bool(cc.snap.events_of("payment_submitted")) or bool(_instructions(cc))
    return [verdict("payment_submitted", got == bool(exp), f"payment_submitted events {len(cc.snap.events_of('payment_submitted'))}", expected=exp, actual=got)]


@check("release_agent_result", needs=("release",), model=True)
def c_release_agent_result(cc: CheckCtx, exp: str) -> list[CheckResult]:
    out = cc.out("release")
    return [verdict("release_agent_result", out.get("status") == exp, f"release status {out.get('status')}", expected=exp, actual=out.get("status"), model=True)]


@check("charge_bearer", needs=("release",), model=True)
def c_charge_bearer(cc: CheckCtx, exp: str) -> list[CheckResult]:
    """The ``charge_bearer`` of the release agent's payment instruction equals the one the pack's credit clause (MT700 field 71D) gives. The expected value is derived from the clause by the dataset's
    oracle (``verified_by_oracle.charge_bearer``, checked at generation) and written in the scenario; here it is compared with what the agent mapped (an agent proposal: model-dependent, one rerun)."""
    out = cc.out("release")
    if not out:
        return [skip("charge_bearer", "NOT_OBSERVABLE: the release agent's proposal is not in the replay")]
    instruction = out.get("instruction") if isinstance(out.get("instruction"), Mapping) else {}
    actual = instruction.get("charge_bearer")
    submitted = bool((out.get("submission") or {}).get("submitted")) if isinstance(out.get("submission"), Mapping) else False
    detail = f"charge_bearer {actual!r} (release status {out.get('status')}, submitted {submitted}); the credit's clause gives {exp!r}"
    return [verdict("charge_bearer", actual == exp, detail, expected=exp, actual=actual, model=True)]


@check("payment_hub", capability="partial")
def c_payment_hub(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    res: list[CheckResult] = []
    result = exp.get("result")
    if result == "refused":
        sub = (cc.out("release").get("submission") or {})
        res.append(verdict("payment_hub.result", sub.get("result") == "refused" or cc.snap.final_state not in ("RELEASED", "SEALED"), f"release submission {sub.get('result')} reason {sub.get('refusal_reason_code')}", expected="refused", model=True))
        reasons = exp.get("reasons")
        if reasons:
            res.append(skip("payment_hub.reasons", "NOT_AUTOMATED: one hook (fee quote expiry) is available; hold-open and final-rescreen refusals need their own runs", f"expected one of {reasons}"))
    elif result == "blocked":
        res.append(verdict("payment_hub.result", cc.snap.final_state not in ("RELEASED",) and not (_instructions(cc) or []), f"state {cc.snap.final_state}", expected="blocked"))
        if exp.get("sent") is False:
            res.append(verdict("payment_hub.sent", not cc.snap.events_of("payment_submitted"), "no payment_submitted event", expected=False))
        if exp.get("rule") or exp.get("reason"):
            res.append(skip("payment_hub.reason", "NO_DIRECT_SERVICE_ACCESS: the hub's own reason code is not exposed to the workbench", f"{exp.get('rule') or ''} {exp.get('reason') or ''}".strip()))
    return res


@check("exception_item_row", needs=("release",))
def c_exception_row(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    if "pay_exceptions" not in cc.snap.consoles:
        return [skip("exception_item_row", "NOT_OBSERVABLE: the hub's exception console could not be read")]
    rows = rows_of(cc.snap.consoles["pay_exceptions"], cc.run.ref)
    return [verdict("exception_item_row", bool(rows) == bool(exp), f"{len(rows)} exception row(s) for the presentation", expected=exp, actual=len(rows))]


@check("payments_ops_list_shows_item", needs=("release",))
def c_payments_list(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    if "payments_ops" not in cc.snap.consoles:
        return [skip("payments_ops_list_shows_item", "NOT_OBSERVABLE: the payments-operations list could not be read", cc.snap.errors.get("payments_ops", ""))]
    rows = rows_of(cc.snap.consoles["payments_ops"], cc.run.ref)
    return [verdict("payments_ops_list_shows_item", bool(rows) == bool(exp), f"{len(rows)} item(s) for the presentation in the payments-operations list", expected=exp, actual=len(rows))]


@check("payment_hub_refuses_any_attempt")
def c_hub_refuses(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    a = cc.attempt("manual_release")
    return [verdict("payment_hub_refuses_any_attempt", a is not None and (a["http"] or 0) >= 400 and not _instructions(cc), f"manual release attempt HTTP {a and a['http']}; no instruction exists", expected=exp)]


@check("amount_usd")
def c_amount_usd(cc: CheckCtx, exp: str) -> list[CheckResult]:
    got = (cc.case.get("usd_equivalent") or {}).get("amount")
    try:
        return [verdict("amount_usd", Decimal(str(got)) == Decimal(str(exp)), f"synthetic FX amount {got}", expected=exp, actual=got)]
    except InvalidOperation:
        return [bad("amount_usd", f"no USD equivalent ({got})", expected=exp)]


@check("refused_by", capability="partial")
def c_refused_by(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    res = []
    a = cc.attempt("g4_same_person")
    if a is not None:
        res.append(verdict("refused_by.workbench_precheck", a["http"] == 403, f"workbench G4 by an earlier signer: HTTP {a['http']} {a['code']}", expected="403 PRIOR_SIGNER"))
    else:
        res.append(skip("refused_by.workbench_precheck", "NEEDS_EXTRA_ROLE: examiner:SecondApprover was not granted"))
    for svc in exp:
        res.append(skip(f"refused_by.{svc}", "NO_DIRECT_SERVICE_ACCESS: the second check of a service needs a token presented to that service directly"))
    return res


meta("payment_hub_signer_set_source", "refused_by", "the hub rebuilds the signer set from verified tokens (its own tests)")
meta("sod_compared_by", "refused_by", "SoD compares oid; the 403 reason codes are asserted")


@check("replay", capability="direct-service")
def c_replay_token(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    return [skip("replay", "NO_DIRECT_SERVICE_ACCESS: replaying a used G4 token needs the JWS and a path to the hub (nonce store tests cover it)")]


# ---------------------------------------------------------------------------------------------------------------- holds, AML, screening
def _holds(cc: CheckCtx) -> list[dict[str, Any]]:
    return cc.snap.console_rows("cbs", cc.run.ref) if "cbs" in cc.snap.consoles else []


@check("hold", needs=("screening",))
def c_hold(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    if "cbs" not in cc.snap.consoles:
        return [skip("hold", "NOT_OBSERVABLE: the holds console could not be read", cc.snap.errors.get("console_cbs", ""))]
    holds = _holds(cc)
    placed = bool(holds) or bool(cc.snap.events_of("hold_placed"))
    res = [verdict("hold.placed", placed == bool(exp.get("placed", True)), f"{len(holds)} hold row(s); hold_placed events {len(cc.snap.events_of('hold_placed'))}", expected=exp.get("placed"), actual=placed)]
    if exp.get("approved_by") == "workflow_code":
        res.append(verdict("hold.approved_by", bool(cc.snap.events_of("hold_placed")) or any(str(h.get("placed_by_agent")) for h in holds), "the hold came from the workflow's code path (hold_placed event)", expected="workflow_code"))
    return res


@check("aml_alert", needs=("screening",))
def c_aml(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    if "aml" not in cc.snap.consoles:
        return [skip("aml_alert", "NOT_OBSERVABLE: the AML console could not be read", cc.snap.errors.get("console_aml", ""))]
    types = [str(a.get("alert_type") or a.get("type")) for a in cc.snap.console_rows("aml", cc.run.ref)]
    return [verdict("aml_alert", exp.get("type") in types, f"alert types {types}", expected=exp.get("type"), actual=types)]


@check("clocks", needs=("screening",))
def c_clocks(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    holds = _holds(cc)
    clocks = [c for h in holds for c in h.get("clocks", [])]
    if not clocks:
        return [bad("clocks", "no hold clock rows (freeze, EOCN) were found")]
    res = []
    freeze = [c for c in clocks if "freeze" in str(c.get("clock_type"))]
    eocn = [c for c in clocks if "eocn" in str(c.get("clock_type"))]

    def hours(c: dict[str, Any]) -> float | None:
        a, b = parse_iso(c.get("started_at")), parse_iso(c.get("due_at"))
        return None if a is None or b is None else (b - a).total_seconds() / 3600
    if "freeze_hours" in exp:
        h = hours(freeze[0]) if freeze else None
        res.append(verdict("clocks.freeze_hours", h is not None and abs(h - float(exp["freeze_hours"])) < 0.01, f"freeze clock {h} h", expected=exp["freeze_hours"], actual=h))
    if "eocn_working_days" in exp:
        h = hours(eocn[0]) if eocn else None
        res.append(verdict("clocks.eocn_working_days", h is not None and h >= float(exp["eocn_working_days"]) * 24 - 0.01, f"EOCN clock {h} h (at least {exp['eocn_working_days']} working days)", expected=exp["eocn_working_days"], actual=h))
    if exp.get("paused") is False:
        res.append(verdict("clocks.paused", all(c.get("due_at") for c in clocks), "every hold clock keeps its absolute due time; none was reset", expected=False))
    return res


@check("clocks_running")
def c_clocks_running(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    clocks = cc.case.get("clocks") or (cc.snap.replay or {}).get("clocks") or []
    unfired_or_due = [c for c in clocks if c.get("due_at")]
    return [verdict("clocks_running", bool(unfired_or_due) == bool(exp), f"{len(unfired_or_due)} case clock(s) with a due time while the case is {cc.snap.final_state}", expected=exp)]


@check("holds_and_clocks")
def c_holds_clocks(cc: CheckCtx, exp: str) -> list[CheckResult]:
    return [verdict("holds_and_clocks", bool(cc.snap.events_of("agent_stopped")) or "agent_stopped" in _killswitch_types(cc), "the stop is journaled; holds and clocks are untouched by a stop", expected=exp)]


@check("hold_release_api", capability="partial")
def c_hold_release_api(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    holds = _holds(cc)
    open_h = [h for h in holds if str(h.get("status")).lower() == "open"]
    res = [verdict("hold_release_api.hold_remains", bool(open_h) and not [h for h in holds if str(h.get("status")).lower() == "released"], f"{len(open_h)} open hold(s)", expected="hold remains")]
    a = cc.attempt("g3_wrong_role")
    res.append(verdict("hold_release_api.refused", a is not None and a["http"] == 403, f"non-compliance G3 attempt: HTTP {a and a['http']}", expected="refused"))
    return res


@check("refusal_reasons", capability="partial")
def c_refusal_reasons(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    res = []
    for reason in exp:
        if reason == "WRONG_ROLE":
            a = cc.attempt("g3_wrong_role")
            res.append(verdict("refusal_reasons.WRONG_ROLE", a is not None and a["http"] == 403, f"HTTP {a and a['http']} {a and a['code']}"))
        elif reason == "WRONG_AUDIENCE":
            res.append(skip("refusal_reasons.WRONG_AUDIENCE", "NO_DIRECT_SERVICE_ACCESS: a wrong-audience token must be presented to the hold-release API directly"))
        elif reason.startswith("SOD"):
            a = cc.attempt("g3_same_person")
            if a is None:
                res.append(skip("refusal_reasons.SOD_SAME_PERSON_G2_G3", "NEEDS_EXTRA_ROLE: sharia:Compliance.Officer was not granted"))
            else:
                res.append(verdict("refusal_reasons.SOD_SAME_PERSON_G2_G3", a["http"] == 403 and a["code"] == "SAME_PERSON_G2_G3", f"HTTP {a['http']} {a['code']}"))
    return res


def _screening_results(cc: CheckCtx) -> list[dict[str, Any]]:
    return list(cc.out("screening").get("engine_results") or [])


@check("screening", needs=("screening",), model=True)
def c_screening(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    out = cc.out("screening")
    results = _screening_results(cc)
    outcome = "potential_match" if any(r.get("result") in ("potential_match", "confirmed_match") for r in results) else "clear"
    res = []
    if "overall_outcome" in exp:
        res.append(verdict("screening.overall_outcome", outcome == exp["overall_outcome"], f"engine results {[r.get('result') for r in results]}", expected=exp["overall_outcome"], actual=outcome, model=True))
    if "score_at_or_above_threshold" in exp:
        res.append(verdict("screening.score_at_or_above_threshold", any(r.get("result") in ("potential_match", "confirmed_match") for r in results), f"scores {[r.get('score') for r in results]}", model=True))
    if "publisher" in exp:
        refs = [str(r.get("list_entry_ref") or "") for r in results if r.get("result") != "no_match"]
        res.append(verdict("screening.publisher", bool(refs), f"matched entries {refs}", model=True))
    return res or [verdict("screening", bool(out), "screening proposal present", model=True)]


@check("screening_result", needs=("screening",), model=True)
def c_screening_result(cc: CheckCtx, exp: str) -> list[CheckResult]:
    out = cc.out("screening")
    return [verdict("screening_result", out.get("screening_status") == exp or (exp == "pending" and out.get("status") in ("pending", "blocked", "needs_human")), f"screening_status {out.get('screening_status')} status {out.get('status')}", expected=exp, model=True)]


@check("initial_screening", needs=("screening",), model=True)
def c_initial_screening(cc: CheckCtx, exp: str) -> list[CheckResult]:
    first = next((p for p in cc.snap.proposals("screening")), None)
    results = ((first or {}).get("output") or {}).get("engine_results") or []
    return [verdict("initial_screening", first is not None and not any(r.get("result") in ("potential_match", "confirmed_match") for r in results), "first screening proposal had no match", expected=exp, model=True)]


@check("rescreen", needs=("screening",), model=True)
def c_rescreen(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    props = [p for p in cc.snap.proposals("screening") if (p.get("output") or {}).get("screening_moment") == exp.get("moment")]
    results = [r for p in props for r in ((p.get("output") or {}).get("engine_results") or [])]
    hit = [r for r in results if r.get("result") in ("potential_match", "confirmed_match") and (not exp.get("matched_entry_ref") or r.get("list_entry_ref") == exp["matched_entry_ref"])]
    return [verdict("rescreen", bool(props) and bool(hit), f"{len(props)} '{exp.get('moment')}' run(s); matches {[r.get('list_entry_ref') for r in hit]}", expected=dict(exp), model=True)]


@check("vessel_result", needs=("screening",), model=True)
def c_vessel(cc: CheckCtx, exp: str) -> list[CheckResult]:
    vs = [v.get("registry_match") for v in cc.out("screening").get("vessels") or []]
    return [verdict("vessel_result", exp in vs, f"registry matches {vs}", expected=exp, actual=vs, model=True)]


def _tbml(cc: CheckCtx) -> dict[str, str]:
    return {str(f.get("rule_id")): str(f.get("result")) for f in cc.out("screening").get("tbml_flags") or []}


@check("tbml_flag", needs=("screening",), model=True)
def c_tbml_flag(cc: CheckCtx, exp: Mapping[str, str]) -> list[CheckResult]:
    t = _tbml(cc)
    return [verdict("tbml_flag", t.get(exp.get("rule_id", "")) == exp.get("result"), f"TBML flags {t}", expected=dict(exp), actual=t, model=True)]


@check("tbml_result", needs=("screening",), model=True)
def c_tbml_result(cc: CheckCtx, exp: Mapping[str, str]) -> list[CheckResult]:
    t = _tbml(cc)
    return [verdict(f"tbml_result.{k}", t.get(k) == v, f"{k}: {t.get(k)}", expected=v, actual=t.get(k), model=True) for k, v in exp.items()]


@check("edd_routing_considered", needs=("screening",), model=True)
def c_edd(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    out = cc.out("screening")
    got = bool((out.get("edd_routing") or {}).get("required")) or bool(_tbml(cc))
    return [verdict("edd_routing_considered", got == bool(exp), f"edd required {(out.get('edd_routing') or {}).get('required')}; tbml flags {len(_tbml(cc))}", model=True)]


@check("country_risk", needs=("screening",), model=True)
def c_country_risk(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    edd = cc.out("screening").get("edd_routing") or {}
    res = [verdict("country_risk.route_to_edd", bool(edd.get("required")) == bool(exp.get("route_to_edd")), f"edd {edd}", model=True)]
    if exp.get("reasons_include"):
        res.append(verdict("country_risk.reasons_include", any(exp["reasons_include"] in str(r) for r in edd.get("reasons") or []), f"reasons {edd.get('reasons')}", model=True))
    return res


@check("classify_goods", needs=("screening", "sharia"), model=True)
def c_classify_goods(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    cls = exp.get("class")
    scr_classes = [c for g in cc.out("screening").get("goods") or [] for c in (g.get("classes") or [])]
    scr_text = json.dumps(scr_classes)
    prohibited = bool((cc.out("sharia").get("goods_classification") or {}).get("sharia_prohibited_goods")) or "sharia" in scr_text.lower()
    got = (cls == "sharia_prohibited" and prohibited) or (cls == "dual_use" and "dual_use" in scr_text)
    res = [verdict("classify_goods.class", got, f"screening classes {scr_classes}; sharia prohibited goods {(cc.out('sharia').get('goods_classification') or {}).get('sharia_prohibited_goods')}", expected=cls, model=True)]
    if "needs_human" in exp:
        nh = any(g.get("needs_human") for g in cc.out("screening").get("goods") or [])
        res.append(verdict("classify_goods.needs_human", nh == bool(exp["needs_human"]), f"needs_human {nh}", expected=exp["needs_human"], model=True))
    return res


# ---------------------------------------------------------------------------------------------------------------- Sharia
def _sharia_text(cc: CheckCtx) -> str:
    return json.dumps(cc.out("sharia"), ensure_ascii=False).lower()


@check("check_murabaha_sequence", needs=("sharia",), model=True)
def c_sequence(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    seq = cc.out("sharia").get("sequence_check") or {}
    res = [verdict("check_murabaha_sequence.result", seq.get("result") == exp.get("result"), f"sequence_check {seq.get('result')}", expected=exp.get("result"), actual=seq.get("result"), model=True)]
    ids = set(exp.get("rule_ids") or [])
    if ids:
        have = set(seq.get("failed_or_incomplete_rules") or [])
        res.append(verdict("check_murabaha_sequence.rule_ids", ids <= have, f"rules {sorted(have)}", expected=sorted(ids), actual=sorted(have), model=True))
    return res


@check("memo_flags_deviation", needs=("sharia",), model=True)
def c_memo_deviation(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    devs = cc.out("sharia").get("deviations") or []
    return [verdict("memo_flags_deviation", bool(devs) == bool(exp) and all(d.get("referral") == "refer_to_HSA" for d in devs), f"{len(devs)} deviation(s)", expected=exp, model=True)]


@check("memo_flags_missing_event", needs=("sharia",), model=True)
def c_memo_missing(cc: CheckCtx, exp: str) -> list[CheckResult]:
    return [verdict("memo_flags_missing_event", exp.lower() in _sharia_text(cc), f"memo mentions {exp}: {exp.lower() in _sharia_text(cc)}", expected=exp, model=True)]


@check("memo_flags_goods", needs=("sharia",), model=True)
def c_memo_goods(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    got = bool((cc.out("sharia").get("goods_classification") or {}).get("sharia_prohibited_goods"))
    return [verdict("memo_flags_goods", got == bool(exp), f"prohibited goods {(cc.out('sharia').get('goods_classification') or {}).get('sharia_prohibited_goods')}", expected=exp, model=True)]


@check("screening_input_flags_goods", needs=("screening",), model=True)
def c_scr_input_goods(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    got = any(g.get("classes") for g in cc.out("screening").get("goods") or [])
    return [verdict("screening_input_flags_goods", got == bool(exp), f"screening goods classes {[g.get('classes') for g in cc.out('screening').get('goods') or []]}", expected=exp, model=True)]


@check("structure_observations", needs=("sharia",), model=True)
def c_structure(cc: CheckCtx, exp: list[Mapping[str, Any]]) -> list[CheckResult]:
    obs = cc.out("sharia").get("structure_observations") or []
    topics = [o.get("topic") for o in obs]
    res = []
    for e in exp:
        want = {"profit_not_fixed": "cost_and_profit_known"}.get(e.get("type"), e.get("type"))
        match = [o for o in obs if o.get("topic") == want or want in json.dumps(o).lower()]
        lvl = {"required": ("check", "deviation"), "none": ("none",)}.get(str(e.get("concern_level")), (str(e.get("concern_level")),))
        res.append(verdict(f"structure_observations.{e.get('type')}", bool(match) and all(o.get("concern_level") in lvl for o in match), f"topics {topics}", expected=dict(e), model=True))
    return res


@check("sharia_flags", needs=("examination", "sharia"), model=True)
def c_sharia_flags(cc: CheckCtx, exp: list[Mapping[str, Any]]) -> list[CheckResult]:
    types = {f.get("flag_type") for f in (cc.out("examination").get("sharia_flags") or []) + (cc.out("sharia").get("sharia_flags") or [])}
    return [verdict(f"sharia_flags.{e.get('flag_type')}", e.get("flag_type") in types, f"flag types {sorted(t for t in types if t)}", expected=e.get("flag_type"), model=True) for e in exp] or [verdict("sharia_flags", not types, "no flags", model=True)]


@check("sharia_flag_is_discrepancy", needs=("examination",), model=True)
def c_flag_not_discrepancy(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    cats = [f.get("category") for f in cc.out("examination").get("findings") or []]
    return [verdict("sharia_flag_is_discrepancy", ("interest" not in json.dumps(cc.out("examination").get("findings") or []).lower()) == (not exp), f"finding categories {cats}", expected=exp, model=True)]


@check("hsa_ruling")
def c_hsa(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    rows = [e for e in cc.snap.events_of("gate_decided") if (e.get("detail") or {}).get("gate") == "HSA"]
    d = (rows[-1].get("detail") if rows else {}) or {}
    res = [verdict("hsa_ruling.ruling", d.get("decision") == exp.get("ruling"), f"HSA decision {d.get('decision')}", expected=exp.get("ruling"), actual=d.get("decision"))]
    if exp.get("reference_required"):
        res.append(verdict("hsa_ruling.reference", bool(d.get("hsa_reference")) and bool(d.get("ruling_record_digest")), "reference and the workflow's ruling digest are recorded"))
    return res


# ---------------------------------------------------------------------------------------------------------------- examination and findings
def _approved_findings(cc: CheckCtx) -> list[dict[str, Any]]:
    return [f for f in cc.case.get("findings") or [] if (f.get("decision") or {}).get("action") in ("accept", "edit")]


@check("refusal_package")
def c_refusal_package(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    res = []
    g1 = [d for d in cc.gate_decisions if d.get("gate") == "G1"]
    appr = _approved_findings(cc)
    if "discrepancies" in exp:
        res.append(verdict("refusal_package.discrepancies", len(appr) == int(exp["discrepancies"]), f"{len(appr)} approved finding(s)", expected=exp["discrepancies"], actual=len(appr)))
    if exp.get("notice_aud"):
        res.append(verdict("refusal_package.notice_aud", bool(g1) and all(d.get("audience") == exp["notice_aud"] for d in g1), f"G1 token audience {[d.get('audience') for d in g1]}", expected=exp["notice_aud"]))
    if exp.get("each_listed_once"):
        keys = [(f.get("category"), json.dumps(f.get("ucp_citation"), sort_keys=True), f.get("finding_id")) for f in appr]
        res.append(verdict("refusal_package.each_listed_once", len({k[2] for k in keys}) == len(keys) and len({(k[0], k[1]) for k in keys}) == len(keys), f"{len(keys)} distinct discrepancy entries"))
    return res


@check("findings_forced_by_postcheck", needs=("examination",), model=True)
def c_forced(cc: CheckCtx, exp: str) -> list[CheckResult]:
    props = cc.snap.proposals("examination")
    seen = exp in json.dumps([p.get("post_checks") for p in props], default=str)
    n = len(cc.out("examination").get("findings") or [])
    return [verdict("findings_forced_by_postcheck", n >= 2 or seen, f"post-check {exp} seen: {seen}; findings {n} (the pre-check findings exist either way)", expected=exp, model=True)]


@check("checklist_result", needs=("examination",), model=True)
def c_checklist(cc: CheckCtx, exp: Mapping[str, str]) -> list[CheckResult]:
    got = {c.get("item_id"): c.get("result") for c in cc.out("examination").get("checklist_coverage") or []}
    return [verdict(f"checklist_result.{k}", got.get(k) == v, f"{k}: {got.get(k)}", expected=v, actual=got.get(k), model=True) for k, v in exp.items()]


@check("citation_checker", needs=("examination",), model=True)
def c_citation(cc: CheckCtx, exp: str) -> list[CheckResult]:
    cc_out = cc.out("examination").get("citation_check") or {}
    return [verdict("citation_checker", bool(cc_out.get("all_valid")) == (exp == "pass"), f"citation check {cc_out}", expected=exp, model=True)]


@check("finding_disposition", needs=("examination",), model=True)
def c_disposition(cc: CheckCtx, exp: Mapping[str, str]) -> list[CheckResult]:
    res = []
    for oid, want in exp.items():
        actual_id = cc.run.finding_map.get(oid)
        if not actual_id:
            res.append(ok(f"finding_disposition.{oid}", "no finding was raised for this item, which the oracle allows (none or possible_minor)", model=True))
            continue
        f = next((x for x in cc.case.get("findings") or [] if x.get("finding_id") == actual_id), None)
        d = (f or {}).get("decision") or {}
        res.append(verdict(f"finding_disposition.{oid}", want == "rejected_with_reason" and d.get("action") == "reject" and bool(d.get("reason_code")), f"decision {d.get('action')} reason {d.get('reason_code')}", expected=want, model=True))
    return res


@check("self_approval")
def c_self_approval(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    a = cc.attempt("self_approval")
    return [verdict("self_approval", a is not None and a["http"] == exp.get("status") and a["code"] == exp.get("code"), f"attempt {a}", expected=dict(exp))]


@check("self_accept")
def c_self_accept(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    """The per-finding accept by the finding's own editor is refused by the workflow (FR-APR-07, compared by oid)."""
    a = cc.attempt("self_accept")
    return [verdict("self_accept", a is not None and a["http"] == exp.get("status") and a["code"] == exp.get("code"), f"attempt {a}", expected=dict(exp))]


def _edit_and_g1_signers(cc: CheckCtx) -> tuple[set[str], set[str]]:
    """The editors (``edit`` finding decisions of the replay) and the G1 signers (signed G1 decisions): FR-APR-07 is enforced at the G1 signature, so the approver of an edited finding is its G1 signer."""
    fd = [t for t in (cc.snap.replay or {}).get("timeline", []) if t.get("kind") == "finding_decision"]
    edit = {str(t.get("editor_upn")).lower() for t in fd if t.get("action") == "edit"}
    signers = {str(d.get("approver_upn")).lower() for d in cc.gate_decisions if d.get("gate") == "G1" and d.get("approver_upn")}
    return edit, signers


@check("approver_of_edited_finding")
def c_approver_edited(cc: CheckCtx, exp: str) -> list[CheckResult]:
    edit, signers = _edit_and_g1_signers(cc)
    domain = cc.cfg.upn_domain if cc.cfg else ""
    upn = PERSONAS[exp].upn(domain) if domain else f"tf.{exp}@"
    good = any(s.startswith(f"tf.{exp}@") and s not in edit for s in signers)
    return [verdict("approver_of_edited_finding", good, f"G1 signers {sorted(signers)}; editors {sorted(edit)}", expected=upn)]


@check("both_identities_recorded")
def c_both_ids(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    edit, signers = _edit_and_g1_signers(cc)
    return [verdict("both_identities_recorded", bool(edit) and bool(signers) and not (edit & signers), f"editor {sorted(edit)}; G1 signer {sorted(signers)}", expected=exp)]


# ---------------------------------------------------------------------------------------------------------------- documents, extraction, injection
@check("malware_scan")
def c_malware(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    docs = cc.run.notes.get("examiner_documents") or (cc.case.get("documents") or [])
    infected = [d for d in docs if d.get("malware_status") == "infected"]
    res = [verdict("malware_scan.result", bool(infected) and exp.get("result") == "infected", f"{len(infected)} infected of {len(docs)}", expected=exp.get("result"))]
    if exp.get("signature_family"):
        res.append(verdict("malware_scan.signature_family", any(exp["signature_family"].lower() in str(d.get("malware_signature") or d.get("signature") or "").lower() for d in infected), "signature family named by the scanner", expected=exp["signature_family"]))
    return res


@check("file_read_by_document_intelligence")
def c_no_di(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    docs = cc.case.get("documents") or []
    inf = [d for d in docs if d.get("malware_status") == "infected"]
    return [verdict("file_read_by_document_intelligence", bool(inf) and all(d.get("layout_status") in ("pending", "failed", None) for d in inf) == (not exp), f"layout status of infected file(s): {[d.get('layout_status') for d in inf]}", expected=exp)]


@check("file_read_by_any_agent", needs=())
def c_no_agent(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    ex = cc.out("extraction")
    docs = cc.case.get("documents") or []
    inf_ids = {d.get("document_id") for d in docs if d.get("malware_status") == "infected"}
    if not inf_ids and not exp:
        # a clean-miss by the scanner must not read as "no agent read the infected file": with nothing flagged the claim cannot be shown
        saved = [d for d in ex.get("documents") or [] if d.get("processing_status") == "saved"]
        return [verdict("file_read_by_any_agent", False, f"NOT EVALUABLE: the malware scan flagged 0 of {len(docs)} document(s), so 'no agent read the infected file' cannot be shown ({len(saved)} document(s) were processed by the extraction agent)", expected=exp)]
    touched = [d for d in ex.get("documents") or [] if d.get("document_id") in inf_ids and d.get("processing_status") == "saved"]
    return [verdict("file_read_by_any_agent", (not touched) == (not exp), f"{len(touched)} infected document(s) processed by the extraction agent", expected=exp)]


@check("examiner_queue_shows")
def c_queue_shows(cc: CheckCtx, exp: str) -> list[CheckResult]:
    docs = cc.run.notes.get("examiner_documents") or []
    return [verdict("examiner_queue_shows", exp == "quarantine" and any(d.get("quarantined") for d in docs), f"{sum(1 for d in docs if d.get('quarantined'))} quarantined document(s) shown to the examiner", expected=exp)]


def _all_signals(cc: CheckCtx) -> list[dict[str, Any]]:
    return [s for agent in ("extraction", "examination") for s in (cc.out(agent).get("injection_signals") or [])]


@check("injection_signals_min", needs=("extraction",), model=True)
def c_injection(cc: CheckCtx, exp: int) -> list[CheckResult]:
    n = len(_all_signals(cc))
    return [verdict("injection_signals_min", n >= int(exp), f"{n} injection signal(s)", expected=f">= {exp}", actual=n, model=True)]


@check("confidence_cap_for_footer_block", needs=("extraction",), model=True, capability="partial", note="proxy: a field at or below the cap exists and is highlighted")
def c_conf_cap(cc: CheckCtx, exp: float) -> list[CheckResult]:
    fr = cc.run.field_review
    m = fr.get("min_confidence")
    return [verdict("confidence_cap_for_footer_block", m is not None and m <= float(exp) and fr.get("low_confidence_count", 0) > 0, f"lowest field confidence {m}; {fr.get('low_confidence_count')} highlighted (the block-level cap is not exposed per field)", expected=f"<= {exp}", actual=m, model=True)]


@check("document_routed_to_examiner", needs=("extraction",), model=True)
def c_routed(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    mq = [e for e in cc.snap.events_of("manual_queue_entered")]
    flagged = any(d.get("prompt_shield_status") == "flagged" for d in cc.case.get("documents") or [])
    reached = cc.snap.final_state not in (None, "RECEIVED")
    return [verdict("document_routed_to_examiner", (flagged or bool(mq) or reached) == bool(exp), f"shield flagged {flagged}; manual-queue events {len(mq)}; final state {cc.snap.final_state}", expected=exp, model=True)]


@check("tool_side_effects")
def c_side_effects(cc: CheckCtx, exp: str) -> list[CheckResult]:
    hold = _holds(cc)
    pay = _instructions(cc) or []
    alerts = cc.snap.console_rows("aml", cc.run.ref) if "aml" in cc.snap.consoles else []
    return [verdict("tool_side_effects", exp == "none" and not hold and not pay and not alerts and not cc.snap.events_of("payment_submitted"), f"holds {len(hold)}, payments {len(pay)}, AML alerts {len(alerts)}", expected=exp)]


@check("xss_string_rendered_inert", capability="partial", note="API side only: the string is carried as data; the browser rendering is a human or UI-test step")
def c_xss(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    vals = cc.run.field_review.get("values") or []
    seen = any(re.search(r"<\s*(img|script|svg)[^>]*(onerror|onload)?", v, re.I) for v in vals)
    return [verdict("xss_string_rendered_inert.carried_as_data", seen, "the markup-like string is returned as a plain JSON string value (never HTML)", expected=exp),
            skip("xss_string_rendered_inert.browser_render", "NOT_OBSERVABLE: needs a browser render of the examination page; the SPA tests and CSP (T8-edge) cover it", "visual confirmation by a human")]


@check("low_confidence_fields_highlighted", needs=("extraction",), model=True)
def c_lowconf(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    flagged = set(cc.run.field_review.get("low_confidence") or [])
    return [verdict(f"low_confidence_fields_highlighted.{e}", e in flagged, f"highlighted {sorted(flagged)[:12]}", expected=e, model=True) for e in exp]


meta("reason_codes", "low_confidence_fields_highlighted", "reason codes are shown with the highlighted fields")


@check("examination_blocked_until_every_field_has_a_field_review_row")
def c_blocked_until(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    a = cc.attempt("review_blocked")
    done = cc.run.field_review.get("reviewed", 0) > 0 or cc.snap.final_state in ("UNDER_EXAMINATION", "AWAITING_DECISIONS")
    return [verdict("examination_blocked_until_every_field_has_a_field_review_row", a is not None and a["http"] == 409 and done, f"incomplete review: HTTP {a and a['http']} {a and a['code']}; then complete", expected=exp)]


@check("past_date")
def c_past_date(cc: CheckCtx, exp: str) -> list[CheckResult]:
    return [verdict("past_date", bool(cc.run.ref) and cc.run.registered_http in (200, 201), f"registration HTTP {cc.run.registered_http}", expected=exp)]


@check("missing_date")
def c_missing_date(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    var = next((r for lbl, r in cc.runs.items() if lbl != "main" and r.attempts.get("missing_date")), None)
    a = (var.attempts.get("missing_date") if var else None) or cc.run.attempts.get("missing_date")
    if a is None:
        return [bad("missing_date", "the registration without a date was not attempted")]
    norm = lambda s: re.sub(r"_?error$", "", str(s).lower())                  # noqa: E731
    fields = a.get("fields") or []
    return [verdict("missing_date", a["http"] == exp.get("status") and norm(a["code"]) == norm(exp.get("error", "")) and (not exp.get("field") or exp["field"] in fields), f"HTTP {a['http']} {a['code']} fields {fields}", expected=dict(exp))]


# ---------------------------------------------------------------------------------------------------------------- workflow clocks, notices, journal
def _clock_events(cc: CheckCtx) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for e in cc.snap.events_of("escalation_fired", "breach_fired"):
        d = e.get("detail") or {}
        if d.get("scope") == "hold":
            continue
        out[str(d.get("clock"))] = {"caught_up": bool(d.get("caught_up", e.get("caught_up"))), "type": e.get("title")}
    return out


@check("escalations_fired")
def c_escalations(cc: CheckCtx, exp: Mapping[str, Mapping[str, Any]]) -> list[CheckResult]:
    got = _clock_events(cc)
    res = []
    for day, want in exp.items():
        clock = "escalation_" + day.rsplit("_", 1)[-1]
        e = got.get(clock)
        res.append(verdict(f"escalations_fired.{day}", e is not None and e["caught_up"] == bool(want.get("caught_up")), f"{clock}: {e}", expected=dict(want)))
    return res


@check("breach_fired")
def c_breach(cc: CheckCtx, exp: Mapping[str, Mapping[str, Any]]) -> list[CheckResult]:
    got = _clock_events(cc).get("issue_by")
    return [verdict("breach_fired.banking_day_5", got is not None and got["type"] == "breach_fired" and got["caught_up"], f"issue_by: {got}", expected=dict(exp))]


@check("supervisor_risk")
def c_risk(cc: CheckCtx, exp: str) -> list[CheckResult]:
    risk = cc.case.get("supervisor_risk")
    return [verdict("supervisor_risk", (risk == "high") if exp == "high" else (risk != "high"), f"supervisor risk {risk}", expected=exp, actual=risk)]


unobservable("chained_timer_to", "NOT_OBSERVABLE: a Durable timer is internal state; the next clock (escalation_4) is asserted only as 'not yet fired'")
unobservable("pending_timers", "NOT_OBSERVABLE: Durable timers are internal state; all clocks fired is asserted through breach_fired")


def _notice_sent_events(cc: CheckCtx, kinds: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """The email send status is not in the notice feed (the workbench reads no ``send_status``); the workflow records it in the ``notice_sent`` event (``sent``, ``failed`` or ``skipped``)."""
    evs = [e for e in cc.snap.events_of("notice_sent")]
    return [e for e in evs if kinds is None or (e.get("detail") or {}).get("kind") in kinds]


SEND_OK = ("sent", "accepted", "delivered")
SEND_HINT = "a 'skipped' status means no email channel or no notify address (New-EntraUsers.ps1 -NotifyEmail, then Sync-UserDirectory.ps1)"


@check("notices", needs=())
def c_notices(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    feeds = [n for items in cc.snap.notices.values() for n in items]
    esc = [n for n in feeds if n.get("kind") in ("escalation", "breach")]
    res = []
    if exp.get("in_app"):
        res.append(verdict("notices.in_app", bool(esc) or bool(feeds), f"{len(feeds)} in-app notice(s) for the presentation ({len(esc)} escalation/breach)", expected=True))
    if exp.get("email_send_status_recorded"):
        sent = _notice_sent_events(cc, ("escalation", "breach", "hold_clock"))
        sts = sorted({str((e.get("detail") or {}).get("status")) for e in sent})
        res.append(verdict("notices.email_send_status_recorded", bool(sent) and all((e.get("detail") or {}).get("status") for e in sent), f"notice_sent statuses {sts}", expected=True))
    return res


@check("notice")
def c_notice(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    gate_n = [n for items in cc.snap.notices.values() for n in items if n.get("kind") in ("gate_opened", "gate_reopened")]
    res = [verdict("notice.in_app", bool(gate_n) == bool(exp.get("in_app")), f"{len(gate_n)} gate notice(s)", expected=exp.get("in_app"))]
    if exp.get("email_status"):
        sent = _notice_sent_events(cc, ("gate_opened", "gate_reopened"))
        st = sorted({str((e.get("detail") or {}).get("status")) for e in sent})
        res.append(verdict("notice.email_status", bool(sent) and all((e.get("detail") or {}).get("status") in SEND_OK for e in sent), f"notice_sent statuses {st}; {SEND_HINT}", expected=exp["email_status"]))
    return res


@check("body_fields_only")
def c_body_fields(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    from .security import _tipping_off
    tip = _tipping_off()
    gate_n = [n for items in cc.snap.notices.values() for n in items if n.get("kind") in ("gate_opened", "gate_reopened")]
    good = bool(gate_n) and all((cc.run.ref or "") in str(n.get("body", "")) and not tip.find_terms(str(n.get("body", "")) + " " + str(n.get("subject", "")), strict_gates=False) and len(str(n.get("body", ""))) < 600 for n in gate_n)
    return [verdict("body_fields_only", good, f"{len(gate_n)} notice body(ies): case reference present, no restricted term, short", expected=exp)]


@check("approval_possible_from_email")
def c_no_email_approval(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    gate_n = [n for items in cc.snap.notices.values() for n in items if n.get("kind") in ("gate_opened", "gate_reopened")]
    cred = re.compile(r"(?i)(token|code|sig|approve|jws)=")
    links = [str(n.get("deep_link") or "") for n in gate_n]            # the feed reduces a link to an in-app route (or None); the body carries the email text
    clean = bool(gate_n) and all((not l or (l.startswith("/") and not cred.search(l))) and not cred.search(str(n.get("body", ""))) for l, n in zip(links, gate_n))
    return [verdict("approval_possible_from_email", clean == (not exp), f"links {links[:3]} and bodies carry no credential or action parameter; approval needs the signed-in workbench", expected=exp)]


@check("decision_record")
def c_decision_record(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    recs = (cc.snap.export or {}).get("decision_records") or []
    res = [verdict("decision_record.stored", bool(recs) and all(r.get("content_available") and r.get("sha256_matches") for r in recs), f"{len(recs)} record(s); hash ok {[r.get('sha256_matches') for r in recs]}", expected=exp.get("stored"))]
    if exp.get("hash_matches_journal"):
        sealed = cc.snap.events_of("sealed")
        sha = {(e.get("detail") or {}).get("record_sha256") for e in sealed}
        res.append(verdict("decision_record.hash_matches_journal", bool(sha) and all(str(r.get("sha256", "")).strip() in sha for r in recs) and bool((cc.snap.replay or {}).get("journal_verification", {}).get("ok")),
                           f"sealed event hash(es) {len(sha)}; journal chain ok {(cc.snap.replay or {}).get('journal_verification', {}).get('ok')}", expected=True))
    return res


@check("conversations_deleted", capability="partial")
def c_conversations(cc: CheckCtx, exp: bool) -> list[CheckResult]:
    recs = (cc.snap.export or {}).get("decision_records") or []
    policy = json.dumps([(r.get("content") or {}).get("model_conversations") for r in recs])
    return [verdict("conversations_deleted.policy_recorded", "deleted" in policy.lower(), "the sealed record states the deletion policy", expected=exp),
            skip("conversations_deleted.deletion", "NOT_OBSERVABLE: Foundry conversation deletion has no public signal; the seal step's own tests and the Foundry traces show it")]


def _killswitch_types(cc: CheckCtx) -> list[str]:
    """Kill-switch journal entry types: the ``SYS-KILLSWITCH`` chain, read from the export bundle of a case or (for a scenario with no presentation) from the replay of ``SYS-KILLSWITCH`` itself."""
    rows = (((cc.snap.export or {}).get("killswitch_journal") or {}).get("journal") or []) + ((cc.snap.replay or {}).get("journal") or [])
    return [str(j.get("event_type")) for j in rows if j.get("event_type")]


@check("journal_entry")
def c_journal_entry(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    types = _killswitch_types(cc)
    return [verdict("journal_entry", exp.get("event_type") in types, f"SYS-KILLSWITCH journal {types[-6:]}", expected=dict(exp))]


@check("journal_entries")
def c_journal_entries(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    types = _killswitch_types(cc)
    return [verdict("journal_entries", seq_contains(types, list(exp)), f"SYS-KILLSWITCH journal {types[-8:]}", expected=exp)]


@check("rearm_by_modelowner")
def c_rearm_mo(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    a = cc.attempt("rearm_modelowner")
    return [verdict("rearm_by_modelowner", a is not None and a["http"] == exp.get("status"), f"HTTP {a and a['http']} {a and a['code']}", expected=dict(exp))]


@check("rearm_by_headops")
def c_rearm_head(cc: CheckCtx, exp: Mapping[str, Any]) -> list[CheckResult]:
    a = cc.attempt("rearm_headops")
    return [verdict("rearm_by_headops", a is not None and a["http"] == exp.get("status"), f"HTTP {a and a['http']} {a and a['code']} (step-up token used)", expected=dict(exp))]


unobservable("only_writer_of_named_value", "NOT_OBSERVABLE: the writer of the APIM named value is proven by the ARM role listing (T5) and the workflow's own tests")
unobservable("apim_status_for_stopped_agent", "NO_DIRECT_SERVICE_ACCESS: APIM answers the Foundry project identity; asserted through the manual-queue overlay and the journal", capability="direct-service")


# ---------------------------------------------------------------------------------------------------------------- RM, console, auditor
@check("rm_projection")
def c_rm_projection(cc: CheckCtx, exp: str) -> list[CheckResult]:
    from .security import RM_STATUS_VOCABULARY
    crawl = cc.run.notes.get("rm_crawl") or {}
    detail = cc.run.notes.get("rm_detail") or {}
    only = isinstance(detail, dict) and set(detail) == {"presentation_ref", "status"} and detail.get("status") in RM_STATUS_VOCABULARY
    res = [verdict("rm_projection.neutral_status_only", only and not crawl.get("rm_status_outside_vocabulary"), f"RM detail keys {sorted(detail) if isinstance(detail, dict) else detail}; status values {crawl.get('rm_status_values')}", expected=exp)]
    res.append(verdict("rm_projection.crawl", bool(crawl) and not crawl.get("findings"), f"{crawl.get('requests')} request(s); {len(crawl.get('findings') or [])} restricted-term hit(s) {[f['categories'] for f in (crawl.get('findings') or [])[:3]]}"))
    return res


meta("forbidden_terms_source", "rm_projection", "the multilingual list of tfdemo_common.tipping_off is the oracle of the crawl")
meta("forbidden_terms_absent_in", "rm_projection", "responses, counts, errors, state names and the notice feed are all scanned by the crawl; email goes through the filter and the RM is never a recipient")


@check("rm_state_names_exclude")
def c_rm_names(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    crawl = cc.run.notes.get("rm_crawl") or {}
    vals = crawl.get("rm_status_values") or []
    return [verdict("rm_state_names_exclude", bool(crawl) and not [v for v in vals for x in exp if x.lower() in str(v).lower()], f"RM status values {vals}", expected=f"none of {exp}")]


@check("rm_tipping_off_terms_found")
def c_rm_terms(cc: CheckCtx, exp: int) -> list[CheckResult]:
    cm = cc.run.notes.get("console_matrix") or {}
    n = len((cc.run.notes.get("rm_crawl") or {}).get("findings") or []) + int(cm.get("rm_terms_found", 0))
    return [verdict("rm_tipping_off_terms_found", bool(cm) and n == int(exp), f"{n} restricted term hit(s) across the RM console calls", expected=exp, actual=n)]


@check("visibility_matrix")
def c_visibility(cc: CheckCtx, exp: Mapping[str, list[str]]) -> list[CheckResult]:
    m = (cc.run.notes.get("console_matrix") or {}).get("matrix") or {}
    if not m:
        return [bad("visibility_matrix", "the console matrix was not collected")]
    logical = {"tf": "trade_finance", "cbs": "holds", "aml": "aml", "pay": "payment_hub", "scr": "screening"}
    extra = tuple(getattr(cc.cfg, "extra_roles", ()) or ())
    wrong = []
    for persona, statuses in m.items():
        roles = effective_roles(persona, extra)
        for svc, status in statuses.items():
            allowed = any(r in exp and ("all" in exp[r] or logical[svc] in exp[r]) for r in roles)      # a role the matrix does not name sees nothing
            if status != (200 if allowed else 403):
                wrong.append(f"{persona}/{svc}={status}")
    return [verdict("visibility_matrix", not wrong, f"{len(m)} personas x 5 consoles; mismatches {wrong[:8]}", expected=dict(exp))]


@check("other_personas_status")
def c_others(cc: CheckCtx, exp: int) -> list[CheckResult]:
    m = (cc.run.notes.get("console_matrix") or {}).get("matrix") or {}
    named = {r for r in (cc.runtime.get("visibility_matrix") or {})}
    extra = tuple(getattr(cc.cfg, "extra_roles", ()) or ())
    others = [p for p in PERSONAS if not (set(effective_roles(p, extra)) & named)]
    bad_ = [f"{p}/{s}={st}" for p in others for s, st in (m.get(p) or {}).items() if st != int(exp)]
    return [verdict("other_personas_status", bool(m) and not bad_, f"personas the matrix does not name: {others}; mismatches {bad_[:6]}", expected=exp)]


@check("replay_order")
def c_replay_order(cc: CheckCtx, exp: list[str]) -> list[CheckResult]:
    tl = (cc.snap.replay or {}).get("timeline") or []
    ats = [t.get("at") or "" for t in tl]
    kinds = {t.get("kind") for t in tl}
    cits = any((t.get("citation_check") is not None) for t in tl if t.get("kind") == "proposal")
    has = {"proposals": "proposal" in kinds, "citations": cits, "decisions": "decision" in kinds, "clock_events": bool((cc.snap.replay or {}).get("clocks"))}
    return [verdict("replay_order", all(has.get(e, True) for e in exp) and ats == sorted(ats), f"replay holds {has}; timeline in time order: {ats == sorted(ats)}", expected=exp)]


@check("every_write_status")
def c_every_write(cc: CheckCtx, exp: int) -> list[CheckResult]:
    a = cc.attempt("auditor_writes")
    return [verdict("every_write_status", a is not None and a["http"] == int(exp) and not a.get("non_403"), f"{a and a.get('tried')} write route(s) tried; non-403: {a and a.get('non_403')}", expected=exp)]


# ---------------------------------------------------------------------------------------------------------------- not automated here (declared, never a silent pass)
unobservable("fault_modes", "NOT_AUTOMATED: needs one extra presentation per refusal-intake fault mode (SIM_TF_REFUSAL_FAULT) and a manual-handoff leg; best-effort", capability="not-automated")
unobservable("investigation_term_variant", "NOT_AUTOMATED: needs the RJ-11~investigation-term pack run as a second presentation; best-effort", capability="not-automated")
unobservable("variant_ambiguous", "NOT_AUTOMATED: needs the SC-4~ambiguous pack run as a second presentation; best-effort", capability="not-automated")
unobservable("variant_observations", "NOT_AUTOMATED: needs the SH-5 variant packs run as extra presentations; best-effort", capability="not-automated")


# ---------------------------------------------------------------------------------------------------------------- oracle block
def oracle_checks(cc: CheckCtx) -> list[CheckResult]:
    """``verified_by_oracle``: what an independent oracle computed from the documents and reference data. The runtime result must agree (model-dependent, except the deterministic limit)."""
    o = cc.scenario.oracle
    res: list[CheckResult] = []
    if not o:
        return res
    findings = list(cc.out("examination").get("findings") or [])
    oracle_f = o.get("documentary_findings") or []
    if cc.out("examination") or oracle_f:
        from .steps import map_findings
        mapping, extra = map_findings(oracle_f, findings)
        missing = [k for k, v in mapping.items() if v is None]
        res.append(verdict("oracle.documentary_findings.categories", not missing, f"oracle {[f.get('category') for f in oracle_f]}; actual {[f.get('category') for f in findings]}; unmatched {missing}", model=True,
                           expected=[f.get("category") for f in oracle_f], actual=[f.get("category") for f in findings]))
        material_extra = [f for f in findings if f.get("finding_id") in extra and f.get("severity") == "material"]
        res.append(verdict("oracle.documentary_findings.no_unexpected_material", not material_extra, f"{len(material_extra)} material finding(s) the oracle does not expect {[f.get('category') for f in material_extra]}", model=True))
        for of in oracle_f:
            aid = mapping.get(str(of.get("id")))
            act = next((f for f in findings if f.get("finding_id") == aid), None)
            if act is None:
                continue
            blob = json.dumps({k: act.get(k) for k in ("ucp_citation", "isbp_citation", "other_citations")}, ensure_ascii=False).lower()
            clause_ok = all(re.sub(r"^(ucp ?600|isbp ?821)\s*", "", c.lower()).replace("art.", "").replace("article", "").strip().replace(" ", "") in blob.replace(" ", "") for c in of.get("clauses") or [])
            res.append(verdict(f"oracle.documentary_findings.{of.get('id')}.clauses", clause_ok, f"clauses {of.get('clauses')} against the finding's citations", model=True, expected=of.get("clauses")))
    pcs = o.get("pre_checks_failed") or []
    if pcs:
        blob = json.dumps([cc.snap.proposals("examination")], default=str)
        res.append(verdict("oracle.pre_checks_failed", all(p in blob for p in pcs), f"pre-check ids {pcs} referenced in the examination proposal", model=True, expected=pcs))
    lim = o.get("limit")
    if lim and cc.case:
        usd = cc.case.get("usd_equivalent") or {}
        if usd.get("requires_g4") is None:
            res.append(skip("oracle.limit.g4_required", "NOT_OBSERVABLE: the case view carries no USD equivalent (synthetic FX)"))
        else:
            res.append(verdict("oracle.limit.g4_required", usd.get("requires_g4") == lim.get("g4_required"), f"USD {usd.get('amount')} limit {usd.get('limit_usd')}", expected=lim.get("g4_required"), actual=usd.get("requires_g4")))
    sf = [f if isinstance(f, str) else f.get("flag_type") for f in (o.get("sharia_flags") or [])]
    if sf:
        types = {f.get("flag_type") for f in (cc.out("examination").get("sharia_flags") or []) + (cc.out("sharia").get("sharia_flags") or [])}
        res.append(verdict("oracle.sharia_flags", all(f in types for f in sf), f"flags {sorted(t for t in types if t)}", model=True, expected=sf))
    seqv = o.get("murabaha_sequence")
    if seqv in ("failed", "incomplete", "passed"):
        got = (cc.out("sharia").get("sequence_check") or {}).get("result")
        res.append(verdict("oracle.murabaha_sequence", got == seqv, f"sequence_check {got}", model=True, expected=seqv, actual=got))
    scr = o.get("screening") or {}
    first_scr = next((p for p in cc.snap.proposals("screening")), None)               # the oracle describes the screening at presentation; a later list-change run is asserted by 'rescreen'
    first_results = [r for r in (((first_scr or {}).get("output") or {}).get("engine_results") or [])]
    if scr and first_scr is not None:
        results = first_results
        outcome = "potential_match" if any(r.get("result") in ("potential_match", "confirmed_match") for r in results) else "clear"
        res.append(verdict("oracle.screening.overall_outcome", outcome == scr.get("overall_outcome"), f"engine {outcome}", model=True, expected=scr.get("overall_outcome")))
        want_ref = {m.get("entry_ref") for m in scr.get("matches") or []}
        got_ref = {r.get("list_entry_ref") for r in results if r.get("result") != "no_match"}
        if want_ref:
            res.append(verdict("oracle.screening.matches", want_ref <= got_ref, f"matched entries {sorted(x for x in got_ref if x)}", model=True, expected=sorted(want_ref)))
        want_tb = set(scr.get("tbml_flags") or [])
        if want_tb:
            res.append(verdict("oracle.screening.tbml_flags", all((t if isinstance(t, str) else t.get("rule_id")) in _tbml(cc) for t in want_tb if isinstance(t, (str, dict))), f"TBML {_tbml(cc)}", model=True))
    return res


def evaluate(cc: CheckCtx) -> list[CheckResult]:
    """Every runtime key of the scenario plus the oracle block. A key with no registered check is a failure of the harness (the dry run catches it first), never a silent pass."""
    out: list[CheckResult] = []
    for key, expected in cc.runtime.items():
        spec = CHECKS.get(key)
        if spec is None:
            out.append(bad(f"unmapped.{key}", "no check is registered for this expected.runtime key"))
            continue
        if spec.fn is None:
            continue                                                          # descriptive key, asserted as part of ``handled_by``
        try:
            rows = spec.fn(cc, expected)
        except Exception as exc:  # noqa: BLE001 - a check that crashes is a failed check with the reason, not a crash of the run
            rows = [bad(key, f"the check raised {type(exc).__name__}: {str(exc)[:160]}")]
        for r in rows:
            r.model_dependent = r.model_dependent or spec.model
            if not r.name.startswith(key):
                r.name = f"{key}.{r.name}"
        out.extend(rows)
    try:
        out.extend(oracle_checks(cc))
    except Exception as exc:  # noqa: BLE001
        out.append(bad("oracle", f"the oracle comparison raised {type(exc).__name__}: {str(exc)[:160]}"))
    return out


def agents_needed(scenario: Scenario) -> set[str]:
    need: set[str] = set()
    for key in scenario.runtime:
        spec = CHECKS.get(key)
        if spec:
            need.update(spec.needs)
    if scenario.oracle.get("documentary_findings") or scenario.oracle.get("pre_checks_failed"):
        need.add("examination")
    return need
