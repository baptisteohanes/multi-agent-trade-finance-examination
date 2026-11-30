"""``sim-core-banking`` - holds, the hold-release API and AML case management of the simulated bank systems.

Schemas ``cbs`` and ``aml`` are owned here (interfaces section 10.1). Every decision comes from rows and from verified signed approval tokens: a hold exists only for a screening run
that matched, a release needs a valid G3 ``hold-release`` token whose signer set is rebuilt here from the ledger, and an AML alert is accepted only when the run it names
supports it.
"""

__version__ = "0.1.0"
