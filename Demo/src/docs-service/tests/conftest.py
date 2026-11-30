from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import support
from docs_service.app import Deps, create_app
from docs_service.config import DocsConfig
from docs_service.extraction import CatalogueProvider
from docs_service.pages import PageService
from docs_service.pipeline import IntakePipeline
from docs_service.repository import DocsRepository
from docs_service.review import ReviewService
from docs_service.routes import build_registry
from docs_service.service import ExtractionService
from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider
from tfdemo_common.config import Settings

CATALOGUE = {
    "catalogue_version": "fields-v1",
    "value_types": ["text", "amount", "date", "quantity", "code", "boolean", "party", "place"],
    "document_types": {
        "commercial_invoice": [
            {"field_id": "invoice_number", "value_type": "code"}, {"field_id": "invoice_date", "value_type": "date"},
            {"field_id": "credit_number", "value_type": "code"}, {"field_id": "total_amount", "value_type": "amount"},
            {"field_id": "quantity", "value_type": "quantity"}, {"field_id": "issuer_name", "value_type": "party"},
        ],
        "bill_of_lading": [{"field_id": "credit_number", "value_type": "code"}, {"field_id": "on_board_date", "value_type": "date"}],
    },
}


class Env:
    def __init__(self) -> None:
        self.db = support.SqliteDocs()
        self.blobs = support.MemoryBlobs()
        self.clam = support.FakeClam()
        self.di = support.FakeDI()
        self.shields = support.FakeShields()
        self.config = DocsConfig(
            settings=Settings(tenant_id=support.TENANT, platform_audiences=frozenset({support.PLATFORM_CLIENT, support.PLATFORM_URI}),
                              workbench_audiences=frozenset({support.WORKBENCH_CLIENT}), sql_server="s", sql_database="d", storage_account="acct"),
            foundry_endpoint="https://foundry.invalid", max_upload_bytes=1024 * 1024,
        )
        self.repo = DocsRepository(self.db.connect)
        self.pipeline = IntakePipeline(self.repo, self.blobs, self.clam, self.di, self.shields, self.config, max_workers=2)
        self.catalogues = CatalogueProvider(self.repo, CATALOGUE)
        self.extraction = ExtractionService(self.repo, self.catalogues)
        self.authenticator = Authenticator(
            AuthConfig(tenant_id=support.TENANT, audiences=self.config.settings.platform_audiences, forwarded_audiences=self.config.settings.workbench_audiences),
            build_registry(), StaticSigningKeyProvider({"k1": support.KEY.public_key()}), clock=lambda: support.NOW,
        )
        self.review = ReviewService(self.repo, low_confidence_threshold=0.85)
        self.pages = PageService(self.repo, self.blobs, self.config)
        self.deps = Deps(self.config, self.authenticator, self.pipeline, self.extraction, self.clam, self.review, self.pages)

    def client(self) -> TestClient:
        return TestClient(create_app(self.deps))


@pytest.fixture
def env() -> Env:
    return Env()
