"""Command line: ``python -m tfe2e <command>``.

Commands: ``list``, ``dry-run`` (no estate), ``packs`` (write the pack catalogue), ``run`` (scenarios), ``security`` (T-tests), ``crosscheck`` (static), ``all`` (crosscheck, security, run),
``signin-check`` (every persona signs in once, plus a step-up for the approver personas; nothing else is touched), ``agents-status`` (the six agent switches; ``--rearm <agent>`` re-arms one).
The PowerShell wrapper ``Demo/scripts/smoke/Run-Scenarios.ps1`` resolves the azd environment, seeds the run date, warms the estate and calls this module.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__, crosschecks, plan
from .api import WorkbenchApi
from .auth import AuthError, InteractiveProvider, PromptCredentialSource, RopcProvider, StdinCredentialSource
from .config import DEMO_ROOT, SIGNING_INTERACTIVE, SIGNING_ROPC, RunConfig, parse_dotenv, stepup_max_age_from_env
from .http import ApiClient, UrllibTransport
from .personas import SettingsError
from .scenarios import PackCatalog, load_scenarios
from .seedops import SeedOps
from .signincheck import failed, sign_in_personas, write_report
from .util import Clock, redact, utc_stamp

AUTO_SIGN_IN_TIMEOUT = 180.0        # an unattended sign-in that has not reached the workbench after this long is stuck (the operator timeout stays 600 s)


def _csv(value: str | None) -> list[str]:
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tfe2e", description="CS22 demo end-to-end scenario runner")
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--env", default="demo", help="azd environment name (reads Demo/.azure/<env>/.env)")
        sp.add_argument("--config", type=Path, help="JSON file with RunConfig fields (overrides the azd environment)")
        sp.add_argument("--run-date", help="YYYY-MM-DD used by the seed (decides credit references and presentation dates)")
        sp.add_argument("--pack-catalog", type=Path, help="pack catalogue JSON (from 'tfe2e packs'); default: resolved from the dataset generator")
        sp.add_argument("--out", type=Path, help="output folder (default Demo/tests/e2e/out, gitignored)")
        sp.add_argument("--critical", action="store_true", help="only the 23 demo-critical scenarios")
        sp.add_argument("--scenario", "-s", action="append", default=[], help="scenario ids (comma separated, repeatable)")

    common(sub.add_parser("list", help="list scenarios, tiers and actors"))
    d = sub.add_parser("dry-run", help="validate that every scenario maps to runner steps and checks; print the coverage table (no estate, no Azure)")
    common(d)
    d.add_argument("--markdown", action="store_true")
    pk = sub.add_parser("packs", help="write the pack catalogue for a run date (needs the dataset generator environment)")
    common(pk)
    for name, helptext in (("run", "run scenarios against the deployed estate"), ("security", "run the security, edge and cost tests"), ("all", "cross-checks, security tests, then the scenarios"),
                           ("signin-check", "sign every persona in once (plus one step-up for the approver personas); no presentation, no estate route; writes signin-check.md/json")):
        r = sub.add_parser(name, help=helptext)
        common(r)
        r.add_argument("--signing", choices=[SIGNING_INTERACTIVE, SIGNING_ROPC], default=SIGNING_INTERACTIVE, help="persona sign-in: recorded-interactive (default) or ropc-optin")
        r.add_argument("--i-have-a-ca-exclusion", action="store_true", help="REQUIRED for ropc-optin: the tenant owner granted a Conditional Access MFA exclusion for the demo-user group")
        r.add_argument("--credentials-stdin", action="store_true", help="ropc-optin: read {persona: password} JSON from stdin (the PowerShell wrapper feeds it); default: prompt with getpass")
        r.add_argument("--smoke-client-id", help="tf-demo-smoke client ID (ropc-optin only)")
        r.add_argument("--workbench-url"); r.add_argument("--workbench-client-id"); r.add_argument("--upn-domain")
        r.add_argument("--concurrency", type=int, help="concurrent presentations, 1 to 4 (default 1 until the model 429 storm of the diagnosis, RC-2, is re-measured; the old default was 2)")
        r.add_argument("--extra-roles", help="comma list granted by New-EntraUsers -GrantExtraRole, e.g. examiner:SecondApprover,sharia:Compliance.Officer")
        r.add_argument("--wait-scale", type=float); r.add_argument("--no-rerun", action="store_true"); r.add_argument("--no-variants", action="store_true")
        r.add_argument("--throttled-cooldown", type=float, help="seconds to wait before the one rerun of a scenario that parked on a saturated model deployment (default 180; x --wait-scale; --no-rerun turns the rerun off)")
        r.add_argument("--no-seed-ops", action="store_true"); r.add_argument("--include-eicar", action="store_true"); r.add_argument("--skip-warmup", action="store_true")
        r.add_argument("--no-unit-evidence", action="store_true", help="do not run the service tests that evidence RL-5 (the scenario then SKIPs with NO_DIRECT_SERVICE_ACCESS and the critical verdict is BLOCKED)")
        r.add_argument("--unit-python", help="interpreter for the service tests (default: the service's own .venv, else this one)")
        r.add_argument("--reset-first", action="store_true", help="run reset-demo before the scenarios (new references for every presentation)")
        r.add_argument("--rm-ref", help="a seeded SC-1 presentation reference for the standalone RM crawl")
        r.add_argument("--ref", help="a tradeops case still at intake (state RECEIVED) for the T8 upload allow-list test; without it the first RECEIVED case tradeops can list is used, else the test SKIPs")
        r.add_argument("--fast-fail-signin-timeout", type=float, default=600.0)
        r.add_argument("--auto-sign-in", action="store_true", help="unattended: the runner types the user name and the Temporary Access Pass into the Entra page itself (first sign-in and every step-up). "
                                                                      "The passes are read from stdin (Run-Scenarios.ps1 -AutoSignIn feeds them from the operator-only DPAPI file); never an argument, variable or file")
        r.add_argument("--pre-sign-in", action="store_true", help="warm phase: every persona of the selection signs in once before the first scenario (harmless with --auto-sign-in)")
        if name == "signin-check":
            r.add_argument("--personas", help="comma list of personas to check (default: the actors of the selection, which defaults to --critical)")
            r.add_argument("--no-step-up", action="store_true", help="skip the step-up re-authentication of the approver personas (first sign-in only)")
    common(sub.add_parser("crosscheck", help="static cross-checks (tool list, schema copies, no mock markers)"))
    ac = sub.add_parser("actors", help="print the personas the selected scenarios sign in (comma list; the wrapper checks their Temporary Access Passes with it)")
    common(ac)
    ac.add_argument("--everyone", action="store_true", help="all 11 personas (the security suite signs in as every persona)")
    ag = sub.add_parser("agents-status", help="print the six agent switches (layer 1 and the split flag) as the model owner; --rearm <agent> re-arms one as the head of trade operations (step-up). Touches no presentation")
    ag.add_argument("--env", default="demo", help="azd environment name (reads Demo/.azure/<env>/.env)")
    ag.add_argument("--config", type=Path, help="JSON file with RunConfig fields (overrides the azd environment)")
    ag.add_argument("--out", type=Path, help="unused output folder (kept so the shared configuration reader works)")
    ag.add_argument("--rearm", metavar="AGENT", help="re-arm this agent (extraction, examination, sharia, screening, release, supervisor) after the status is read; signs in headops too")
    ag.add_argument("--reason", help="reason recorded with the re-arm")
    ag.add_argument("--workbench-url"); ag.add_argument("--workbench-client-id"); ag.add_argument("--upn-domain")
    ag.add_argument("--auto-sign-in", action="store_true", help="unattended: the Temporary Access Passes of the personas arrive as JSON on stdin (see docs/runbook/scenario-runner.md); default: the browser asks you to sign in")
    ag.add_argument("--fast-fail-signin-timeout", type=float, default=600.0)
    return p


def make_config(args: argparse.Namespace) -> RunConfig:
    if getattr(args, "config", None):
        cfg = RunConfig.from_json(args.config)
    else:
        cfg = RunConfig.from_azd_env(args.env)
    cfg.environment = getattr(args, "env", cfg.environment) or cfg.environment
    for attr, src in (("run_date", "run_date"), ("workbench_url", "workbench_url"), ("workbench_client_id", "workbench_client_id"), ("upn_domain", "upn_domain"), ("concurrency", "concurrency"),
                      ("wait_scale", "wait_scale"), ("smoke_client_id", "smoke_client_id"), ("out_dir", "out"), ("throttled_cooldown_s", "throttled_cooldown")):
        v = getattr(args, src, None)
        if v is not None:
            setattr(cfg, attr, v)
    cfg.stepup_max_age = stepup_max_age_from_env(os.environ.get("TF_STEPUP_MAX_AGE"), cfg.stepup_max_age)
    if getattr(args, "extra_roles", None):
        cfg.extra_roles = tuple(_csv(args.extra_roles))
    if getattr(args, "signing", None):
        cfg.signing_method = args.signing
    if getattr(args, "auto_sign_in", False):
        cfg.auto_sign_in = True
    if getattr(args, "pre_sign_in", False):
        cfg.pre_sign_in = True
    if getattr(args, "no_rerun", False):
        cfg.rerun_model_dependent = 0
        cfg.rerun_throttled = 0
    if getattr(args, "no_variants", False):
        cfg.run_variants = False
    if getattr(args, "no_seed_ops", False):
        cfg.seed_ops = False
    if getattr(args, "include_eicar", False):
        cfg.include_eicar = True
    if getattr(args, "no_unit_evidence", False):
        cfg.unit_evidence = False
    if getattr(args, "unit_python", None):
        cfg.unit_python = args.unit_python
    return cfg


def all_scenario_ids() -> list[str]:
    """Every known scenario id, whatever the selection: ``pack.from`` may name a scenario that is not selected (the pack catalogue is built from all scenarios)."""
    return [s.id for s in load_scenarios()]


def select(args: argparse.Namespace):
    ids = [i for chunk in (args.scenario or []) for i in _csv(chunk)]
    return load_scenarios(ids=ids or None, critical_only=bool(args.critical))


def get_catalog(args: argparse.Namespace, cfg: RunConfig, scenarios) -> PackCatalog | None:
    if args.pack_catalog:
        return PackCatalog.from_file(args.pack_catalog)
    if cfg.run_date:
        return PackCatalog.from_generator(cfg.run_date, scenarios=load_scenarios())
    return None


def cmd_list(args: argparse.Namespace) -> int:
    for s in select(args):
        print(f"{s.id:7} {s.tier:11} {s.family:4} {s.title[:90]}")
    return 0


def cmd_dry_run(args: argparse.Namespace) -> int:
    cfg = make_config(args)
    scs = select(args)
    cat = None
    if args.pack_catalog or cfg.run_date:
        try:
            cat = get_catalog(args, cfg, scs)
        except RuntimeError as exc:
            print(f"WARNING: pack catalogue not checked: {redact(str(exc))[:200]}")
    problems = plan.validate(scs, cat, known_ids=all_scenario_ids())
    errors = [p for p in problems if p.severity == "error"]
    for p in problems:
        print(p)
    rows = plan.coverage(scs, seed_available=cfg.seed_ops)
    if args.markdown:
        print(plan.coverage_markdown(rows))
    else:
        from collections import Counter
        lv = Counter(r.level for r in rows)
        print(f"{len(scs)} scenario(s), {sum(1 for s in scs if s.critical)} critical; coverage {dict(lv)}; pack catalogue {'checked' if cat else 'not checked'}")
    print(f"dry run: {'FAILED' if errors else 'OK'} ({len(errors)} error(s), {len(problems) - len(errors)} warning(s))")
    return 1 if errors else 0


def cmd_packs(args: argparse.Namespace) -> int:
    cfg = make_config(args)
    if not cfg.run_date:
        print("--run-date is required", file=sys.stderr)
        return 2
    cat = PackCatalog.from_generator(cfg.run_date, scenarios=load_scenarios())
    out = args.out or Path(f"pack-catalog-{cfg.run_date}.json")
    out.write_text(json.dumps(cat.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {len(cat.ids())} packs to {out}")
    return 0


def cmd_crosscheck(args: argparse.Namespace) -> int:
    bad = 0
    for r in crosschecks.run_all():
        print(f"{r.status.upper():5} {r.id}: {r.title}{' - ' + r.reason if r.reason else ''}")
        bad += r.status == "fail"
    return 1 if bad else 0


def cmd_actors(args: argparse.Namespace) -> int:
    from .scenarios import personas_needed
    print(",".join(personas_needed(select(args), everyone=bool(args.everyone))))
    return 0


def build_estate(args: argparse.Namespace, cfg: RunConfig, personas: list[str] | None = None):
    problems = cfg.validate(need_estate=True)
    if problems:
        raise SystemExit("configuration problem(s):\n  - " + "\n  - ".join(problems))
    http = ApiClient(UrllibTransport(), max_concurrency=cfg.http_concurrency)
    if cfg.signing_method == SIGNING_ROPC:
        creds = StdinCredentialSource(cfg.upn_domain, sys.stdin) if getattr(args, "credentials_stdin", False) else PromptCredentialSource(cfg.upn_domain)
        provider: Any = RopcProvider(cfg, http, creds, acknowledged_ca_exclusion=bool(getattr(args, "i_have_a_ca_exclusion", False)))
    else:
        from .browser import PlaywrightDriver
        from .signin import TapSource
        sign_in_timeout = getattr(args, "fast_fail_signin_timeout", 600.0)
        taps = None
        if cfg.auto_sign_in:
            taps = TapSource.from_stream(sys.stdin)                 # the passes arrive once, over the pipe; checked for every persona this run signs in BEFORE a browser or the estate is touched
            try:
                taps.require(personas if personas is not None else list(taps.personas()))
            except AuthError:
                taps.clear()
                raise
            sign_in_timeout = min(sign_in_timeout, AUTO_SIGN_IN_TIMEOUT)
        provider = InteractiveProvider(cfg, http, PlaywrightDriver(cfg.environment), notify=lambda m: print(f"\n>>> {redact(m)}\n", flush=True), sign_in_timeout=sign_in_timeout, taps=taps)
    api = WorkbenchApi(cfg.workbench_url, http, provider)
    return http, provider, api


def cmd_run(args: argparse.Namespace, *, with_security: bool = False, with_scenarios: bool = True) -> int:
    from .runner import Runner
    from .scenarios import personas_needed
    from .suite import run_suite, write_suite
    cfg = make_config(args)
    scs = select(args) if with_scenarios else []
    out_root = (cfg.out_dir / utc_stamp())
    code = 0
    needed = personas_needed(scs, everyone=with_security)
    try:
        http, provider, api = build_estate(args, cfg, needed)
    except AuthError as exc:
        print(f"sign-in problem: {redact(str(exc))}", file=sys.stderr)
        return 2
    env_values = {}
    envfile = DEMO_ROOT / ".azure" / cfg.environment / ".env"
    if envfile.exists():
        env_values = parse_dotenv(envfile.read_text(encoding="utf-8"))
    try:
        seed = SeedOps(cfg)
        if with_scenarios and not args.skip_warmup:
            w = seed.warm_up()
            print(f"warm-up: {'ok' if w.ok else 'WARNING ' + w.detail[:160]}")
        if cfg.pre_sign_in:
            print(f"pre-sign-in: first sign-in of {len(needed)} persona(s): {', '.join(needed)}{' (automatic, Temporary Access Pass)' if cfg.auto_sign_in else ' (you sign in)'}", flush=True)
            sign_in_personas(provider, needed, cfg.upn_domain, stop_on_failure=True, log=lambda m: print(f"pre-sign-in: {m}", flush=True))
        if with_security:
            results = run_suite(cfg, api, http, env_values=env_values, ref=getattr(args, "ref", None), rm_ref=getattr(args, "rm_ref", None))
            payload = write_suite(results, out_root)
            print(f"security: {payload['verdict']} {payload['counts']} -> {out_root / 'security.md'}")
            code |= 1 if payload["counts"]["fail"] else 0
        if with_scenarios:
            problems = [p for p in plan.validate(scs, known_ids=all_scenario_ids()) if p.severity == "error"]
            if problems:
                raise SystemExit("the scenarios do not map to runner steps:\n  " + "\n  ".join(map(str, problems)))
            catalog = get_catalog(args, cfg, scs)
            if catalog is None:
                raise SystemExit("--run-date (or --pack-catalog) is required to run scenarios")
            if args.reset_first:
                r = seed.reset_demo(cfg.run_date)
                print(f"reset-demo: {'ok' if r.ok else 'FAILED ' + r.detail[:160]}")
                if not r.ok:
                    return 3
            runner = Runner(cfg, api, seed, catalog, scs, log=lambda m: print(redact(m), flush=True), out_dir=cfg.out_dir)
            summary = runner.run()
            print(f"scenarios: critical {summary['critical']['verdict']} | {summary['counts']} -> {runner.out / 'summary.md'}")
            code |= 1 if summary["critical"]["verdict"] in ("FAIL", "BLOCKED") else 0
    except AuthError as exc:
        print(f"sign-in problem: {redact(str(exc))}", file=sys.stderr)
        code = 2
    finally:
        if hasattr(provider, "close"):
            provider.close()
    return code


def cmd_signin_check(args: argparse.Namespace) -> int:
    """Sign every persona in once (the path of ``--pre-sign-in``), plus one real step-up for the approver personas; no presentation, no estate route. Exit 0 only if every persona passed."""
    from .personas import PERSONAS, step_up_personas
    from .scenarios import personas_needed
    cfg = make_config(args)
    explicit = _csv(getattr(args, "personas", None))
    if explicit:
        unknown = [p for p in explicit if p not in PERSONAS]
        if unknown:
            print(f"unknown persona(s): {', '.join(unknown)} (known: {', '.join(sorted(PERSONAS))})", file=sys.stderr)
            return 2
        personas = sorted(dict.fromkeys(explicit))
    else:
        scs = select(args) if (args.scenario or args.critical) else load_scenarios(critical_only=True)      # default: the actors of the 23 demo-critical scenarios
        personas = personas_needed(scs)
    stamp = utc_stamp()
    out_root = cfg.out_dir / stamp
    try:
        http, provider, api = build_estate(args, cfg, personas)
    except AuthError as exc:
        print(f"sign-in problem: {redact(str(exc))}", file=sys.stderr)
        return 2
    step_for = [] if getattr(args, "no_step_up", False) else [p for p in personas if p in step_up_personas()]
    print(f"signin-check: {len(personas)} persona(s): {', '.join(personas)} ({'automatic, Temporary Access Pass' if cfg.auto_sign_in else 'you sign in'}); "
          f"step-up (max_age={cfg.stepup_max_age} s) for: {', '.join(step_for) or 'none'}; no presentation is registered, no estate route is called", flush=True)
    try:
        records = sign_in_personas(provider, personas, cfg.upn_domain, step_up_for=step_for, log=lambda m: print(f"signin-check: {m}", flush=True))
    except AuthError as exc:                                         # not reachable for a persona failure (recorded); a failure of the check itself
        print(f"sign-in problem: {redact(str(exc))}", file=sys.stderr)
        return 2
    finally:
        if hasattr(provider, "close"):
            provider.close()
    meta = {"stamp": stamp, "environment": cfg.environment, "mode": "automatic (Temporary Access Pass)" if cfg.auto_sign_in else cfg.signing_method, "stepup_max_age": cfg.stepup_max_age,
            "upn_domain": cfg.upn_domain, "personas": personas, "step_up_personas": step_for}
    payload = write_report(records, out_root, meta)
    print(f"signin-check: {payload['verdict']} {payload['counts']} -> {out_root / 'signin-check.md'}", flush=True)
    for r in failed(records):
        if r.result != "PASS":
            print(f"  FAIL {r.persona}: {r.reason}: {r.detail}", file=sys.stderr)
        if r.step_up.result == "FAIL":
            print(f"  FAIL {r.persona} step-up: {r.step_up.reason}: {r.step_up.detail}", file=sys.stderr)
    return 1 if payload["counts"]["fail"] else 0


def cmd_agents_status(args: argparse.Namespace) -> int:
    """Print the six agent switches; with ``--rearm <agent>`` re-arm one (see :mod:`tfe2e.agents`). Exit 0 only if the status was read and, when asked, the agent is running again."""
    from .agents import normalise_agent, personas_for, run_agents_status
    cfg = make_config(args)
    if args.rearm is not None and normalise_agent(args.rearm) is None:
        return run_agents_status(None, rearm=args.rearm, out=lambda m: print(m, file=sys.stderr))          # type: ignore[arg-type]  # the unknown name is refused before any sign-in
    try:
        http, provider, api = build_estate(args, cfg, personas_for(args.rearm))
    except AuthError as exc:
        print(f"sign-in problem: {redact(str(exc))}", file=sys.stderr)
        return 2
    try:
        return run_agents_status(api, rearm=args.rearm, reason=args.reason, out=lambda m: print(redact(m), flush=True))
    except AuthError as exc:
        print(f"sign-in problem: {redact(str(exc))}", file=sys.stderr)
        return 2
    finally:
        if hasattr(provider, "close"):
            provider.close()


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except SettingsError as exc:                                    # a tenant setting is missing: say which and how to set it, no traceback
        print(f"configuration problem: {exc}", file=sys.stderr)
        return 2


def _main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "agents-status":
        return cmd_agents_status(args)
    if args.command == "signin-check":
        return cmd_signin_check(args)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "dry-run":
        return cmd_dry_run(args)
    if args.command == "packs":
        return cmd_packs(args)
    if args.command == "crosscheck":
        return cmd_crosscheck(args)
    if args.command == "actors":
        return cmd_actors(args)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "security":
        return cmd_run(args, with_security=True, with_scenarios=False)
    if args.command == "all":
        rc = cmd_crosscheck(args)
        return rc | cmd_run(args, with_security=True, with_scenarios=True)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
