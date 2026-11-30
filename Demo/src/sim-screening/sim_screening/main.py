"""Production wiring of sim-screening: real SQL (pyodbc + Entra token) and the real workflow notifier.
Start with ``uvicorn sim_screening.main:create_production_app --factory --host 0.0.0.0 --port 8000``.
"""

from __future__ import annotations

from fastapi import FastAPI

from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.platform_token import PlatformTokenProvider
from tfdemo_common.redact import configure_logging
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .app import Deps, create_app
from .config import ScreeningConfig
from .db import Db
from .notify import WorkflowNotifier
from .routes import build_registry
from .service import ScreeningService


def create_production_app() -> FastAPI:
    configure_logging()
    cfg = ScreeningConfig.from_env()
    s = cfg.settings
    credential = build_credential(s.client_id)
    authenticator = Authenticator(
        AuthConfig(tenant_id=s.tenant_id, audiences=s.platform_audiences, forwarded_audiences=s.workbench_audiences),
        build_registry(cfg.console_user_scope),
        JwksSigningKeyProvider(s.tenant_id),
    )
    sql = SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential)
    headers = PlatformTokenProvider(s.platform_scope, client_id=s.client_id, credential=credential).headers if s.platform_scope else None
    workflow_url = s.service_urls.get("workflow")
    notifier = WorkflowNotifier(workflow_url, headers, timeout_seconds=cfg.notify_timeout_seconds)
    return create_app(Deps(cfg, authenticator, ScreeningService(Db(sql.connect), cfg, notifier)))
