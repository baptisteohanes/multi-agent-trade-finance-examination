from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import support
from approval_service.app import Deps, create_app
from approval_service.config import ApprovalConfig
from approval_service.db import Db
from approval_service.routes import build_registry
from approval_service.service import ApprovalService
from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider
from tfdemo_common.config import Settings


class Env:
    def __init__(self, *, jwks: bool = False) -> None:
        self.db = support.Sqlite()
        self.signer = support.LocalSigner()
        self.config = ApprovalConfig(
            settings=Settings(tenant_id=support.TENANT, platform_audiences=frozenset({support.PLATFORM_CLIENT}), workbench_audiences=frozenset({support.WORKBENCH_CLIENT}), sql_server="s", sql_database="d"),
            kv_uri="https://kv.invalid", jwks_enabled=jwks,
        )
        self.clock = datetime.fromtimestamp(support.NOW, timezone.utc)
        self.service = ApprovalService(Db(self.db.connect), self.signer, ttl_seconds=1800, clock=lambda: self.clock)
        self.registry = build_registry(jwks)
        self.authenticator = Authenticator(
            AuthConfig(tenant_id=support.TENANT, audiences=self.config.settings.platform_audiences, forwarded_audiences=self.config.settings.workbench_audiences),
            self.registry, StaticSigningKeyProvider({"k1": support.KEY.public_key()}), clock=lambda: support.NOW,
        )
        self.deps = Deps(self.config, self.authenticator, self.service, self.signer)

    def client(self) -> TestClient:
        return TestClient(create_app(self.deps))

    # -- helpers used by many tests
    def open_gate(self, client: TestClient, ref: str, gate: str, *, evidence: str = support.EVIDENCE, deadline: str | None = None, allowed: list[str] | None = None):
        body = {"presentation_ref": ref, "gate": gate, "evidence_hash": evidence}
        if deadline:
            body["deadline"] = deadline
        if allowed:
            body["allowed_decisions"] = allowed
        return client.post("/approvals/gates", json=body, headers=support.bearer(support.app_token("Svc.Workflow")))

    def sign(self, client: TestClient, ref: str, gate: str, gate_id: str, decision: str, *, role: str | None = None, oid: str | None = None, auth_age: int | None = 10, **extra):
        user = support.user_token(role or support.ROLE_FOR_GATE[gate], oid=oid, auth_age=auth_age)
        body = {"presentation_ref": ref, "gate": gate, "gate_id": gate_id, "decision": decision, **extra}
        return client.post("/approvals/sign", json=body, headers=support.with_user(support.app_token("Svc.Workbench"), user))


@pytest.fixture
def env() -> Env:
    e = Env()
    e.db.presentation("PRS-1")
    return e


@pytest.fixture
def client(env: Env) -> TestClient:
    return env.client()
