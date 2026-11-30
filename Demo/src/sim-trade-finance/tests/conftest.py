from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import support
from sim_trade_finance.app import Deps, create_app
from sim_trade_finance.config import TradeFinanceConfig
from sim_trade_finance.db import Db
from sim_trade_finance.routes import build_registry
from sim_trade_finance.service import TradeFinanceService
from tfdemo_common.approval import StaticPublicKeyProvider
from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider
from tfdemo_common.config import Settings


class Env:
    def __init__(self, *, console_user_scope: bool = False, holidays: tuple[str, ...] = (), keys: object = None) -> None:
        self.db = support.Sqlite()
        self.db.seed_reference(holidays)
        self.config = TradeFinanceConfig(
            settings=Settings(tenant_id=support.TENANT, platform_audiences=frozenset({support.PLATFORM_CLIENT, support.PLATFORM_URI}),
                              workbench_audiences=frozenset({support.WORKBENCH_CLIENT}), sql_server="s", sql_database="d"),
            kv_uri="https://kv.invalid", console_user_scope=console_user_scope,
        )
        self.clock = datetime.fromtimestamp(support.NOW, timezone.utc)
        self.service = TradeFinanceService(Db(self.db.connect, clock=lambda: self.clock), keys or StaticPublicKeyProvider({support.KID: support.APPROVAL_KEY.public_key()}))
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


@pytest.fixture
def workflow() -> dict[str, str]:
    return support.bearer(support.app_token("Svc.Workflow"))
