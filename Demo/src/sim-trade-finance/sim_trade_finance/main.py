"""Production wiring of sim-trade-finance: real SQL (pyodbc + Entra token) and the Key Vault public-key reader (``keys/read`` only).
Start with ``uvicorn sim_trade_finance.main:create_production_app --factory --host 0.0.0.0 --port 8000``.
"""

from __future__ import annotations

from fastapi import FastAPI

from tfdemo_common.approval import KeyVaultPublicKeyProvider
from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.redact import configure_logging
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .app import Deps, create_app
from .config import TradeFinanceConfig
from .db import Db
from .routes import build_registry
from .service import TradeFinanceService


def create_production_app() -> FastAPI:
    configure_logging()
    cfg = TradeFinanceConfig.from_env()
    s = cfg.settings
    credential = build_credential(s.client_id)
    authenticator = Authenticator(
        AuthConfig(tenant_id=s.tenant_id, audiences=s.platform_audiences, forwarded_audiences=s.workbench_audiences),
        build_registry(cfg.console_user_scope),
        JwksSigningKeyProvider(s.tenant_id),
    )
    sql = SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential)
    keys = KeyVaultPublicKeyProvider(cfg.kv_uri, cfg.signing_key_name, credential=credential)
    return create_app(Deps(cfg, authenticator, TradeFinanceService(Db(sql.connect), keys)))
