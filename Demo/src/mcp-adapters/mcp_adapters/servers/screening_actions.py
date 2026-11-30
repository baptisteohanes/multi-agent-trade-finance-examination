"""``mcp-tf-screening-actions``: ``place_hold``, ``raise_aml_alert``. Backend: ``sim-core-banking`` (``require_approval: always``: the workflow's deny-by-default
``approval_policies`` approve the call in the agent run before it reaches this layer).

The simulator checks the call against the stored screening run itself (a hold only for a completed run of the same presentation that matched; an alert only when the run's data
supports it), takes amount and currency from the run, derives the severity and starts the clocks: the adapter forwards the arguments and nothing else."""

from __future__ import annotations

from typing import Any

from ..backends import CoreBankingClient
from .base import ServerModule, ToolCall

SERVER = "mcp-tf-screening-actions"


def build(cbs: CoreBankingClient) -> ServerModule:
    def place_hold(call: ToolCall) -> dict[str, Any]:
        return call.shape(cbs.place_hold(dict(call.args)))

    def raise_aml_alert(call: ToolCall) -> dict[str, Any]:
        return call.shape(cbs.raise_alert(dict(call.args)))

    return ServerModule(SERVER, {"place_hold": place_hold, "raise_aml_alert": raise_aml_alert})
