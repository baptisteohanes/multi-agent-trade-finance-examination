"""Production wiring of approval-service: real SQL (pyodbc + Entra token) and Key Vault signing (``keys/sign/action`` on ``tf-approval-signing`` only).
Start with ``uvicorn approval_service.main:create_production_app --factory --host 0.0.0.0 --port 8000``.
"""

from __future__ import annotations

from fastapi import FastAPI

from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.redact import configure_logging
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .app import Deps, create_app
from .config import ApprovalConfig
from .db import Db
from .routes import build_registry
from .service import ApprovalService
from .signing import KeyVaultSigner


def create_production_app() -> FastAPI:
    configure_logging()
    cfg = ApprovalConfig.from_env()
    s = cfg.settings
    credential = build_credential(s.client_id)
    authenticator = Authenticator(
        AuthConfig(tenant_id=s.tenant_id, audiences=s.platform_audiences, forwarded_audiences=s.workbench_audiences),
        build_registry(cfg.jwks_enabled),
        JwksSigningKeyProvider(s.tenant_id),
    )
    sql = SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential)
    signer = KeyVaultSigner(cfg.kv_uri, cfg.signing_key_name, credential=credential)
    return create_app(Deps(cfg, authenticator, ApprovalService(Db(sql.connect), signer, ttl_seconds=cfg.token_ttl_seconds), signer))
