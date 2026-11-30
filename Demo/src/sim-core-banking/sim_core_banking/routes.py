"""Route registry of sim-core-banking (interfaces section 4.3, prefixes ``/cbs/**`` and ``/aml/**``). Default deny: a route not listed here answers 403.

Console scope (plan Details section 9, project decision OQ9): holds and AML are for the Compliance officer and the Auditor (read only); every other persona, the relationship manager
included, sees nothing. The workbench enforces the role in its own API (``GET /api/console/cbs/**`` and ``/api/console/aml/**``); set ``console_user_scope``
(environment ``TF_CONSOLE_USER_SCOPE``) to make this service require the forwarded user token of an allowed persona as well.
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

ADAPTERS, WORKFLOW, WORKBENCH = "Svc.Adapters", "Svc.Workflow", "Svc.Workbench"
CONSOLE_ROLES = ("Compliance.Officer", "Auditor.ReadOnly")


def build_registry(console_user_scope: bool = False) -> RouteRegistry:
    r = RouteRegistry("sim-core-banking")                    # GET /healthz is the single public route
    forwarded = CONSOLE_ROLES if console_user_scope else ()
    r.add("POST", "/cbs/holds", token_type=APP, roles=[ADAPTERS, WORKFLOW])                      # place_hold (approved by workflow code; the workflow also places the fail-safe hold)
    r.add("GET", "/cbs/holds", token_type=APP, roles=[ADAPTERS, WORKFLOW])                       # ?presentation_ref=&status=
    r.add("GET", "/cbs/holds/{hold_id}", token_type=APP, roles=[ADAPTERS, WORKFLOW])
    r.add("POST", "/cbs/holds/{hold_id}/release", token_type=APP, roles=[WORKFLOW])              # the G3 token (audience hold-release) is in the body; no agent holds this role
    r.add("POST", "/aml/alerts", token_type=APP, roles=[ADAPTERS])                               # raise_aml_alert: write-only
    r.add("GET", "/cbs/console/**", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=forwarded)
    r.add("GET", "/aml/console/**", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=forwarded)
    return r
