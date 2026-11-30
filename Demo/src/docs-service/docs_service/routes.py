"""Route registry of docs-service (interfaces section 4.3, prefix ``/docs/**``). Default deny: a route not listed here answers 403.

The router in ``app.py`` implements exactly these routes. Every route is registered together with its handler, so a path that nothing implements stays denied.
"""

from __future__ import annotations

from tfdemo_common.routes import APP, RouteRegistry

WORKBENCH, WORKFLOW, ADAPTERS = "Svc.Workbench", "Svc.Workflow", "Svc.Adapters"
EXAMINER = "Examiner"


def build_registry() -> RouteRegistry:
    r = RouteRegistry("docs-service")                      # GET /healthz is the single public route
    r.add("POST", "/docs/presentations/{ref}/files", token_type=APP, roles=[WORKBENCH])
    r.add("POST", "/docs/presentations/{ref}/analyse", token_type=APP, roles=[WORKFLOW])
    # Specific routes win over the prefix rule, so Workbench is listed again where the prefix rule `/docs/presentations/{ref}/**` would have admitted it.
    r.add("GET", "/docs/presentations/{ref}/documents", token_type=APP, roles=[ADAPTERS, WORKBENCH])
    r.add("PUT", "/docs/presentations/{ref}/extraction", token_type=APP, roles=[ADAPTERS])
    r.add("GET", "/docs/documents/{document_id}/layout", token_type=APP, roles=[ADAPTERS])
    # new inside the existing prefix and for an allowed caller (interfaces 0): the post-check and the clock-independent scan status
    r.add("GET", "/docs/presentations/{ref}/field-rules", token_type=APP, roles=[WORKFLOW])
    r.add("GET", "/docs/presentations/{ref}/extraction-saved", token_type=APP, roles=[WORKFLOW])
    r.add("GET", "/docs/scan/status", token_type=APP, roles=[WORKFLOW, WORKBENCH])
    # per-field review, the review gate, the examination read and the page images of the review screen
    r.add("PUT", "/docs/fields/{field_id}/review", token_type=APP, roles=[WORKBENCH], forwarded_user_roles=[EXAMINER])        # the reviewer is the forwarded Examiner token
    r.add("GET", "/docs/presentations/{ref}/review-status", token_type=APP, roles=[WORKFLOW, ADAPTERS, WORKBENCH])           # the gate; the adapters count pending reviews for get_case_state
    r.add("GET", "/docs/presentations/{ref}/fields", token_type=APP, roles=[ADAPTERS])                                      # get_extracted_fields: reviewed fields only
    r.add("GET", "/docs/presentations/{ref}/review-fields", token_type=APP, roles=[WORKBENCH])                              # review screen: all fields with box, confidence, status
    r.add("GET", "/docs/documents/{document_id}/pages/{page}/image", token_type=APP, roles=[WORKBENCH])
    r.add("GET", "/docs/documents/{document_id}/pages/{page}/boxes", token_type=APP, roles=[WORKBENCH])
    return r
