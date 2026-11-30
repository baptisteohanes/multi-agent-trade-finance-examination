"""Shared fixtures. Every key is generated at test time and never written to disk; no tenant, client or user identifier is a real one."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from tfdemo_common.auth import AuthConfig, Authenticator, StaticSigningKeyProvider
from tfdemo_common.routes import APP, USER, RouteRegistry

TENANT_ID = str(uuid.uuid4())
OTHER_TENANT_ID = str(uuid.uuid4())
WORKBENCH_CLIENT_ID = str(uuid.uuid4())
PLATFORM_CLIENT_ID = str(uuid.uuid4())
WORKBENCH_URI = "api://tf-workbench-demo"
PLATFORM_URI = "api://tf-platform-demo"
ISSUER = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"
PERSONA_ROLES = ("TradeOps.Officer", "Examiner", "ExamTeamLead", "HeadTradeOps", "ShariaBoard", "Compliance.Officer", "SecondApprover", "PaymentsOps", "Auditor.ReadOnly", "RelationshipManager", "ModelOwner")
NOW = 1_800_000_000.0      # fixed clock for every auth and token test


@pytest.fixture(scope="session")
def rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def other_rsa_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def ec_key():
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture(scope="session")
def other_ec_key():
    return ec.generate_private_key(ec.SECP256R1())


@dataclass
class EntraTokens:
    """Mints Entra-shaped v2 tokens signed with a locally generated key."""

    key: Any
    other_key: Any
    kid: str = "test-kid"
    defaults: dict[str, Any] = field(default_factory=dict)

    def make(
        self,
        *,
        roles: tuple[str, ...] = (),
        kind: str = "user",
        aud: str | list[str] | None = None,
        iss: str = ISSUER,
        tid: str = TENANT_ID,
        exp_in: float = 3600,
        nbf_in: float = -10,
        auth_time_ago: float | None = 10,
        oid: str | None = None,
        upn: str | None = "demo.user@example.test",
        signer: Any = None,
        alg: str = "RS256",
        kid: str | None = None,
        extra: dict[str, Any] | None = None,
        drop: tuple[str, ...] = (),
    ) -> str:
        claims: dict[str, Any] = {
            "iss": iss,
            "tid": tid,
            "aud": aud if aud is not None else (WORKBENCH_CLIENT_ID if kind == "user" else PLATFORM_CLIENT_ID),
            "exp": int(NOW + exp_in),
            "nbf": int(NOW + nbf_in),
            "iat": int(NOW - 5),
            "oid": oid or str(uuid.uuid4()),
            "roles": list(roles),
            "ver": "2.0",
        }
        if kind == "user":
            claims["scp"] = "access_as_user"
            claims["preferred_username"] = upn
            if auth_time_ago is not None:
                claims["auth_time"] = int(NOW - auth_time_ago)
        else:
            claims["idtyp"] = "app"
            claims["azp"] = str(uuid.uuid4())
        claims.update(extra or {})
        for name in drop:
            claims.pop(name, None)
        return jwt.encode(claims, signer or self.key, algorithm=alg, headers={"kid": kid or self.kid})


@pytest.fixture
def entra(rsa_key, other_rsa_key) -> EntraTokens:
    return EntraTokens(rsa_key, other_rsa_key)


def build_registry() -> RouteRegistry:
    """A registry shaped like interfaces section 4.3 (workbench, approval-service, mcp-adapters and workflow routes in one table for testing)."""
    r = RouteRegistry("test-app")
    r.add("GET", "/api/me", token_type=USER, roles=PERSONA_ROLES)
    r.add("GET", "/api/replay/{ref}", token_type=USER, roles=["Auditor.ReadOnly"])
    r.add("GET", "/api/console/tf/**", token_type=USER, roles=["TradeOps.Officer", "Examiner", "Auditor.ReadOnly"])
    r.add("GET", "/api/console/scr/**", token_type=USER, roles=["Auditor.ReadOnly"])
    r.add("POST", "/api/presentations/{ref}/gates/{gate}/sign", token_type=USER, roles=["Examiner", "ShariaBoard", "Compliance.Officer", "SecondApprover"], step_up_seconds=300)
    r.add("POST", "/approvals/sign", token_type=APP, roles=["Svc.Workbench"], forwarded_user_roles=["Examiner", "ShariaBoard", "Compliance.Officer", "SecondApprover"], step_up_seconds=300)
    r.add("POST", "/api/agents/{agent}/stop", token_type=APP, roles=["Svc.Workbench"], forwarded_user_roles=["ModelOwner", "HeadTradeOps"], step_up_seconds=300)
    r.add("GET", "/approvals/presentations/{ref}/**", token_type=APP, roles=["Svc.Workflow", "Svc.Workbench"])
    r.add("POST", "/mcp-tf-extraction/{operation}", token_type=APP, roles=["Svc.Apim"])
    return r


@pytest.fixture
def registry() -> RouteRegistry:
    return build_registry()


@pytest.fixture
def authenticator(registry, rsa_key) -> Authenticator:
    config = AuthConfig(
        tenant_id=TENANT_ID,
        audiences=frozenset({WORKBENCH_CLIENT_ID, WORKBENCH_URI, PLATFORM_CLIENT_ID, PLATFORM_URI}),
        forwarded_audiences=frozenset({WORKBENCH_CLIENT_ID, WORKBENCH_URI}),
    )
    return Authenticator(config, registry, StaticSigningKeyProvider({"test-kid": rsa_key.public_key()}), clock=lambda: NOW)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
