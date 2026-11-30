"""Dry run: prove that every scenario file maps onto runner steps and assertion checks, and derive the coverage table (what is automated, what is partial, what needs a human or direct service access).

No estate is needed. This is also the guard that fails the build when a scenario author adds an action or an ``expected.runtime`` key the runner does not know.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from . import checks as C
from . import steps as S
from . import unit_evidence as UE
from .personas import GATE_DECISIONS, PERSONAS, SCENARIO_DECISION
from .scenarios import PackCatalog, Scenario

HUMAN_ACTORS = set(PERSONAS)
NON_PERSONA_ACTORS = {"system", "runner"}


@dataclass
class Problem:
    scenario: str
    severity: str                 # error | warning
    message: str

    def __str__(self) -> str:
        return f"{self.severity.upper()} {self.scenario}: {self.message}"


def validate(scenarios: Iterable[Scenario], catalog: PackCatalog | None = None, known_ids: Iterable[str] | None = None) -> list[Problem]:
    """``known_ids``: every scenario id that exists (the pack catalogue is built from all of them), so a subset run (``--scenario WF-2``) does not fail on a ``pack.from`` that names a scenario outside the
    subset. Omitted = the ids of ``scenarios`` themselves (the whole set is being validated)."""
    problems: list[Problem] = []
    scs = list(scenarios)
    ids = {s.id for s in scs} | (set(known_ids) if known_ids is not None else set())
    for s in scs:
        err = lambda m: problems.append(Problem(s.id, "error", m))          # noqa: E731
        warn = lambda m: problems.append(Problem(s.id, "warning", m))       # noqa: E731
        if s.tier not in ("critical", "best-effort"):
            err(f"tier '{s.tier}' is neither critical nor best-effort")
        if not s.runtime:
            err("no expected.runtime block")
        if not s.actions:
            err("no actions")
        elif s.actions[0].get("action") != "register_presentation" and not (s.id == "SC-7"):
            warn(f"first action is {s.actions[0].get('action')}, not register_presentation")
        oracle_ids = {str(f.get("id")) for f in (S_oracle_findings(s))}
        origin = s.pack_id
        if isinstance(s.pack, dict) and origin not in ids:
            err(f"pack.from refers to unknown scenario {origin}")
        for a in s.actions:
            name = str(a.get("action"))
            spec = S.ACTIONS.get(name)
            if spec is None:
                err(f"step {a.get('step')}: action '{name}' has no runner step")
                continue
            actor = a.get("actor")
            if actor not in HUMAN_ACTORS and actor not in NON_PERSONA_ACTORS:
                err(f"step {a.get('step')}: unknown actor '{actor}'")
            if name == "sign_gate":
                if (a.get("gate"), a.get("decision")) not in SCENARIO_DECISION:
                    err(f"step {a.get('step')}: no decision word for gate {a.get('gate')} '{a.get('decision')}'")
            if name == "record_hsa_ruling":
                if a.get("ruling") not in GATE_DECISIONS["HSA"] or not a.get("hsa_reference"):
                    err(f"step {a.get('step')}: HSA ruling needs endorsed|rejected and a reference")
            if name in ("approve_findings", "edit_finding", "reject_finding"):
                for fid in a.get("finding_ids") or []:
                    if str(fid) not in oracle_ids:
                        warn(f"step {a.get('step')}: finding {fid} is not an oracle finding of this scenario (the step skips it if the agent raises none)")
            if name == "register_presentation" and catalog is not None:
                src = str(a.get("source", "pack"))
                pid = src.split(None, 1)[1] if src.startswith("pack ") else s.pack_id
                if not catalog.has(pid):
                    err(f"step {a.get('step')}: no prepared pack '{pid}' in the catalogue")
            if name in ("stop_agent", "rearm_agent") and a.get("agent") not in ("extraction", "examination", "sharia", "screening", "release", "supervisor"):
                err(f"step {a.get('step')}: unknown agent {a.get('agent')}")
        for key in s.runtime:
            if key not in C.CHECKS:
                err(f"expected.runtime key '{key}' has no check")
        if catalog is not None and not catalog.has(s.pack_id):
            err(f"no prepared pack '{s.pack_id}' in the catalogue")
    crit = sum(1 for s in scs if s.critical)
    if len(scs) == 52 and crit != 23:
        problems.append(Problem("*", "error", f"{crit} critical scenarios, expected 23"))
    return problems


def S_oracle_findings(s: Scenario) -> list[dict[str, Any]]:
    return list(s.oracle.get("documentary_findings") or [])


@dataclass
class Coverage:
    scenario: str
    tier: str
    family: str
    automated: list[str] = field(default_factory=list)            # runtime keys fully checked from outside
    partial: list[str] = field(default_factory=list)              # checked in part (the rest is named)
    human_or_direct: list[str] = field(default_factory=list)      # not checkable from here: needs a browser render, a direct service call or an in-VNet identity
    not_automated: list[str] = field(default_factory=list)        # possible, not built (best-effort variants)
    step_gaps: list[str] = field(default_factory=list)            # actions that are recorded skips
    needs: list[str] = field(default_factory=list)                # extra roles, seed hooks
    exclusive: list[str] = field(default_factory=list)
    blocked: str | None = None
    unit_evidence: str | None = None                              # a service whose own tests are the evidence (RL-5): the scenario is not run against the estate

    @property
    def level(self) -> str:
        if self.unit_evidence:
            return "unit-test evidence"
        if self.blocked:
            return "not-runnable"
        if self.human_or_direct or self.not_automated or self.step_gaps:
            return "partial"
        if self.partial:
            return "automated (partial proxy)"
        return "automated"


def coverage(scenarios: Iterable[Scenario], *, seed_available: bool = True) -> list[Coverage]:
    rows: list[Coverage] = []
    for s in scenarios:
        c = Coverage(s.id, s.tier, s.family)
        c.blocked = S.preflight(s, None, seed_available)                    # type: ignore[arg-type]
        ev = UE.for_scenario(s.id)
        if ev is not None and c.blocked:
            c.unit_evidence, c.blocked = ev.service, None
            c.needs.append("service tests: " + ev.service)
        c.exclusive = sorted(S.exclusive_resources(s))
        for a in s.actions:
            spec = S.ACTIONS.get(str(a.get("action")))
            if spec is None:
                continue
            if spec.capability == "direct-service":
                c.step_gaps.append(spec.name)
            if spec.capability == "extra-role" and (a.get("requires_extra_role") or spec.name == "attempt_g4_signature"):
                c.needs.append("extra role " + str(a.get("requires_extra_role") or "examiner:SecondApprover"))
            if spec.capability == "seed-op":
                c.needs.append("seed hook " + str(a.get("setting") or spec.name))
            if a.get("token") == "wrong_audience":
                c.step_gaps.append("attempt_g3_release(wrong_audience)")
        for key in s.runtime:
            spec = C.CHECKS.get(key)
            if spec is None or spec.fn is None:
                continue
            if spec.capability in ("not-observable", "direct-service"):
                c.human_or_direct.append(key)
            elif spec.capability == "not-automated":
                c.not_automated.append(key)
            elif spec.capability == "partial":
                c.partial.append(key)
            else:
                c.automated.append(key)
        rows.append(c)
    return rows


def coverage_markdown(rows: list[Coverage]) -> str:
    lines = ["| ID | Tier | Automation | Needs | Recorded gaps (skipped with a reason, never a pass) |", "|---|---|---|---|---|"]
    for r in rows:
        gaps = sorted(set(r.human_or_direct + r.not_automated + r.step_gaps + r.partial))
        lines.append(f"| {r.scenario} | {r.tier} | {r.level}{' (runs alone)' if r.exclusive else ''} | {'; '.join(sorted(set(r.needs))) or 'none'} | {', '.join(gaps) or 'none'} |")
    return "\n".join(lines)
