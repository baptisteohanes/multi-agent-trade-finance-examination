"""Route registry of the workbench (interfaces section 4.3, rows ``workbench``). Default deny: a method and path that is not listed here answers 403.

The table below is data: ``build_registry`` turns it into the ``tfdemo_common`` registry that the middleware enforces, and the tests (and the implementation) read it to generate the auth
matrix: unauthenticated 401, wrong role 403, and the step-up routes 403 ``STALE_AUTH`` with an old ``auth_time``. Every route is a user route; the workbench has no app route besides
the anonymous ``GET /healthz``. The static SPA files and ``/config.json`` are served outside this registry by the gateway in ``gateway.py`` (they carry no data and no secret).

Two routes are additions inside the existing ``/api`` prefix for roles that section 4.3 already admits (section 0, change procedure): ``GET /api/system/status`` (any persona: the
malware-signature date label and nothing else) and the page-image read of the field review (``Examiner``, the role of the field-review routes of the same section).
"""

from __future__ import annotations

from dataclasses import dataclass

from tfdemo_common.routes import USER, RouteRegistry

from . import roles as R


@dataclass(frozen=True)
class RouteSpec:
    method: str
    path: str
    roles: tuple[str, ...]
    step_up_seconds: int | None = None


_SIGN = {"G1": R.EXAMINER, "G2": R.SHARIA, "HSA": R.SHARIA, "G3": R.COMPLIANCE, "G4": R.APPROVER2}

ROUTES: tuple[RouteSpec, ...] = (
    RouteSpec("GET", "/api/me", R.ALL_PERSONAS),
    RouteSpec("GET", "/api/notices", R.ALL_PERSONAS),
    RouteSpec("GET", "/api/system/status", R.ALL_PERSONAS),
    # trade operations officer
    RouteSpec("POST", "/api/presentations", (R.TRADEOPS,)),
    RouteSpec("POST", "/api/presentations/{ref}/documents", (R.TRADEOPS,)),
    RouteSpec("POST", "/api/presentations/{ref}/submit", (R.TRADEOPS,)),                # "Submit for examination": raises intake_complete (the workflow waits for it at RECEIVED)
    RouteSpec("POST", "/api/presentations/{ref}/refusal-issuance", (R.TRADEOPS,)),
    RouteSpec("POST", "/api/presentations/{ref}/manual-handoff", (R.TRADEOPS,)),
    # case reads: every persona, the response is a role projection (the relationship manager gets the neutral status only)
    RouteSpec("GET", "/api/presentations", R.ALL_PERSONAS),
    RouteSpec("GET", "/api/presentations/{ref}", R.ALL_PERSONAS),
    # field review and examination
    RouteSpec("GET", "/api/presentations/{ref}/fields", (R.EXAMINER,)),
    RouteSpec("GET", "/api/presentations/{ref}/documents/{document_id}/pages/{page}/image", (R.EXAMINER,)),
    RouteSpec("GET", "/api/presentations/{ref}/documents/{document_id}/pages/{page}/boxes", (R.EXAMINER,)),
    RouteSpec("PUT", "/api/presentations/{ref}/fields/{field_id}/review", (R.EXAMINER,)),
    RouteSpec("POST", "/api/presentations/{ref}/fields-review-complete", (R.EXAMINER,)),
    RouteSpec("PUT", "/api/presentations/{ref}/findings/{finding_id}", (R.EXAMINER,)),
    # gate signing: one literal route per gate so the allow-list is the gate's own role; an unknown gate name is not registered (403)
    *(RouteSpec("POST", f"/api/presentations/{{ref}}/gates/{gate}/sign", (role,), 300) for gate, role in _SIGN.items()),
    # deadline queue, KPI, escalations
    RouteSpec("GET", "/api/queue", (R.TEAM_LEAD, R.HEAD)),
    RouteSpec("POST", "/api/presentations/{ref}/manual-resume", (R.TEAM_LEAD, R.HEAD), 300),      # run the failed step of a manual-queue case again (step-up; the workflow checks role and step-up again)
    RouteSpec("GET", "/api/kpi", (R.TEAM_LEAD, R.HEAD)),
    RouteSpec("GET", "/api/escalations", (R.TEAM_LEAD, R.HEAD)),
    # agent switches
    RouteSpec("GET", "/api/agents", (R.MODEL_OWNER, R.HEAD)),
    RouteSpec("POST", "/api/agents/{agent}/stop", (R.MODEL_OWNER, R.HEAD), 300),
    RouteSpec("POST", "/api/agents/{agent}/rearm", (R.HEAD,), 300),
    # auditor: read only
    RouteSpec("GET", "/api/replay/{ref}", (R.AUDITOR,)),
    RouteSpec("GET", "/api/exports/{ref}", (R.AUDITOR,)),
    # role-scoped read-only bank-systems console (Details section 9)
    RouteSpec("GET", "/api/console/tf/**", R.CONSOLE_ROLES["tf"]),
    RouteSpec("GET", "/api/console/cbs/**", R.CONSOLE_ROLES["cbs"]),
    RouteSpec("GET", "/api/console/aml/**", R.CONSOLE_ROLES["aml"]),
    RouteSpec("GET", "/api/console/pay/**", R.CONSOLE_ROLES["pay"]),
    RouteSpec("GET", "/api/console/scr/**", R.CONSOLE_ROLES["scr"]),
    # payments operations
    RouteSpec("GET", "/api/payments/exceptions", (R.PAYMENTS,)),
    RouteSpec("GET", "/api/payments/approved-cases", (R.PAYMENTS,)),
    RouteSpec("POST", "/api/payments/{instruction_id}/manual-release", (R.PAYMENTS,)),
    # screening list administration (SC-8, synthetic lists only)
    RouteSpec("POST", "/api/admin/screening-lists/{list_name}/entries", (R.COMPLIANCE,), 300),
)


def build_registry() -> RouteRegistry:
    registry = RouteRegistry("workbench")                      # GET /healthz is the single public route
    for spec in ROUTES:
        registry.add(spec.method, spec.path, token_type=USER, roles=spec.roles, step_up_seconds=spec.step_up_seconds)
    return registry


def route_table() -> list[dict[str, object]]:
    """Machine-readable listing (imports this module to generate the auth-matrix test T1)."""
    return build_registry().export()
