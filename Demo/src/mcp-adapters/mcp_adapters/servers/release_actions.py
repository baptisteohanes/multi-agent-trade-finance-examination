"""``mcp-tf-release-actions``: ``submit_payment_instruction``. Backend: ``sim-payment-hub`` (``require_approval: always``; the workflow approves the call only with the G4
token when the amount needs one).

The hub fills amount, currency, beneficiary, value date and token itself and refuses with a reason code (``status: refused``, a normal answer with a recorded exception item);
the adapter forwards the arguments the agent may set and nothing else."""

from __future__ import annotations

from typing import Any

from ..backends import PaymentClient
from .base import ServerModule, ToolCall

SERVER = "mcp-tf-release-actions"


def build(pay: PaymentClient) -> ServerModule:
    def submit_payment_instruction(call: ToolCall) -> dict[str, Any]:
        return call.shape(pay.submit(dict(call.args)))

    return ServerModule(SERVER, {"submit_payment_instruction": submit_payment_instruction})
