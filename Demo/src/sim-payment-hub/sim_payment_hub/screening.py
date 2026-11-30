"""Client of sim-screening for the final re-screen of the payment message (``POST /scr/rescreen``, caller role ``Svc.BankSystems``; interfaces section 4.3).

The hub sends the parties of the message it built itself (beneficiary, beneficiary bank, applicant: from the verified records) and never forwards names from the caller's request.
Anything other than a completed run is not a pass: a pending run, an HTTP error or an unreachable engine all raise :class:`ScreeningUnavailable`.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol


class ScreeningUnavailable(Exception):
    pass


class FinalScreening(Protocol):
    def rescreen(self, *, presentation_ref: str, run_id: str, parties: list[dict[str, Any]]) -> Mapping[str, Any]:
        """The ``/scr/rescreen`` answer (status, overall_outcome, results); raises :class:`ScreeningUnavailable` when the engine did not complete a run."""


class HttpFinalScreening:
    def __init__(self, base_url: str, headers: Callable[[], dict[str, str]], *, session: Any = None, timeout_seconds: float = 30.0) -> None:
        self._base = base_url.rstrip("/")
        self._headers = headers
        self._session = session
        self._timeout = timeout_seconds

    def rescreen(self, *, presentation_ref: str, run_id: str, parties: list[dict[str, Any]]) -> Mapping[str, Any]:
        try:
            if self._session is None:
                import requests

                self._session = requests.Session()
            response = self._session.post(f"{self._base}/scr/rescreen", json={"presentation_ref": presentation_ref, "moment": "final", "run_id": run_id, "subjects": {"parties": parties}},
                                          headers=self._headers(), timeout=self._timeout)
        except Exception as exc:                                          # network and token errors
            raise ScreeningUnavailable(type(exc).__name__) from None
        if response.status_code != 200:
            raise ScreeningUnavailable(f"HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise ScreeningUnavailable("not JSON") from None
