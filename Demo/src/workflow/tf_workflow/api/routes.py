"""Route registry of the workflow HTTP API (interfaces section 4.3, rows ``workflow``). Default deny: a method and path not listed here answers 403 after authentication.

Routes: start, status, the agent list, stop and re-arm (skeleton slice) and, with the state machine, the event route (``POST /api/presentations/{ref}/events/{event}``), the finding decision
route (forwarded ``Examiner``) and the screening list-change notice (``Svc.BankSystems``).

``/api/healthz`` is handled before authentication by the HTTP adapter (it is the Easy Auth excluded path of the Function app) and touches nothing. The Durable built-in
``/runtime/webhooks/durabletask/**`` routes are not in the registry and Easy Auth admits no identity to them: no caller exists.
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

WORKBENCH = "Svc.Workbench"
BANK_SYSTEMS = "Svc.BankSystems"
STOP_ROLES = ["ModelOwner", "HeadTradeOps"]
REARM_ROLES = ["HeadTradeOps"]
FINDING_ROLES = ["Examiner"]
RESUME_ROLES = ["HeadTradeOps", "ExamTeamLead"]          # who may ask for a manual-queue step to run again (step-up required)
HEALTH = "/api/healthz"


def build_registry() -> RouteRegistry:
    r = RouteRegistry("workflow", with_health=False)
    r.add("POST", "/api/presentations", token_type=APP, roles=[WORKBENCH])
    r.add("GET", "/api/presentations/{ref}/status", token_type=APP, roles=[WORKBENCH])
    r.add("POST", "/api/presentations/{ref}/events/{event}", token_type=APP, roles=[WORKBENCH])
    r.add("POST", "/api/presentations/{ref}/findings/{findingId}/decision", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=FINDING_ROLES)
    r.add("POST", "/api/presentations/{ref}/manual-resume", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=RESUME_ROLES, step_up_seconds=300)
    r.add("POST", "/api/screening/list-changed", token_type=APP, roles=[BANK_SYSTEMS])
    r.add("GET", "/api/agents", token_type=APP, roles=[WORKBENCH])
    r.add("POST", "/api/agents/{agent}/stop", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=STOP_ROLES, step_up_seconds=300)
    r.add("POST", "/api/agents/{agent}/rearm", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=REARM_ROLES, step_up_seconds=300)
    return r
