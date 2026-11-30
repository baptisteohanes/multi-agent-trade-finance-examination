"""Scenario hooks (simulator switches, list data update, fee-quote expiry, restore) and ``reset-demo``, through the existing operator scripts.

The operator machine cannot reach SQL, so a hook is an ``ops-runner`` job execution started by ``Demo/scripts/seed/Invoke-SeedOperation.ps1``. This module only builds the command line and
reads the exit code; it holds no credential and never opens a data path. A hook that is unavailable (``seed_ops`` off, ``pwsh`` missing, the script failed) makes the scenario that
needs it SKIP with the stated reason; it never lets the scenario pass without the hook.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from .config import DEMO_ROOT, RunConfig
from .util import redact

SWITCH_NAMES = {
    "screening_engine_available": "SIM_SCR_ENGINE_AVAILABLE",
    "refusal_intake_fault": "SIM_TF_REFUSAL_FAULT",
    "fee_quote_ttl_minutes": "SIM_TF_FEE_QUOTE_TTL_MINUTES",
}


@dataclass
class OpResult:
    ok: bool
    exit_code: int
    detail: str = ""

    def summary(self) -> dict[str, object]:
        return {"ok": self.ok, "exit_code": self.exit_code, "detail": self.detail[:240]}


Runner = Callable[[Sequence[str], float], tuple[int, str]]


def _run(cmd: Sequence[str], timeout: float) -> tuple[int, str]:
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace", check=False, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "pwsh was not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    return p.returncode, redact((p.stdout or "")[-600:] + (p.stderr or "")[-300:])


class SeedOps:
    def __init__(self, cfg: RunConfig, runner: Runner | None = None, scripts_dir: Path | None = None, timeout: float = 1500.0) -> None:
        self._cfg = cfg
        self._run = runner or _run
        self._dir = scripts_dir or (DEMO_ROOT / "scripts" / "seed")
        self._timeout = timeout
        self.log: list[dict[str, object]] = []

    @property
    def available(self) -> bool:
        return self._cfg.seed_ops

    def _op(self, *args: str) -> OpResult:
        if not self._cfg.seed_ops:
            return OpResult(False, -1, "seed operations are disabled for this run (--no-seed-ops)")
        cmd = [self._cfg.pwsh, "-NoProfile", "-File", str(self._dir / "Invoke-SeedOperation.ps1"), "-EnvironmentName", self._cfg.environment, *args]
        code, out = self._run(cmd, self._timeout)
        res = OpResult(code == 0, code, redact(out))
        self.log.append({"op": list(args), **res.summary()})
        return res

    def set_switch(self, name: str, value: str) -> OpResult:
        v = str(value)
        return self._op("-Operation", "set-switch", "-Name", SWITCH_NAMES.get(name, name), "-Value", v.lower() if v in ("True", "False") else v)

    def restore_switches(self) -> OpResult:
        return self._op("-Operation", "restore-switches")

    def list_update(self, file: str = "SC-8") -> OpResult:
        return self._op("-Operation", "list-update", "-File", file)

    def restore_lists(self) -> OpResult:
        return self._op("-Operation", "restore-lists")

    def expire_fee_quote(self, presentation_ref: str) -> OpResult:
        return self._op("-Operation", "expire-fee-quote", "-PresentationRef", presentation_ref)

    def warm_up(self) -> OpResult:
        """``Demo/scripts/hooks/warm-up.ps1``: health routes of every app, one non-polling SQL query (resumes the serverless database), the ClamAV daemon. A failure is a warning: the runner's own waits are long."""
        if not self._cfg.seed_ops:
            return OpResult(False, -1, "warm-up skipped (--no-seed-ops)")
        cmd = [self._cfg.pwsh, "-NoProfile", "-File", str(DEMO_ROOT / "scripts" / "hooks" / "warm-up.ps1"), "-EnvironmentName", self._cfg.environment]
        code, out = self._run(cmd, self._timeout)
        res = OpResult(code == 0, code, out)
        self.log.append({"op": ["warm-up"], **res.summary()})
        return res

    def reset_demo(self, run_date: str | None = None) -> OpResult:
        """``Reset-Demo.ps1 -Force``: deletes the runtime data (presentations and their records) and re-seeds; the next presentations get new references (the ledgers keep their history)."""
        if not self._cfg.seed_ops:
            return OpResult(False, -1, "seed operations are disabled for this run (--no-seed-ops)")
        cmd = [self._cfg.pwsh, "-NoProfile", "-File", str(self._dir / "Reset-Demo.ps1"), "-EnvironmentName", self._cfg.environment, "-Force"]
        if run_date:
            cmd += ["-RunDate", run_date]
        code, out = self._run(cmd, self._timeout)
        res = OpResult(code == 0, code, out)
        self.log.append({"op": ["reset-demo"], **res.summary()})
        return res
