"""Route registry of sim-payment-hub (interfaces section 4.3, prefix ``/pay/**``). Default deny: a route not listed here answers 403.

Console scope (plan Details section 9, project decision OQ9): the payment hub and its exception list are visible to payments operations and the auditor, read only; every other persona sees
nothing. The workbench enforces the role in its own API (``GET /api/console/pay/**``, ``GET /api/payments/exceptions``); set ``console_user_scope`` (environment
``TF_CONSOLE_USER_SCOPE``) to make this service require the forwarded user token of an allowed persona as well. Manual release always needs the forwarded ``PaymentsOps`` user.
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

ADAPTERS, WORKFLOW, WORKBENCH = "Svc.Adapters", "Svc.Workflow", "Svc.Workbench"
CONSOLE_ROLES = ("PaymentsOps", "Auditor.ReadOnly")
MANUAL_RELEASE_ROLES = ("PaymentsOps",)


def build_registry(console_user_scope: bool = False) -> RouteRegistry:
    r = RouteRegistry("sim-payment-hub")                     # GET /healthz is the single public route
    forwarded = CONSOLE_ROLES if console_user_scope else ()
    r.add("POST", "/pay/instructions", token_type=APP, roles=[ADAPTERS])                                   # submit_payment_instruction (approved by workflow code in the agent run)
    r.add("GET", "/pay/instructions/{instruction_id}", token_type=APP, roles=[ADAPTERS, WORKFLOW])
    r.add("GET", "/pay/presentations/{ref}", token_type=APP, roles=[ADAPTERS, WORKFLOW])
    r.add("GET", "/pay/presentations/{ref}/intent", token_type=APP, roles=[ADAPTERS, WORKFLOW])             # the payment as the hub fills it and the G4 evidence hash (new inside the prefix)
    r.add("GET", "/pay/exceptions", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=forwarded)
    r.add("POST", "/pay/instructions/{instruction_id}/manual-release", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=MANUAL_RELEASE_ROLES)
    r.add("GET", "/pay/console/**", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=forwarded)
    return r
