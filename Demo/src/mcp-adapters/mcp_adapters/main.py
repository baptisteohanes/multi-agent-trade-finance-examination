"""Production wiring of mcp-adapters. Start with
``uvicorn mcp_adapters.main:create_production_app --factory --host 0.0.0.0 --port 8000``."""

from __future__ import annotations

import os

from fastapi import FastAPI

from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.config import ConfigError, Settings
from tfdemo_common.platform_token import PlatformTokenProvider
from tfdemo_common.redact import configure_logging
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .app import Deps, create_app
from .backends import CoreBankingClient, DocsClient, PaymentClient, ScreeningClient, ServiceClient, TradeFinanceClient
from .contract import Contract
from .data import SqlReader
from .lease import SqlLeaseStore
from .routes import build_registry
from .servers import build_modules


def create_production_app() -> FastAPI:
    configure_logging()
    s = Settings.from_env()
    if not (s.sql_server and s.sql_database and s.platform_scope):
        raise ConfigError("TF_SQL_SERVER, TF_SQL_DATABASE and TF_PLATFORM_SCOPE are required")
    contract = Contract.load()
    credential = build_credential(s.client_id)
    tokens = PlatformTokenProvider(s.platform_scope, client_id=s.client_id, credential=credential)

    def client(service: str) -> ServiceClient:
        return ServiceClient(s.url(service), tokens.get_token)           # every backend URL is required: a missing one stops the service at start

    docs, tf, scr = DocsClient(client("docs")), TradeFinanceClient(client("tf")), ScreeningClient(client("scr"))
    cbs, pay = CoreBankingClient(client("cbs")), PaymentClient(client("pay"))
    sql = SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential)
    fulltext = os.environ.get("TF_RULEBOOK_FULLTEXT", "true").strip().lower() not in ("0", "false", "no", "off")
    modules = build_modules(docs=docs, tf=tf, scr=scr, cbs=cbs, pay=pay, reader=SqlReader(sql.connect), fulltext=fulltext)
    authenticator = Authenticator(AuthConfig(tenant_id=s.tenant_id, audiences=s.platform_audiences), build_registry(contract), JwksSigningKeyProvider(s.tenant_id))
    return create_app(Deps(contract, authenticator, SqlLeaseStore(sql.connect), modules, float(os.environ.get("TF_TOOL_DEADLINE_SECONDS", "80"))))
