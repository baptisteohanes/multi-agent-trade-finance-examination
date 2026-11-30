"""``mcp-tf-screening``: ``read_reference_data``, ``classify_goods``, ``submit_screening``. Backend: ``sim-screening`` (the generated tool contracts are its bodies and answers).

The adapters pass the arguments through and shape the answer to the output schema. The engine, thresholds and rules are the simulator's data: nothing here decides a match."""

from __future__ import annotations

from typing import Any

from ..backends import ScreeningClient
from .base import ServerModule, ToolCall

SERVER = "mcp-tf-screening"


def build(scr: ScreeningClient) -> ServerModule:
    def read_reference_data(call: ToolCall) -> dict[str, Any]:
        return call.shape(scr.reference(call.args["dataset"], call.args["key"]))

    def classify_goods(call: ToolCall) -> dict[str, Any]:
        return call.shape(scr.classify(dict(call.args)))

    def submit_screening(call: ToolCall) -> dict[str, Any]:
        return call.shape(scr.submit(dict(call.args)))

    return ServerModule(SERVER, {"read_reference_data": read_reference_data, "classify_goods": classify_goods, "submit_screening": submit_screening})
