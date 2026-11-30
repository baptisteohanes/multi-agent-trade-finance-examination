"""Route registry of approval-service (interfaces section 4.3, prefix ``/approvals/**``). Default deny: a route not listed here answers 403.

* ``POST /approvals/gates``: the workflow opens a gate with the evidence hash it computed;
* ``POST /approvals/sign``: the workbench's app token plus the user's own access token (``X-TF-User-Assertion``, validated here, step-up 300 s); the persona roles below are the
  union over the gates, the gate's own role is checked again in ``service.py``;
* ``GET /approvals/presentations/{ref}/**``: gate status for the workflow and the workbench;
* ``GET /approvals/jwks``: the ADR-005 alternative, registered only when ``TF_APPROVAL_JWKS`` is on.

No agent identity, no project identity and no ``Svc.Adapters`` or ``Svc.Apim`` caller is ever allowed here (they hold no approval).
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

WORKFLOW, WORKBENCH, BANK_SYSTEMS = "Svc.Workflow", "Svc.Workbench", "Svc.BankSystems"
GATE_ROLES = ("Examiner", "ShariaBoard", "Compliance.Officer", "SecondApprover")      # union of the gate roles (G1, G2 and HSA, G3, G4)
STEP_UP_SECONDS = 300


def build_registry(jwks_enabled: bool = False) -> RouteRegistry:
    r = RouteRegistry("approval-service")                         # GET /healthz is the single public route
    r.add("POST", "/approvals/gates", token_type=APP, roles=[WORKFLOW])
    r.add("POST", "/approvals/sign", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=GATE_ROLES, step_up_seconds=STEP_UP_SECONDS)
    r.add("GET", "/approvals/presentations/{ref}/**", token_type=APP, roles=[WORKFLOW, WORKBENCH])
    if jwks_enabled:
        r.add("GET", "/approvals/jwks", token_type=APP, roles=[WORKFLOW, BANK_SYSTEMS])
    return r
