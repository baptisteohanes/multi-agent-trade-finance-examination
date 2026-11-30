"""``sim-trade-finance`` - the trade-finance system of record of the simulated bank systems.

Schema ``tfs`` is owned here (interfaces section 10.1): letters of credit and amendments, Murabaha contracts and events, Sharia fee quotes, the approved-case view and the refusal
intake with its acknowledgement. Answers come from rows; the refusal intake verifies the G1 ``notice`` token and rebuilds the signer set from the ledger itself.
"""

__version__ = "0.1.0"
