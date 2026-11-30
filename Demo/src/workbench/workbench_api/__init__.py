"""Workbench API of the CS22 demo: in-code Entra token validation, a default-deny route registry, role projections, forwarded user tokens, and the built SPA.

Every human step and every read-only view of the demo goes through this app. It holds no APIM role and no Key Vault role; it reads case tables with a read-only SQL
user and sends every decision to ``approval-service`` or ``workflow`` with the user's own token (interfaces sections 4.2, 7.2 and 8).
"""

__version__ = "0.1.0"
