"""Production wiring of sim-payment-hub: real SQL (pyodbc + Entra token), the Key Vault public-key reader (``keys/read`` only) and the screening client (platform token, role ``Svc.BankSystems``).
Start with ``uvicorn sim_payment_hub.main:create_production_app --factory --host 0.0.0.0 --port 8000``.
"""

from __future__ import annotations

from fastapi import FastAPI

from tfdemo_common.approval import KeyVaultPublicKeyProvider
from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.platform_token import PlatformTokenProvider
from tfdemo_common.redact import configure_logging
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .app import Deps, create_app
from .config import PaymentHubConfig
from .db import Db
from .routes import build_registry
from .screening import HttpFinalScreening
from .service import PaymentHubService


def create_production_app() -> FastAPI:
    configure_logging()
    cfg = PaymentHubConfig.from_env()
    s = cfg.settings
    credential = build_credential(s.client_id)
    authenticator = Authenticator(
        AuthConfig(tenant_id=s.tenant_id, audiences=s.platform_audiences, forwarded_audiences=s.workbench_audiences),
        build_registry(cfg.console_user_scope),
        JwksSigningKeyProvider(s.tenant_id),
    )
    sql = SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential)
    keys = KeyVaultPublicKeyProvider(cfg.kv_uri, cfg.signing_key_name, credential=credential)
    screening = HttpFinalScreening(cfg.screening_url, PlatformTokenProvider(cfg.platform_scope, client_id=s.client_id, credential=credential).headers,
                                   timeout_seconds=cfg.screening_timeout_seconds)
    return create_app(Deps(cfg, authenticator, PaymentHubService(Db(sql.connect), keys, screening)))
