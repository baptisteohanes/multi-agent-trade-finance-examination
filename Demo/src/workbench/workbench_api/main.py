"""Production wiring of the workbench: real SQL (pyodbc + Entra token, a read-only user), the platform token of ``id-workbench`` for every downstream call, and the evidence container (read only).

Start with ``uvicorn workbench_api.main:create_production_app --factory --host 0.0.0.0 --port 8000``. This is the only app without Easy Auth: the middleware validates every ``/api`` token in code.
"""

from __future__ import annotations

from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.config import ConfigError
from tfdemo_common.platform_token import PlatformTokenProvider
from tfdemo_common.redact import configure_logging
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .app import Deps, create_app
from .backends import HttpBackends
from .config import WorkbenchConfig
from .ops import AzureEvidenceStore
from .repository import CaseRepository
from .routes import build_registry


def create_production_app():
    configure_logging()
    cfg = WorkbenchConfig.from_env()
    s = cfg.settings
    if not (s.sql_server and s.sql_database):
        raise ConfigError("TF_SQL_SERVER and TF_SQL_DATABASE are required")
    if not s.platform_scope:
        raise ConfigError("TF_PLATFORM_SCOPE is required (the platform token for every downstream call)")
    credential = build_credential(s.client_id)
    authenticator = Authenticator(
        AuthConfig(tenant_id=s.tenant_id, audiences=s.workbench_audiences),      # a v2 access token carries the client ID as aud; the App ID URI is accepted too (interfaces section 2)
        build_registry(),
        JwksSigningKeyProvider(s.tenant_id),
    )
    sql = SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential)
    tokens = PlatformTokenProvider(s.platform_scope, client_id=s.client_id, credential=credential)
    evidence = AzureEvidenceStore(s.storage_account, client_id=s.client_id, credential=credential) if s.storage_account else None
    return create_app(Deps(cfg, authenticator, CaseRepository(sql.connect), HttpBackends(s, tokens), evidence))
