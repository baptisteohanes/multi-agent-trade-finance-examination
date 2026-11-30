"""Route registry of sim-screening (interfaces section 4.3, prefix ``/scr/**``). Default deny: a route not listed here answers 403.

Console scope (plan Details section 9, project decision OQ9): ``GET /scr/console/**`` is read-only and meant for the Auditor only. The workbench enforces the persona role in its own
API (``GET /api/console/scr/**``); set ``console_user_scope`` (environment ``TF_CONSOLE_USER_SCOPE``) to make this service require the forwarded user token of an allowed persona as
well, so the role scope is enforced a second time here.
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

ADAPTERS, WORKFLOW, WORKBENCH, BANK_SYSTEMS = "Svc.Adapters", "Svc.Workflow", "Svc.Workbench", "Svc.BankSystems"
CONSOLE_ROLES = ("Auditor.ReadOnly",)          # RelationshipManager and every other persona: none
ADMIN_ROLES = ("Compliance.Officer",)


def build_registry(console_user_scope: bool = False) -> RouteRegistry:
    r = RouteRegistry("sim-screening")                       # GET /healthz is the single public route
    r.add("POST", "/scr/runs", token_type=APP, roles=[ADAPTERS])                       # submit_screening
    r.add("GET", "/scr/reference/{dataset}", token_type=APP, roles=[ADAPTERS])         # read_reference_data (?key=)
    r.add("POST", "/scr/goods/classify", token_type=APP, roles=[ADAPTERS])             # classify_goods
    r.add("GET", "/scr/goods/{ref}", token_type=APP, roles=[ADAPTERS])                 # get_goods_classification (read by the Sharia server)
    r.add("POST", "/scr/rescreen", token_type=APP, roles=[WORKFLOW, BANK_SYSTEMS])     # list change (workflow) and final payment message (payment hub)
    r.add("POST", "/scr/admin/list-entries", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=ADMIN_ROLES, step_up_seconds=300)   # SC-8, synthetic lists only
    r.add("GET", "/scr/console/**", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=CONSOLE_ROLES if console_user_scope else ())
    return r
