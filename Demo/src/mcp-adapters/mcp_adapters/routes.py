"""Route registry of mcp-adapters (interfaces section 4.3): ``POST /mcp-tf-<server>/{operationId}`` for every tool of the catalogue, caller ``Svc.Apim`` only.

Every one of the 21 routes is registered from the first build, so the auth matrix (T1) covers the whole surface. All eight server modules are built; a tool whose module were
missing would answer 501 ``TOOL_NOT_IMPLEMENTED`` after the authentication and agent checks (it never returns a made-up result).
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

from .contract import Contract

APIM = "Svc.Apim"


def build_registry(contract: Contract) -> RouteRegistry:
    r = RouteRegistry("mcp-adapters")                        # GET /healthz is the single public route
    for tool in sorted(contract.tools.values(), key=lambda t: t.path):
        r.add("POST", tool.path, token_type=APP, roles=[APIM])
    return r
