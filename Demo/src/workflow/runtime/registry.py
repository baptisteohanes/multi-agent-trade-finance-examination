"""Agent registry of the runtime, loaded from ``runtime/schemas/registry.json`` (generated from the manifest by ``build/sync_agent_assets.py``).

Names: the Foundry agent and the ``x-tf-agent`` header use the pack name (``tf-extraction``); the kill switch (``tf.agent_switch``, ``tf-ks-<agent>``) uses the short name
(``extraction``). Both come from this one table.

Model settings (reasoning effort, output-token cap) are part of the deployed agent definition (``deploy_agents.py`` writes them). The Agent Service was seen NOT to apply the definition's
``max_output_tokens`` (SC-10), so the step runner also sends the cap with every Responses call (``TF_AGENT_SEND_MAX_OUTPUT_TOKENS``, default on, on for the GPT-5.1 deployment; off only while the
caps are being re-measured). The caps are the A25 values measured on GPT-5.1 (restored by A34). The
runtime reads the cap here to do that, to bound the stream's volume (whether or not the cap is sent), to record it with the usage of every step
 and to flag a step whose output reached the cap.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

SCHEMAS = Path(__file__).resolve().parent / "schemas"


@dataclass(frozen=True)
class AgentProfile:
    name: str                       # tf-extraction
    short: str                      # extraction
    registry_id: str
    deployment: str
    model: str
    model_version: str
    reasoning_effort: str
    max_output_tokens: int
    instructions_sha256: str
    output_schema_sha256: str
    mcp_servers: tuple[str, ...]
    tools: tuple[str, ...]

    def output_schema(self) -> dict[str, Any]:
        """The strict ``text.format`` object; the JSON Schema itself is under ``["schema"]``."""
        return json.loads((SCHEMAS / f"{self.name}.output.schema.json").read_text(encoding="utf-8"))


class AgentRegistry:
    def __init__(self, agents: Mapping[str, AgentProfile]) -> None:
        self._by_name = dict(agents)
        self._by_short = {a.short: a for a in agents.values()}

    @classmethod
    def load(cls, path: Path | None = None) -> "AgentRegistry":
        raw = json.loads((path or SCHEMAS / "registry.json").read_text(encoding="utf-8"))
        agents = {
            name: AgentProfile(name, a["short"], a["registry_id"], a["deployment"], a["model"], a["model_version"], a["reasoning_effort"], int(a["max_output_tokens"]),
                               a["instructions_sha256"], a["output_schema_sha256"], tuple(a["mcp_servers"]), tuple(a["tools"]))
            for name, a in raw["agents"].items()
        }
        return cls(agents)

    def get(self, name_or_short: str) -> AgentProfile:
        try:
            return self._by_name.get(name_or_short) or self._by_short[name_or_short]
        except KeyError:
            raise KeyError(f"unknown agent {name_or_short!r}") from None

    def names(self) -> list[str]:
        return sorted(self._by_name)

    def shorts(self) -> list[str]:
        return sorted(self._by_short)

    def agents_on(self, deployment: str) -> list[str]:
        """Pack names of every agent that calls the same model deployment (they share its token-per-minute quota)."""
        return sorted(a.name for a in self._by_name.values() if a.deployment == deployment)
