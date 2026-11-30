"""The tool contract, read from the build output (``Demo/src/agents/build/out``): ``tool-catalogue.json`` and ``openapi/<server>.openapi.json``.

The Dockerfile copies those two paths into ``/app/contract`` so the image carries exactly the contract the agents and API Management were built from. Nothing here
is hand-written: route list, agent per server, input and output schemas all come from the generated files, so a regenerated pack cannot drift from the code
unnoticed (the contract tests compare both ways).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


class ContractError(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolContract:
    name: str
    server: str                      # mcp-tf-extraction
    agent: str                       # tf-extraction: the x-tf-agent value API Management sets
    prefix: str                      # /mcp-tf-extraction
    read_write: str
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]
    approval: str                    # never | always (server level, from the catalogue)

    @property
    def path(self) -> str:
        return f"{self.prefix}/{self.name}"


@dataclass(frozen=True)
class Contract:
    version: str
    tools: Mapping[str, ToolContract]            # key: "<server>/<tool>"

    @classmethod
    def load(cls, directory: str | os.PathLike[str] | None = None) -> "Contract":
        base = Path(directory or os.environ.get("TF_CONTRACT_DIR", "/app/contract"))
        try:
            catalogue = json.loads((base / "tool-catalogue.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ContractError(f"tool-catalogue.json not found in {base}") from None
        tools: dict[str, ToolContract] = {}
        for server in catalogue["servers"]:
            for tool in server["tools"]:
                key = f"{server['server']}/{tool['name']}"
                tools[key] = ToolContract(
                    name=tool["name"], server=server["server"], agent=server["agent"], prefix=server["adapters_route_prefix"], read_write=tool.get("read_write", ""),
                    input_schema=tool["input_schema"], output_schema=tool["output_schema"], approval=server.get("approval", "never"),
                )
        if not tools:
            raise ContractError("the tool catalogue lists no tools")
        return cls(str(catalogue["catalogue_version"]), tools)

    def by_path(self, path: str) -> ToolContract | None:
        return next((t for t in self.tools.values() if t.path == path), None)

    def servers(self) -> list[str]:
        return sorted({t.server for t in self.tools.values()})
