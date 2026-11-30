"""The sign-in check: sign every persona in once, register no presentation, touch no estate route, and say per persona what happened.

``python -m tfe2e signin-check`` (wrapper: ``Run-Scenarios.ps1 -SignInCheck``) runs the same code path as the pre-sign-in phase of a run (:func:`sign_in_personas` is what ``--pre-sign-in``
calls, one ``provider.get`` per persona, automatic with ``--auto-sign-in``), and then, for the personas that sign with a step-up token somewhere in the scenarios (the gate signers, the
agent kill-switch and re-arm operators: :func:`tfe2e.personas.step_up_personas`), one **real** step-up re-authentication (``prompt=login`` + positive ``max_age``, the token's ``auth_time``
checked): the proof that the unattended path can produce the fresh sign-in every gate demands. It exists so that a persona that never completed an Entra sign-in (a registration prompt, a forced
password change, a missing method) is found in minutes, before the long scenario run.

The report (``signin-check.json`` / ``signin-check.md`` under ``out/<UTC stamp>/``) holds, per persona: persona, UPN, result, reason code, duration, the page states seen (state names only) and the
step-up result. It never holds a pass, a token, a page text or a screenshot.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .auth import AuthError
from .personas import PERSONAS
from .util import redact

OK = "PASS"
BAD = "FAIL"


@dataclass
class StepUpRecord:
    checked: bool = False
    result: str = ""                    # PASS / FAIL / SKIPPED (not checked: not a step-up persona, disabled, or the first sign-in failed)
    reason: str = ""
    detail: str = ""
    duration_s: float = 0.0
    auth_age_s: float | None = None
    pages: list[str] = field(default_factory=list)


@dataclass
class SignInRecord:
    persona: str
    upn: str
    result: str = BAD                   # PASS / FAIL
    reason: str = ""                    # "" on PASS, else a stable code (signin.py codes, AUTH_ERROR, ROLE_MISSING, TOKEN_REDEMPTION_FAILED, STEP_UP_NOT_FRESH)
    detail: str = ""                    # redacted, short, never a pass or a page text
    duration_s: float = 0.0
    auth_age_s: float | None = None
    pages: list[str] = field(default_factory=list)
    step_up: StepUpRecord = field(default_factory=StepUpRecord)
    error: BaseException | None = field(default=None, repr=False, compare=False)     # the original failure (not serialised)


def reason_of(exc: BaseException) -> str:
    """A stable reason code for any failure of a sign-in: the sign-in state machine's own code, else one derived from the message of the generic :class:`AuthError`."""
    code = getattr(exc, "reason", None)
    if isinstance(code, str) and code:
        return code
    msg = str(exc)
    if "lacks the app role" in msg:
        return "ROLE_MISSING"
    if "token redemption failed" in msg:
        return "TOKEN_REDEMPTION_FAILED"
    if "auth_time" in msg:
        return "STEP_UP_NOT_FRESH"
    if "timed out" in msg:
        return "TIMEOUT"
    return "AUTH_ERROR"


def _pages(provider: Any, persona: str, exc: BaseException | None = None) -> list[str]:
    trace = list(getattr(exc, "trace", []) or [])
    if trace:
        return trace
    fn = getattr(provider, "trace_of", None)
    try:
        return [str(s) for s in (fn(persona) if callable(fn) else [])]
    except Exception:  # noqa: BLE001 - a diagnostic aid, never a reason to fail the check
        return []


def sign_in_personas(provider: Any, personas: Iterable[str], upn_domain: str, *, step_up_for: Iterable[str] = (), stop_on_failure: bool = False,
                     log: Callable[[str], None] | None = None, clock: Callable[[], float] = time.monotonic, now: Callable[[], float] = time.time) -> list[SignInRecord]:
    """Sign each persona in once (``provider.get``: the path of the pre-sign-in phase), then, for ``step_up_for``, once more with a real step-up. Returns one record per persona.
    ``stop_on_failure`` re-raises the first failure (the pre-sign-in phase of a run: fail fast); otherwise every persona is tried and the failures are recorded."""
    say = log or (lambda m: None)
    step_set = set(step_up_for)
    records: list[SignInRecord] = []
    for persona in personas:
        rec = SignInRecord(persona, PERSONAS[persona].upn(upn_domain))
        records.append(rec)
        started = clock()
        try:
            token = provider.get(persona)
            rec.result, rec.auth_age_s = OK, _age(token, now)
        except AuthError as exc:
            rec.result, rec.reason, rec.detail, rec.error = BAD, reason_of(exc), redact(str(exc))[:400], exc
        rec.duration_s = round(clock() - started, 1)
        rec.pages = _pages(provider, persona, rec.error)
        if rec.result == OK:
            say(f"{persona} ok")
        else:
            say(f"{persona} FAILED {rec.reason}")
            if stop_on_failure and rec.error is not None:
                raise rec.error
        if persona in step_set:
            _step_up(provider, rec, clock=clock, now=now, log=say)
    return records


def _age(token: Any, now: Callable[[], float]) -> float | None:
    fn = getattr(token, "age_seconds", None)
    age = fn(now()) if callable(fn) else None
    return None if age is None else round(float(age), 1)


def _step_up(provider: Any, rec: SignInRecord, *, clock: Callable[[], float], now: Callable[[], float], log: Callable[[str], None]) -> None:
    su = rec.step_up
    if rec.result != OK:
        su.result, su.detail = "SKIPPED", "the first sign-in failed"
        return
    su.checked = True
    started = clock()
    try:
        fn = getattr(provider, "reauthenticate", None)
        token = fn(rec.persona) if callable(fn) else provider.get(rec.persona, step_up=True)
        su.result, su.auth_age_s = OK, _age(token, now)
    except AuthError as exc:
        su.result, su.reason, su.detail = BAD, reason_of(exc), redact(str(exc))[:400]
        su.pages = list(getattr(exc, "trace", []) or [])
    su.duration_s = round(clock() - started, 1)
    if not su.pages:
        su.pages = _pages(provider, rec.persona)
    log(f"{rec.persona} step-up {'ok' if su.result == OK else 'FAILED ' + su.reason}")


def failed(records: Iterable[SignInRecord]) -> list[SignInRecord]:
    return [r for r in records if r.result != OK or r.step_up.result == BAD]


def to_json(records: list[SignInRecord], meta: Mapping[str, Any]) -> dict[str, Any]:
    bad = failed(records)
    rows = []
    for r in records:
        d = asdict(replace(r, error=None))                             # the original exception is never serialised (nor deep-copied)
        d.pop("error", None)
        rows.append(d)
    return {"verdict": "FAIL" if bad else "PASS", "counts": {"personas": len(records), "pass": len(records) - len(bad), "fail": len(bad)}, "meta": dict(meta), "personas": rows}


def to_markdown(records: list[SignInRecord], meta: Mapping[str, Any]) -> str:
    bad = failed(records)
    lines = [f"# Sign-in check {meta.get('stamp', '')}", "",
             f"Environment `{meta.get('environment', '')}`, sign-in `{meta.get('mode', '')}`, step-up `max_age={meta.get('stepup_max_age', '')}` s. No presentation was registered, no estate route was called.", "",
             f"**Verdict: {'FAIL' if bad else 'PASS'}**: {len(records) - len(bad)} of {len(records)} persona(s) signed in" + (f"; failed: {', '.join(r.persona for r in bad)}" if bad else "") + ".", "",
             "| Persona | UPN | Sign-in | Reason | Seconds | auth_time age (s) | Step-up | Step-up reason | Step-up age (s) | Pages seen |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in records:
        su = r.step_up
        step = su.result if su.result else "not checked"
        pages = " > ".join(r.pages) or "n/a"
        spages = (" | step-up: " + " > ".join(su.pages)) if su.checked and su.pages else ""
        lines.append(f"| {r.persona} | {r.upn} | {r.result} | {r.reason or '-'} | {r.duration_s} | {_n(r.auth_age_s)} | {step} | {su.reason or '-'} | {_n(su.auth_age_s)} | {pages}{spages} |")
    if bad:
        lines += ["", "## Failures", ""]
        for r in bad:
            if r.result != OK:
                lines.append(f"* **{r.persona}** (`{r.reason}`): {r.detail}")
            if r.step_up.result == BAD:
                lines.append(f"* **{r.persona}** step-up (`{r.step_up.reason}`): {r.step_up.detail}")
    return "\n".join(lines) + "\n"


def _n(v: float | None) -> str:
    return "-" if v is None else f"{v:g}"


def write_report(records: list[SignInRecord], out_dir: Path, meta: Mapping[str, Any]) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = to_json(records, meta)
    (out_dir / "signin-check.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_dir / "signin-check.md").write_text(to_markdown(records, meta), encoding="utf-8")
    return payload
