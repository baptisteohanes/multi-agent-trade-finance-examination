from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import support
import dataset_support
from sim_screening.app import Deps, create_app
from sim_screening.config import ScreeningConfig
from sim_screening.db import Db
from sim_screening.routes import build_registry
from sim_screening.service import ScreeningService
from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider
from tfdemo_common.config import Settings


class FakeNotifier:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[dict] = []

    def list_changed(self, *, publisher: str, version_no: str, entry_ref: str, changed_at: str) -> bool:
        self.calls.append({"publisher": publisher, "version_no": version_no, "entry_ref": entry_ref, "changed_at": changed_at})
        return self.ok


class Env:
    def __init__(self, *, console_user_scope: bool = False, notifier_ok: bool = True, dataset: bool = False, **seed_kw) -> None:
        self.db = support.Sqlite()
        if dataset:
            dataset_support.load_reference(self.db)
        else:
            support.seed(self.db, **seed_kw)
        self.config = ScreeningConfig(
            settings=Settings(tenant_id=support.TENANT, platform_audiences=frozenset({support.PLATFORM_CLIENT, support.PLATFORM_URI}),
                              workbench_audiences=frozenset({support.WORKBENCH_CLIENT}), sql_server="s", sql_database="d"),
            console_user_scope=console_user_scope,
        )
        self.notifier = FakeNotifier(notifier_ok)
        self.clock = datetime.fromtimestamp(support.NOW, timezone.utc)
        self.service = ScreeningService(Db(self.db.connect, clock=lambda: self.clock), self.config, self.notifier)
        self.registry = build_registry(console_user_scope)
        self.authenticator = Authenticator(
            AuthConfig(tenant_id=support.TENANT, audiences=self.config.settings.platform_audiences, forwarded_audiences=self.config.settings.workbench_audiences),
            self.registry, StaticSigningKeyProvider({"k1": support.KEY.public_key()}), clock=lambda: support.NOW,
        )

    def client(self) -> TestClient:
        return TestClient(create_app(Deps(self.config, self.authenticator, self.service)))


@pytest.fixture
def env() -> Env:
    return Env()


@pytest.fixture
def client(env: Env) -> TestClient:
    return env.client()


@pytest.fixture
def adapters() -> dict[str, str]:
    return support.bearer(support.app_token("Svc.Adapters"))
