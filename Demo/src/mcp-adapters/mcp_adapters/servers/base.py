"""Server modules: one per MCP server, each a table ``tool name -> handler``. ``build_modules`` (``__init__.py``) builds all eight; the route registry, guards, validation,
deadline and response checking are generic (``app.py``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ..contract import ToolContract
from ..lease import Lease


def conform(schema: Mapping[str, Any], value: Any) -> Any:
    """Keep only what the generated output schema names. A backend that answers more than the contract (extra keys of a simulator) cannot leak them through a tool, and a ``null``
    where the contract says string becomes ``""``. A missing required key is NOT invented: the answer then fails the output check (``OUTPUT_CONTRACT``)."""
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    if isinstance(value, Mapping) and "object" in kinds:
        props = schema.get("properties", {})
        return {k: conform(props[k], v) for k, v in value.items() if k in props}
    if isinstance(value, list) and "array" in kinds:
        return [conform(schema.get("items", {}), x) for x in value]
    if value is None and "string" in kinds and "null" not in kinds:
        return ""
    return value


@dataclass(frozen=True)
class ToolCall:
    contract: ToolContract
    args: Mapping[str, Any]
    lease: Lease

    def shape(self, result: Any) -> Any:
        """``result`` restricted to the output schema of this tool."""
        return conform(self.contract.output_schema, result)


class ToolArgumentError(Exception):
    """A handler refused an argument the JSON schema cannot express (for example a number list carried as a string). ``app.py`` answers 422 ``INVALID_ARGUMENTS`` with ``path`` and
    ``rule`` (never the value), the same body as a schema violation, so the agent can fix the call."""

    def __init__(self, path: str, rule: str) -> None:
        super().__init__(f"{path} {rule}")
        self.path = path
        self.rule = rule


ToolHandler = Callable[[ToolCall], dict[str, Any]]


@dataclass
class ServerModule:
    server: str                                  # mcp-tf-extraction
    handlers: dict[str, ToolHandler] = field(default_factory=dict)