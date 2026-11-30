"""``mcp-tf-supervisor``: ``get_case_state``. Backend: the case-state module (``deterministic/casestate.py``) over narrow reads of the workflow and approval views, the banking
calendar, the step leases and the finding counts, plus docs-service for the number of pending field reviews (a service API, not a table read).

Neutral by construction (BR-16): see ``casestate.py``. The module reports no hold overlay, no screening or alert state and no person."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from tfdemo_common.calendar import CalendarCoverageError, ClockParams

from ..backends import BackendRefused, DocsClient
from ..data import CaseStateStore
from ..deterministic import casestate
from .base import ServerModule, ToolCall

SERVER = "mcp-tf-supervisor"


def build(*, store: CaseStateStore, docs: DocsClient, clock: Callable[[], datetime] | None = None) -> ServerModule:
    now = clock or (lambda: datetime.now(timezone.utc))

    def get_case_state(call: ToolCall) -> dict[str, Any]:
        ref = call.args["presentation_ref"]
        case = store.case(ref)
        if case is None:
            raise BackendRefused(404, "PRESENTATION_NOT_FOUND")
        place_row, holidays = store.calendar_rows(str(case["place"]))
        if place_row is None:
            raise BackendRefused(503, "CALENDAR_NOT_COVERED")
        try:
            result = casestate.build(
                case, store.gates(ref), casestate.calendar_for(place_row, holidays), ClockParams.from_settings(store.settings()), now(),
                store.steps(ref), store.finding_counts(ref), int(docs.review_status(ref)["fields_pending"]),
            )
        except CalendarCoverageError:
            raise BackendRefused(503, "CALENDAR_NOT_COVERED") from None
        return call.shape(result)

    return ServerModule(SERVER, {"get_case_state": get_case_state})
