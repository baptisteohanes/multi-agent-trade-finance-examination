"""``mcp-tf-extraction``: ``get_presentation_documents``, ``get_layout_result`` and ``save_extraction_result``. Backend: docs-service (interfaces 9)."""

from __future__ import annotations

import math
import re
from typing import Any

from ..backends import DocsClient
from .base import ServerModule, ToolArgumentError, ToolCall

SERVER = "mcp-tf-extraction"

_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


def parse_bbox(value: Any, path: str) -> list[float]:
    """The tool contract carries a field's box as ONE string ``"x1 y1 x2 y2"`` (the Foundry MCP import drops arrays of numbers, HP-1 diagnosis). docs-service takes ``list[float]``:
    this turns the string back. An empty (or blank) string is no box (``[]``, allowed when ``present`` is false or the layout has none). Otherwise exactly four finite decimal
    numbers separated by spaces (commas between them are tolerated); anything else is a ``ToolArgumentError`` naming ``path`` (never the value). The ordering rule
    (``x1 <= x2``, ``y1 <= y2``) stays in docs-service (``BAD_BBOX`` validation error)."""
    if not isinstance(value, str):
        raise ToolArgumentError(path, "type")
    tokens = [t for t in re.split(r"[\s,]+", value.strip()) if t]
    if not tokens:
        return []
    if len(tokens) != 4:
        raise ToolArgumentError(path, "count")
    numbers: list[float] = []
    for token in tokens:
        if not _NUMBER.fullmatch(token):
            raise ToolArgumentError(path, "number")
        number = float(token)
        if not math.isfinite(number):
            raise ToolArgumentError(path, "finite")
        numbers.append(number)
    return numbers


def build(docs: DocsClient) -> ServerModule:
    def get_presentation_documents(call: ToolCall) -> dict[str, Any]:
        return docs.documents(call.args["presentation_ref"])

    def get_layout_result(call: ToolCall) -> dict[str, Any]:
        a = call.args
        return docs.layout(a["presentation_ref"], a["document_id"], a["page_from"], a["page_to"])

    def save_extraction_result(call: ToolCall) -> dict[str, Any]:
        a = dict(call.args)
        ref = a.pop("presentation_ref")
        # every field's box arrives as a string and goes to docs-service as list[float]; a bad one is refused here (422) before any backend call
        a["fields"] = [{**f, "bbox": parse_bbox(f.get("bbox", ""), f"fields/{i}/bbox")} for i, f in enumerate(a.get("fields") or [])]
        # The step and the agent version come from the lease the workflow wrote, never from the model's arguments. The agent writes its own slot only.
        body = {**a, "step_id": call.lease.step_id, "agent_version": call.lease.agent_version, "run_id": None}
        return docs.save_extraction(ref, body)

    return ServerModule(SERVER, {"get_presentation_documents": get_presentation_documents, "get_layout_result": get_layout_result, "save_extraction_result": save_extraction_result})
