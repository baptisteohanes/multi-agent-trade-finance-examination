"""SKELETON-ONLY client that runs INSIDE the estate (a Container Apps job created and deleted by the walking-skeleton harness). Never part of the product.

Why it exists: three things of Gate GS cannot be done from the operator machine, because the data planes are private (ADR-006) and the services accept only app tokens of
named identities (Easy Auth `allowedApplications`, interfaces section 5):

  * register one presentation the way the workbench would (upload the documents to docs-service, start the workflow): the workbench is not built at the skeleton, so this
    stands in for it by using the workbench identity `id-workbench` (the only caller the Easy Auth lists admit). The registration is labelled `skeleton-client` in every record;
  * set the kill switch the way the workflow does (`tf-ks-extraction` through ARM, as `id-workflow` with the custom writer role) and prove what that identity is NOT allowed to do;
  * read back counts (documents, pages, tokens, events) from SQL with the job identity (SQL administrator, through the private endpoint), and give calendar coverage to the skeleton
    database (the seed that normally does it does not exist yet; one fixed, idempotent UPDATE of `dir.calendar_place`, nothing else is ever written to SQL).

The job image is the ops-runner image (Python 3.12, ODBC 18, `requests`, `azure-identity`, `ops_runner`, `tfdemo_common`). The harness starts it with `--run-id <guid> --plan-b64 <base64 JSON>`.
Plan = {"config": {...non-secret URLs and IDs...}, "ops": [{"op": "...", "params": {...}}], "files": [{declared_type, filename, b64}]}.
Output: one JSON line per op `{"ops":"step","runId":...,"mode":"<op>","status":"ok"|"failed","counts":{...},"detail":{...}}` and a final `{"ops":"result",...}` line, the same envelope as the
ops-runner, so `Get-OpsRunnerLogLines` and `ConvertFrom-OpsLogLines` read it. Lines carry statuses, counts and identifiers only: no token, no password, no document text, and every line passes
`redact` again.

Safety rules in this file: SQL writes = the one UPDATE in `op_seed_calendar`; ARM writes = the kill-switch named value `tf-ks-extraction` by the writer identity, and the two denied-by-design
PUTs, which carry an `If-Match` that can never match so that even a wrongly granted role cannot change anything (HTTP 412 instead of a change).
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping

_SECRET = re.compile(r"(eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{12,}|(?i:[?&;]sig=)[^&\s\"']{6,})")
ARM = "https://management.azure.com"
ARM_SCOPE = "https://management.azure.com/.default"
KV_SCOPE = "https://vault.azure.net/.default"
APIM_API = "2024-05-01"
APIM_MCP_API = "2025-09-01-preview"
OK_STATES = ("EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "CLEARED", "RELEASED", "REFUSED", "SEALED")
RETRY_STATUSES = (-1, 429, 502, 503, 504)
BOGUS_ETAG = '"skeleton-no-such-etag"'
KS_NAMED_VALUE = "tf-ks-extraction"
EMPTY_POLICY = "<policies><inbound><base /></inbound><backend><base /></backend><outbound><base /></outbound><on-error><base /></on-error></policies>"


def redact(text: str) -> str:
    return _SECRET.sub("[redacted]", text)


def emit(obj: Mapping[str, Any]) -> None:
    print(redact(json.dumps(obj, separators=(",", ":"), default=str)), flush=True)


# ---------------------------------------------------------------------------------------------------------------------------------------
# HTTP and tokens (injectable)
# ---------------------------------------------------------------------------------------------------------------------------------------
def http(method: str, url: str, headers: Mapping[str, str] | None = None, body: bytes | None = None, timeout: float = 60.0) -> tuple[int, bytes]:
    """One request, no redirects followed beyond urllib's default, never raises: a transport failure is status -1 with the exception type name as the body."""
    req = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - https URLs from the harness config
            return int(r.status), r.read()
    except urllib.error.HTTPError as exc:
        try:
            return int(exc.code), exc.read() or b""
        except Exception:  # noqa: BLE001
            return int(exc.code), b""
    except Exception as exc:  # noqa: BLE001
        return -1, type(exc).__name__.encode()


class Tokens:
    """Access tokens by (identity client ID, scope), held in memory only. `factory(client_id)` returns an object with `get_token(scope)` (azure-identity)."""

    def __init__(self, factory: Callable[[str], Any] | None = None, clock: Callable[[], float] = time.time) -> None:
        self._factory = factory or self._managed_identity
        self._cache: dict[tuple[str, str], tuple[str, float]] = {}
        self._clock = clock

    @staticmethod
    def _managed_identity(client_id: str) -> Any:
        from azure.identity import ManagedIdentityCredential

        return ManagedIdentityCredential(client_id=client_id)

    def get(self, client_id: str, scope: str) -> str:
        key = (client_id, scope)
        hit = self._cache.get(key)
        if hit and hit[1] - 300 > self._clock():
            return hit[0]
        tok = self._factory(client_id).get_token(scope)
        self._cache[key] = (str(tok.token), float(tok.expires_on))
        return str(tok.token)


class Env:
    """Everything an op needs; every field is replaceable in tests."""

    def __init__(self, cfg: Mapping[str, Any], run_id: str, *, send: Callable[..., tuple[int, bytes]] = http, tokens: Tokens | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic, now: Callable[[], dt.datetime] | None = None,
                 sql: Callable[[], Any] | None = None) -> None:
        self.cfg = dict(cfg)
        self.run_id = run_id
        self.send = send
        self.tokens = tokens or Tokens()
        self.sleep = sleep
        self.clock = clock
        self.now = now or (lambda: dt.datetime.now(dt.timezone.utc))
        self._sql = sql

    def identity(self, name: str) -> str:
        cid = (self.cfg.get("identities") or {}).get(name)
        if not cid:
            raise ValueError(f"identity '{name}' is not configured")
        return str(cid)

    def bearer(self, identity: str, scope: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.tokens.get(self.identity(identity), scope)}"}

    def platform_scope(self) -> str:
        scope = str(self.cfg.get("platformScope", ""))
        if not scope.endswith("/.default"):
            raise ValueError("platformScope must be '<App ID URI>/.default'")
        return scope

    def sql_connection(self) -> Any:
        if self._sql is not None:
            return self._sql()
        from ops_runner.context import Context, Settings  # in the ops-runner image: /app is on PYTHONPATH

        return Context(Settings.from_env(), self.run_id).sql_connection(max_wait_seconds=150.0)


def _json_body(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:
        return None


def _utc_iso(now: dt.datetime) -> str:
    return now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ---------------------------------------------------------------------------------------------------------------------------------------
# ops
# ---------------------------------------------------------------------------------------------------------------------------------------
def op_seed_calendar(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Skeleton only: the calendar of Dubai gets coverage (run date minus 45 days to plus 120 days, a margin over the 30/90 rule) when it has none or less. No other SQL write exists."""
    run_date = dt.date.fromisoformat(str(p["runDate"]))
    want_from, want_to = run_date - dt.timedelta(days=45), run_date + dt.timedelta(days=120)
    conn = env.sql_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT coverage_from, coverage_to FROM dir.calendar_place WHERE place = N'Dubai'")
        row = cur.fetchone()
        if row is None:
            return "failed", {"reason": "place Dubai is missing: the schema mode has not run"}, {}
        have_from, have_to = (_as_date(row[0]), _as_date(row[1]))
        if have_from and have_to and have_from <= want_from and have_to >= want_to:
            return "ok", {"updated": False, "coverageFrom": have_from.isoformat(), "coverageTo": have_to.isoformat()}, {"updated": 0}
        new_from = min(d for d in (want_from, have_from) if d)
        new_to = max(d for d in (want_to, have_to) if d)
        cur.execute("UPDATE dir.calendar_place SET coverage_from = ?, coverage_to = ? WHERE place = N'Dubai'", (new_from.isoformat(), new_to.isoformat()))
        try:
            conn.commit()
        except Exception:  # noqa: BLE001 - autocommit connection
            pass
        return "ok", {"updated": True, "coverageFrom": new_from.isoformat(), "coverageTo": new_to.isoformat(), "label": "skeleton-only calendar coverage (seed not built)"}, {"updated": 1}
    finally:
        _close(conn)


def _as_date(value: Any) -> dt.date | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value)[:10])


def _close(conn: Any) -> None:
    try:
        conn.close()
    except Exception:  # noqa: BLE001
        pass


def op_authmatrix(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Cases = [{name, identity: none|workbench|workflow|..., method, url, expect: [statuses]}]. A response whose status is in `expect` passes (T1)."""
    rows = []
    for c in p.get("cases", []):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if c.get("identity", "none") != "none":
            headers.update(env.bearer(str(c["identity"]), env.platform_scope()))
        body = b"{}" if str(c["method"]).upper() in ("POST", "PUT", "PATCH") else None
        status, _ = env.send(str(c["method"]).upper(), str(c["url"]), headers, body, 60.0)
        expect = [int(x) for x in c.get("expect", [])]
        rows.append({"name": c["name"], "identity": c.get("identity", "none"), "status": status, "expect": expect, "ok": status in expect})
    failed = [r["name"] for r in rows if not r["ok"]]
    return ("failed" if failed else "ok"), {"cases": rows, "failed": failed}, {"cases": len(rows), "failed": len(failed)}


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def op_t4(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """T4: a verifier identity (id-workflow holds the public-key reader role only) cannot sign: HTTP 403 from Key Vault through the private endpoint. The public key read is recorded (expected 200)."""
    key_id = str(env.cfg["signingKeyId"])
    if not re.match(r"^https://[a-z0-9-]+\.vault\.azure\.net/keys/[A-Za-z0-9-]+(/[0-9a-f]+)?$", key_id):
        raise ValueError("signingKeyId is not a Key Vault key identifier")
    h = {**env.bearer("workflow", KV_SCOPE), "Content-Type": "application/json"}
    digest = hashlib.sha256(b"skeleton-t4").digest()
    sign_status, _ = env.send("POST", f"{key_id}/sign?api-version=7.4", h, json.dumps({"alg": "ES256", "value": _b64u(digest)}).encode(), 60.0)
    read_status, _ = env.send("GET", f"{key_id}?api-version=7.4", h, None, 60.0)
    ok = sign_status == 403
    return ("ok" if ok else "failed"), {"signAsVerifier": sign_status, "expectedSign": 403, "publicKeyRead": read_status, "publicKeyReadExpected": 200}, {"signStatus": sign_status}


def op_t5(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """T5: neither the workbench identity nor the workflow writer may PUT an API policy (403), the workbench may not touch the kill-switch value, and the writer may not touch another named
    value (its role is scoped to the six tf-ks-* values). Every PUT carries an If-Match that cannot match: a wrongly granted role would answer 412 and change nothing."""
    apim = str(env.cfg["apimId"])
    if not re.match(r"^/subscriptions/[0-9a-f-]{36}/resourceGroups/[A-Za-z0-9._()-]+/providers/Microsoft.ApiManagement/service/[A-Za-z0-9-]+$", apim):
        raise ValueError("apimId is not an API Management resource ID")
    policy = json.dumps({"properties": {"format": "rawxml", "value": EMPTY_POLICY}}).encode()
    named = json.dumps({"properties": {"displayName": KS_NAMED_VALUE, "value": "running", "secret": False}}).encode()
    other = json.dumps({"properties": {"displayName": "tf-tenant-id", "value": "x", "secret": False}}).encode()
    cases = [
        ("workbench-put-api-policy", "workbench", f"{ARM}{apim}/apis/mcp-tf-extraction/policies/policy?api-version={APIM_MCP_API}", policy),
        ("workflow-put-api-policy", "workflow", f"{ARM}{apim}/apis/mcp-tf-extraction/policies/policy?api-version={APIM_MCP_API}", policy),
        ("workbench-put-killswitch-value", "workbench", f"{ARM}{apim}/namedValues/{KS_NAMED_VALUE}?api-version={APIM_API}", named),
        ("workflow-put-other-named-value", "workflow", f"{ARM}{apim}/namedValues/tf-tenant-id?api-version={APIM_API}", other),
    ]
    rows = []
    for name, identity, url, body in cases:
        status, _ = env.send("PUT", url, {**env.bearer(identity, ARM_SCOPE), "Content-Type": "application/json", "If-Match": BOGUS_ETAG}, body, 60.0)
        rows.append({"name": name, "identity": identity, "status": status, "expected": 403, "ok": status == 403})
    failed = [r["name"] for r in rows if not r["ok"]]
    return ("failed" if failed else "ok"), {"cases": rows, "failed": failed}, {"cases": len(rows), "failed": len(failed)}


def op_ks(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Kill switch as the writer: read the value; with `value` (running|stopped) write it with the writer identity and poll until it reads back (PUT is asynchronous, G0 D22: 5 s, 90 s)."""
    apim = str(env.cfg["apimId"])
    url = f"{ARM}{apim}/namedValues/{KS_NAMED_VALUE}?api-version={APIM_API}"
    h = {**env.bearer("workflow", ARM_SCOPE), "Content-Type": "application/json"}

    def read() -> tuple[int, str | None]:
        st, raw = env.send("GET", url, h, None, 60.0)
        body = _json_body(raw) if st == 200 else None
        return st, (str((body or {}).get("properties", {}).get("value")) if isinstance(body, dict) else None)

    read_status, before = read()
    detail: dict[str, Any] = {"readStatus": read_status, "before": before}
    want = p.get("value")
    if want is None:
        return ("ok" if read_status == 200 else "failed"), detail, {}
    if want not in ("running", "stopped"):
        raise ValueError("value must be running or stopped")
    body = json.dumps({"properties": {"displayName": KS_NAMED_VALUE, "value": want, "secret": False}}).encode()
    put_status, _ = env.send("PUT", url, {**h, "If-Match": "*"}, body, 60.0)
    detail["putStatus"] = put_status
    if put_status not in (200, 201, 202):
        return "failed", detail, {}
    t0 = env.clock()
    now_value: str | None = None
    while env.clock() - t0 <= float(p.get("timeoutSec", 90)):
        env.sleep(float(p.get("pollSec", 5)))
        _, now_value = read()
        if now_value == want:
            detail.update({"after": now_value, "confirmedSec": round(env.clock() - t0, 1)})
            return "ok", detail, {"confirmedSec": int(env.clock() - t0)}
    detail["after"] = now_value
    return "failed", {**detail, "reason": f"the value did not read back as {want} within the time limit"}, {}


def op_register(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Stand-in for the workbench: upload the documents to docs-service (raw PDF, Content-Type application/pdf), then start the workflow (`POST /api/presentations`), then raise `intake_complete` (`POST /api/presentations/{ref}/events/intake_complete`, no body, 202) as the workbench does (DEV-050)."""
    ref = str(p["presentationRef"])
    docs_url, wf_url = str(env.cfg["docsUrl"]).rstrip("/"), str(env.cfg["workflowUrl"]).rstrip("/")
    scope = env.platform_scope()
    t0 = env.now()
    detail: dict[str, Any] = {"presentationRef": ref, "t0Utc": _utc_iso(t0), "uploads": [], "actor": "skeleton-client (identity id-workbench; stand-in for the unbuilt workbench)"}

    def call(method: str, url: str, ctype: str, body: bytes) -> tuple[int, bytes, int, int]:
        started = env.clock()
        attempts = 0
        while True:
            attempts += 1
            status, raw = env.send(method, url, {**env.bearer("workbench", scope), "Content-Type": ctype, "Accept": "application/json"}, body, 240.0)
            if status not in RETRY_STATUSES or attempts >= 4:
                return status, raw, attempts, int((env.clock() - started) * 1000)
            env.sleep(15.0)

    for f in p["files"]:
        data = base64.b64decode(f["b64"])
        qs = f"declared_type={f['declaredType']}&language_hint=en"
        status, raw, attempts, ms = call("POST", f"{docs_url}/docs/presentations/{ref}/files?{qs}", "application/pdf", data)
        body = _json_body(raw) if isinstance(raw, bytes) else None
        detail["uploads"].append({"declaredType": f["declaredType"], "status": status, "attempts": attempts, "ms": ms, "sha256": hashlib.sha256(data).hexdigest()[:16],
                                  "error": (body or {}).get("error") if isinstance(body, dict) else None})
        if status not in (200, 201):
            return "failed", detail, {"uploaded": len([u for u in detail["uploads"] if u["status"] in (200, 201)])}
    start = {"presentation_ref": ref, "credit_ref": str(p["creditRef"]), "presentation_date": str(p["presentationDate"]), "amount": str(p["amount"]), "currency": str(p["currency"]),
             "place": "Dubai", "scenario_id": "GS-HP1"}
    status, raw, attempts, ms = call("POST", f"{wf_url}/api/presentations", "application/json", json.dumps(start).encode())
    body = _json_body(raw)
    detail["start"] = {"status": status, "attempts": attempts, "ms": ms, "state": (body or {}).get("state") if isinstance(body, dict) else None,
                       "error": (body or {}).get("error") if isinstance(body, dict) else None, "detail": ((body or {}).get("detail") if isinstance(body, dict) else None)}
    ok = status in (200, 201)
    counts = {"uploaded": len(p["files"]), "startStatus": status}
    if ok:
        # DEV-050: the orchestration waits at RECEIVED for intake_complete (the workbench raises it when TradeOps submits, app.py `workflow_event(ref, "intake_complete", {})`). Same caller identity, no body, expect 202
        # (409 NOT_AWAITING_INTAKE and 422 are failures: the presentation would never leave RECEIVED).
        i_status, i_raw, i_attempts, i_ms = call("POST", f"{wf_url}/api/presentations/{ref}/events/intake_complete", "application/json", b"")
        i_body = _json_body(i_raw)
        detail["intake"] = {"status": i_status, "attempts": i_attempts, "ms": i_ms, "error": (i_body or {}).get("error") if isinstance(i_body, dict) else None}
        counts["intakeStatus"] = i_status
        ok = i_status == 202
    detail["t1Utc"] = _utc_iso(env.now())
    return ("ok" if ok else "failed"), detail, counts


def op_poll(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Poll `GET /api/presentations/{ref}/status` every 10 s until the state is EXTRACTED (or later), the manual-queue overlay appears, or the time limit passes.

    GS-04 (HP-1) keeps this contract: the manual-queue overlay is a failure. GS-05 is a TIMING check and passes `acceptNeedsHuman: true` (an earlier revision/221, DEV-072): `needs_human` is a designed outcome of the
    extraction step (the orchestration enters the manual queue and still records EXTRACTED), so the overlay is recorded (`needsHuman: true`) and the poll goes on until the state is EXTRACTED or later. It is still a
    failure when the state does not follow within `needsHumanGraceSec` (default 60 s) of the overlay.
    """
    ref = str(p["presentationRef"])
    accept_needs_human = bool(p.get("acceptNeedsHuman", False))
    grace = float(p.get("needsHumanGraceSec", 60))
    url = f"{str(env.cfg['workflowUrl']).rstrip('/')}/api/presentations/{ref}/status"
    t0 = env.clock()
    transitions: list[dict[str, Any]] = []
    last: dict[str, Any] = {}
    needs_human_at: float | None = None
    while True:
        status, raw = env.send("GET", url, {**env.bearer("workbench", env.platform_scope()), "Accept": "application/json"}, None, 60.0)
        body = _json_body(raw) if status == 200 else None
        if isinstance(body, dict):
            last = body
            if not transitions or transitions[-1]["state"] != body.get("state"):
                transitions.append({"state": body.get("state"), "atSec": round(env.clock() - t0, 1)})
            overlays = body.get("overlays") or {}
            if overlays.get("manual_queue"):
                if not accept_needs_human:
                    return "failed", {"finalState": body.get("state"), "overlays": overlays, "transitions": transitions, "reason": "the presentation went to the manual queue"}, {}
                if needs_human_at is None:
                    needs_human_at = env.clock()
            if body.get("state") in OK_STATES:
                detail = {"finalState": body["state"], "overlays": overlays, "transitions": transitions, "elapsedSec": round(env.clock() - t0, 1)}
                if needs_human_at is not None or overlays.get("manual_queue"):
                    detail["needsHuman"] = True
                return "ok", detail, {"elapsedSec": int(env.clock() - t0)}
            if needs_human_at is not None and env.clock() - needs_human_at > grace:
                return "failed", {"finalState": body.get("state"), "overlays": overlays, "transitions": transitions, "needsHuman": True,
                                  "reason": f"the manual queue was entered and the state did not reach EXTRACTED within {int(grace)} s"}, {}
        if env.clock() - t0 > float(p.get("timeoutSec", 900)):
            return "failed", {"finalState": last.get("state"), "overlays": last.get("overlays"), "transitions": transitions, "lastHttp": status, "reason": "timeout"}, {}
        env.sleep(float(p.get("pollSec", 10)))


def _rows(cur: Any) -> list[tuple]:
    return [tuple(r) for r in cur.fetchall()]


def op_report(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Read-only counts for one presentation (no text, no field values): documents, pages, layout status, agent proposals with token counts, events with Foundry run IDs, step leases."""
    ref = str(p["presentationRef"])
    if not re.match(r"^[A-Za-z0-9._-]{1,32}$", ref):
        raise ValueError("bad presentation ref")
    conn = env.sql_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT layout_status, malware_status, prompt_shield_status, COUNT(*), SUM(page_count) FROM doc.document WHERE presentation_ref = ? GROUP BY layout_status, malware_status, prompt_shield_status", (ref,))
        docs = [{"layout": r[0], "malware": r[1], "promptShield": r[2], "documents": int(r[3]), "pages": int(r[4] or 0)} for r in _rows(cur)]
        cur.execute("SELECT agent_name, agent_version, input_tokens, cached_input_tokens, output_tokens FROM tf.agent_proposal WHERE presentation_ref = ?", (ref,))
        proposals = [{"agent": r[0], "version": r[1], "inputTokens": r[2], "cachedInputTokens": r[3], "outputTokens": r[4]} for r in _rows(cur)]
        cur.execute("SELECT event_type, COUNT(*), SUM(CASE WHEN foundry_run_id IS NULL THEN 0 ELSE 1 END), MIN(occurred_at), MAX(occurred_at) FROM wf.workflow_event WHERE presentation_ref = ? GROUP BY event_type", (ref,))
        events = [{"type": r[0], "count": int(r[1]), "withFoundryRunId": int(r[2] or 0), "first": _iso(r[3]), "last": _iso(r[4])} for r in _rows(cur)]
        # DEV-038/DEV-046: the CAUSE of a failed agent step as the workflow records it (HTTP status, Foundry error code, 429 retries taken): codes and counts only, never a message or content
        cur.execute("SELECT TOP 20 JSON_VALUE(detail_json, '$.http_status'), JSON_VALUE(detail_json, '$.error_code'), JSON_VALUE(detail_json, '$.rate_limit_retries') FROM wf.workflow_event WHERE presentation_ref = ? AND event_type = 'agent_step_failed' ORDER BY occurred_at", (ref,))
        failures = [{"httpStatus": _opt_int(r[0]), "errorCode": (str(r[1])[:80] if r[1] else None), "rateLimitRetries": _opt_int(r[2])} for r in _rows(cur)]
        cur.execute("SELECT COUNT(DISTINCT foundry_run_id) FROM wf.workflow_event WHERE presentation_ref = ? AND foundry_run_id IS NOT NULL", (ref,))
        run_ids = int(cur.fetchone()[0])
        cur.execute("SELECT agent_name, agent_version, mode, opened_at, closed_at FROM tf.step_lease WHERE presentation_ref = ?", (ref,))
        leases = [{"agent": r[0], "version": r[1], "mode": r[2], "openedAt": _iso(r[3]), "closedAt": _iso(r[4])} for r in _rows(cur)]
        cur.execute("SELECT status, COUNT(*) FROM doc.extraction_result WHERE presentation_ref = ? GROUP BY status", (ref,))
        extraction = {str(r[0]): int(r[1]) for r in _rows(cur)}
        cur.execute("SELECT COUNT(*), SUM(CAST(approved AS int)) FROM tf.tool_approval_log WHERE presentation_ref = ?", (ref,))
        ap = cur.fetchone()
    finally:
        _close(conn)
    detail = {"documents": docs, "proposals": proposals, "events": events, "failures": failures, "distinctFoundryRunIds": run_ids, "leases": leases, "extractionResults": extraction,
              "toolApprovals": {"requests": int(ap[0] or 0), "approved": int(ap[1] or 0)}}
    counts = {"pages": sum(d["pages"] for d in docs), "inputTokens": sum(int(x["inputTokens"] or 0) for x in proposals), "outputTokens": sum(int(x["outputTokens"] or 0) for x in proposals)}
    return "ok", detail, counts


def _opt_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and str(value) != "" else None
    except (TypeError, ValueError):
        return None


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return (value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return str(value)


def op_egress(env: Env, p: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, int]]:
    """Outbound reachability from the job's subnet (Container Apps integrated subnet): any HTTP answer, even 401 or 404, proves the path; a transport failure (status -1) does not. Plain https GETs only."""
    rows = []
    for c in p.get("targets", []):
        url = str(c["url"])
        if not re.match(r"^https://[a-z0-9.-]+(/[A-Za-z0-9._~/-]*)?$", url):
            raise ValueError("egress target must be a plain https URL")
        status, _ = env.send("GET", url, {"User-Agent": "cs22-skeleton-client"}, None, 20.0)
        rows.append({"name": str(c.get("name", url))[:40], "status": status, "reachable": status > 0})
    failed = [r["name"] for r in rows if not r["reachable"]]
    return ("failed" if failed else "ok"), {"targets": rows, "failed": failed}, {"targets": len(rows), "failed": len(failed)}


OPS: dict[str, Callable[[Env, Mapping[str, Any]], tuple[str, dict[str, Any], dict[str, int]]]] = {
    "seed-calendar": op_seed_calendar, "authmatrix": op_authmatrix, "t4": op_t4, "t5": op_t5, "ks": op_ks, "register": op_register, "poll": op_poll, "report": op_report, "egress": op_egress,
}
def run(plan: Mapping[str, Any], env: Env) -> int:
    """Runs the ops in order. An op that fails does not stop the others, except register (a presentation that was not registered cannot be polled or reported). A failed poll still runs report: the counts help the diagnosis."""
    t_all = time.monotonic()
    failed = False
    files = [{"declaredType": f["declared_type"], "b64": f["b64"], "filename": f.get("filename", "")} for f in plan.get("files", [])]
    for step in plan.get("ops", []):
        name = str(step.get("op"))
        params = dict(step.get("params") or {})
        if name == "register":
            params["files"] = files
        t0 = time.monotonic()
        try:
            if name not in OPS:
                raise ValueError(f"unknown op '{name}'")
            status, detail, counts = OPS[name](env, params)
        except Exception as exc:  # noqa: BLE001 - the type name only: the text could carry data
            status, detail, counts = "failed", {"error": type(exc).__name__}, {}
        emit({"ops": "step", "runId": env.run_id, "mode": name, "label": step.get("label"), "status": status, "counts": counts, "detail": detail, "durationMs": int((time.monotonic() - t0) * 1000)})
        if status != "ok":
            failed = True
            if name == "register":
                break
    emit({"ops": "result", "runId": env.run_id, "modes": [s.get("op") for s in plan.get("ops", [])], "status": "failed" if failed else "ok", "exitCode": 1 if failed else 0, "counts": {},
          "durationMs": int((time.monotonic() - t_all) * 1000)})
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="skeleton_client")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--plan-b64", required=True)
    ns = ap.parse_args(argv)
    if not re.match(r"^[0-9a-fA-F-]{36}$", ns.run_id):
        print('{"ops":"result","status":"failed","exitCode":2,"error":"bad run id"}')
        return 2
    plan = json.loads(base64.b64decode(ns.plan_b64).decode("utf-8"))
    return run(plan, Env(plan.get("config", {}), ns.run_id))


if __name__ == "__main__":
    sys.exit(main())
