"""Route registry of sim-trade-finance (interfaces section 4.3, prefix ``/tf/**``). Default deny: a route not listed here answers 403.

Console scope (plan Details section 9, project decision OQ9): trade finance is visible to the trade operations officer, the examiner (and team lead) and the auditor, read only; every other
persona sees nothing. The workbench enforces the role in its own API (``GET /api/console/tf/**``); set ``console_user_scope`` (environment ``TF_CONSOLE_USER_SCOPE``) to make this
service require the forwarded user token of an allowed persona as well.
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

ADAPTERS, WORKFLOW, WORKBENCH = "Svc.Adapters", "Svc.Workflow", "Svc.Workbench"
CONSOLE_ROLES = ("TradeOps.Officer", "Examiner", "ExamTeamLead", "Auditor.ReadOnly")


def build_registry(console_user_scope: bool = False) -> RouteRegistry:
    r = RouteRegistry("sim-trade-finance")                   # GET /healthz is the single public route
    # tool routes (caller: the adapter layer). The tools are keyed by the credit or contract the adapter resolved from the presentation.
    r.add("GET", "/tf/credits/{credit_ref}", token_type=APP, roles=[ADAPTERS])                    # get_credit_terms
    r.add("GET", "/tf/credits/{credit_ref}/contracts", token_type=APP, roles=[ADAPTERS])          # get_contract_terms
    r.add("GET", "/tf/contracts/{contract_id}/events", token_type=APP, roles=[ADAPTERS])          # get_transaction_events
    r.add("GET", "/tf/approved-cases/{ref}", token_type=APP, roles=[ADAPTERS])                    # get_approved_case
    r.add("POST", "/tf/fee-quotes", token_type=APP, roles=[ADAPTERS, WORKFLOW])                   # get_sharia_fees; the workflow binds G4 to the quote (and asks for a fresh one on a re-open)
    # approved-case record (caller: the workflow; nothing else writes tfs.approved_case)
    r.add("POST", "/tf/approved-cases", token_type=APP, roles=[WORKFLOW])
    # refusal intake (caller: the workflow)
    r.add("POST", "/tf/refusal-packages", token_type=APP, roles=[WORKFLOW])
    r.add("GET", "/tf/refusal-packages/{package_id}", token_type=APP, roles=[WORKFLOW])
    r.add("POST", "/tf/refusal-packages/{package_id}/issuance", token_type=APP, roles=[WORKFLOW])  # refusal_issuance_recorded
    r.add("GET", "/tf/console/**", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=CONSOLE_ROLES if console_user_scope else ())
    return r
