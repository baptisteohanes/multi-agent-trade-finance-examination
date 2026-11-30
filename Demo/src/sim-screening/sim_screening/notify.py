"""List-change notice to the workflow (interfaces section 4.3: ``POST /api/screening/list-changed``, caller ``Svc.BankSystems``).

The notice carries the list name, the new version and the entry reference only. The workflow then re-screens every open presentation (``moment = list_change``) through
``POST /scr/rescreen``. A notice that cannot be delivered does not undo the list change (the version is committed); the admin response says so.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Protocol

from tfdemo_common.redact import log_event

_LOG = logging.getLogger("tfdemo.screening.notify")


class ListNotifier(Protocol):
    def list_changed(self, *, publisher: str, version_no: str, entry_ref: str, changed_at: str) -> bool:
        """True when the workflow accepted the notice."""


class WorkflowNotifier:
    def __init__(self, base_url: str | None, headers: Callable[[], dict[str, str]] | None, *, session: Any = None, timeout_seconds: float = 5.0) -> None:
        self._base = (base_url or "").rstrip("/")
        self._headers = headers
        self._session = session
        self._timeout = timeout_seconds

    def list_changed(self, *, publisher: str, version_no: str, entry_ref: str, changed_at: str) -> bool:
        if not self._base or self._headers is None:
            log_event(_LOG, logging.WARNING, "list_change_not_notified", reason="TF_URL_WORKFLOW is not configured")
            return False
        try:
            if self._session is None:
                import requests

                self._session = requests.Session()
            response = self._session.post(f"{self._base}/api/screening/list-changed", json={"publisher": publisher, "version_no": version_no, "entry_ref": entry_ref, "changed_at": changed_at},
                                          headers=self._headers(), timeout=self._timeout)
            ok = 200 <= response.status_code < 300
        except Exception as exc:  # network and token errors: the list change stays committed
            log_event(_LOG, logging.WARNING, "list_change_notice_failed", error=type(exc).__name__)
            return False
        log_event(_LOG, logging.INFO if ok else logging.WARNING, "list_change_notice", status=response.status_code)
        return ok
