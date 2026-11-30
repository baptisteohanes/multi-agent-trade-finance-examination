"""approval-service: the only signer of approval tokens (interfaces section 7; ADR-005).

A package, not a framework: ``config`` (environment), ``routes`` (default-deny registry), ``signing`` (ES256 compact JWS through Key Vault), ``repository`` (SQL on schema ``apr``),
``service`` (rules: fresh authentication, role, gate, decision, segregation of duties, limit), ``app`` / ``main`` (FastAPI and production wiring).
"""
