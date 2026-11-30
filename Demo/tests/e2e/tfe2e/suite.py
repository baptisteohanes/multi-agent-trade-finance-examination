"""The security, edge and cost suite (Details section 17): runs the T-tests that a machine outside the VNet can run, writes ``security.json`` and a markdown table."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from . import crosschecks, security as sec
from .api import WorkbenchApi
from .config import DEMO_ROOT, REPO_ROOT, RunConfig
from .http import ApiClient
from .security import EstateFacts, TestResult
from .util import Clock, redact_obj


def run_suite(cfg: RunConfig, api: WorkbenchApi, http: ApiClient, *, env_values: Mapping[str, str] | None = None, ref: str | None = None, rm_ref: str | None = None,
              clock: Clock | None = None, include_slow: bool = True, log_dirs: list[Path] | None = None, cmd: Any = None) -> list[TestResult]:
    """``ref`` is a tradeops case still at intake (``--ref`` / ``-Ref``) for the upload allow-list test (else the first ``RECEIVED`` case tradeops can list; else that test SKIPs); ``rm_ref`` a seeded SC-1 case for the standalone RM crawl (the WF-5 scenario also crawls)."""
    facts = EstateFacts.from_env_values(env_values or {}, cfg.upn_domain)
    kw = {"cmd": cmd} if cmd is not None else {}
    results: list[TestResult] = []
    regs, errs = sec.load_registries()
    if errs:
        results.append(sec.failed("T1-registries", "Every route registry can be imported", f"{len(errs)} app(s) not importable: {errs}"))
    results.append(sec.unauthenticated_matrix(cfg, http, regs, clock=clock))
    results.append(sec.wrong_role_matrix(api, regs["workbench"], extra_roles=cfg.extra_roles)) if "workbench" in regs else None
    results.append(sec.user_token_on_service_routes(cfg, api, http, regs, clock=clock))
    results.append(sec.forged_approver_body(api))
    results.append(sec.edge_headers(cfg, http))
    results.append(sec.upload_allow_list(api, ref))
    results.append(sec.operator_token_without_role(cfg, **kw))
    results.append(sec.role_listing_users(facts, **kw))
    results.append(sec.role_listing_workbench(facts, **kw))
    results.append(sec.signing_key_roles(facts, **kw))
    results.append(sec.password_grep([REPO_ROOT / "Demo", DEMO_ROOT / ".azure", *(log_dirs or []), cfg.out_dir], extra_allow=()))
    results.append(sec.image_digests(env_values or {}, facts, **kw))
    results.extend(sec.private_posture(facts, http, **kw))
    head_code, head_out, _ = (cmd or sec.run_cmd)(["git", "rev-parse", "--short", "HEAD"], 15)
    results.extend(sec.direct_service_tests(head_out.strip() if head_code == 0 and head_out.strip() else None))
    if rm_ref:
        crawl = sec.crawl_relationship_manager(api, rm_ref)
        bad = crawl["findings"] or crawl["rm_status_outside_vocabulary"]
        results.append(sec.failed("T9-rm-crawl", "RM crawl finds no hold, screening, AML or G3 term", f"{len(crawl['findings'])} hit(s)", requests=crawl["requests"], findings=crawl["findings"][:10]) if bad else
                       sec.passed("T9-rm-crawl", "RM crawl finds no hold, screening, AML or G3 term", requests=crawl["requests"], reachable=len(crawl["reachable_routes"])))
    else:
        results.append(sec.skipped("T9-rm-crawl", "RM crawl finds no hold, screening, AML or G3 term", "NEEDS_PRESENTATION: pass --rm-ref of a seeded SC-1 case (scenario WF-5 runs the same crawl)"))
    if include_slow:
        results.append(sec.stale_auth_time(api, clock=clock))
        results.extend(sec.dependency_audit(**kw))
    results.extend(crosschecks.run_all())
    results.append(sec.log_query_no_tokens(facts, **kw))
    return results


def write_suite(results: list[TestResult], out: Path) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    counts = {s: sum(1 for r in results if r.status == s) for s in ("pass", "fail", "skip")}
    payload = {"schema": "tfe2e-security-v1", "counts": counts, "verdict": "FAIL" if counts["fail"] else ("PASS_WITH_SKIPS" if counts["skip"] else "PASS"), "tests": [r.to_json() for r in results]}
    (out / "security.json").write_text(json.dumps(redact_obj(payload, max_len=500), indent=2, ensure_ascii=False), encoding="utf-8")
    lines = ["# Security, edge and cost tests (Details section 17)", "", f"Verdict: **{payload['verdict']}** ({counts})", "", "| Test | Status | Reason |", "|---|---|---|"]
    lines += [f"| {r.id}: {r.title} | {r.status.upper()} | {r.reason[:140]} |" for r in results]
    (out / "security.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return payload
