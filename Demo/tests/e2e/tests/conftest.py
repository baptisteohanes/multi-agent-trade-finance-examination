from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import pytest

# Fake tenant settings, set before any test module (or tfe2e itself) reads them: the suite never depends on the developer's own environment.
os.environ["AZURE_TENANT_ID"] = "00000000-0000-4000-8000-0000000000a1"
os.environ["DEMO_TENANT_DOMAIN"] = "sandbox-tenant.onmicrosoft.com"

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_estate import FakeEstate, token_for                     # noqa: E402
from tfe2e.api import WorkbenchApi                                 # noqa: E402
from tfe2e.auth import StaticProvider                              # noqa: E402
from tfe2e.config import RunConfig                                 # noqa: E402
from tfe2e.http import ApiClient, Response, RetryPolicy            # noqa: E402
from tfe2e.personas import PERSONAS                                # noqa: E402
from tfe2e.runner import Runner                                    # noqa: E402
from tfe2e.scenarios import PackCatalog, PackDoc, PackInfo, load_scenarios   # noqa: E402
from tfe2e.seedops import SeedOps                                  # noqa: E402
from tfe2e.util import Clock                                       # noqa: E402

RUN_DATE = "2026-11-23"


class FakeClock(Clock):
    """Time that only moves when something sleeps: waits and backoff cost nothing, a timeout is reached after the right number of virtual seconds."""

    def __init__(self) -> None:
        self.t = time.time()
        self.m = 0.0
        self.slept: list[float] = []
        self._lock = threading.Lock()

    def now(self) -> float:
        return self.t

    def monotonic(self) -> float:
        with self._lock:
            self.m += 0.01
            return self.m

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self.slept.append(seconds)
            self.t += seconds
            self.m += seconds


class LockedTransport:
    """Serialises the (not thread-safe) fake estate."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self._lock = threading.Lock()

    def request(self, method: str, url: str, headers: Any, body: Any, timeout: float) -> Response:
        with self._lock:
            return self.inner.request(method, url, headers, body, timeout)


@pytest.fixture(scope="session")
def all_scenarios():
    return load_scenarios()


@pytest.fixture(scope="session")
def catalog(all_scenarios) -> PackCatalog:
    try:
        return PackCatalog.from_generator(RUN_DATE, scenarios=all_scenarios)
    except RuntimeError:                                           # the generator environment is not installed: a synthetic catalogue keeps the logic tests running
        packs = {}
        for s in all_scenarios:
            if s.pack == "own":
                packs[s.id] = PackInfo(s.id, s.id, f"DLC-26-{s.seq:05d}", "2026-11-20", "46000", "USD", "Dubai",
                                       [PackDoc(f"{s.id}/{i:02d}-doc.pdf", f"{i:02d}-doc.pdf", t, "en", raw=(s.id == "INT-1" and i == 1)) for i, t in enumerate(("draft", "commercial_invoice", "bill_of_lading"), 1)])
        packs["INT-2~date-missing"] = PackInfo("INT-2~date-missing", "INT-2", "DLC-26-00099", None, "46000", "USD", "Dubai", packs["INT-2"].documents)
        return PackCatalog(RUN_DATE, packs)


class World:
    def __init__(self, scenarios, catalog, *, concurrency: int = 1, extra_roles: tuple[str, ...] = (), retry_sleep: bool = False) -> None:
        self.clock = FakeClock()
        self.estate = FakeEstate(scenarios, catalog)
        self.estate.now = self.clock.t
        self.cfg = RunConfig(environment="test", workbench_url="https://wb.example.test", workbench_client_id="00000000-0000-0000-0000-000000000001", run_date=RUN_DATE, concurrency=concurrency,
                             extra_roles=extra_roles, out_dir=Path(pytest.importorskip("tempfile").mkdtemp(prefix="tfe2e-out-")), seed_ops=True, rerun_model_dependent=1)
        extra = {"examiner": ("SecondApprover",) if any("SecondApprover" in e for e in extra_roles) else (), "sharia": ("Compliance.Officer",) if any("Compliance.Officer" in e for e in extra_roles) else ()}
        self.tokens = {p: token_for(p, now=self.clock.t, extra_roles=extra.get(p, ())) for p in PERSONAS}
        self.provider = StaticProvider(self.tokens)
        self.http = ApiClient(LockedTransport(self.estate), max_concurrency=4, retry=RetryPolicy(max_attempts=3), clock=self.clock)
        self.api = WorkbenchApi(self.cfg.workbench_url, self.http, self.provider)
        self.seed_calls: list[list[str]] = []

        def fake_run(cmd, timeout):
            self.seed_calls.append(list(cmd))
            if "-Operation" in cmd:
                op = cmd[cmd.index("-Operation") + 1]
                if op == "set-switch":
                    self.estate.sim_settings[cmd[cmd.index("-Name") + 1]] = cmd[cmd.index("-Value") + 1]
                elif op == "restore-switches":
                    self.estate.sim_settings.clear()
            return 0, "ok"
        self.seed = SeedOps(self.cfg, runner=fake_run)
        self.catalog = catalog
        self.scenarios = scenarios
        self.unit_calls: list[list[str]] = []
        self.unit_result: tuple[int, str] = (0, "2 passed in 1.20s")

    def unit_runner(self, cmd: Any, cwd: Any, timeout: float) -> tuple[int, str]:
        """The payment hub's own tests (RL-5 evidence) are replaced by a recorded answer: the suite never starts another interpreter."""
        self.unit_calls.append(list(cmd) + [str(cwd)])
        return self.unit_result

    def runner(self, ids: Iterable[str]) -> Runner:
        chosen = [s for s in self.scenarios if s.id in set(ids)]
        return Runner(self.cfg, self.api, self.seed, self.catalog, chosen, clock=self.clock, out_dir=self.cfg.out_dir, poll_seconds=0.0, unit_runner=self.unit_runner)


@pytest.fixture
def world(all_scenarios, catalog) -> Callable[..., World]:
    def make(**kw: Any) -> World:
        return World(all_scenarios, catalog, **kw)
    return make
