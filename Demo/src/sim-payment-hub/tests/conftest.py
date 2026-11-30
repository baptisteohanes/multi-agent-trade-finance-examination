from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

import support
from sim_payment_hub.app import Deps, create_app
from sim_payment_hub.config import PaymentHubConfig
from sim_payment_hub.db import Db
from sim_payment_hub.routes import build_registry
from sim_payment_hub.service import PaymentHubService
from tfdemo_common.approval import StaticPublicKeyProvider
from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider
from tfdemo_common.config import Settings

G1_OID, G2_OID, G3_OID, G4_OID = (str(uuid.uuid4()) for _ in range(4))


class Env:
    def __init__(self, *, console_user_scope: bool = False, holidays: tuple[str, ...] = (), calendar: bool = True, keys: Any = None) -> None:
        self.db = support.Sqlite()
        if calendar:
            self.db.seed_reference(holidays)
        self.screening = support.FakeScreening()
        self.config = PaymentHubConfig(
            settings=Settings(tenant_id=support.TENANT, platform_audiences=frozenset({support.PLATFORM_CLIENT, support.PLATFORM_URI}),
                              workbench_audiences=frozenset({support.WORKBENCH_CLIENT}), sql_server="s", sql_database="d"),
            kv_uri="https://kv.invalid", screening_url="https://scr.invalid", platform_scope="api://tf-platform-demo/.default", console_user_scope=console_user_scope,
        )
        self.clock = datetime.fromtimestamp(support.NOW, timezone.utc)
        self.service = PaymentHubService(Db(self.db.connect, clock=lambda: self.clock), keys or StaticPublicKeyProvider({support.KID: support.APPROVAL_KEY.public_key()}), self.screening)
        self.registry = build_registry(console_user_scope)
        self.authenticator = Authenticator(
            AuthConfig(tenant_id=support.TENANT, audiences=self.config.settings.platform_audiences, forwarded_audiences=self.config.settings.workbench_audiences),
            self.registry, StaticSigningKeyProvider({"k1": support.KEY.public_key()}), clock=lambda: support.NOW,
        )

    def client(self) -> TestClient:
        return TestClient(create_app(Deps(self.config, self.authenticator, self.service)))

    # ---------------------------------------------------------------- scenario helpers
    def sign(self, gate: str, *, ref: str = "PRS-1", evidence: str | None = None, **kw: Any) -> dict[str, Any]:
        """Record a token in the ledger as the approval service would, and return its claims."""
        signer_history = kw.pop("signer_history", True)
        token, claims = support.approval_token(gate, ref, evidence or "a" * 64, **kw)
        self.db.ledger(token, claims, signer_history=signer_history)
        return claims

    def sign_g4(self, client: TestClient, workflow: dict[str, str], *, ref: str = "PRS-1", **kw: Any) -> dict[str, Any]:
        """A G4 token over the evidence hash the hub itself publishes for the presentation (what the workflow opens the gate with)."""
        evidence = client.get(f"/pay/presentations/{ref}/intent", headers=workflow).json()["g4_evidence_hash"]
        kw.setdefault("oid", G4_OID)
        return self.sign("G4", ref=ref, evidence=evidence, **kw)


def request(**over: Any) -> dict[str, Any]:
    """The tool body of ``submit_payment_instruction``: no amount, currency, value date or token."""
    body = {"presentation_ref": "PRS-1", "settlement_ref": "STL-PRS-1", "fee_quote_id": "FQ-1", "creditor_record_ref": "BEN-1", "creditor_agent_bic": "GMBKAEAA", "intermediary_agent_bic": "",
            "charge_bearer": "SHAR", "remittance_information": "LC-1 PRS-1", "instruction_source_refs": ["DOC-INV-1"]}
    body.update(over)
    return body


@pytest.fixture
def env() -> Env:
    return Env()


@pytest.fixture
def client(env: Env) -> TestClient:
    return env.client()


@pytest.fixture
def adapters() -> dict[str, str]:
    return support.bearer(support.app_token("Svc.Adapters"))


@pytest.fixture
def workflow() -> dict[str, str]:
    return support.bearer(support.app_token("Svc.Workflow"))


@pytest.fixture
def cleared(env: Env) -> Env:
    """A conventional USD 50,000 case with a fee quote and a compliant G1 sign-off: the happy path needs nothing else."""
    env.db.seed_case()
    env.sign("G1", oid=G1_OID)
    return env
