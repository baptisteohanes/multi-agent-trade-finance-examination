from __future__ import annotations

from datetime import datetime, timezone

import pytest

import support
from runtime.foundry import FoundryGateway
from runtime.invoke_agent import AgentStepRunner
from runtime.registry import AgentRegistry
from runtime.runtime_store import RuntimeStore
from tf_workflow.activities.handlers import WorkflowActivities
from tf_workflow.api.routes import build_registry
from tf_workflow.api.service import WorkflowApi
from tf_workflow.services.db import Db
from tf_workflow.services.events import EventRecorder
from tf_workflow.services.killswitch import KillSwitchService
from tf_workflow.services.presentations import PresentationRepo
from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider

NOW = datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)      # a Friday, 12:00 in Dubai


class World:
    def __init__(self, *, now: datetime = NOW, lag: int = 0, never_confirm: bool = False) -> None:
        self.now = now
        self.clock = lambda: self.now
        self.sql = support.Sqlite()
        self.db = Db(self.sql.connect)
        self.events = EventRecorder("id-workflow-client", clock=self.clock)
        self.repo = PresentationRepo(self.db, self.events, clock=self.clock)
        self.docs = support.FakeDocs()
        self.gateway = support.FakeGateway()
        self.registry = AgentRegistry.load()
        self.store = RuntimeStore(self.db, self.docs, self.registry, clock=self.clock)
        self.emitted: list[tuple] = []

        def emit(ref, event_type, run_id, detail):
            self.emitted.append((ref, event_type, run_id, dict(detail)))
            with self.db.tx() as cur:
                self.events.record(cur, ref, event_type, foundry_run_id=run_id, detail=detail)

        self.runner = AgentStepRunner(self.store, self.gateway, self.registry, emit)
        self.activities = WorkflowActivities(self.runner, self.docs, self.repo)
        self.apim = support.FakeApim(self.sql, lag=lag, never_confirm=never_confirm)
        self.sleeps: list[float] = []
        self.ks = KillSwitchService(self.db, self.events, self.apim, poll_seconds=5, timeout_seconds=90, clock=self.clock, sleep=self.sleeps.append, monotonic=self._mono)
        self._mono_t = 0.0
        self.authenticator = Authenticator(
            AuthConfig(tenant_id=support.TENANT, audiences=frozenset({support.PLATFORM_CLIENT}), forwarded_audiences=frozenset({support.WORKBENCH_CLIENT})),
            build_registry(), StaticSigningKeyProvider({"k1": support.KEY.public_key()}), clock=lambda: support.NOW,
        )
        self.api = WorkflowApi(self.authenticator, self.repo, self.ks)

    def _mono(self) -> float:
        # simulated monotonic time: advances by the sleeps taken so far
        return sum(self.sleeps)

    def start_body(self, ref: str = "PRS-1", **kw):
        body = {"presentation_ref": ref, "credit_ref": "LC-1", "presentation_date": "2026-11-20", "amount": "50000.00", "currency": "USD"}
        body.update(kw)
        return body


@pytest.fixture
def world() -> World:
    return World()
