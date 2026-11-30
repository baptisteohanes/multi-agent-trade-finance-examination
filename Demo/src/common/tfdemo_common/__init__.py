"""Shared library of the CS22 trade-finance demo services (Python package ``tfdemo_common``).

Modules
-------
``auth`` / ``routes`` / ``asgi``  fail-closed token validation, default-deny route registry, ASGI adapter
``approval``                     approval-token verification, signer-set rebuild, SoD helpers, per-system nonce stores (S3, S4)
``calendar``                     banking calendar, clock plan, catch-up, pre-checks (Details section 5)
``fx``                           fixed synthetic FX table and the G4 limit conversion
``tipping_off``                  multilingual tipping-off filter and the neutral RM status (S9)
``journal``                      hash-chained journal writer and verifier
``redact``                       redacting structured logger (S10)
``sql`` / ``sqlscript``          pyodbc + Entra-token connections, ``GO``-batch splitter
``platform_token``               platform-token acquisition for service-to-service calls
``appsettings``                  ``dir.app_setting`` loader
``config``                       environment loader (no secrets)

The library holds no service-specific logic and no secret. Heavy dependencies (pyodbc, azure-identity, azure-keyvault-keys)
are imported lazily so the pure logic imports and tests run anywhere.
"""

__version__ = "0.1.0"
