"""Production wiring of docs-service: real SQL (pyodbc + Entra token), real Blob (managed identity), real ClamAV sidecar, real Document Intelligence and Content Safety
(through the Foundry AIServices endpoint). Start with ``uvicorn docs_service.main:create_production_app --factory --host 0.0.0.0 --port 8000``.
"""

from __future__ import annotations

from fastapi import FastAPI

from tfdemo_common.auth import AuthConfig, Authenticator, JwksSigningKeyProvider
from tfdemo_common.redact import configure_logging
from tfdemo_common.sql import SqlConnectionFactory, build_credential

from .app import Deps, create_app
from .blob import AzureBlobStore
from .clamav import ClamdClient
from .config import DocsConfig
from .extraction import CatalogueProvider
from .layout import TOKEN_SCOPE, DocumentIntelligenceClient
from .pipeline import IntakePipeline
from .pages import PageService
from .repository import DocsRepository
from .review import ReviewService
from .routes import build_registry
from .service import ExtractionService
from .shields import PromptShieldsClient


def create_production_app() -> FastAPI:
    configure_logging()
    cfg = DocsConfig.from_env()
    s = cfg.settings
    credential = build_credential(s.client_id)

    def token() -> str:
        return credential.get_token(TOKEN_SCOPE).token

    authenticator = Authenticator(
        AuthConfig(tenant_id=s.tenant_id, audiences=s.platform_audiences, forwarded_audiences=s.workbench_audiences),
        build_registry(),
        JwksSigningKeyProvider(s.tenant_id),
    )
    sql = SqlConnectionFactory(s.sql_server, s.sql_database, client_id=s.client_id, credential=credential)
    repo = DocsRepository(sql.connect)
    clam = ClamdClient(cfg.clamav_host, cfg.clamav_port, timeout_seconds=cfg.clamav_timeout_seconds)
    pipeline = IntakePipeline(
        repo,
        AzureBlobStore(s.storage_account, client_id=s.client_id, credential=credential),
        clam,
        DocumentIntelligenceClient(cfg.foundry_endpoint, token_provider=token, api_version=cfg.di_api_version, poll_seconds=cfg.di_poll_seconds, timeout_seconds=cfg.di_timeout_seconds),
        PromptShieldsClient(cfg.foundry_endpoint, token_provider=token, api_version=cfg.shield_api_version, max_calls=cfg.shield_max_calls),
        cfg,
    )
    extraction = ExtractionService(repo, CatalogueProvider.from_file(repo, cfg.catalogue_path))
    blobs = AzureBlobStore(s.storage_account, client_id=s.client_id, credential=credential)
    return create_app(Deps(cfg, authenticator, pipeline, extraction, clam, ReviewService(repo, low_confidence_threshold=cfg.low_confidence_threshold), PageService(repo, blobs, cfg)))
