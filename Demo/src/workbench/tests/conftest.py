from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import support
from workbench_api.app import Deps, create_app
from workbench_api.config import WorkbenchConfig
from workbench_api.ops import EvidenceStore
from workbench_api.repository import CaseRepository
from workbench_api.routes import build_registry
from tfdemo_common.config import Settings


class FakeEvidence:
    def __init__(self) -> None:
        self.blobs: dict[tuple[str, str], bytes] = {}

    def read(self, container: str, blob_name: str) -> bytes | None:
        return self.blobs.get((container, blob_name))


@dataclass
class Env:
    client: TestClient
    db: support.Db
    backends: support.FakeBackends
    tokens: support.Tokens
    evidence: FakeEvidence
    deps: Deps
    static: Path


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    static = tmp_path / "web"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>workbench</title>", encoding="utf-8")
    (static / "assets" / "app-abc123.js").write_text("console.log('x')", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("must never be served", encoding="utf-8")
    settings = Settings(tenant_id=support.TENANT, workbench_audiences=frozenset({support.CLIENT_ID, support.APP_URI}), platform_scope="api://tf-platform-demo/.default")
    cfg = WorkbenchConfig(settings=settings, client_id=support.CLIENT_ID, app_id_uri=support.APP_URI, scope=f"{support.APP_URI}/access_as_user", static_dir=static, max_upload_bytes=4096)
    db, backends, evidence = support.Db(), support.FakeBackends(), FakeEvidence()
    deps = Deps(cfg, support.make_authenticator(build_registry()), CaseRepository(db.connect), backends, evidence, clock=lambda: support.NOW)
    app = create_app(deps)
    return Env(TestClient(app, raise_server_exceptions=False), db, backends, support.Tokens(), evidence, deps, static)
