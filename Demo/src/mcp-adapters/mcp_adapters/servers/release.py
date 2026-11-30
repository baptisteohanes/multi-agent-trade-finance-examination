"""``mcp-tf-release``: ``get_approved_case``, ``get_sharia_fees``. Backend: ``sim-trade-finance`` (gates from the verified ledger tokens, hold status from core banking, fee quote
from the active fee rules). The release agent reads the hold status as a precondition field only."""

from __future__ import annotations

from typing import Any

from ..backends import TradeFinanceClient
from .base import ServerModule, ToolCall

SERVER = "mcp-tf-release"


def build(tf: TradeFinanceClient) -> ServerModule:
    def get_approved_case(call: ToolCall) -> dict[str, Any]:
        return call.shape(tf.approved_case(call.args["presentation_ref"]))

    def get_sharia_fees(call: ToolCall) -> dict[str, Any]:
        return call.shape(tf.fee_quote(call.args["presentation_ref"], call.args["settlement_ref"]))

    return ServerModule(SERVER, {"get_approved_case": get_approved_case, "get_sharia_fees": get_sharia_fees})
