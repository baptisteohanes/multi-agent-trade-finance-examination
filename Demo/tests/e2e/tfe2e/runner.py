"""The scenario runner: runs the selected scenarios against the estate, collects the evidence, asserts, reruns a model-dependent failure once, and writes results.

Order of a run (Details section 11): warm-up first; scenarios that change a global resource (a simulator switch, the screening list, an agent kill switch) run ALONE after the
parallel pool; the pool runs at most ``concurrency`` presentations at a time (default 1 until the model 429 storm, RC-2, is re-measured; ``--concurrency`` overrides, max 4); every selected scenario runs in
one pass; 429 and 5xx are retried with exponential backoff and jitter by the HTTP client. Results go to a gitignored folder: one JSON per scenario, ``gates.jsonl`` (gate evidence), ``summary.json`` and ``summary.md``.
"""

from __future__ import annotations

import json
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import checks as C
from . import steps as S
from . import unit_evidence as UE
from .api import WorkbenchApi
from .auth import AuthError
from .config import RunConfig
from .evidence import PresentationRun, collect_snapshot, read_failure, snapshot_plan
from .scenarios import PackCatalog, Scenario
from .seedops import SeedOps
from .util import Clock, redact, redact_obj, utc_iso, utc_stamp

Log = Callable[[str], None]


@dataclass
class ScenarioResult:
    scenario: str
    tier: str
    family: str
    status: str                              # PASS | FAIL | SKIP
    reason: str = ""
    coverage: str = "full"                   # full | partial (some checks or steps were recorded skips) | unit-test (evidenced by a service's own tests, no estate run) | none
    classification: str = ""                 # for a FAIL: model-dependent | timing | deterministic ; for a SKIP: the reason code
    attempts: list[dict[str, Any]] = field(default_factory=list)       # one entry per run of the scenario (a rerun is a second entry with its own presentation reference)
    checks: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    skips: list[dict[str, str]] = field(default_factory=list)
    gates: list[dict[str, Any]] = field(default_factory=list)
    duration_s: float = 0.0
    states: list[str] = field(default_factory=list)
    foundry_run_ids: list[str] = field(default_factory=list)
    evidence: str = "estate"                 # estate (the scenario ran against the deployed estate) | unit-test (a service's own test suite is the evidence: RL-5)
    notes: dict[str, Any] = field(default_factory=dict)                # the last attempt's run notes that explain a result: snapshot_error, settle_error, abort_kind, ...
    snapshot_errors: dict[str, str] = field(default_factory=dict)      # the last attempt's reads the snapshot could not do (key -> reason): why a check is NOT_OBSERVABLE

    def to_json(self) -> dict[str, Any]:
        return redact_obj({
            "scenario": self.scenario, "tier": self.tier, "family": self.family, "status": self.status, "evidence": self.evidence, "reason": self.reason, "coverage": self.coverage,
            "classification": self.classification,
            "duration_s": round(self.duration_s, 1), "states": self.states, "foundry_run_ids": self.foundry_run_ids, "attempts": self.attempts, "checks": self.checks, "steps": self.steps,
            "skips": self.skips, "gates": self.gates, "notes": self.notes, "snapshot_errors": self.snapshot_errors}, max_len=600)


class Runner:
    def __init__(self, cfg: RunConfig, api: WorkbenchApi, seed: SeedOps, catalog: PackCatalog, scenarios: list[Scenario], *, clock: Clock | None = None, log: Log | None = None,
                 out_dir: Path | None = None, poll_seconds: float | None = None, unit_runner: UE.Runner | None = None) -> None:
        self.cfg, self.api, self.seed, self.catalog, self.scenarios = cfg, api, seed, catalog, scenarios
        self.unit_runner = unit_runner
        self.clock = clock or Clock()
        self.log = log or (lambda m: None)
        self.out = Path(out_dir or cfg.out_dir) / utc_stamp()
        self.poll_seconds = poll_seconds
        self._lock = threading.Lock()
        self._registered = 0
        self.results: list[ScenarioResult] = []
        self._gate_lines: list[dict[str, Any]] = []
        self._stop = threading.Event()

    def _count_registration(self) -> None:
        with self._lock:
            self._registered += 1

    # ------------------------------------------------------------------ one scenario, one attempt
    def _attempt(self, sc: Scenario, attempt: int) -> tuple[S.ScenarioContext, str, str]:
        run = PresentationRun(sc.id, "main", sc.pack_id)
        ctx = S.ScenarioContext(self.cfg, self.api, self.seed, self.clock, sc, self.catalog, run, expected_states=tuple(sc.runtime.get("states_include", [])) + tuple(sc.runtime.get("states", [])),
                                on_register=self._count_registration)
        if self.poll_seconds is not None:
            ctx.poll = self.poll_seconds
        outcome, reason = "ran", ""
        try:
            S.apply_hooks(ctx)
            for a in sc.actions:
                if self._stop.is_set():
                    raise S.ScenarioSkip("RUN_STOPPED: the run was stopped (interrupt)")
                spec = S.ACTIONS[a["action"]]
                try:
                    spec.handler(ctx, a)
                except S.StepAbort as exc:
                    if not run.steps or run.steps[-1].action != a["action"] or run.steps[-1].status != "failed":
                        ctx.step(a, "failed", None, None, redact(str(exc)))
                    outcome, reason = "aborted", redact(str(exc))
                    run.notes["abort_kind"] = exc.kind
                    break
                except S.ScenarioSkip as exc:
                    ctx.step(a, "skipped", None, str(exc).split(":", 1)[0], redact(str(exc)))
                    outcome, reason = "skipped", redact(str(exc))
                    break
        except S.ScenarioSkip as exc:
            outcome, reason = "skipped", redact(str(exc))
        except BaseException:
            self._restore(ctx)                                                 # an unexpected crash must not leave a switch, a list or a stopped agent behind
            raise
        return ctx, outcome, reason

    def _restore(self, ctx: S.ScenarioContext) -> None:
        """Undo the scenario's global changes (switches, list data, a stopped agent) AFTER the snapshot: some effects only materialise while the case settles."""
        undo_list, ctx.restores = list(reversed(ctx.restores)), []
        for name, undo in undo_list:
            try:
                undo()
            except Exception as exc:  # noqa: BLE001 - a failed restore is reported, it must not hide the scenario's result
                ctx.run.notes.setdefault("restore_failures", []).append(f"{name}: {type(exc).__name__}")

    def _settle_and_snapshot(self, ctx: S.ScenarioContext, outcome: str) -> None:
        run = ctx.run
        ref = run.ref or ("SYS-KILLSWITCH" if any(a.get("action") in ("stop_agent", "rearm_agent") for a in ctx.scenario.actions) else None)
        if not ref:
            return
        need = C.agents_needed(ctx.scenario)
        if outcome == "ran" and run.ref:
            try:
                if need:
                    S.ensure_reviewed(ctx)                             # the agents run only after the examiner's field review
                S.complete_to_expected(ctx)
            except (S.StepAbort, AuthError) as exc:                 # a persona that cannot sign in is a recorded settle error: the snapshot below still runs
                run.notes["settle_error"] = redact(str(exc))
                run.steps.append(S.StepRecord(0, "system", "settle", "failed", None, None, redact(str(exc))))
        if need and outcome == "ran" and run.ref:
            def have(_: Any) -> bool:
                r = self.api.replay(ref)
                if not (r.ok and isinstance(r.data, dict)):
                    return False
                present = {str(t.get("agent", "")) for t in r.data.get("timeline", []) if t.get("kind") == "proposal"}
                return all(any(p.endswith(a) for p in present) for a in need)
            deadline = self.clock.monotonic() + ctx.timeout("agents")
            try:
                while not have(None) and self.clock.monotonic() < deadline:
                    self.clock.sleep(ctx.poll)
            except AuthError as exc:
                run.notes["settle_error"] = redact(str(exc))
        plan = snapshot_plan(ctx.scenario.runtime)                                      # the same plan personas_needed signed in up front
        run.snap = (collect_snapshot(self.api, ref, notice_personas=plan.notice_personas, payments_ops=plan.payments_ops) if run.ref
                    else collect_snapshot(self.api, ref, consoles=(), notice_personas=(), payments_ops=False))
        for g in run.gates:
            g.foundry_run_ids = run.foundry_run_ids()

    def _evaluate(self, ctx: S.ScenarioContext) -> list[C.CheckResult]:
        cc = C.CheckCtx(ctx.scenario, ctx.run, ctx.runs, self.cfg)
        return C.evaluate(cc)

    def _unit_evidence(self, res: ScenarioResult, ev: UE.UnitEvidence) -> ScenarioResult:
        """A scenario the estate cannot produce (RL-5) is evidenced by the owning service's own tests: no presentation is registered and nothing is called in the estate."""
        out = UE.run(ev, runner=self.unit_runner, python=self.cfg.unit_python or None)
        res.evidence = UE.EVIDENCE_UNIT_TEST
        res.status, res.reason, res.classification = out.status, out.reason, out.classification
        res.coverage = "unit-test" if out.status == "PASS" else "none"
        res.checks = [{"name": f"unit_test.{ev.service}.{ev.reason_code}", "status": {"PASS": "pass", "FAIL": "fail", "SKIP": "skip"}[out.status], "detail": out.reason, "expected": ev.reason_code,
                       "actual": out.detail, "model_dependent": False, "reason": out.classification}]
        res.steps = [{"step": 0, "actor": "runner", "action": "unit_test_evidence", "status": {"PASS": "ok", "FAIL": "failed", "SKIP": "skipped"}[out.status], "http": None, "code": ev.reason_code,
                      "detail": f"{ev.service}: {', '.join(t.split('::')[-1] for t in ev.tests)}", "at": utc_iso()}]
        return res

    def run_scenario(self, sc: Scenario) -> ScenarioResult:
        t0 = time.monotonic()
        res = ScenarioResult(sc.id, sc.tier, sc.family, "SKIP")
        unit = UE.for_scenario(sc.id)
        if unit is not None and self.cfg.unit_evidence:
            self.log(f"[{sc.id}] evidenced by the {unit.service} tests (no estate run)")
            self._unit_evidence(res, unit)
            self._finish(res, t0)
            return res
        why = S.preflight(sc, self.cfg, self.seed.available)
        if why:
            res.reason, res.classification, res.coverage = why, why.split(":", 1)[0], "none"
            self._finish(res, t0)
            return res
        attempts_allowed = 1 + max(0, self.cfg.rerun_model_dependent)
        rerun_of: dict[str, Any] = {}
        for n in range(1, attempts_allowed + 1):
            self.log(f"[{sc.id}] attempt {n}")
            ctx, outcome, reason = self._attempt(sc, n)
            try:
                self._settle_and_snapshot(ctx, outcome)
            except Exception as exc:  # noqa: BLE001
                ctx.run.notes["snapshot_error"] = read_failure(exc)
            finally:
                self._restore(ctx)
            results = self._evaluate(ctx) if (ctx.run.ref or ctx.run.snap.replay is not None) else []
            fails = [r for r in results if r.status == "fail"]
            skips = [r for r in results if r.status == "skip"]
            step_fail = [s for s in ctx.run.steps if s.status == "failed"]
            docs = [d for d in (ctx.run.snap.case or {}).get("documents", []) if not d.get("quarantined")]
            entry = {"attempt": n, "presentation_ref": ctx.run.ref, "outcome": outcome, "reason": reason, "foundry_run_ids": ctx.run.foundry_run_ids(), "failed_checks": [r.name for r in fails],
                     "durable_instance_id": ctx.run.ref, "pack_id": sc.pack_id, "layout_statuses": [str(d.get("layout_status")) for d in docs] if ctx.run.ref else None}
            if rerun_of:                                                       # this attempt is the rerun of a throttled or model-output post-check park: say so (the cool-down waited / the check codes seen)
                entry.update(rerun_of)
                rerun_of = {}
            if ctx.run.snap.errors:
                entry["snapshot_errors"] = dict(ctx.run.snap.errors)
            if ctx.run.notes.get("snapshot_error"):
                entry["snapshot_error"] = ctx.run.notes["snapshot_error"]
            res.attempts.append(entry)
            res.notes = {k: v for k, v in ctx.run.notes.items() if isinstance(v, (str, int, float, bool, list, dict))}
            res.snapshot_errors = dict(ctx.run.snap.errors)
            res.checks, res.steps = [r.to_json() for r in results], [s.to_json() for s in ctx.run.steps]
            res.skips = [{"what": s.what, "reason": s.reason} for s in ctx.run.skips]
            res.gates = [g.to_json() for g in ctx.run.gates]
            res.states = ctx.run.snap.state_sequence
            res.foundry_run_ids = ctx.run.foundry_run_ids()
            if outcome == "skipped" and not ctx.run.ref:
                res.status, res.reason, res.classification, res.coverage = "SKIP", reason, reason.split(":", 1)[0], "none"
                res.checks = []
                break
            if outcome == "skipped":
                res.status, res.reason, res.classification = "SKIP", reason, reason.split(":", 1)[0]
                res.coverage = "none"
                res.checks = []                                # a skipped scenario asserts nothing: partial evidence must not read as a result
                break
            if not fails and not step_fail and outcome == "ran" and any(r.status == "pass" for r in results):
                res.status = "PASS"
                res.reason = ""
                res.coverage = "partial" if (skips or ctx.run.skips) else "full"
                break
            res.status = "FAIL"
            res.reason = reason or (fails[0].detail if fails else ("a step failed" if step_fail else "no check produced evidence"))
            kind = ctx.run.notes.get("abort_kind", "harness")
            only_model = (bool(fails) and all(r.model_dependent for r in fails) and not step_fail and outcome == "ran") or (outcome == "aborted" and kind == "model-dependent")
            post_check = outcome == "aborted" and kind == S.MODEL_OUTPUT_POST_CHECK
            timed = outcome == "aborted" and kind == "timeout"
            res.classification = ("model-dependent" if (only_model or post_check) else ("timing" if timed else ("throttled" if kind == "throttled" and outcome == "aborted" else
                                  ("deterministic" if kind == "unexpected-answer" and outcome == "aborted" else ("harness" if outcome == "aborted" else "deterministic")))))
            throttled = outcome == "aborted" and kind == "throttled" and self.cfg.rerun_throttled > 0
            if not (only_model or timed or throttled or post_check) or n == attempts_allowed:
                break
            if post_check and not (only_model or timed or throttled):
                codes = ctx.run.notes.get("manual_queue_checks")
                rerun_of = {"rerun_of": S.MODEL_OUTPUT_POST_CHECK, "check_codes": list(codes) if codes else None}
                if not codes:
                    rerun_of["check_codes_observable"] = False                # classed by the park reason alone: the park event carried no failed-check codes
            if throttled and not (only_model or timed):
                cooldown = max(0.0, self.cfg.throttled_cooldown_s) * self.cfg.wait_scale
                self.log(f"[{sc.id}] throttled: cool-down {int(cooldown)} s before the one rerun")
                self.clock.sleep(cooldown)                                     # the saturated deployment needs time to drain: a rerun at once would meet the same 429s
                rerun_of = {"rerun_of": "throttled", "cooldown_s": cooldown}
            unsettled = self._previous_unsettled(ctx)
            if unsettled:                                                      # RC-3: a rerun would register a second presentation while the first one's agent step still loads the model
                res.reason = f"{res.reason} | RERUN_NOT_STARTED: the previous attempt's {unsettled}"
                self.log(f"[{sc.id}] rerun not started: {unsettled}")
                break
            self.log(f"[{sc.id}] {res.classification} failure; one rerun")
        with self._lock:
            for g in res.gates:
                self._gate_lines.append(g)
        self._finish(res, t0)
        return res

    def _previous_unsettled(self, ctx: S.ScenarioContext) -> str | None:
        """Before a rerun: wait (bounded by ``rerun_settle_timeout`` x ``wait_scale``) until the previous attempt's agent step is no longer in flight, so that two attempts never load the model at
        the same time (RC-3 of the CS22 the final deployment diagnosis). ``None`` = settled (or nothing is known to run); otherwise why it is still in flight after the bound, and the rerun is not started."""
        limit = max(0.0, self.cfg.rerun_settle_timeout) * self.cfg.wait_scale
        deadline = self.clock.monotonic() + limit
        poll = self.poll_seconds if self.poll_seconds is not None else S.POLL_SECONDS
        while True:
            try:
                why = S.agent_step_in_flight(ctx, ctx.run)
            except Exception:  # noqa: BLE001 - an unreadable case must not block the run: nothing is known to be in flight
                return None
            if why is None:
                return None
            if self.clock.monotonic() >= deadline:
                return f"{why} (still in flight after {int(limit)} s)"
            self.clock.sleep(poll)

    def _finish(self, res: ScenarioResult, t0: float) -> None:
        res.duration_s = time.monotonic() - t0
        with self._lock:
            self.results.append(res)
        self._write(res)
        self.log(f"[{res.scenario}] {res.status}{' (' + res.reason[:90] + ')' if res.reason else ''}")

    def _write(self, res: ScenarioResult) -> None:
        d = self.out / "results"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{res.scenario}.json").write_text(json.dumps(res.to_json(), indent=2, ensure_ascii=False), encoding="utf-8")

    # ------------------------------------------------------------------ the run
    def run(self) -> dict[str, Any]:
        """Every selected scenario in one pass: the parallel pool first, then the scenarios that change a global resource, each alone."""
        self.out.mkdir(parents=True, exist_ok=True)
        started = utc_iso()
        t0 = time.monotonic()
        pool = [s for s in self.scenarios if not S.exclusive_resources(s)]
        excl = [s for s in self.scenarios if S.exclusive_resources(s)]
        try:
            with ThreadPoolExecutor(max_workers=max(1, self.cfg.concurrency)) as ex:
                list(ex.map(self._guarded, pool))
            for s in excl:
                self._guarded(s)                                          # alone: a switch, a list or a kill switch is global to the estate
        except KeyboardInterrupt:
            self._stop.set()
        summary = self.summarise(started, time.monotonic() - t0)
        self.write_summary(summary)
        return summary

    def _guarded(self, sc: Scenario) -> ScenarioResult:
        try:
            return self.run_scenario(sc)
        except Exception as exc:  # noqa: BLE001 - one scenario's crash is its own FAIL, never the end of the run
            r = ScenarioResult(sc.id, sc.tier, sc.family, "FAIL", redact(f"harness error {type(exc).__name__}: {exc}"), "none", "harness")
            r.steps = [{"step": 0, "actor": "runner", "action": "crash", "status": "failed", "detail": redact(traceback.format_exc()[-600:])}]
            self._finish(r, time.monotonic())
            return r

    # ------------------------------------------------------------------ summary
    def layout_cache_evidence(self) -> dict[str, Any]:
        """T12 from the run itself: a pack registered more than once (the scenarios that reuse HP-1, SC-1, ... and every rerun) must hit the layout cache (same SHA-256) for every presentation after the first.
        ``pass``: at least all but one presentation of each reused pack show ``cache_hit`` for every clean document. ``skip``: no pack was registered twice."""
        by_pack: dict[str, list[list[str]]] = {}
        for r in self.results:
            for a in r.attempts:
                if a.get("pack_id") and a.get("layout_statuses"):
                    by_pack.setdefault(a["pack_id"], []).append(a["layout_statuses"])
        reused = {p: v for p, v in by_pack.items() if len(v) >= 2}
        if not reused:
            return {"status": "skip", "reason": "NOT_ENOUGH_DATA: no pack was registered twice in this run"}
        bad = {}
        for p, v in reused.items():
            hits = sum(1 for st in v if all(s == "cache_hit" for s in st))
            if hits < len(v) - 1:
                bad[p] = {"presentations": len(v), "all_cache_hit": hits}
        return {"status": "fail" if bad else "pass", "packs_reused": len(reused), "presentations_on_reused_packs": sum(len(v) for v in reused.values()), "not_cached": bad}

    def summarise(self, started: str, seconds: float) -> dict[str, Any]:
        def count(rows: list[ScenarioResult], status: str) -> int:
            return sum(1 for r in rows if r.status == status)
        crit = [r for r in self.results if r.tier == "critical"]
        best = [r for r in self.results if r.tier != "critical"]
        crit_expected = [s.id for s in self.scenarios if s.critical]
        ran_crit = {r.scenario for r in crit}
        missing = [i for i in crit_expected if i not in ran_crit]
        partial = [r.scenario for r in crit if r.status == "PASS" and r.coverage != "full"]
        unit_test = [r.scenario for r in crit if r.status == "PASS" and r.evidence == UE.EVIDENCE_UNIT_TEST]
        if any(r.status == "FAIL" for r in crit) or missing:
            verdict = "FAIL"
        elif any(r.status == "SKIP" for r in crit):
            verdict = "BLOCKED"
        elif partial:
            verdict = "PASS_WITH_GAPS"
        else:
            verdict = "PASS" if crit else "NOT_RUN"
        reasons: dict[str, int] = {}
        for r in self.results:
            if r.status == "SKIP":
                reasons[r.classification or "SKIP"] = reasons.get(r.classification or "SKIP", 0) + 1
        skip_codes: dict[str, int] = {}
        for r in self.results:
            for c in r.checks:
                if c.get("status") == "skip":
                    skip_codes[c.get("reason") or "SKIP"] = skip_codes.get(c.get("reason") or "SKIP", 0) + 1
        stats = self.api._http.stats                                        # noqa: SLF001
        return {
            "schema": "tfe2e-summary-v1", "environment": self.cfg.environment, "run_date": self.cfg.run_date, "started": started, "duration_s": round(seconds, 1),
            "t12_layout_cache": self.layout_cache_evidence(),
            "signing_method": self.cfg.signing_method, "auto_sign_in": bool(getattr(self.cfg, "auto_sign_in", False)), "concurrency": self.cfg.concurrency,
            "presentations_registered": self._registered,
            "counts": {"scenarios": len(self.results), "PASS": count(self.results, "PASS"), "FAIL": count(self.results, "FAIL"), "SKIP": count(self.results, "SKIP")},
            "critical": {"expected": len(crit_expected), "run": len(crit), "PASS": count(crit, "PASS"), "PASS_partial": len(partial), "FAIL": count(crit, "FAIL"), "SKIP": count(crit, "SKIP"),
                         "PASS_unit_test": len(unit_test), "unit_test_evidence": unit_test, "not_run": missing, "verdict": verdict},
            "best_effort": {"run": len(best), "PASS": count(best, "PASS"), "FAIL": count(best, "FAIL"), "SKIP": count(best, "SKIP"),
                            "failures": {r.scenario: r.classification for r in best if r.status == "FAIL"}},
            "skip_reasons": reasons, "check_skip_codes": skip_codes,
            "http": {"requests": stats.requests, "retries": stats.retries, "throttled_429": stats.throttled_429, "transport_errors": stats.transport_errors, "max_in_flight": stats.max_in_flight},
            "scenarios": {r.scenario: {"tier": r.tier, "status": r.status, "evidence": r.evidence, "coverage": r.coverage, "classification": r.classification, "reason": redact(r.reason)[:200],
                                       "presentation_refs": [a.get("presentation_ref") for a in r.attempts], "duration_s": round(r.duration_s, 1),
                                       "snapshot_error": redact(str(r.notes.get("snapshot_error", "")))[:200], "snapshot_errors": r.snapshot_errors} for r in sorted(self.results, key=lambda x: x.scenario)},
            "seed_operations": self.seed.log,
        }

    def write_summary(self, summary: dict[str, Any]) -> None:
        (self.out / "summary.json").write_text(json.dumps(redact_obj(summary, max_len=600), indent=2, ensure_ascii=False), encoding="utf-8")
        with (self.out / "gates.jsonl").open("w", encoding="utf-8") as fh:
            for g in self._gate_lines:
                fh.write(json.dumps(redact_obj(g), ensure_ascii=False) + "\n")
        (self.out / "summary.md").write_text(render_markdown(summary), encoding="utf-8")


def render_markdown(s: dict[str, Any]) -> str:
    c, b = s["critical"], s["best_effort"]
    lines = [f"# Scenario run: {s['environment']} ({s['started']})", "",
             f"* Signing method: `{s['signing_method']}`{' (automatic: user name and Temporary Access Pass typed by the runner)' if s.get('auto_sign_in') else ''}; concurrency {s['concurrency']}; "
             f"presentations registered {s['presentations_registered']}; duration {s['duration_s']} s",
             f"* **Critical gate verdict: {c['verdict']}** (expected {c['expected']}, run {c['run']}: {c['PASS']} PASS of which {c['PASS_partial']} with recorded gaps, {c['FAIL']} FAIL, {c['SKIP']} SKIP, not run {c['not_run']})",
             f"* Evidenced by a service's own tests, not by an estate run (`evidence: unit-test`): {c.get('unit_test_evidence') or 'none'}",
             f"* Best-effort: {b['PASS']} PASS, {b['FAIL']} FAIL, {b['SKIP']} SKIP; failures {b['failures']}",
             f"* T12 layout cache (same file, no second Layout call): {s['t12_layout_cache']}",
             f"* HTTP: {s['http']}", "", "| Scenario | Tier | Status | Coverage | Class / reason |", "|---|---|---|---|---|"]
    for sid, r in s["scenarios"].items():
        lines.append(f"| {sid} | {r['tier']} | {r['status']} | {r['coverage']} | {(r['classification'] + ': ' if r['classification'] else '') + r['reason'][:110]} |")
    unread = {sid: r for sid, r in s["scenarios"].items() if r.get("snapshot_error") or r.get("snapshot_errors")}
    if unread:
        lines += ["", "Reads the end-of-run snapshot could not do (the checks that need them are NOT_OBSERVABLE, not passed):", ""]
        for sid, r in unread.items():
            lines.append(f"* {sid}: {r.get('snapshot_error') or ''} {r.get('snapshot_errors') or ''}".rstrip())
    lines += ["", f"Check skips by reason code: {s['check_skip_codes']}", ""]
    return "\n".join(lines)
