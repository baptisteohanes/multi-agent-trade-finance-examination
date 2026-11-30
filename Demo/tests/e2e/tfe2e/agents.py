"""``tfe2e agents-status``: read the six agent switches through the workbench and, on request, re-arm one.

Why: a stop that fails half way (the APIM Developer SKU upgrade of run 20261128T014056Z answered ARM 409 after the workflow had written layer 1) used to leave an agent stopped inside the workflow
while the gateway said ``running``, and nothing told the operator. The workflow now keeps layer 1 stopped on purpose (fail closed) and reports it (``split: true``); this command shows it and
re-arms with the documented route (``POST /api/agents/{agent}/rearm``: the gateway value first, then layer 1, step-up sign-in, HeadTradeOps only).

Personas: the status is read as ``modelowner`` (the Model Owner may list the agents); a re-arm is signed in as ``headops`` (only the head of trade operations may re-arm). The command touches no
presentation, no seed and no Azure resource of its own: it is the same two workbench routes the Agents page uses.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .api import ApiResult, WorkbenchApi
from .util import redact

AGENT_NAMES = ("extraction", "examination", "sharia", "screening", "release", "supervisor")
STATUS_PERSONA = "modelowner"
REARM_PERSONA = "headops"
DEFAULT_REASON = "re-armed with tfe2e agents-status"


def normalise_agent(name: str | None) -> str | None:
    """``examination`` or ``tf-examination`` (any case) -> ``examination``; ``None`` when it is not one of the six agents."""
    short = str(name or "").strip().lower()
    short = short[3:] if short.startswith("tf-") else short
    return short if short in AGENT_NAMES else None


def personas_for(rearm: str | None) -> list[str]:
    """The personas to sign in: the status reader, plus the head of trade operations when an agent is re-armed."""
    return sorted({STATUS_PERSONA, *([REARM_PERSONA] if rearm else [])})


def read_agents(api: WorkbenchApi) -> tuple[ApiResult, list[dict[str, Any]]]:
    r = api.agents(STATUS_PERSONA)
    rows = r.data.get("agents") if r.ok and isinstance(r.data, dict) else None
    return r, [x for x in rows if isinstance(x, dict)] if isinstance(rows, list) else []


def _state(row: Mapping[str, Any]) -> str:
    return str(row.get("state") or "unknown")


def format_agents(rows: list[dict[str, Any]]) -> list[str]:
    """One line per agent: the workflow switch (layer 1), the split flag, when and why it last changed. The gateway value (layer 2) is not exposed by the API: ``split`` is how a stop that could not
    write or confirm it shows."""
    lines = [f"{'agent':<12} {'layer 1':<8} {'split':<6} {'changed (UTC)':<26} reason"]
    for r in rows:
        split = "YES" if r.get("split") else ("no" if "split" in r else "?")
        lines.append(f"{str(r.get('agent', '?')):<12} {_state(r):<8} {split:<6} {str(r.get('changed_at') or '-'):<26.26} {redact(str(r.get('reason') or ''))[:90]}")
    return lines


def attention(rows: list[dict[str, Any]]) -> list[str]:
    out = []
    for r in rows:
        if r.get("split"):
            out.append(f"ATTENTION {r.get('agent')}: stopped in the workflow (layer 1) but the gateway value was not written or not confirmed (split state). "
                       f"Re-arm it: tfe2e agents-status --rearm {r.get('agent')}")
        elif _state(r) != "running":
            out.append(f"NOTE {r.get('agent')}: stopped (layer 1). It stays stopped until the head of trade operations re-arms it: tfe2e agents-status --rearm {r.get('agent')}")
    return out


def run_agents_status(api: WorkbenchApi, *, rearm: str | None = None, reason: str | None = None, out: Callable[[str], Any] = print) -> int:
    """Exit codes: 0 the status was read (and, with ``rearm``, the agent is running again); 1 a workbench call failed or the agent is still stopped; 2 an unknown agent name."""
    target = None
    if rearm is not None:
        target = normalise_agent(rearm)
        if target is None:
            out(f"agents-status: unknown agent '{redact(str(rearm))[:40]}' (known: {', '.join(AGENT_NAMES)})")
            return 2
    r, rows = read_agents(api)
    if not r.ok:
        out(f"agents-status: GET /api/agents answered HTTP {r.status} {r.code or ''}".rstrip())
        return 1
    for line in format_agents(rows):
        out(line)
    for line in attention(rows):
        out(line)
    if target is None:
        return 0
    current = next((x for x in rows if x.get("agent") == target), None)
    if current is not None and _state(current) == "running" and not current.get("split"):
        out(f"agents-status: {target} is already running (layer 1) and not split: nothing to re-arm")
        return 0
    out(f"agents-status: re-arming {target} as {REARM_PERSONA} (step-up sign-in; the workflow writes the gateway value first, then layer 1) ...")
    a = api.rearm_agent(REARM_PERSONA, target, reason or DEFAULT_REASON)
    detail = a.data.get("detail") if isinstance(a.data, dict) and isinstance(a.data.get("detail"), str) else ""
    out(f"agents-status: re-arm answered HTTP {a.status} {a.code or ''} {redact(detail)[:200]}".rstrip())
    r2, rows2 = read_agents(api)
    if not r2.ok:
        out(f"agents-status: the status could not be read back: HTTP {r2.status} {r2.code or ''}".rstrip())
        return 1
    for line in format_agents(rows2):
        out(line)
    after = next((x for x in rows2 if x.get("agent") == target), None)
    done = after is not None and _state(after) == "running" and not after.get("split")
    out(f"agents-status: {target} is {'running again' if done else 'STILL STOPPED: check the platform (APIM health), then repeat the command'}")
    return 0 if done else 1
