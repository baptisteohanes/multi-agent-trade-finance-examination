"""Scenarios whose critical assertion cannot be produced through the workbench and is evidenced by a service's own test suite instead (``evidence: unit-test``).

RL-5 ("a G4 token whose evidence hash does not match the payment instruction is refused") is the case. The payment hub builds the instruction itself from the approved case and the fee quote, so
the evidence hash it recomputes always equals the one the workflow opened the G4 gate with: no workbench action, no documented seed operation (``set-switch``, ``list-update``,
``expire-fee-quote``) and no data change available to the operator machine alters the case between the G4 signature and the release (the orchestration releases at once, and an expired quote
re-opens G4 with a NEW quote, a new gate and a new token instead of mismatching). The only way to present an altered instruction is a direct, app-token call to the hub, which the operator
machine does not have, and a normal run of the scenario would release the payment and prove nothing. The negative is therefore asserted where it can be driven: ``Demo/src/sim-payment-hub/tests``.

This module runs those tests (pytest, the service's own interpreter) and reports the result as a scenario result of type ``unit-test``: status ``PASS`` with ``evidence: unit-test`` and coverage
``unit-test`` (never ``full``), so the critical verdict is ``PASS_WITH_GAPS`` at best and the summary names the scenario. A failing test is a ``FAIL``; tests that cannot run here (no interpreter with
the service's dependencies) are a ``SKIP`` with ``UNIT_EVIDENCE_UNAVAILABLE``, never a pass. Nothing here talks to the estate.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .config import DEMO_ROOT
from .util import redact

EVIDENCE_ESTATE = "estate"
EVIDENCE_UNIT_TEST = "unit-test"

Runner = Callable[[Sequence[str], Path, float], "tuple[int, str]"]


@dataclass(frozen=True)
class UnitEvidence:
    scenario: str
    service: str                       # folder under Demo/src
    tests: tuple[str, ...]             # pytest node ids, relative to the service folder
    reason_code: str                   # the refusal code the tests assert (the scenario's ``expected.runtime.payment_hub.reason`` in the hub's own vocabulary)
    why: str                           # why the estate cannot produce this evidence


REGISTRY: Mapping[str, UnitEvidence] = {
    "RL-5": UnitEvidence(
        "RL-5", "sim-payment-hub",
        ("tests/test_checks.py::test_rl5_a_g4_token_over_another_payment_is_refused",
         "tests/test_checks.py::test_a_g4_token_bound_to_an_older_fee_quote_does_not_authorise_a_new_quote"),
        "EVIDENCE_MISMATCH",
        "the hub fills the instruction from the approved case, so an evidence-hash mismatch needs a direct call to the hub with an altered instruction; no workbench action or documented seed operation can alter the case after the G4 signature",
    ),
}


def for_scenario(scenario_id: str) -> UnitEvidence | None:
    return REGISTRY.get(scenario_id)


def interpreter_for(service: str) -> str:
    """The service's own virtual environment when it exists (it has the service's dependencies), otherwise the current interpreter."""
    base = DEMO_ROOT / "src" / service / ".venv"
    for candidate in (base / "Scripts" / "python.exe", base / "bin" / "python"):
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def _run(cmd: Sequence[str], cwd: Path, timeout: float) -> tuple[int, str]:
    try:
        p = subprocess.run(list(cmd), cwd=str(cwd), capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace", check=False, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "interpreter not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    return p.returncode, redact((p.stdout or "")[-1200:] + (p.stderr or "")[-300:])


@dataclass
class UnitResult:
    status: str                        # PASS | FAIL | SKIP
    reason: str
    classification: str = ""
    passed: int = 0
    detail: str = ""


def run(ev: UnitEvidence, *, runner: Runner | None = None, python: str | None = None, timeout: float = 300.0) -> UnitResult:
    """Run the evidence tests of one scenario. ``pytest`` exit code 0 with every named test passed is a PASS; 1 (a test failed) is a FAIL; anything else (collection error, missing module, no
    interpreter, timeout) means the evidence could not be produced here: a SKIP."""
    cwd = DEMO_ROOT / "src" / ev.service
    cmd = [python or interpreter_for(ev.service), "-m", "pytest", "-p", "no:cacheprovider", *ev.tests]       # no -q: the service's pytest.ini may already say -q, and -qq drops the "N passed" line
    code, out = (runner or _run)(cmd, cwd, timeout)
    m = re.search(r"(\d+) passed", out)
    passed = int(m.group(1)) if m else 0
    tail = out.strip().splitlines()[-1][:200] if out.strip() else ""
    if code == 0 and passed == len(ev.tests):
        return UnitResult("PASS", f"evidence: unit-test: {passed} {ev.service} test(s) assert the refusal {ev.reason_code}; the estate run is not possible ({ev.why})", "", passed, tail)
    if code == 1 or (code == 0 and passed != len(ev.tests)):
        return UnitResult("FAIL", f"UNIT_EVIDENCE_FAILED: {ev.service} tests {ev.tests} did not all pass (exit {code}, {passed} passed): {tail}", "deterministic", passed, tail)
    return UnitResult("SKIP", f"UNIT_EVIDENCE_UNAVAILABLE: the {ev.service} tests could not be run here (exit {code}): {tail}", "UNIT_EVIDENCE_UNAVAILABLE", passed, tail)
