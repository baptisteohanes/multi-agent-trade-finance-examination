"""Generate Demo/docs/scenarios.md from the scenario files (the implementation).

Sources, read only:

* Demo/data/dataset/scenarios/*.yaml (id, title, tier, family, pack, actions, expected, variants)
* the dry run of the scenario runner (`python -m tfe2e dry-run --markdown`, run from
  Demo/tests/e2e) for the automation coverage column

Run from the repository root with the runner's environment (it already has PyYAML):

    Demo/.build/e2e-venv/Scripts/python.exe Demo/docs/runbook/tools/generate_scenarios_doc.py
    Demo/.build/e2e-venv/Scripts/python.exe Demo/docs/runbook/tools/generate_scenarios_doc.py --check

`--check` exits 1 when the committed file differs from what the files would produce.
Nothing here calls Azure.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml

DEMO = Path(__file__).resolve().parents[3]
SCENARIOS = DEMO / "data" / "dataset" / "scenarios"
E2E = DEMO / "tests" / "e2e"
OUT = DEMO / "docs" / "scenarios.md"
MS_DATE = "2026-11-22"

FAMILIES = [
    ("HP", "Happy paths"),
    ("RJ", "Refusals for documentary discrepancies"),
    ("SH", "Sharia review and the HSA referral"),
    ("SC", "Screening, holds and goods risk"),
    ("RL", "Release and payment controls"),
    ("WF", "Workflow, platform and visibility"),
    ("INT", "Intake"),
]

PERSONA = {
    "tradeops": "TradeOps",
    "examiner": "Examiner",
    "examlead": "ExamTeamLead",
    "headops": "HeadTradeOps",
    "sharia": "ShariaBoard",
    "compliance": "Compliance",
    "approver2": "SecondApprover",
    "payments": "PaymentsOps",
    "auditor": "Auditor",
    "rm": "RM",
    "modelowner": "ModelOwner",
    "system": "system",
    "runner": "runner",
}

VERB = {
    "register_presentation": "registers",
    "review_every_extracted_field": "reviews every field",
    "approve_findings": "approves findings",
    "release_and_seal": "releases and seals",
    "record_refusal_issuance": "records refusal issuance",
    "record_hsa_ruling": "records HSA ruling",
    "submit_payment_instruction": "submits payment instruction",
    "attempt_g3_release": "attempts G3 release",
    "attempt_manual_release": "attempts manual release",
    "attempt_g4_signature": "attempts G4 signature",
}


def natural(scenario_id: str) -> tuple[int, str]:
    match = re.match(r"^[A-Z]+-(\d+)(.*)$", scenario_id)
    return (int(match.group(1)), match.group(2)) if match else (0, scenario_id)


def step_text(step: dict) -> str:
    action = step["action"]
    if action == "sign_gate":
        return f"signs {step.get('gate', '?')} ({step.get('decision', '?')})"
    if action in ("stop_agent", "rearm_agent"):
        extra = " with step-up" if step.get("step_up") else ""
        return f"{action.split('_')[0]}s {step.get('agent', 'agent')}{extra}"
    return VERB.get(action, action.replace("_", " "))


def persona_path(actions: list[dict]) -> str:
    groups: list[tuple[str, list[str]]] = []
    for step in sorted(actions, key=lambda s: s.get("step", 0)):
        actor = PERSONA.get(step["actor"], step["actor"])
        if groups and groups[-1][0] == actor:
            groups[-1][1].append(step_text(step))
        else:
            groups.append((actor, [step_text(step)]))
    return " > ".join(f"{actor}: {', '.join(texts)}" for actor, texts in groups)


def compact(value) -> str:
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(compact(v) for v in value[:4]) + (", ..." if len(value) > 4 else "") + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {compact(v)}" for k, v in list(value.items())[:3]) + "}"
    return str(value)


def outcome(data: dict) -> str:
    expected = data.get("expected") or {}
    runtime = expected.get("runtime") or {}
    oracle = expected.get("verified_by_oracle") or {}
    parts: list[str] = []
    gate_outcomes = runtime.get("gate_outcomes")
    if isinstance(gate_outcomes, dict) and gate_outcomes:
        parts.append("gates " + ", ".join(f"{k} {v}" for k, v in gate_outcomes.items()))
    elif isinstance(runtime.get("gates"), list) and runtime["gates"]:
        parts.append("gates " + ", ".join(runtime["gates"]))
    states = runtime.get("states")
    if isinstance(states, list) and len(states) >= 2:
        parts.append("ends " + " > ".join(states[-2:]))
    payments = runtime.get("payment_instructions")
    if isinstance(payments, int):
        parts.append(f"{payments} payment instruction{'s' if payments != 1 else ''}")
    findings = oracle.get("documentary_findings")
    if isinstance(findings, list) and findings:
        categories = sorted({str(f.get("category", "?")) for f in findings if isinstance(f, dict)})
        parts.append(f"{len(findings)} finding{'s' if len(findings) != 1 else ''} ({', '.join(categories)})")
    flags = oracle.get("sharia_flags")
    if isinstance(flags, list) and flags:
        parts.append(f"{len(flags)} Sharia flag{'s' if len(flags) != 1 else ''}")
    screening = oracle.get("screening")
    if isinstance(screening, dict) and screening.get("overall_outcome") not in (None, "clear"):
        parts.append(f"screening {screening['overall_outcome']}")
    hold = runtime.get("hold")
    if isinstance(hold, dict) and hold.get("placed"):
        parts.append("hold placed")
    if len(parts) < 2:
        scalars = [
            f"{k}={compact(v)}"
            for k, v in runtime.items()
            if k not in ("gates", "gate_outcomes", "states", "payment_instructions", "hold")
        ][:3]
        parts.extend(scalars)
    text = "; ".join(parts) if parts else "see the scenario file"
    return text if len(text) <= 260 else text[:257] + "..."


def pack_text(data: dict) -> str:
    pack = data.get("pack")
    if isinstance(pack, dict) and "from" in pack:
        return f"pack of {pack['from']}"
    return "own pack"


def variants_text(data: dict) -> str:
    variants = data.get("variants")
    if isinstance(variants, dict) and variants:
        return "; variants " + ", ".join(variants)
    return ""


def runner_coverage() -> dict[str, str]:
    result = subprocess.run(
        [sys.executable, "-m", "tfe2e", "dry-run", "--markdown"],
        cwd=E2E,
        capture_output=True,
        text=True,
        check=True,
    )
    coverage: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if not line.startswith("| ") or line.startswith("| ID") or line.startswith("|---"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split(" | ")]
        if len(cells) < 5:
            continue
        scenario_id, _tier, automation, needs, gaps = cells[:5]
        text = automation
        if needs != "none":
            text += f"; needs {needs}"
        if gaps != "none":
            text += f"; gaps: {gaps}"
        coverage[scenario_id] = text
    return coverage


def esc(text: str) -> str:
    return text.replace("|", "/")


def table(headers: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) for i in range(len(headers))]
    line = lambda cells: "| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cells)) + " |"
    return [line(headers), "|" + "|".join("-" * (w + 2) for w in widths) + "|"] + [line(r) for r in rows]


def build() -> str:
    scenarios = []
    for path in sorted(SCENARIOS.glob("*.yaml")):
        scenarios.append(yaml.safe_load(path.read_text(encoding="utf-8")))
    coverage = runner_coverage()
    critical = sum(1 for s in scenarios if s["tier"] == "critical")
    out: list[str] = [
        "---",
        "title: Scenario catalogue",
        "description: All 52 demo scenarios with tier, persona path, data trigger, expected outcome and runner coverage",
        "author: CS22 demo team",
        f"ms.date: {MS_DATE}",
        "ms.topic: reference",
        "---",
        "",
        "## Scope",
        "",
        f"The demo carries {len(scenarios)} scenarios, {critical} critical and {len(scenarios) - critical} best-effort. "
        "Critical scenarios are the ones the demo must show or prove. Best-effort scenarios are shown when time allows. "
        "A scenario is a prepared document pack (or a reuse of one) plus the personas' actions plus an expected outcome. "
        "The dataset oracle recomputes every expected discrepancy from the generated PDF text, so the outcome is a property of the data and never a scripted answer.",
        "",
        "This file is generated. Do not edit the tables by hand.",
        "",
        "* Source of the rows: `Demo/data/dataset/scenarios/*.yaml` (the ID links to the file)",
        "* Source of the coverage column: `python -m tfe2e dry-run --markdown`, the dry run of the end-to-end runner ([Run-Scenarios.ps1](../scripts/smoke/README.md))",
        "* Regenerate: `Demo/.build/e2e-venv/Scripts/python.exe Demo/docs/runbook/tools/generate_scenarios_doc.py`, check only with `--check`",
        "",
        "How to read the columns:",
        "",
        "* Persona path lists who acts, in order. `system` is the workflow acting alone. `runner` is the scenario runner applying a data or switch change that a person does not perform in the demo",
        "* Data trigger is the scenario title, which states what is in the documents or reference data, and whether the pack is its own or reused",
        "* Expected outcome is derived from the `expected` block: gates and decisions, final states, payment instructions, finding categories, screening and Sharia results",
        "* Runner coverage says what `Run-Scenarios.ps1` automates. `automated` means every assertion runs. `partial` and `partial proxy` name the assertions that are skipped with a reason code, never passed",
        "",
        "Related documents: [demo-day runbook](runbook/demo-day.md), [running the scenario runner](runbook/scenario-runner.md), [demo README](../README.md).",
        "",
    ]
    for family, heading in FAMILIES:
        members = sorted((s for s in scenarios if s["family"] == family), key=lambda s: natural(s["id"]))
        if not members:
            continue
        out += [f"## {heading} ({family})", ""]
        rows = []
        for s in members:
            rows.append(
                [
                    f"[{s['id']}](../data/dataset/scenarios/{s['id']}.yaml)",
                    s["tier"],
                    esc(persona_path(s["actions"])),
                    esc(s["title"] + variants_text(s) + f" ({pack_text(s)})"),
                    esc(outcome(s)),
                    esc(coverage.get(s["id"], "not in dry run")),
                ]
            )
        out += table(["ID", "Tier", "Persona path", "Data trigger", "Expected outcome", "Runner coverage"], rows)
        out.append("")
    covered = [v.split(";")[0] for v in coverage.values()]
    not_runnable = [k for k, v in sorted(coverage.items()) if v.split(";")[0] == "not-runnable"]
    unit_evidence = [k for k, v in sorted(coverage.items()) if v.split(";")[0].startswith("unit-test evidence")]
    out += [
        "## Coverage summary",
        "",
        f"* Automated by the runner: {sum(1 for c in covered if c == 'automated')}",
        f"* Automated with a partial proxy: {sum(1 for c in covered if c.startswith('automated (partial proxy)'))}",
        f"* Partial: {sum(1 for c in covered if c.startswith('partial'))}",
        f"* Not runnable from outside the estate: {len(not_runnable)}" + (f" ({', '.join(not_runnable)})" if not_runnable else ""),
        f"* Evidenced by the service's own unit tests instead of an estate run: {len(unit_evidence)}"
        + (f" ({', '.join(unit_evidence)}; the live refusal stays a recorded gap, so the best critical verdict is PASS_WITH_GAPS)" if unit_evidence else ""),
        "",
        "Reasons a check is skipped and what each reason code means: [Demo/tests/e2e/README.md](../tests/e2e/README.md).",
    ]
    return "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the file is out of date")
    args = parser.parse_args()
    text = build()
    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print("scenarios.md is out of date")
            return 1
        print("scenarios.md is up to date")
        return 0
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT} ({len(text.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
