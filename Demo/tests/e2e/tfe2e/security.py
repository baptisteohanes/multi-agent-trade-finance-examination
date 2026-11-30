"""Cross-service security and edge tests (Details section 17) that a machine OUTSIDE the VNet can run honestly.

Everything here goes through public endpoints, persona tokens, ``az`` read calls (ARM) or local files. What needs a ``Svc.*`` app token, a signed JWS, SQL or an in-VNet identity is NOT
faked: it is returned as a SKIP with a reason code (``NO_DIRECT_SERVICE_ACCESS``, ``NEEDS_CONFIG``, ``TOOL_NOT_INSTALLED``) and named in the coverage report, to be proven by the gate that owns it
(the implementation GS-06, role listing, the services' own tests).
"""

from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .api import WorkbenchApi
from .config import DEMO_ROOT, REPO_ROOT, RunConfig
from .http import ApiClient, Response
from .personas import PERSONAS, effective_roles
from .util import Clock, jwt_claims, redact, register_secret


@dataclass
class TestResult:
    """One security or edge test: ``pass``, ``fail`` or ``skip`` with a reason code and compact evidence (counts, statuses, route names; never a token or a body)."""
    __test__ = False                                             # not a pytest class

    id: str
    title: str
    status: str
    reason: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "status": self.status, "reason": self.reason, "evidence": self.evidence}


def passed(i: str, title: str, **ev: Any) -> TestResult:
    return TestResult(i, title, "pass", evidence=ev)


def failed(i: str, title: str, reason: str, **ev: Any) -> TestResult:
    return TestResult(i, title, "fail", reason, ev)


def skipped(i: str, title: str, reason: str, **ev: Any) -> TestResult:
    return TestResult(i, title, "skip", reason, ev)


# ---------------------------------------------------------------------------------------------------------------- route registries (the executable authority, interfaces 4.3)
APP_REGISTRIES: dict[str, tuple[str, str, str]] = {
    # app -> (source folder under Demo/src, module, builder)
    "workbench": ("workbench", "workbench_api.routes", "build_registry"),
    "approval-service": ("approval-service", "approval_service.routes", "build_registry"),
    "docs-service": ("docs-service", "docs_service.routes", "build_registry"),
    "mcp-adapters": ("mcp-adapters", "mcp_adapters.routes", "build_registry"),
    "sim-trade-finance": ("sim-trade-finance", "sim_trade_finance.routes", "build_registry"),
    "sim-core-banking": ("sim-core-banking", "sim_core_banking.routes", "build_registry"),
    "sim-screening": ("sim-screening", "sim_screening.routes", "build_registry"),
    "sim-payment-hub": ("sim-payment-hub", "sim_payment_hub.routes", "build_registry"),
    "workflow": ("workflow", "tf_workflow.api.routes", "build_registry"),
}
_CACHE: dict[str, Any] = {}


def load_registries(src_root: Path | None = None, only: Iterable[str] | None = None) -> tuple[dict[str, Any], dict[str, str]]:
    """Import each app's route registry from source (pure data modules; no server is started). Returns ``(registries, errors)``; an app that cannot be imported is an error, never skipped silently."""
    src = src_root or (DEMO_ROOT / "src")
    regs: dict[str, Any] = {}
    errs: dict[str, str] = {}
    for app, (folder, module, builder) in APP_REGISTRIES.items():
        if only and app not in only:
            continue
        key = f"{src}:{app}"
        if key in _CACHE:
            regs[app] = _CACHE[key]
            continue
        try:
            for p in (str(src / folder), str(src / "common")):            # common last-inserted = first on the path, so a staged copy inside an app never shadows it
                if p in sys.path:
                    sys.path.remove(p)
                sys.path.insert(0, p)
            mod = importlib.import_module(module)
            fn = getattr(mod, builder)
            if app == "mcp-adapters":
                from mcp_adapters.contract import Contract           # type: ignore[import-not-found]
                reg = fn(Contract.load(src / "agents" / "build" / "out"))        # the image's contract directory is a copy of the agents build output
            else:
                reg = fn()
            _CACHE[key] = reg
            regs[app] = reg
        except Exception as exc:  # noqa: BLE001
            errs[app] = redact(f"{type(exc).__name__}: {str(exc)[:160]}")
    return regs, errs


def workbench_registry() -> Any:
    regs, errs = load_registries(only=["workbench"])
    if "workbench" not in regs:
        raise RuntimeError(f"the workbench route registry could not be imported: {errs.get('workbench')}")
    return regs["workbench"]


_PLACEHOLDERS = {"ref": "PRS-00000000-AAAAAA", "gate": "G1", "agent": "extraction", "finding_id": "F-01", "field_id": "00000000-0000-0000-0000-000000000001", "document_id": "00000000-0000-0000-0000-000000000002",
                 "page": "1", "instruction_id": "PAY-00000000", "list_name": "SYN-LIST-A", "event": "g1_decision", "findingId": "F-01", "hold_id": "00000000-0000-0000-0000-000000000003",
                 "credit_ref": "DLC-00-00000", "contract_id": "C-00000", "package_id": "00000000-0000-0000-0000-000000000004", "dataset": "vessel_registry", "publisher": "SYN-LIST-A",
                 "version_no": "1", "run_id": "00000000-0000-0000-0000-000000000005", "case_id": "00000000-0000-0000-0000-000000000006"}


def expand_path(template: str, ref: str | None = None) -> str:
    """A concrete request path for a registry template: ``{name}`` gets a harmless placeholder, a trailing ``**`` one more segment."""
    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        return ref if (name == "ref" and ref) else _PLACEHOLDERS.get(name, "x")
    path = re.sub(r"\{([A-Za-z_]+)\}", sub, template)
    if path.endswith("/**"):
        path = path[:-3] + "/x"
    return path


def write_probe_requests(registry: Any, ref: str | None) -> list[tuple[str, str, dict[str, Any]]]:
    """Every write route (POST, PUT, PATCH, DELETE) of a registry as ``(method, path, body)``. Bodies are schema-shaped but inert: a role refusal answers before any handler runs."""
    out: list[tuple[str, str, dict[str, Any]]] = []
    for r in registry.routes():
        if r.method == "GET" or r.token_type == "public":
            continue
        out.append((r.method, expand_path(r.path, ref), {}))
    return out


# ---------------------------------------------------------------------------------------------------------------- T1: auth matrix
TRANSIENT_5XX = (502, 503, 504)                      # a platform answer while a scale-to-zero host allocates an instance: not a decision of the app, so it is retried (a persistent one still fails)
TRANSIENT_BACKOFF_S = (5.0, 10.0)                    # two retries at most


def probe_with_retry(http: ApiClient, method: str, url: str, *, token: str | None = None, body: Any = None, clock: Clock | None = None,
                     backoff: Sequence[float] = TRANSIENT_BACKOFF_S) -> tuple[Response, int]:
    """One request; a 502, 503 or 504 is retried after each back-off delay (a Flex Consumption cold start answers 503 while the instance is allocated). Returns ``(final response, attempts)``.
    Never turns a 5xx into a pass: the caller still compares the FINAL status with the expected refusal."""
    clock = clock or Clock()
    attempts = 1
    res = http.request(method, url, token=token, json_body=body, retry_5xx=False)
    for delay in backoff:
        if res.status not in TRANSIENT_5XX:
            break
        clock.sleep(delay)
        attempts += 1
        res = http.request(method, url, token=token, json_body=body, retry_5xx=False)
    return res, attempts


def _retry_evidence(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    retried = [{k: x[k] for k in ("app", "route", "attempts", "status")} for x in rows if x.get("attempts", 1) > 1]
    return {"retried_count": len(retried), "retried": retried[:20], "max_attempts": max([x.get("attempts", 1) for x in rows] or [1])}


def unauthenticated_matrix(cfg: RunConfig, http: ApiClient, registries: Mapping[str, Any], *, clock: Clock | None = None) -> TestResult:
    """T1, part 1: every route of every app without a token answers 401 (the platform edge for the eight Easy Auth apps, the in-code middleware for the workbench); the single public route is /healthz.
    A 502, 503 or 504 is retried twice (cold start); a persistent 5xx fails."""
    rows: list[dict[str, Any]] = []
    missing_url: list[str] = []
    for app, reg in registries.items():
        base = cfg.workbench_url if app == "workbench" else cfg.app_urls.get(app, "")
        if not base:
            missing_url.append(app)
            continue
        for r in reg.routes():
            path = expand_path(r.path)
            res, attempts = probe_with_retry(http, r.method, base.rstrip("/") + path, body={} if r.method != "GET" else None, clock=clock)
            want = 200 if r.token_type == "public" else 401
            rows.append({"app": app, "route": f"{r.method} {r.path}", "status": res.status, "want": want, "ok": res.status == want, "attempts": attempts})
    bad = [x for x in rows if not x["ok"]]
    ev = {"routes_tested": len(rows), "apps": sorted({x["app"] for x in rows}), "apps_without_url": missing_url, "failures": bad[:20], **_retry_evidence(rows)}
    if missing_url:
        return failed("T1-unauth", "Unauthenticated requests are refused on every route of all 9 apps", f"NEEDS_CONFIG: no URL for {', '.join(missing_url)}", **ev)
    if bad:
        return failed("T1-unauth", "Unauthenticated requests are refused on every route of all 9 apps", f"{len(bad)} of {len(rows)} routes did not answer as expected", **ev)
    return passed("T1-unauth", "Unauthenticated requests are refused on every route of all 9 apps", **ev)


def wrong_role_matrix(api: WorkbenchApi, registry: Any, *, personas: Iterable[str] | None = None, extra_roles: Iterable[str] = ()) -> TestResult:
    """T1, part 2: for every workbench route and every persona whose roles are NOT in the route's allow-list the answer is 403, and every unregistered route is 403 (default deny).
    Refusals happen before any handler runs, so no write happens; a route is never called as a persona that IS allowed (an optional extra role counts as a role)."""
    names = list(personas or PERSONAS)
    extra = tuple(extra_roles)
    rows: list[dict[str, Any]] = []
    for r in registry.routes():
        if r.token_type == "public":
            continue
        path = expand_path(r.path)
        for p in names:
            if set(effective_roles(p, extra)) & set(r.allowed_roles):
                continue
            res = api.call(p, r.method, path, json_body={} if r.method != "GET" else None, retry_5xx=False, step_up=bool(r.step_up_seconds))
            rows.append({"persona": p, "route": f"{r.method} {r.path}", "status": res.status, "ok": res.status == 403})
    unreg = []
    for method, path in (("GET", "/api/not-registered"), ("POST", "/api/admin/not-registered"), ("DELETE", "/api/presentations/PRS-00000000-AAAAAA"), ("PATCH", "/api/presentations")):
        res = api.call("auditor", method, path, json_body={} if method != "GET" else None, retry_5xx=False)
        unreg.append({"route": f"{method} {path}", "status": res.status, "ok": res.status in (403, 404, 405) and res.status != 200})
    bad = [x for x in rows + unreg if not x["ok"]]
    ev = {"requests": len(rows) + len(unreg), "personas": len(names), "unregistered_checked": len(unreg), "failures": bad[:20]}
    if bad:
        return failed("T1-wrong-role", "A wrong role or an unregistered route is refused (403) on the workbench", f"{len(bad)} request(s) were not refused", **ev)
    return passed("T1-wrong-role", "A wrong role or an unregistered route is refused (403) on the workbench", **ev)


def user_token_on_service_routes(cfg: RunConfig, api: WorkbenchApi, http: ApiClient, registries: Mapping[str, Any], persona: str = "auditor", *, clock: Clock | None = None) -> TestResult:
    """T1, part 3: a persona's USER token is refused on every route of the eight service apps (wrong token type / audience: 401 at the edge or 403 in code); it never reaches a handler.
    A 502, 503 or 504 (a scale-to-zero host still allocating an instance) is retried twice with a short back-off and the attempts are recorded; a persistent 5xx stays a failure."""
    tok = api.token(persona).access_token
    rows: list[dict[str, Any]] = []
    for app, reg in registries.items():
        if app == "workbench" or not cfg.app_urls.get(app):
            continue
        for r in reg.routes():
            if r.token_type == "public":
                continue
            res, attempts = probe_with_retry(http, r.method, cfg.app_urls[app].rstrip("/") + expand_path(r.path), token=tok, body={} if r.method != "GET" else None, clock=clock)
            rows.append({"app": app, "route": f"{r.method} {r.path}", "status": res.status, "ok": res.status in (401, 403), "attempts": attempts})
    bad = [x for x in rows if not x["ok"]]
    ev = {"routes_tested": len(rows), "failures": bad[:20], **_retry_evidence(rows)}
    if not rows:
        return skipped("T1-user-on-svc", "A user token is refused on Svc.* routes", "NEEDS_CONFIG: no service URLs (SERVICE_<APP>_URI)")
    if bad:
        return failed("T1-user-on-svc", "A user token is refused on Svc.* routes", f"{len(bad)} route(s) accepted or crashed on a user token", **ev)
    return passed("T1-user-on-svc", "A user token is refused on Svc.* routes", **ev)


# ---------------------------------------------------------------------------------------------------------------- T2: forged approver, stale auth_time
def forged_approver_body(api: WorkbenchApi, persona: str = "examiner") -> TestResult:
    """T2: a sign request that carries an approver identity (``approver_oid``, ``approver_upn``, ``role``) is refused: the body model forbids unknown fields, identity comes only from the verified token."""
    body = {"gate_id": "00000000-0000-0000-0000-000000000000", "decision": "approve", "approver_oid": "00000000-0000-0000-0000-0000000000aa", "approver_upn": "tf.someone@example.invalid", "role": "ShariaBoard"}
    r = api.sign(persona, "PRS-00000000-AAAAAA", "G1", body)
    fields = (r.data or {}).get("fields") if isinstance(r.data, dict) else None
    ok = r.status == 422 and isinstance(fields, list) and {"approver_oid", "approver_upn"} <= set(fields)
    ev = {"status": r.status, "code": r.code, "rejected_fields": fields}
    return passed("T2-forged-approver", "A forged approver in the sign body is refused", **ev) if ok else failed("T2-forged-approver", "A forged approver in the sign body is refused", f"HTTP {r.status} {r.code}", **ev)


STALE_THRESHOLD_S = 365.0            # 300 s step-up window + 60 s skew + 5 s
STALE_EXPIRY_MARGIN_S = 10.0         # the token must still be valid this long after the wait (the service checks expiry BEFORE auth_time, by design)
_STALE_TITLE = "A stale auth_time is refused on a step-up route"


def token_timing(tok: Any, now: float) -> dict[str, Any]:
    """``iat``, ``exp``, ``auth_time`` (epoch seconds) and the lifetime of a token, decoded WITHOUT verification from its claims (never the token itself)."""
    claims = jwt_claims(tok.access_token)
    num = lambda v: int(v) if isinstance(v, (int, float)) else None            # noqa: E731
    iat, exp, auth_time = num(claims.get("iat")), num(claims.get("exp")), num(claims.get("auth_time"))
    if exp is None:
        exp = int(tok.expires_at)
    if auth_time is None and tok.auth_time is not None:
        auth_time = int(tok.auth_time)
    return {"iat": iat, "exp": exp, "auth_time": auth_time, "lifetime_s": (exp - iat) if (exp is not None and iat is not None) else None,
            "auth_time_to_exp_s": (exp - auth_time) if (exp is not None and auth_time is not None) else None, "valid_for_s": int(exp - now) if exp is not None else None}


def stale_auth_time(api: WorkbenchApi, *, persona: str = "examiner", clock: Clock | None = None, max_wait: float = 420.0) -> TestResult:
    """T2: a token whose ``auth_time`` is older than 300 s (+60 s skew) is refused on a step-up route with 403 ``STALE_AUTH`` (the pass condition is unchanged). The runner takes the persona's cached token
    WITHOUT step-up and, if it is not yet stale, waits until it is (nothing is forged).

    Expiry wins over ``auth_time`` in the service (step 3 before step 9), so the token must still be valid after the wait. ``iat``, ``exp``, ``auth_time``, the lifetime and the wait are recorded.
    If the token would expire first, the provider's ``refresh_without_reauthentication(persona)`` (a silent refresh that keeps the old ``auth_time``) is tried when it exists; if no token can be obtained the
    result is a SKIP ``TOKEN_LIFETIME_TOO_SHORT`` with the measured lifetime, never a FAIL for an expired token."""
    clock = clock or Clock()
    tok = api.token(persona)
    now = clock.now()
    age = tok.age_seconds(now)
    if age is None:
        return skipped("T2-stale-auth", _STALE_TITLE, "NO_AUTH_TIME: the token carries no auth_time claim")
    timing = token_timing(tok, now)
    need = max(0.0, STALE_THRESHOLD_S - age)
    refreshed = False

    def too_short(t: dict[str, Any], wait: float) -> bool:
        return t["exp"] is None or now + wait + STALE_EXPIRY_MARGIN_S >= t["exp"]

    if too_short(timing, need):
        refresher = getattr(getattr(api, "_tokens", None), "refresh_without_reauthentication", None)
        new = None
        if callable(refresher):
            try:
                new = refresher(persona)
            except Exception:  # noqa: BLE001
                new = None
        if new is not None and new.age_seconds(now) is not None:
            n_timing = token_timing(new, now)
            n_need = max(0.0, STALE_THRESHOLD_S - (new.age_seconds(now) or 0.0))
            if not too_short(n_timing, n_need):
                tok, timing, need, refreshed = new, n_timing, n_need, True
        if not refreshed:
            return skipped("T2-stale-auth", _STALE_TITLE, f"TOKEN_LIFETIME_TOO_SHORT: the token lives {timing['lifetime_s']} s ({timing['auth_time_to_exp_s']} s from auth_time to exp), shorter than the {int(STALE_THRESHOLD_S)} s "
                           "needed to make auth_time stale, and no silent refresh is available; the service refuses an expired token first (TOKEN_EXPIRED), so STALE_AUTH cannot be shown with a real token",
                           token_age_s=int(age), wait_needed_s=int(need), silent_refresh=callable(refresher), **timing)
    if need > max_wait:
        return skipped("T2-stale-auth", _STALE_TITLE, f"TOKEN_TOO_FRESH: would need to wait {int(need)} s", wait_needed_s=int(need), **timing)
    if need > 0:
        clock.sleep(need)
    r = api.sign(persona, "PRS-00000000-AAAAAA", "G1", {"gate_id": "00000000-0000-0000-0000-000000000000", "decision": "approve"}, token=tok.access_token)
    ev = {"token_age_s": int((tok.age_seconds(clock.now()) or 0)), "waited_s": int(need), "refreshed_without_reauthentication": refreshed, "status": r.status, "code": r.code, **timing}
    if r.status == 403 and r.code == "STALE_AUTH":
        return passed("T2-stale-auth", _STALE_TITLE, **ev)
    if r.status == 401 and r.code == "TOKEN_EXPIRED":
        return skipped("T2-stale-auth", _STALE_TITLE, "TOKEN_LIFETIME_TOO_SHORT: the token expired during the wait (401 TOKEN_EXPIRED): expiry is checked before auth_time, so this says nothing about STALE_AUTH", **ev)
    return failed("T2-stale-auth", _STALE_TITLE, f"HTTP {r.status} {r.code}, expected 403 STALE_AUTH", **ev)


def direct_service_tests(head: str | None = None) -> list[TestResult]:
    """T2 (agent / project MI token), T3 (tampered ``apr.signer_history``), T4 (verifier cannot sign), T5 (workbench MI cannot PUT an API policy) need identities or data paths the operator machine does not have.
    They stay deferred SKIPs; the reason cites the evidence that exists TODAY (the services' own unit tests on the current commit and the ARM role-listing tests of this suite), not an earlier gate:
    no claim is made that an older gate result still holds on the current code."""
    at = f" on commit {head}" if head else " on the current commit"
    prefix = "NO_DIRECT_SERVICE_ACCESS: needs a Svc.*/MI token or an in-VNet identity"
    return [skipped("T2-agent-mi", "An agent or project MI token is refused on approval routes", f"{prefix}; unit evidence{at}: Demo/src/common/tests/test_auth.py, Demo/src/approval-service/tests/test_signing.py (rerun them; not a live proof)"),
            skipped("T3-signer-history", "A tampered apr.signer_history row does not defeat the payment hub", f"{prefix}; unit evidence{at}: Demo/src/sim-payment-hub/tests/test_checks.py (rerun it; not a live proof)"),
            skipped("T4-verifier-sign", "A verifier identity cannot sign (403 from Key Vault)", f"{prefix}; the live sign attempt needs the verifier MI. Current evidence: the ARM role listing of the signing key (test T4-key-roles) and the unit tests{at}: Demo/src/approval-service/tests/test_signing.py"),
            skipped("T5-apim-policy-put", "The workbench MI cannot PUT an API policy (403)", f"{prefix}; the live PUT needs the workbench identity. Current evidence: the ARM role listing at the APIM scope (test T5-role-listing: the workbench identity holds no APIM role); no unit test stands in for the live 403")]


# ---------------------------------------------------------------------------------------------------------------- RM crawl (T9, WF-5, WF-8) and console matrix
def _tipping_off() -> Any:
    p = str(DEMO_ROOT / "src" / "common")
    if p not in sys.path:
        sys.path.insert(0, p)
    from tfdemo_common import tipping_off                                    # type: ignore[import-not-found]
    return tipping_off


RM_STATUS_VOCABULARY = ("In review", "Settled", "Discrepancies notified", "Closed")


def crawl_relationship_manager(api: WorkbenchApi, ref: str) -> dict[str, Any]:
    """T9: as the relationship manager call every GET route of the registry (the ones the role may reach AND the ones it may not, so error messages are scanned too) and scan every answer, header and
    notice with the multilingual tipping-off term list of ``tfdemo_common``. Returns counts and the term categories found (never the text)."""
    tip = _tipping_off()
    reg = workbench_registry()
    findings: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    statuses_seen: set[str] = set()
    requests = 0
    reachable: list[str] = []

    def scan(where: str, payload: Any, status: int) -> None:
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
        cats = sorted(tip.find_terms(text, strict_gates=True))
        if cats:
            findings.append({"where": where, "status": status, "categories": cats})

    for r in reg.routes():
        if r.method != "GET" or r.token_type == "public":
            continue
        path = expand_path(r.path, ref)
        res = api.call("rm", "GET", path)
        requests += 1
        allowed = "RelationshipManager" in r.allowed_roles
        statuses.append({"route": f"GET {r.path}", "status": res.status, "rm_allowed": allowed})
        if allowed:
            reachable.append(r.path)
        scan(f"GET {r.path}", res.data if res.data is not None else "", res.status)
        scan(f"GET {r.path} headers", " ".join(f"{k}: {v}" for k, v in res.headers.items() if k.lower() not in ("set-cookie",)), res.status)
        if allowed and r.path in ("/api/presentations", "/api/presentations/{ref}") and res.ok:
            data = res.data or {}
            items = data.get("presentations", []) if isinstance(data, dict) and "presentations" in data else [data]
            for it in items:
                if isinstance(it, dict):
                    statuses_seen.add(str(it.get("status")))
                    extra = sorted(set(it) - {"presentation_ref", "status"})
                    if extra:
                        findings.append({"where": f"GET {r.path} projection", "status": res.status, "categories": ["extra_fields:" + ",".join(extra)]})
    feed = api.notices("rm")
    requests += 1
    scan("GET /api/notices", feed.data if feed.data is not None else "", feed.status)
    bad_status = sorted(s for s in statuses_seen if s not in RM_STATUS_VOCABULARY and s != "None")
    return {"requests": requests, "reachable_routes": reachable, "statuses": statuses, "findings": findings, "rm_status_values": sorted(statuses_seen), "rm_status_outside_vocabulary": bad_status}


CONSOLE_SERVICES = {"tf": "trade_finance", "cbs": "holds", "aml": "aml", "pay": "payment_hub", "scr": "screening"}
CONSOLE_ROLES = {"tf": ("TradeOps.Officer", "Examiner", "ExamTeamLead", "Auditor.ReadOnly"), "cbs": ("Compliance.Officer", "Auditor.ReadOnly"), "aml": ("Compliance.Officer", "Auditor.ReadOnly"),
                 "pay": ("PaymentsOps", "Auditor.ReadOnly"), "scr": ("Auditor.ReadOnly",)}
CONSOLE_PATH = {"tf": "credits", "cbs": "holds", "aml": "alerts", "pay": "instructions", "scr": "runs"}


def console_visibility_matrix(api: WorkbenchApi) -> dict[str, Any]:
    """WF-8: call every bank-systems console as each of the 11 personas. Returns ``{persona: {service: status}}``; the check compares it with the decided matrix (allowed 200, others 403)."""
    matrix: dict[str, dict[str, int]] = {}
    tip = _tipping_off()
    rm_terms: list[str] = []
    for p in PERSONAS:
        matrix[p] = {}
        for svc, path in CONSOLE_PATH.items():
            r = api.console(p, svc, path)
            matrix[p][svc] = r.status
            if p == "rm":
                rm_terms.extend(sorted(tip.find_terms(json.dumps(r.data, ensure_ascii=False, default=str) if r.data is not None else "", strict_gates=True)))
    return {"matrix": matrix, "rm_terms_found": len(rm_terms)}


# ---------------------------------------------------------------------------------------------------------------- T8: edge headers
def edge_headers(cfg: RunConfig, http: ApiClient) -> TestResult:
    """T8 (part): the workbench serves its pages with the strict CSP and no-sniff headers; API answers are JSON. The XSS string rendering itself is a browser-side fact (see WF-3)."""
    base = cfg.workbench_url.rstrip("/")
    problems: list[str] = []
    seen: dict[str, Any] = {}
    for path in ("/", "/healthz", "/config.json"):
        r = http.request("GET", base + path, retry_5xx=True)
        csp = r.header("Content-Security-Policy") or ""
        seen[path] = {"status": r.status, "csp_default_src_self": "default-src 'self'" in csp, "nosniff": (r.header("X-Content-Type-Options") or "").lower() == "nosniff",
                      "frame_deny": (r.header("X-Frame-Options") or "").upper() == "DENY"}
        if r.status != 200:
            problems.append(f"{path}: HTTP {r.status}")
        elif not (seen[path]["csp_default_src_self"] and seen[path]["nosniff"]):
            problems.append(f"{path}: missing CSP default-src 'self' or nosniff")
    cors = http.request("OPTIONS", base + "/api/me", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"}, retry_5xx=False)
    allow = cors.header("Access-Control-Allow-Origin")
    seen["cors_preflight"] = {"status": cors.status, "allow_origin": allow}
    if allow:
        problems.append("a CORS preflight was answered with Access-Control-Allow-Origin")
    return failed("T8-edge", "Strict CSP, nosniff and no CORS on the workbench", "; ".join(problems), **seen) if problems else passed("T8-edge", "Strict CSP, nosniff and no CORS on the workbench", **seen)


def pick_intake_case(api: WorkbenchApi, persona: str = "tradeops") -> str | None:
    """A case still at intake (state ``RECEIVED``) that ``persona`` may list: ``GET /api/presentations`` is read-only; nothing is registered or changed. ``None`` when there is none."""
    r = api.cases(persona)
    rows = r.data.get("presentations", []) if r.ok and isinstance(r.data, dict) else []
    for row in rows:
        if isinstance(row, dict) and row.get("state") == "RECEIVED" and isinstance(row.get("presentation_ref"), str):
            return row["presentation_ref"]
    return None


def upload_allow_list(api: WorkbenchApi, ref: str | None) -> TestResult:
    """T8 (part): an upload with a type outside the allow-list (HTML, EXE, SVG) is refused with HTTP 415 (``UNSUPPORTED_TYPE``) before it reaches the malware scan. Any other status fails: a 403 or a 409
    ``CASE_CLOSED`` would only show that the case was not open for uploads, not that the allow-list works.
    Needs a case of the ``tradeops`` role that is still at intake: ``--ref`` / ``-Ref``, else the first ``RECEIVED`` case ``tradeops`` can list. Refused uploads are inert (rejected before storage)."""
    title = "An upload outside the type allow-list is refused (415)"
    source = "argument"
    if not ref:
        ref, source = pick_intake_case(api), "auto-intake"
    if not ref:
        return skipped("T8-upload-allow-list", title, "NEEDS_PRESENTATION: no -Ref given and no case at intake (state RECEIVED) is listed for tradeops; pass -Ref <a tradeops case still in intake>")
    codes = []
    for ctype, name in (("text/html", "page.html"), ("application/x-msdownload", "tool.exe"), ("image/svg+xml", "x.svg")):
        r = api.call("tradeops", "POST", f"/api/presentations/{ref}/documents", raw=b"<script>alert(1)</script>", content_type=ctype, params={"declared_type": "invoice"}, retry_5xx=False)
        codes.append({"content_type": ctype, "status": r.status, "code": r.code})
    bad = [c for c in codes if c["status"] != 415]
    ev = {"ref_source": source, "attempts": codes}
    if bad:
        return failed("T8-upload-allow-list", title, f"{len(bad)} type(s) were not refused with 415 (statuses {sorted({c['status'] for c in bad})}); the case must be a tradeops case still in intake", **ev)
    return passed("T8-upload-allow-list", title, **ev)


# ---------------------------------------------------------------------------------------------------------------- ARM and local-tool backed checks (T4 role listing, T5, T6, T10, T13)
Cmd = Callable[[Sequence[str], float], tuple[int, str, str]]


def resolve_executable(name: str, which: Callable[[str], str | None] = shutil.which) -> str | None:
    """The file to run for ``name``. A bare name goes through ``shutil.which`` (PATH and PATHEXT), so ``az`` finds ``az.CMD`` and ``npm`` finds ``npm.CMD`` on Windows, where ``CreateProcess`` would only try
    ``.exe``. A name that already carries a directory (``sys.executable``) is used as is. ``None``: not installed."""
    if os.path.dirname(name):
        return name
    return which(name)


def run_cmd(cmd: Sequence[str], timeout: float = 120.0, *, which: Callable[[str], str | None] = shutil.which, runner: Callable[..., Any] = subprocess.run) -> tuple[int, str, str]:
    """Run a command and return ``(exit code, stdout, stderr)``: 127 when the executable cannot be found (the caller reports ``TOOL_NOT_INSTALLED``), 124 on a timeout. The environment is inherited
    (``AZURE_CONFIG_DIR`` selects the Azure CLI profile). Arguments must not contain ``"``, ``%`` or ``^``: on Windows a ``.CMD`` runs through ``cmd.exe``."""
    if not cmd:
        return 127, "", "empty command"
    exe = resolve_executable(str(cmd[0]), which)
    if exe is None:
        return 127, "", "not installed"
    try:
        p = runner([exe, *map(str, cmd[1:])], capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace", check=False, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "", "not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    return p.returncode, p.stdout or "", p.stderr or ""


@dataclass
class EstateFacts:
    """Names the ARM-backed tests need; each comes from the azd environment or the command line. A missing one makes only its test SKIP (``NEEDS_CONFIG``)."""
    resource_group: str = ""
    apim_name: str = ""
    workbench_principal_id: str = ""
    approval_principal_id: str = ""
    sql_server_fqdn: str = ""
    key_vault_uri: str = ""
    signing_key_id: str = ""
    storage_account: str = ""
    log_analytics_workspace_id: str = ""
    upn_domain: str = ""

    @classmethod
    def from_env_values(cls, values: Mapping[str, str], upn_domain: str = "") -> "EstateFacts":
        g = lambda *keys: next((values[k] for k in keys if values.get(k)), "")          # noqa: E731
        return cls(resource_group=g("AZURE_RESOURCE_GROUP", "RESOURCE_GROUP_NAME"), apim_name=g("APIM_NAME"), workbench_principal_id=g("ID_WORKBENCH_PRINCIPAL_ID"),
                   approval_principal_id=g("ID_APPROVAL_SERVICE_PRINCIPAL_ID"),
                   sql_server_fqdn=g("SQL_SERVER_FQDN", "TF_SQL_SERVER", "AZURE_SQL_SERVER_FQDN"), key_vault_uri=g("KEY_VAULT_URI", "AZURE_KEY_VAULT_ENDPOINT"), signing_key_id=g("SIGNING_KEY_ID"),
                   storage_account=g("STORAGE_DATA_ACCOUNT", "STORAGE_ACCOUNT_NAME", "TF_STORAGE_ACCOUNT", "AZURE_STORAGE_ACCOUNT"), log_analytics_workspace_id=g("LOG_ANALYTICS_WORKSPACE_ID", "LOG_ANALYTICS_CUSTOMER_ID"),
                   upn_domain=upn_domain)

    @property
    def key_vault_name(self) -> str:
        m = re.match(r"https?://([^./]+)\.vault\.", self.key_vault_uri.strip())
        return m.group(1) if m else ""

    @property
    def sql_server_name(self) -> str:
        return self.sql_server_fqdn.split(".")[0] if self.sql_server_fqdn else ""

    @property
    def signing_key_name(self) -> str:
        m = re.search(r"/keys/([^/]+)", self.signing_key_id or "")
        return m.group(1) if m else "tf-approval-signing"


def role_listing_users(facts: EstateFacts, personas: Iterable[str] | None = None, cmd: Cmd = run_cmd) -> TestResult:
    """T6: the 11 demo users hold no Azure RBAC role (ARM read through ``az role assignment list``)."""
    if not facts.upn_domain:
        return skipped("T6-user-roles", "The 11 demo users hold no Azure role assignment", "NEEDS_CONFIG: UPN domain")
    rows = []
    for p in personas or PERSONAS:
        upn = PERSONAS[p].upn(facts.upn_domain)
        code, out, err = cmd(["az", "role", "assignment", "list", "--all", "--assignee", upn, "-o", "json"], 120)
        if code == 127:
            return skipped("T6-user-roles", "The 11 demo users hold no Azure role assignment", "TOOL_NOT_INSTALLED: az")
        try:
            n = len(json.loads(out)) if code == 0 else -1
        except ValueError:
            n = -1
        row = {"persona": p, "assignments": n}
        if n < 0:
            row.update(exit_code=code, stderr=redact((err or "").strip()[:200]))
        rows.append(row)
    bad = [r for r in rows if r["assignments"] != 0]
    ev = {"users_checked": len(rows), "with_assignments_or_unreadable": bad}
    return failed("T6-user-roles", "The 11 demo users hold no Azure role assignment", f"{len(bad)} user(s) with assignments or unreadable", **ev) if bad else passed("T6-user-roles", "The 11 demo users hold no Azure role assignment", **ev)


def role_listing_workbench(facts: EstateFacts, cmd: Cmd = run_cmd) -> TestResult:
    """T5: the workbench identity holds no role on API Management (ARM read of the assignments at the APIM scope)."""
    if not (facts.resource_group and facts.apim_name and facts.workbench_principal_id):
        return skipped("T5-role-listing", "The workbench identity holds no APIM role", "NEEDS_CONFIG: resource group, APIM name and id-workbench principal id (azd env: AZURE_RESOURCE_GROUP, APIM_NAME, ID_WORKBENCH_PRINCIPAL_ID)")
    code, out, err = cmd(["az", "apim", "show", "-g", facts.resource_group, "-n", facts.apim_name, "--query", "id", "-o", "tsv"], 120)
    if code == 127:
        return skipped("T5-role-listing", "The workbench identity holds no APIM role", "TOOL_NOT_INSTALLED: az")
    scope = out.strip()
    if code != 0 or not scope:
        return failed("T5-role-listing", "The workbench identity holds no APIM role", f"the APIM resource could not be read (exit {code})", exit_code=code, stderr=redact((err or "").strip()[:400]))
    code, out, err = cmd(["az", "role", "assignment", "list", "--assignee", facts.workbench_principal_id, "--scope", scope, "-o", "json"], 120)       # no --all: az refuses it together with --scope
    try:
        rows = json.loads(out) if code == 0 else None
    except ValueError:
        rows = None
    if rows is None:
        return failed("T5-role-listing", "The workbench identity holds no APIM role", f"the assignment list could not be read (exit {code})", exit_code=code, stderr=redact((err or "").strip()[:400]))
    return failed("T5-role-listing", "The workbench identity holds no APIM role", f"{len(rows)} assignment(s) at the APIM scope", count=len(rows)) if rows else passed("T5-role-listing", "The workbench identity holds no APIM role", scope_checked=True)


def operator_token_without_role(cfg: RunConfig, cmd: Cmd = run_cmd) -> TestResult:
    """Interfaces section 2: the signed-in operator holds no ``Svc.*`` role, so a token request for the platform audience is refused (``appRoleAssignmentRequired``): no token comes back."""
    code, out, err = cmd(["az", "account", "get-access-token", "--resource", cfg.platform_audience, "-o", "json"], 120)
    if code == 127:
        return skipped("T2-operator-no-role", "A token for the platform audience is refused to a user without the role", "TOOL_NOT_INSTALLED: az")
    got_token = code == 0 and "accessToken" in out
    ev = {"exit_code": code, "aad_error": bool(re.search(r"AADSTS\d+", err or ""))}
    if got_token:
        return failed("T2-operator-no-role", "A token for the platform audience is refused to a user without the role", "a token was issued to the operator for tf-platform-demo", **ev)
    return passed("T2-operator-no-role", "A token for the platform audience is refused to a user without the role", **ev) if ev["aad_error"] else skipped(
        "T2-operator-no-role", "A token for the platform audience is refused to a user without the role", "INCONCLUSIVE: refused, but not with an AADSTS error (not signed in?)", **ev)


PASSWORD_PATTERN = re.compile(r"(?i)\b(password|passwd|pwd)\b[\"']?\s*[:=]\s*[\"']?(?![\$<{%\[]|None|null|true|false|\*|\.\.\.|REDACTED|redacted|changeme|example)([A-Za-z0-9!@#$%^&*()_+=\-]{10,})")
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".build", "dist", "out", "apm_modules"}
SKIP_FILE_HINTS = ("test", "Test-", "fixture", ".lock", "package-lock", ".svg", ".pdf", ".png", ".ttf", ".pyc")


def _looks_like_a_password(value: str) -> bool:
    """A generated password mixes letters, digits and a symbol; an identifier such as ``New-RandomPassword`` or ``$password`` does not."""
    return bool(re.search(r"[A-Za-z]", value) and re.search(r"\d", value) and re.search(r"[!@#$%^&*()_+=]", value))


def password_grep(roots: Iterable[Path], extra_allow: Iterable[str] = ()) -> TestResult:
    """T6: a password-pattern grep over the repository, ``.azure/`` and the run's own logs. Test fixtures and lock files are not scanned; every hit is reported as ``file:line`` (never the value)."""
    allow = tuple(extra_allow)
    hits: list[str] = []
    scanned = 0
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if not p.is_file() or any(part in SKIP_DIRS for part in p.parts) or any(h in p.name for h in SKIP_FILE_HINTS) or "tests" in p.parts:
                continue
            if p.stat().st_size > 2_000_000 or p.suffix.lower() in (".pdf", ".png", ".jpg", ".ttf", ".zip", ".whl", ".woff", ".woff2", ".ico"):
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            scanned += 1
            for n, line in enumerate(text.splitlines(), 1):
                m = PASSWORD_PATTERN.search(line)
                if m and _looks_like_a_password(m.group(2)) and not any(a in line for a in allow):
                    hits.append(f"{p.relative_to(REPO_ROOT) if REPO_ROOT in p.parents else p}:{n}")
    ev = {"files_scanned": scanned, "hits": hits[:25], "hit_count": len(hits)}
    return failed("T6-password-grep", "No password pattern in the repository, .azure/ or logs", f"{len(hits)} hit(s)", **ev) if hits else passed("T6-password-grep", "No password pattern in the repository, .azure/ or logs", **ev)


def _images_of(item: Mapping[str, Any]) -> list[str]:
    """Every container image of a Container App or job: ``properties.template.containers[*].image`` plus init containers (the ClamAV sidecar is one of the containers)."""
    props = item.get("properties") if isinstance(item.get("properties"), dict) else item
    tpl = (props or {}).get("template") or {}
    images = [c.get("image") for key in ("containers", "initContainers") for c in (tpl.get(key) or []) if isinstance(c, dict)]
    return [i for i in images if isinstance(i, str) and i]


def live_images(facts: EstateFacts, cmd: Cmd = run_cmd) -> tuple[dict[str, list[str]] | None, str]:
    """The images the Container Apps and jobs of the resource group run RIGHT NOW (ARM read: ``az containerapp list`` and ``az containerapp job list``), keyed ``app:<name>`` / ``job:<name>``.
    ``(None, reason)`` when they cannot be read."""
    found: dict[str, list[str]] = {}
    for kind, args in (("app", ["az", "containerapp", "list", "-g", facts.resource_group, "-o", "json"]), ("job", ["az", "containerapp", "job", "list", "-g", facts.resource_group, "-o", "json"])):
        code, out, _ = cmd(args, 180)
        if code == 127:
            return None, "TOOL_NOT_INSTALLED: az"
        try:
            items = json.loads(out) if code == 0 else None
        except ValueError:
            items = None
        if not isinstance(items, list):
            return None, f"INCONCLUSIVE: the {kind} list could not be read (exit {code}; signed in to Azure? AZURE_CONFIG_DIR?)"
        for it in items:
            if isinstance(it, dict):
                found[f"{kind}:{it.get('name', '?')}"] = _images_of(it)
    return found, ""


def image_digests(values: Mapping[str, str], facts: EstateFacts | None = None, cmd: Cmd = run_cmd) -> TestResult:
    """T10: every container image is referenced by digest (``@sha256:``). The authority is the LIVE estate: the images the Container Apps and the ops-runner job run now (ARM read), not only the azd
    environment's ``SERVICE_*_IMAGE_NAME`` (a proxy that can differ from what runs). Without a resource group in the environment only the azd values are checked and the evidence says so; with one,
    an unreadable live estate is a SKIP, never a pass on the proxy alone."""
    title = "Image references are digest-pinned"
    refs = {k: v for k, v in values.items() if k.endswith("_IMAGE_NAME") and v}
    bad_env = sorted(k for k, v in refs.items() if "@sha256:" not in v)
    live: dict[str, list[str]] | None = None
    note = "NEEDS_CONFIG: resource group (azd env AZURE_RESOURCE_GROUP); only the azd environment was checked"
    if facts is not None and facts.resource_group:
        live, note = live_images(facts, cmd)
    unpinned = [{"resource": k, "image": i[:160]} for k, imgs in (live or {}).items() for i in imgs if "@sha256:" not in i]
    ev: dict[str, Any] = {"azd_env_checked": len(refs), "azd_env_unpinned": bad_env, "live_checked": live is not None}
    if live is not None:
        ev.update(live_resources=len(live), live_images=sum(len(v) for v in live.values()), live_unpinned=unpinned[:20], live_unpinned_count=len(unpinned))
    else:
        ev["live_note"] = note
    if live is not None and not live:
        return skipped("T10-image-digests", title, "INCONCLUSIVE: no Container App or job was listed in the resource group", **ev)
    if bad_env or unpinned:
        parts = ([f"{len(unpinned)} live image(s) run without @sha256: (mutable tag)"] if unpinned else []) + ([f"{len(bad_env)} azd reference(s) without @sha256:"] if bad_env else [])
        return failed("T10-image-digests", title, "; ".join(parts), missing=bad_env, **ev)
    if live is None and not facts_missing_config(note):
        return skipped("T10-image-digests", title, note, **ev)
    if live is None and not refs:
        return skipped("T10-image-digests", title, "NEEDS_CONFIG: no SERVICE_*_IMAGE_NAME values in the azd environment and no resource group to read the live images", **ev)
    return passed("T10-image-digests", title, checked=len(refs), **ev)


def facts_missing_config(note: str) -> bool:
    return note.startswith("NEEDS_CONFIG")


PIP_AUDIT_TIMEOUT_S = 300.0              # per lock file; override with the environment variable TF_PIP_AUDIT_TIMEOUT_S or the ``pip_timeout`` argument
PIP_AUDIT_SOCKET_TIMEOUT_S = 30          # pip-audit's own HTTP timeout to the advisory service (its default is 15)
_PIP_ID = "T10-pip-audit"
_PIP_TITLE = "pip-audit finds no known vulnerability"


def pip_audit_timeout(explicit: float | None = None) -> float:
    if explicit is not None:
        return float(explicit)
    try:
        return float(os.environ.get("TF_PIP_AUDIT_TIMEOUT_S", "") or PIP_AUDIT_TIMEOUT_S)
    except ValueError:
        return PIP_AUDIT_TIMEOUT_S


def pip_audit_vulns(stdout: str) -> list[dict[str, Any]] | None:
    """The vulnerabilities in the JSON of ``pip-audit --format json`` as ``{"package", "version", "id", "aliases", "fix_versions"}``; ``None`` when the output is not that JSON (an error, not a clean audit).
    pip-audit reports advisories WITHOUT a severity (OSV and PyPI records are not scored by it), so the runner cannot tell High from Low: any known vulnerability is a finding."""
    try:
        data = json.loads(stdout)
        deps = data["dependencies"] if isinstance(data, dict) else data
        found = []
        for d in deps:
            for v in d.get("vulns") or []:
                found.append({"package": d.get("name"), "version": d.get("version"), "id": v.get("id"), "aliases": list(v.get("aliases") or [])[:4], "fix_versions": list(v.get("fix_versions") or [])[:4]})
        return found
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def pip_audit_locks(cmd: Cmd = run_cmd, *, timeout: float | None = None, clock: Clock | None = None, locks: Sequence[Path] | None = None) -> TestResult:
    """T10: ``pip-audit`` over every ``requirements.lock`` (9 of them), one process per file with its own timeout (``TF_PIP_AUDIT_TIMEOUT_S``, default 300 s). The locks are fully pinned with hashes, so
    ``--require-hashes --no-deps --disable-pip`` makes pip-audit read the file and ask the advisory service only (no virtual environment is built for resolution, which is what timed out before).
    The HTTP cache lives in ``Demo/.build/pip-audit-cache``. Every file is audited even after a problem; the evidence lists, per file, the seconds, the exit code and the result.
    FAIL: any vulnerability (ids, aliases and fix versions listed; pip-audit gives no severity, so no High/Critical filter is possible). SKIP ``TOOL_TIMEOUT`` (the files that timed out are named),
    ``TOOL_FAILED`` (an error that is not a finding) or ``TOOL_NOT_INSTALLED``. A finding wins over a timeout; a timeout is never a pass."""
    clock = clock or Clock()
    limit = pip_audit_timeout(timeout)
    files = list(locks) if locks is not None else sorted((DEMO_ROOT / "src").glob("*/requirements.lock"))
    if not files:
        return skipped(_PIP_ID, _PIP_TITLE, "NEEDS_CONFIG: no requirements.lock files")
    cache = str(DEMO_ROOT / ".build" / "pip-audit-cache")
    per_file: list[dict[str, Any]] = []
    vulns: list[dict[str, Any]] = []
    for lock in files:
        rel = str(lock.relative_to(DEMO_ROOT)) if DEMO_ROOT in lock.parents else str(lock)
        t0 = clock.monotonic()
        code, so, se = cmd([sys.executable, "-m", "pip_audit", "--require-hashes", "--no-deps", "--disable-pip", "-r", str(lock), "--format", "json", "--progress-spinner", "off",
                            "--timeout", str(PIP_AUDIT_SOCKET_TIMEOUT_S), "--cache-dir", cache], limit)
        row: dict[str, Any] = {"lock": rel, "seconds": round(clock.monotonic() - t0, 1), "exit": code}
        if code == 127 or "No module named pip_audit" in se:
            return skipped(_PIP_ID, _PIP_TITLE, "TOOL_NOT_INSTALLED: pip-audit (uv pip install --python Demo/.build/e2e-venv pip-audit)")
        found = pip_audit_vulns(so) if code in (0, 1) else None
        if code == 124:
            row["result"] = "timeout"
        elif found:
            row["result"], row["vulnerabilities"] = "vulnerable", len(found)
            vulns.extend({**v, "lock": rel} for v in found)
        elif code == 0 and found is not None:
            row["result"] = "clean"
        else:
            row["result"], row["error"] = "failed", redact((se or "").strip()[-200:])       # exit 1 without parsable findings is an error, not a finding
        per_file.append(row)
    ev: dict[str, Any] = {"locks": len(files), "timeout_s": limit, "flags": "--require-hashes --no-deps --disable-pip", "files": per_file, "seconds_total": round(sum(r["seconds"] for r in per_file), 1)}
    timed_out = [r["lock"] for r in per_file if r["result"] == "timeout"]
    errored = [r["lock"] for r in per_file if r["result"] == "failed"]
    if vulns:
        ids = sorted({str(v["id"]) for v in vulns})
        return failed(_PIP_ID, _PIP_TITLE, f"{len(vulns)} vulnerable package version(s) in {len({v['lock'] for v in vulns})} lock file(s): {', '.join(ids[:8])}{' ...' if len(ids) > 8 else ''} (pip-audit gives no severity)",
                      vulnerabilities=vulns[:30], vulnerability_ids=ids[:40], **ev)
    if timed_out:
        return skipped(_PIP_ID, _PIP_TITLE, f"TOOL_TIMEOUT: pip-audit did not finish within {int(limit)} s for {', '.join(timed_out)} (set TF_PIP_AUDIT_TIMEOUT_S; offline or a slow advisory service)", **ev)
    if errored:
        return skipped(_PIP_ID, _PIP_TITLE, f"TOOL_FAILED: pip-audit failed for {', '.join(errored)} (offline? see the evidence for the error)", **ev)
    return passed(_PIP_ID, _PIP_TITLE, **ev)


def dependency_audit(cmd: Cmd = run_cmd, *, pip_timeout: float | None = None, clock: Clock | None = None) -> list[TestResult]:
    """T10: ``pip-audit`` (any known vulnerability fails: it reports no severity) and ``npm audit --audit-level=high`` (High or Critical). A missing tool, a timeout or no network to the advisory
    database is a SKIP with the reason, never a pass."""
    out: list[TestResult] = [pip_audit_locks(cmd, timeout=pip_timeout, clock=clock)]
    web = DEMO_ROOT / "src" / "workbench" / "web"
    code, so, se = cmd(["npm", "audit", "--audit-level=high", "--prefix", str(web)], 300)
    if code == 127:
        out.append(skipped("T10-npm-audit", "npm audit finds no High or Critical vulnerability", "TOOL_NOT_INSTALLED: npm"))
    elif code == 0:
        out.append(passed("T10-npm-audit", "npm audit finds no High or Critical vulnerability"))
    elif re.search(r"ENOTFOUND|EAI_AGAIN|ETIMEDOUT|ECONNRESET|network|registry", (so + se), re.I) and not re.search(r"\b(high|critical)\b", so, re.I):
        out.append(skipped("T10-npm-audit", "npm audit finds no High or Critical vulnerability", f"OFFLINE: the advisory service was not reachable (exit {code})"))
    else:
        out.append(failed("T10-npm-audit", "npm audit finds no High or Critical vulnerability", f"exit {code}: High or Critical findings"))
    return out


_LOG_ID = "T10-log-jwt-prefix"
LOG_TABLES = ("ContainerAppConsoleLogs", "ContainerAppConsoleLogs_CL", "ContainerAppSystemLogs", "ContainerAppSystemLogs_CL", "AppTraces", "AppRequests", "AppExceptions", "AppDependencies",
              "FunctionAppLogs", "ApiManagementGatewayLogs")
CONTAINER_APP_LOG_TABLES = ("ContainerAppConsoleLogs", "ContainerAppConsoleLogs_CL")
LOG_ANALYTICS_RESOURCE = "https://api.loganalytics.io"
JWKS_MARKER = "OIDC Keys downloaded"                   # the Easy Auth middleware logs the PUBLIC tenant signing keys (a JWKS, not a token)


LA_TIMESPAN = "P1D"                                    # ISO-8601 duration, the API's own window; the query filters on TimeGenerated too


def jwt_log_query(prefix: str, tables: Sequence[str] = LOG_TABLES, window: str = "1d") -> str:
    """The KQL the log test runs. With several tables: a union (``isfuzzy=true``, so a table the workspace does not have is skipped) and, per table (``$table``), the rows scanned, the public JWKS lines and the
    rows that hold a JWT-shaped string: ``<prefix>`` + base64url, a dot, ``<prefix>`` + base64url, a dot, the signature. ``matches regex`` is case-sensitive. With one table: the same without ``by``.
    No double quote, percent sign or caret in the text; backslashes only in the verbatim regex string (``@'...'``)."""
    shape = f"{prefix}[A-Za-z0-9_-]{{10,}}\\.{prefix}[A-Za-z0-9_-]{{10,}}\\.[A-Za-z0-9_-]*"
    multi = len(tables) > 1
    head = f"union isfuzzy=true {', '.join(tables)}" if multi else tables[0]
    return (f"{head} "
            f"| where TimeGenerated > ago({window}) "
            "| extend RowText = tostring(pack_all()) "
            f"| summarize Scanned = count(), JwksLines = countif(RowText contains '{JWKS_MARKER}'), "
            f"Hits = countif(RowText matches regex @'{shape}' and not(RowText contains '{JWKS_MARKER}'))" + (" by SourceTable = $table" if multi else ""))


def la_request_body(query: str, timespan: str = LA_TIMESPAN) -> bytes:
    """The JSON body of ``POST /v1/workspaces/<id>/query``: ``{"query": ..., "timespan": ...}`` as pure ASCII (``ensure_ascii``), so there is no byte-order mark and no encoding to get wrong;
    a backslash of the regex is escaped once by the JSON encoder and arrives unescaped in the query."""
    return json.dumps({"query": query, "timespan": timespan}, ensure_ascii=True).encode("ascii")


def _la_post(cmd: Cmd, workspace: str, query: str) -> tuple[int, str, str]:
    """``az rest --method post`` to the Log Analytics API with the body in a temporary file (no quoting through ``cmd.exe``); the file is removed afterwards."""
    fd, path = tempfile.mkstemp(prefix="tfe2e-la-", suffix=".json")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(la_request_body(query))
        return cmd(["az", "rest", "--method", "post", "--url", f"{LOG_ANALYTICS_RESOURCE}/v1/workspaces/{workspace}/query", "--resource", LOG_ANALYTICS_RESOURCE,
                    "--headers", "Content-Type=application/json", "--body", "@" + path, "-o", "json"], 240)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _la_error_codes(err: str) -> list[str]:
    """The error codes of a Log Analytics error body, outer to inner (``BadArgumentError`` > ``SemanticError`` > ``SEM0100``): the outer message is the same for every bad query, the inner code says why."""
    return re.findall(r'"code"\s*:\s*"([^"]+)"', err or "")[:6]


def _la_rows(payload: Any) -> list[dict[str, Any]] | None:
    """The rows of a Log Analytics query answer (``{"tables": [{"columns": [...], "rows": [[...]]}]}``) as dictionaries; ``None`` when it does not have that shape."""
    try:
        t = payload["tables"][0]
        cols = [c["name"] for c in t["columns"]]
        return [dict(zip(cols, row)) for row in t["rows"]]
    except (KeyError, IndexError, TypeError):
        return None


def log_query_no_tokens(facts: EstateFacts, cmd: Cmd = run_cmd) -> TestResult:
    """T10: after the smoke run, a Log Analytics query finds no JWT-shaped string in the app and platform logs of the last day. The query goes through ``az rest`` to ``api.loganalytics.io`` (no CLI extension
    needed; ``AZURE_CONFIG_DIR`` is inherited). The prefix is built at run time so that this file and every result written by the runner stay free of it. The evidence holds, per table, the rows scanned
    and the hits, and the query with the prefix masked. A run that scanned nothing, or no Container Apps console log, is inconclusive (a SKIP), never a pass."""
    prefix = "ey" + "J"
    title = "No bearer token in the logs after the run"
    if not facts.log_analytics_workspace_id:
        return skipped(_LOG_ID, title, "NEEDS_CONFIG: Log Analytics workspace id (azd env LOG_ANALYTICS_WORKSPACE_ID)")
    ws = facts.log_analytics_workspace_id
    shape = jwt_log_query(prefix).replace(prefix, "<JWT-PREFIX>")
    code, out, err = _la_post(cmd, ws, jwt_log_query(prefix))
    if code == 127:
        return skipped(_LOG_ID, title, "TOOL_NOT_INSTALLED: az")
    mode, union_error, tables = "union", None, {}
    if code == 0:
        try:
            rows = _la_rows(json.loads(out))
        except ValueError:
            rows = None
        if rows is None:
            return skipped(_LOG_ID, title, "INCONCLUSIVE: the query result could not be read (ingestion delay up to 5 minutes; run again)", query_shape=shape)
        tables = {str(r.get("SourceTable")): {"scanned": int(r.get("Scanned") or 0), "hits": int(r.get("Hits") or 0), "jwks_lines": int(r.get("JwksLines") or 0)} for r in rows}
    else:
        codes = _la_error_codes(err)
        union_error = {"exit": code, "codes": codes, "message": redact((err or "").strip()[:900])}
        if not any(c in ("BadArgumentError", "SemanticError", "SyntaxError") or c.startswith(("SEM", "SYN")) for c in codes):       # not a problem of the query: no point in asking again
            return skipped(_LOG_ID, title, f"INCONCLUSIVE: the log query failed (exit {code}; codes {' > '.join(codes) or 'none'}): {redact((err or '').strip()[:120])}", query_shape=shape, error=union_error)
        mode = "per-table"                                           # the union was refused: ask each table on its own; a table the workspace does not have is simply absent
        for t in LOG_TABLES:
            c2, o2, e2 = _la_post(cmd, ws, jwt_log_query(prefix, (t,)))
            if c2 != 0:
                c2codes = _la_error_codes(e2)
                if "SEM0100" in c2codes or "Failed to resolve" in (e2 or ""):
                    tables[t] = {"scanned": 0, "hits": 0, "jwks_lines": 0, "absent": True}
                    continue
                return skipped(_LOG_ID, title, f"INCONCLUSIVE: the log query failed for {t} (exit {c2}; codes {' > '.join(c2codes) or 'none'})", query_shape=shape, error=union_error,
                               table_error={"table": t, "message": redact((e2 or "").strip()[:500])})
            try:
                r1 = (_la_rows(json.loads(o2)) or [{}])[0]
            except ValueError:
                r1 = {}
            tables[t] = {"scanned": int(r1.get("Scanned") or 0), "hits": int(r1.get("Hits") or 0), "jwks_lines": int(r1.get("JwksLines") or 0)}
    hits = sum(t["hits"] for t in tables.values())
    scanned = sum(t["scanned"] for t in tables.values())
    ev = {"window": "1d", "mode": mode, "tables": tables, "tables_with_rows": sorted(k for k, v in tables.items() if v["scanned"]), "rows_scanned": scanned, "rows": hits,
          "jwks_lines_not_counted": sum(t["jwks_lines"] for t in tables.values()), "query_shape": shape}
    if union_error:
        ev["union_error"] = union_error
    if hits:
        return failed(_LOG_ID, title, f"{hits} row(s) contain a JWT-shaped string (tables: {sorted(k for k, v in tables.items() if v['hits'])})", **ev)
    if not any(tables.get(t, {}).get("scanned") for t in CONTAINER_APP_LOG_TABLES):
        return skipped(_LOG_ID, title, "INCONCLUSIVE: no Container Apps console log row was scanned in the last day (ingestion delay up to 5 minutes, or the table is not in the workspace); a scan that saw nothing proves nothing", **ev)
    return passed(_LOG_ID, title, **ev)


def _arm_json(cmd: Cmd, args: Sequence[str], timeout: float = 120.0) -> tuple[Any, str]:
    """An ARM read through ``az ... -o json``: ``(parsed json, "")`` or ``(None, reason)``."""
    code, out, err = cmd(list(args), timeout)
    if code == 127:
        return None, "TOOL_NOT_INSTALLED: az"
    if code != 0:
        return None, f"INCONCLUSIVE: ARM read failed (exit {code}; signed in to Azure? AZURE_CONFIG_DIR?) {redact((err or '').strip()[:120])}".strip()
    try:
        return json.loads(out), ""
    except ValueError:
        return None, "INCONCLUSIVE: ARM answer not readable"


def _prop(doc: Mapping[str, Any], name: str) -> Any:
    """A property of an ARM resource as ``az`` prints it: flattened at the top level for most commands, under ``properties`` for some."""
    if name in doc:
        return doc[name]
    p = doc.get("properties")
    return p.get(name) if isinstance(p, dict) else None


def _approved_private_endpoints(doc: Mapping[str, Any], cmd: Cmd) -> tuple[int | None, int]:
    """``(approved private endpoint connections, all connections)`` of a resource; the inline list when ``az show`` prints it, else ``az network private-endpoint-connection list --id``. ``None``: unreadable."""
    conns = _prop(doc, "privateEndpointConnections")
    if conns is None and doc.get("id"):
        conns, _ = _arm_json(cmd, ["az", "network", "private-endpoint-connection", "list", "--id", str(doc["id"]), "-o", "json"])
    if not isinstance(conns, list):
        return None, 0
    status = lambda c: str((_prop(c, "privateLinkServiceConnectionState") or c.get("privateLinkServiceConnectionState") or {}).get("status", "")).lower()       # noqa: E731
    return sum(1 for c in conns if isinstance(c, dict) and status(c) == "approved"), len(conns)


def key_vault_arm_posture(doc: Mapping[str, Any], cmd: Cmd = run_cmd) -> tuple[list[str], dict[str, Any]]:
    """The private posture of a Key Vault from its ARM description: ``(problems, evidence)``. Private means ``publicNetworkAccess`` Disabled, ``networkAcls.defaultAction`` Deny, no IP rules, no
    virtual-network rules and at least one APPROVED private endpoint connection."""
    acl = _prop(doc, "networkAcls") or {}
    public, action = _prop(doc, "publicNetworkAccess"), acl.get("defaultAction")
    ips, vnets = len(acl.get("ipRules") or []), len(acl.get("virtualNetworkRules") or [])
    approved, total = _approved_private_endpoints(doc, cmd)
    ev = {"publicNetworkAccess": public, "defaultAction": action, "ip_rules": ips, "vnet_rules": vnets, "private_endpoints_approved": approved, "private_endpoints_total": total}
    problems = []
    if str(public).lower() != "disabled":
        problems.append(f"publicNetworkAccess is {public}")
    if str(action).lower() != "deny":
        problems.append(f"networkAcls.defaultAction is {action}")
    if ips:
        problems.append(f"{ips} IP rule(s)")
    if vnets:
        problems.append(f"{vnets} virtual-network rule(s)")
    if not approved:
        problems.append("no approved private endpoint connection" if approved == 0 else "private endpoint connections unreadable")
    return problems, ev


def storage_arm_posture(doc: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """The private posture of a storage account: ``publicNetworkAccess`` Disabled, ``networkRuleSet.defaultAction`` Deny, no IP rules."""
    rules = _prop(doc, "networkRuleSet") or {}
    public, action, ips = _prop(doc, "publicNetworkAccess"), rules.get("defaultAction"), len(rules.get("ipRules") or [])
    ev = {"publicNetworkAccess": public, "defaultAction": action, "ip_rules": ips, "allowSharedKeyAccess": _prop(doc, "allowSharedKeyAccess")}
    problems = []
    if str(public).lower() != "disabled":
        problems.append(f"publicNetworkAccess is {public}")
    if str(action).lower() != "deny":
        problems.append(f"networkRuleSet.defaultAction is {action}")
    if ips:
        problems.append(f"{ips} IP rule(s)")
    return problems, ev


def _az_access_token(cmd: Cmd, resource: str) -> str | None:
    code, out, _ = cmd(["az", "account", "get-access-token", "--resource", resource, "--query", "accessToken", "-o", "tsv"], 60)
    tok = out.strip() if code == 0 else ""
    if tok.count(".") == 2:
        register_secret(tok)                                    # masked in every message and result, whatever happens
        return tok
    return None


def _scope_args(facts: EstateFacts) -> list[str]:
    return ["-g", facts.resource_group] if facts.resource_group else []


def private_posture(facts: EstateFacts, http: ApiClient, *, resolver: Callable[[str], list[str]] | None = None, cmd: Cmd = run_cmd) -> list[TestResult]:
    """T13: the Blob, Key Vault and SQL data planes are closed to the operator machine.

    * **Key Vault** answers 401 to a request without a token BEFORE it looks at the network, and 403 ``ForbiddenByRbac`` to a caller without a data role: an unauthenticated probe can never show
      ``ForbiddenByConnection``, so a 401 is no evidence either way. PASS: ARM shows ``publicNetworkAccess`` Disabled, ``defaultAction`` Deny, no IP or virtual-network rules and an approved private
      endpoint; or (ARM unreadable) an authenticated data-plane call answers 403 ``ForbiddenByConnection``. FAIL: public access Enabled, default Allow, rules, or a 200.
    * **Blob**: the unauthenticated probe answers 403 ``AuthorizationFailure`` (or no connection) AND ARM shows the account private (when ARM can be read).
    * **SQL** (no TDS client needed): ARM shows ``publicNetworkAccess`` Disabled and 0 firewall rules; an optional ``sqlcmd`` (go-sqlcmd) call that fails with error 47073 adds the live refusal. With ARM
      unreadable and no sqlcmd the result is inconclusive (a SKIP), never a pass."""
    out: list[TestResult] = []
    title_b, title_k, title_s = "Blob data plane is closed to the operator machine", "Key Vault data plane is closed to the operator machine", "SQL is closed to the operator machine"
    # ---- Blob
    if facts.storage_account:
        r = http.request("GET", f"https://{facts.storage_account}.blob.core.windows.net/?comp=list", retry_5xx=False, timeout=30)
        probe_ok = r.status == 0 or (r.status == 403 and "AuthorizationFailure" in r.text())
        ev = {"probe_status": r.status, "transport_error": r.error}
        doc, why = _arm_json(cmd, ["az", "storage", "account", "show", "-n", facts.storage_account, *_scope_args(facts), "-o", "json"])
        problems: list[str] = []
        if isinstance(doc, dict):
            problems, arm = storage_arm_posture(doc)
            ev["arm"] = arm
        else:
            ev["arm"] = f"unavailable: {why}"
        if not probe_ok:
            out.append(failed("T13-blob", title_b, f"HTTP {r.status}: the request passed the network layer (expected AuthorizationFailure or no connection)", **ev))
        elif problems:
            out.append(failed("T13-blob", title_b, "ARM: " + "; ".join(problems), **ev))
        else:
            out.append(passed("T13-blob", title_b, **ev))
    else:
        out.append(skipped("T13-blob", title_b, "NEEDS_CONFIG: storage account name (azd env STORAGE_DATA_ACCOUNT)"))
    # ---- Key Vault
    if facts.key_vault_uri:
        base = facts.key_vault_uri.rstrip("/")
        r = http.request("GET", base + "/keys?api-version=7.4", retry_5xx=False, timeout=30)
        ev = {"unauthenticated_probe_status": r.status, "transport_error": r.error}
        doc, why = _arm_json(cmd, ["az", "keyvault", "show", "-n", facts.key_vault_name, *_scope_args(facts), "-o", "json"]) if facts.key_vault_name else (None, "NEEDS_CONFIG: vault name")
        if r.status == 200:
            out.append(failed("T13-keyvault", title_k, "HTTP 200 without a token: the vault data plane answers publicly", **ev))
        elif isinstance(doc, dict):
            problems, arm = key_vault_arm_posture(doc, cmd)
            ev["arm"] = arm
            out.append(failed("T13-keyvault", title_k, "ARM: " + "; ".join(problems), **ev) if problems else passed("T13-keyvault", title_k, decided_by="arm", **ev))
        else:
            ev["arm"] = f"unavailable: {why}"
            tok = _az_access_token(cmd, "https://vault.azure.net")
            if tok:
                a = http.request("GET", base + "/keys?api-version=7.4", token=tok, retry_5xx=False, timeout=30)
                ev["authenticated_probe_status"], ev["authenticated_probe_code"] = a.status, a.code or ("ForbiddenByConnection" if "ForbiddenByConnection" in a.text() else None)
                if a.status == 403 and "ForbiddenByConnection" in a.text():
                    out.append(passed("T13-keyvault", title_k, decided_by="authenticated-probe", **ev))
                    return out + _sql_posture(facts, title_s, resolver, cmd)
                if a.status == 200:
                    out.append(failed("T13-keyvault", title_k, "HTTP 200 with a token: the vault data plane answers from the operator machine", **ev))
                    return out + _sql_posture(facts, title_s, resolver, cmd)
            out.append(skipped("T13-keyvault", title_k, f"INCONCLUSIVE: ARM was not readable ({why}) and the authenticated probe did not answer ForbiddenByConnection (a 401 challenge, or 403 ForbiddenByRbac, "
                                                      "does not show the network layer)", **ev))
    else:
        out.append(skipped("T13-keyvault", title_k, "NEEDS_CONFIG: Key Vault URI"))
    out.extend(_sql_posture(facts, title_s, resolver, cmd))
    return out


def _sql_posture(facts: EstateFacts, title: str, resolver: Callable[[str], list[str]] | None, cmd: Cmd) -> list[TestResult]:
    if not facts.sql_server_fqdn:
        return [skipped("T13-sql", title, "NEEDS_CONFIG: SQL server FQDN")]
    resolve = resolver or (lambda h: sorted({i[4][0] for i in socket.getaddrinfo(h, 1433, proto=socket.IPPROTO_TCP)}))
    try:
        addrs = resolve(facts.sql_server_fqdn)
    except OSError:
        addrs = []
    ev: dict[str, Any] = {"resolved_addresses": len(addrs)}
    # optional live refusal: go-sqlcmd with the default Entra credential; error 47073 = public network access denied
    code, so, se = cmd(["sqlcmd", "-S", facts.sql_server_fqdn, "--authentication-method", "ActiveDirectoryDefault", "-Q", "SELECT 1", "-l", "15"], 60)
    refused = code not in (0, 127) and "47073" in (so + se)
    if code == 127:
        ev["sqlcmd"] = "not installed (optional; winget install sqlcmd)"
    elif code == 0:
        return [failed("T13-sql", title, "sqlcmd connected and ran a query from the operator machine", sqlcmd="connected", **ev)]
    else:
        ev["sqlcmd"] = "error 47073 (public network access denied)" if refused else f"failed without 47073 (exit {code}): inconclusive"
    if not (facts.resource_group and facts.sql_server_name):
        return [passed("T13-sql", title, decided_by="sqlcmd", **ev)] if refused else [skipped("T13-sql", title, "NEEDS_CONFIG: resource group and SQL server name for the ARM read, or sqlcmd for the live refusal", **ev)]
    srv, why = _arm_json(cmd, ["az", "sql", "server", "show", "-g", facts.resource_group, "-n", facts.sql_server_name, "-o", "json"])
    rules, why2 = _arm_json(cmd, ["az", "sql", "server", "firewall-rule", "list", "-g", facts.resource_group, "-s", facts.sql_server_name, "-o", "json"])
    if isinstance(srv, dict) and isinstance(rules, list):
        public = _prop(srv, "publicNetworkAccess")
        ev["arm"] = {"publicNetworkAccess": public, "firewall_rules": len(rules)}
        problems = ([f"publicNetworkAccess is {public}"] if str(public).lower() != "disabled" else []) + ([f"{len(rules)} firewall rule(s)"] if rules else [])
        return [failed("T13-sql", title, "ARM: " + "; ".join(problems), **ev)] if problems else [passed("T13-sql", title, decided_by="arm", **ev)]
    ev["arm"] = f"unavailable: {why or why2}"
    return [passed("T13-sql", title, decided_by="sqlcmd", **ev)] if refused else [skipped("T13-sql", title, f"INCONCLUSIVE: ARM was not readable ({why or why2}) and no sqlcmd refusal (error 47073) was seen", **ev)]


SIGN_ROLES = ("Key Vault Crypto User", "Key Vault Crypto Officer", "Key Vault Administrator")      # built-in roles whose data actions include keys/sign


def signing_key_roles(facts: EstateFacts, cmd: Cmd = run_cmd) -> TestResult:
    """T4 (role listing): on the signing key only the approval service identity holds a role that can sign (ARM read of the assignments at the key scope, inherited ones included). The verifier, workflow,
    simulator and workbench identities may hold the public-reader role only. The live 403 from Key Vault needs the verifier identity itself and stays a deferred SKIP (T4-verifier-sign)."""
    title = "Only the approval service identity can sign with the approval key"
    if not (facts.key_vault_name and facts.approval_principal_id):
        return skipped("T4-key-roles", title, "NEEDS_CONFIG: Key Vault URI and approval-service principal id (azd env KEY_VAULT_URI, ID_APPROVAL_SERVICE_PRINCIPAL_ID)")
    vault, why = _arm_json(cmd, ["az", "keyvault", "show", "-n", facts.key_vault_name, *_scope_args(facts), "-o", "json"])
    if not isinstance(vault, dict) or not vault.get("id"):
        return skipped("T4-key-roles", title, why or "INCONCLUSIVE: the vault id could not be read")
    scope = f"{vault['id']}/keys/{facts.signing_key_name}"
    rows, why = _arm_json(cmd, ["az", "role", "assignment", "list", "--scope", scope, "--include-inherited", "-o", "json"])
    if not isinstance(rows, list):
        return skipped("T4-key-roles", title, why or "INCONCLUSIVE: the role assignments could not be read")
    signers = {r.get("principalId") for r in rows if isinstance(r, dict) and r.get("roleDefinitionName") in SIGN_ROLES}
    others = sorted(signers - {facts.approval_principal_id})
    ev = {"key": facts.signing_key_name, "assignments": len(rows), "signing_principals": len(signers), "other_signing_principals": len(others),
          "roles_seen": sorted({str(r.get("roleDefinitionName")) for r in rows if isinstance(r, dict)})}
    if others:
        return failed("T4-key-roles", title, f"{len(others)} identity(ies) other than the approval service hold a signing role on the key", **ev)
    if facts.approval_principal_id not in signers:
        return failed("T4-key-roles", title, "the approval service identity holds no signing role on the key", **ev)
    return passed("T4-key-roles", title, **ev)


# ---------------------------------------------------------------------------------------------------------------- T12: layout cache
def layout_cache_hit(api: WorkbenchApi, ref: str, *, clock: Clock | None = None, timeout: float = 420.0) -> TestResult:
    """T12: a presentation registered from a pack that was already ingested shows ``layout_status = cache_hit`` for every document: Document Intelligence Layout was not called again (same SHA-256)."""
    clock = clock or Clock()
    deadline = clock.monotonic() + timeout
    docs: list[dict[str, Any]] = []
    while True:
        r = api.case("auditor", ref)
        docs = (r.data or {}).get("documents", []) if r.ok and isinstance(r.data, dict) else []
        if docs and all(d.get("layout_status") not in ("pending", None) for d in docs):
            break
        if clock.monotonic() >= deadline:
            return failed("T12-layout-cache", "Re-ingesting an identical file hits the layout cache", "timed out waiting for the layout of the re-ingested documents", documents=len(docs))
        clock.sleep(5)
    counts: dict[str, int] = {}
    for d in docs:
        counts[str(d.get("layout_status"))] = counts.get(str(d.get("layout_status")), 0) + 1
    clean = [d for d in docs if not d.get("quarantined")]
    ok = bool(clean) and all(d.get("layout_status") == "cache_hit" for d in clean)
    return passed("T12-layout-cache", "Re-ingesting an identical file hits the layout cache", layout_status=counts) if ok else failed(
        "T12-layout-cache", "Re-ingesting an identical file hits the layout cache", "a document called Layout again", layout_status=counts)
