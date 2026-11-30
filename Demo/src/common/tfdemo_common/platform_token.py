"""Platform-token acquisition for service-to-service calls (interfaces sections 3 and 14).

Every service-to-service call carries an Entra token for the platform resource (scope ``TF_PLATFORM_SCOPE`` = ``<App ID URI>/.default``).
The identity is the app's user-assigned managed identity; ``AZURE_CLIENT_ID`` must be set (a user-assigned token request without a
client id fails). The token is never logged and never stored beyond this object's in-memory cache.
"""

from __future__ import annotations

import time
from typing import Any, Callable

USER_ASSERTION_HEADER = "X-TF-User-Assertion"


class PlatformTokenProvider:
    def __init__(
        self,
        scope: str,
        *,
        client_id: str | None = None,
        credential: Any = None,
        clock: Callable[[], float] = time.time,
        refresh_margin_seconds: int = 300,
    ) -> None:
        if not scope.endswith("/.default"):
            raise ValueError("scope must be '<App ID URI>/.default'")
        self._scope = scope
        self._client_id = client_id
        self._credential = credential
        self._clock = clock
        self._margin = refresh_margin_seconds
        self._token: str | None = None
        self._expires_on = 0.0

    def _cred(self) -> Any:
        if self._credential is None:
            from .sql import build_credential

            self._credential = build_credential(self._client_id)
        return self._credential

    def get_token(self) -> str:
        now = self._clock()
        if self._token is None or now >= self._expires_on - self._margin:
            access = self._cred().get_token(self._scope)
            self._token = access.token
            self._expires_on = float(access.expires_on)
        return self._token

    def headers(self, user_assertion: str | None = None) -> dict[str, str]:
        """Request headers: the app token in ``Authorization`` and, where an action needs the human's identity behind the call (interfaces section 4.2),
        the user's own access token, unchanged, in ``X-TF-User-Assertion``."""
        headers = {"Authorization": f"Bearer {self.get_token()}"}
        if user_assertion:
            headers[USER_ASSERTION_HEADER] = user_assertion
        return headers
