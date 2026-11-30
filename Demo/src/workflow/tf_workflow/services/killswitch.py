"""Stop control: the workflow is the SINGLE WRITER of the kill switch (ADR-002; interfaces section 8).

Layers written here: layer 1 ``tf.agent_switch`` (checked before every agent step) and layer 2 the APIM named value ``tf-ks-<agent>`` (any value other than exactly ``running``
returns 403 at APIM). The workflow writes the named value through ARM with ``id-workflow`` under the custom role ``tf-killswitch-writer`` (namedValues read and write on the six
``tf-ks-*`` resources only): the call cannot PUT an API policy (403).

Write order (changed in an earlier revision: a named-value PUT returns 202 and completes asynchronously, a GET straight after can still show the old value):

* **stop**    (1) ``tf.agent_switch`` = stopped (effective at the next step) (2) PUT ``tf-ks-<agent>`` = ``stopped`` (3) GET every 5 s until it reads ``stopped``, at most 90 s
              (4) journal ``agent_stopped`` with ``confirmed: true``;
* **re-arm**  (1) PUT ``tf-ks-<agent>`` = ``running`` (2) poll until ``running`` (3) ``tf.agent_switch`` = running (4) journal ``agent_rearmed`` with ``confirmed: true``.

On timeout the route answers 504 ``KS_UNCONFIRMED``, journals the attempt with ``confirmed: false`` and leaves layer 1 as written: a stop stays effective through layer 1, a re-arm leaves
the agent stopped. Clocks and holds are not touched. Who may call (role, step-up, ``oid``) is decided by the route registry and the forwarded user token before this service runs.

Resilience (the APIM Developer SKU has short platform-upgrade outages, ARM answers 409 ``ManagementApiRequestFailed`` meanwhile): the named-value PUT is retried on 408/409/429/5xx and on transport
errors with a bounded exponential back-off (2, 4, 8, 16, 20 s ...) and the poll tolerates retryable read errors, all inside one 90 s budget per operation. **Fail closed**: when the gateway write
still fails after a stop, layer 1 stays stopped (a revert would leave a requested safety stop doing nothing), the route answers 502 ``KS_WRITE_FAILED`` with the split state in ``detail``, the journal
records ``confirmed: false`` with ``split: true`` and the agent list shows ``split: true``. A repeated stop or a re-arm (gateway first, idempotent) clears the split state.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any, Callable

from ..config import ARM_API_VERSION, ARM_SCOPE, AGENTS, WorkflowConfig
from .db import Db
from .events import SYSTEM_REF, EventRecorder


class ControlRefused(Exception):
    def __init__(self, status: int, code: str, detail: str = "", *, retryable: bool = False) -> None:
        super().__init__(code)
        self.status, self.code, self.detail, self.retryable = status, code, detail, retryable


# ARM answers worth another attempt: 408, 409 (``ManagementApiRequestFailed`` while the Developer SKU gateway is upgrading underneath), 429 and every 5xx. 4xx otherwise (401, 403, 404, 400) is a configuration
# fault that no retry cures.
_RETRYABLE_STATUS = frozenset({408, 409, 429})
_ERROR_CODE = re.compile(r"^[A-Za-z0-9_.-]{2,64}$")
# Prefix of ``tf.agent_switch.reason`` while layer 1 is stopped but the gateway value was not written or not confirmed (the split state); a later stop or re-arm rewrites the reason.
GATEWAY_UNCONFIRMED = "gateway not confirmed: "


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _arm_error_code(response: Any) -> str:
    try:
        body = response.json()
        code = ((body or {}).get("error") or {}).get("code") if isinstance(body, dict) else None
    except Exception:       # noqa: BLE001 - a non-JSON error body is simply unreadable
        return ""
    return code if isinstance(code, str) and _ERROR_CODE.match(code) else ""


class ApimNamedValues:
    """ARM calls for the six ``tf-ks-*`` named values. Management-plane token of the Function app's user-assigned identity."""

    def __init__(self, cfg: WorkflowConfig, token_provider: Callable[[], str], *, session: Any = None) -> None:
        if not (cfg.subscription_id and cfg.apim_name and cfg.apim_rg):
            raise ControlRefused(503, "KS_NOT_CONFIGURED", "TF_SUBSCRIPTION_ID, TF_APIM_NAME and TF_APIM_RG are required")
        self._base = (f"https://management.azure.com/subscriptions/{cfg.subscription_id}/resourceGroups/{cfg.apim_rg}"
                      f"/providers/Microsoft.ApiManagement/service/{cfg.apim_name}/namedValues/")
        self._token = token_provider
        self._session = session

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _url(self, agent: str) -> str:
        if agent not in AGENTS:
            raise ControlRefused(404, "UNKNOWN_AGENT")
        return f"{self._base}tf-ks-{agent}?api-version={ARM_API_VERSION}"

    def _call(self, code: str, method: str, agent: str, **kw: Any) -> Any:
        """One ARM call. A transport failure (connection reset, timeout) becomes a retryable ``ControlRefused`` like a 5xx."""
        url = self._url(agent)
        try:
            return getattr(self._http(), method)(url, headers={"Authorization": f"Bearer {self._token()}"}, **kw)
        except ControlRefused:
            raise
        except Exception as exc:        # noqa: BLE001 - requests.RequestException, a token failure is not retryable but is also never raw
            transport = type(exc).__module__.startswith("requests") or isinstance(exc, (ConnectionError, TimeoutError))
            raise ControlRefused(502, code, f"ARM call failed ({type(exc).__name__})", retryable=transport) from None

    @staticmethod
    def _refuse(code: str, r: Any) -> ControlRefused:
        arm = _arm_error_code(r)
        status = int(r.status_code)
        return ControlRefused(502, code, f"ARM answered {status}{f' {arm}' if arm else ''}", retryable=status in _RETRYABLE_STATUS or status >= 500)

    def put(self, agent: str, value: str) -> None:
        body = {"properties": {"displayName": f"tf-ks-{agent}", "value": value, "secret": False}}
        r = self._call("KS_WRITE_FAILED", "put", agent, json=body, timeout=30)
        if r.status_code not in (200, 201, 202):
            raise self._refuse("KS_WRITE_FAILED", r)

    def get(self, agent: str) -> str | None:
        r = self._call("KS_READ_FAILED", "get", agent, timeout=30)
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise self._refuse("KS_READ_FAILED", r)
        return str((r.json().get("properties") or {}).get("value"))


class KillSwitchService:
    #: first back-off delay and its cap, seconds (bounded exponential: 2, 4, 8, 16, 20, 20 ...); the whole operation still ends at ``timeout_seconds``
    BACKOFF_FIRST, BACKOFF_CAP = 2.0, 20.0

    def __init__(
        self, db: Db, events: EventRecorder, apim: Any, *, poll_seconds: float = 5.0, timeout_seconds: float = 90.0, clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep, monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._db, self._events, self._apim = db, events, apim
        self._poll, self._timeout = poll_seconds, timeout_seconds
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._sleep, self._monotonic = sleep, monotonic

    # ------------------------------------------------------------------ reads
    def list_agents(self) -> list[dict[str, Any]]:
        """Layer 1 per agent. ``split`` is true while layer 1 is stopped but the gateway value (layer 2) was not written or not confirmed by the last stop: the agent is stopped for the workflow only."""
        with self._db.tx() as cur:
            cur.execute("SELECT agent_name, enabled, changed_by, changed_at, reason FROM tf.agent_switch")
            rows = {r[0]: r for r in cur.fetchall()}
        out = []
        for agent in AGENTS:
            row = rows.get(agent)
            state = ("running" if row[1] else "stopped") if row else "stopped"
            reason = row[4] if row else "no switch row (treated as stopped)"
            out.append({"agent": agent, "state": state, "changed_by": row[2] if row else None,
                        "changed_at": str(row[3]) if row and row[3] is not None else None, "reason": reason,
                        "split": state == "stopped" and bool(reason) and str(reason).startswith(GATEWAY_UNCONFIRMED)})
        return out

    # ------------------------------------------------------------------ writes
    def stop(self, agent: str, *, actor_oid: str, actor_upn: str | None, reason: str = "") -> dict[str, Any]:
        """Stop order: layer 1, then the gateway value. **Fail closed**: when the gateway write fails or is unconfirmed layer 1 stays stopped (never silently reverted: a stop request is a safety action and
        a revert would leave the agent running everywhere). The split state is reported (HTTP 502 ``KS_WRITE_FAILED`` or 504 ``KS_UNCONFIRMED``, journal ``confirmed: false`` with ``split``, ``split: true`` in
        the agent list), the stop can be repeated once the gateway is reachable and a re-arm (gateway first, then layer 1) clears it."""
        self._check(agent)
        deadline = self._monotonic() + self._timeout
        note = reason or "stopped from the workbench"
        self._write_layer1(agent, enabled=False, oid=actor_oid, reason=note)
        try:
            self._put_retrying(agent, "stopped", deadline)
        except ControlRefused as exc:
            self._write_layer1(agent, enabled=False, oid=actor_oid, reason=f"{GATEWAY_UNCONFIRMED}{exc.code}; {note}")
            self._journal("agent_stopped", agent, actor_oid, actor_upn, False, split=True, error=exc.code)
            raise ControlRefused(exc.status, exc.code, f"layer 1 (workflow) is stopped but the gateway value tf-ks-{agent} was not written ({exc.detail}); the agent is stopped inside the workflow "
                                 "only. Stop again when the gateway is reachable, or re-arm to clear it.") from None
        confirmed = self._poll_until(agent, "stopped", deadline)
        if not confirmed:
            self._write_layer1(agent, enabled=False, oid=actor_oid, reason=f"{GATEWAY_UNCONFIRMED}KS_UNCONFIRMED; {note}")
        self._journal("agent_stopped", agent, actor_oid, actor_upn, confirmed, **({} if confirmed else {"split": True, "error": "KS_UNCONFIRMED"}))
        if not confirmed:
            raise ControlRefused(504, "KS_UNCONFIRMED", "layer 1 is stopped; the gateway value was not confirmed within the limit")
        return {"agent": agent, "state": "stopped", "confirmed": True}

    def rearm(self, agent: str, *, actor_oid: str, actor_upn: str | None, reason: str = "") -> dict[str, Any]:
        """Re-arm order: gateway first (idempotent, so it also clears a split state), then layer 1. Any failure leaves layer 1 stopped (fail closed)."""
        self._check(agent)
        deadline = self._monotonic() + self._timeout
        try:
            self._put_retrying(agent, "running", deadline)
        except ControlRefused as exc:
            self._journal("agent_rearmed", agent, actor_oid, actor_upn, False, error=exc.code)
            raise ControlRefused(exc.status, exc.code, f"the gateway value tf-ks-{agent} was not written ({exc.detail}); the agent stays stopped. Try again when the gateway is reachable.") from None
        confirmed = self._poll_until(agent, "running", deadline)
        if confirmed:
            self._write_layer1(agent, enabled=True, oid=actor_oid, reason=reason or "re-armed from the workbench")
        self._journal("agent_rearmed", agent, actor_oid, actor_upn, confirmed)
        if not confirmed:
            raise ControlRefused(504, "KS_UNCONFIRMED", "the gateway value was not confirmed within the limit; the agent stays stopped")
        return {"agent": agent, "state": "running", "confirmed": True}

    # ------------------------------------------------------------------ internals
    @staticmethod
    def _check(agent: str) -> None:
        if agent not in AGENTS:
            raise ControlRefused(404, "UNKNOWN_AGENT")

    def _put_retrying(self, agent: str, value: str, deadline: float) -> None:
        """PUT the named value; a retryable ARM answer (409 ``ManagementApiRequestFailed`` during a platform upgrade, 429, 5xx, a transport failure) is retried with a bounded exponential back-off
        while the operation's budget (``timeout_seconds`` from its start) allows another attempt. The last error is raised when the budget is used up or the error cannot be cured by waiting."""
        delay = self.BACKOFF_FIRST
        while True:
            try:
                self._apim.put(agent, value)
                return
            except ControlRefused as exc:
                if not exc.retryable or self._monotonic() + delay > deadline:
                    raise
            self._sleep(delay)
            delay = min(delay * 2, self.BACKOFF_CAP)

    def _poll_until(self, agent: str, wanted: str, operation_deadline: float | None = None) -> bool:
        # the confirmation always gets two poll intervals, even when retries used most of the budget
        now = self._monotonic()
        deadline = max(operation_deadline if operation_deadline is not None else now + self._timeout, now + 2 * self._poll)
        while True:
            try:
                if self._apim.get(agent) == wanted:
                    return True
            except ControlRefused as exc:
                if not exc.retryable:
                    raise                                  # a read that cannot work (403, 404 on the role) is a fault, not a wait
            if self._monotonic() + self._poll > deadline:
                return False
            self._sleep(self._poll)

    def _write_layer1(self, agent: str, *, enabled: bool, oid: str, reason: str) -> None:
        now = _stamp(self._clock())
        with self._db.tx() as cur:
            cur.execute("UPDATE tf.agent_switch SET enabled = ?, changed_by = ?, changed_at = ?, reason = ? WHERE agent_name = ?", (int(enabled), oid[:128], now, reason[:256], agent))
            if cur.rowcount == 0:
                cur.execute("INSERT INTO tf.agent_switch (agent_name, enabled, changed_by, changed_at, reason) VALUES (?, ?, ?, ?, ?)", (agent, int(enabled), oid[:128], now, reason[:256]))

    def _journal(self, event_type: str, agent: str, oid: str, upn: str | None, confirmed: bool, **extra: Any) -> None:
        with self._db.tx() as cur:
            self._events.record(cur, SYSTEM_REF, event_type, actor=oid, detail={"agent": agent, "confirmed": confirmed, "layer1": "tf.agent_switch", "layer2": f"tf-ks-{agent}", **extra})
