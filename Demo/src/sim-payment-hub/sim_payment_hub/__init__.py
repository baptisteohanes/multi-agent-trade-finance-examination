"""``sim-payment-hub`` - the payment hub of the simulated bank systems.

Schema ``pay`` is owned here (interfaces section 10.1). The hub is the last control before money moves and it does not trust its callers: it verifies the ``payment`` (G4) token and the
other gate tokens itself, rebuilds the signer set from the ledger of verified tokens, applies the limit with the shared synthetic FX table, requires a valid G2 for a
Murabaha, checks the fee quote, the beneficiary and the open holds, re-screens the final message, fills amount, currency and value date server-side and records every refusal as an
exception item.
"""

__version__ = "0.1.0"
