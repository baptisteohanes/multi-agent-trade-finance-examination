"""Edge, route matrix, Key Vault signer and production wiring of approval-service."""

from __future__ import annotations

import base64
import hashlib

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from fastapi.testclient import TestClient

import support
from approval_service.routes import build_registry
from approval_service.signing import KeyVaultSigner, SigningUnavailable, b64url, sign_jws
from conftest import Env
from tfdemo_common.approval import ApprovalTokenVerifier, StaticPublicKeyProvider

PROBE_BODY = {"presentation_ref": "PRS-1", "gate": "G1", "gate_id": "00000000-0000-4000-8000-000000000000", "decision": "refuse", "evidence_hash": "a" * 64}


def test_healthz_is_anonymous_and_touches_nothing(env):
    env.db.raw.close()                                       # a closed database proves that no SQL is used
    resp = TestClient(__import__("approval_service.app", fromlist=["create_app"]).create_app(env.deps)).get("/healthz")
    assert resp.status_code == 200 and resp.json() == {"status": "ok"}


def concrete(path: str) -> str:
    return path.replace("{ref}", "PRS-1").replace("/**", "/gates")


def test_every_route_denies_by_default(env, client):
    """T1: no token 401; a bad token 401; a token with the wrong app role 403; a user token on an app route 403; unregistered paths and methods 403."""
    for route in env.registry:
        if route.token_type == "public":
            continue
        path = concrete(route.path)
        send = lambda headers: client.request(route.method, path, json=PROBE_BODY if route.method == "POST" else None, headers=headers)
        assert send({}).status_code == 401, route.path
        assert send({"Authorization": "Bearer not-a-token"}).status_code == 401, route.path
        assert send(support.bearer(support.app_token("Svc.Adapters"))).status_code == 403, route.path
        assert send(support.bearer(support.app_token("Tools.Examination"))).status_code == 403, route.path
        assert send(support.bearer(support.user_token("Examiner", aud=support.PLATFORM_CLIENT))).status_code == 403, route.path             # a user token on an app route
        assert send(support.bearer(support.user_token("Examiner"))).status_code == 401, route.path                                          # a user token for the workbench audience only
        assert send(support.bearer(support.app_token("Svc.Workbench", aud=support.WORKBENCH_CLIENT))).status_code == 401, route.path      # a token for another audience
    assert client.get("/approvals/unknown", headers=support.bearer(support.app_token("Svc.Workflow"))).status_code == 403
    assert client.delete("/approvals/gates", headers=support.bearer(support.app_token("Svc.Workflow"))).status_code == 403
    assert client.get("/approvals/gates", headers=support.bearer(support.app_token("Svc.Workflow"))).status_code == 403             # GET is not a registered method of that path


def test_only_the_workflow_opens_gates_and_only_the_workbench_signs(env, client):
    gate = {"presentation_ref": "PRS-1", "gate": "G1", "evidence_hash": "a" * 64}
    assert client.post("/approvals/gates", json=gate, headers=support.bearer(support.app_token("Svc.Workbench"))).status_code == 403
    assert client.post("/approvals/gates", json=gate, headers=support.bearer(support.app_token("Svc.Workflow"))).status_code == 201
    sign = {"presentation_ref": "PRS-1", "gate": "G1", "gate_id": "00000000-0000-4000-8000-000000000000", "decision": "refuse"}
    assert client.post("/approvals/sign", json=sign, headers=support.with_user(support.app_token("Svc.Workflow"), support.user_token("Examiner"))).status_code == 403


def test_the_registry_exports_for_the_auth_matrix_and_jwks_is_off_by_default(env):
    exported = env.registry.export()
    assert {(r["method"], r["path"]) for r in exported} == {("GET", "/healthz"), ("POST", "/approvals/gates"), ("POST", "/approvals/sign"), ("GET", "/approvals/presentations/{ref}/**")}
    sign = next(r for r in exported if r["path"] == "/approvals/sign")
    assert sign["step_up_seconds"] == 300 and sign["allowed_roles"] == ["Svc.Workbench"] and "Examiner" in sign["forwarded_user_roles"]
    assert all(not any(r.startswith("Tools.") for r in x["allowed_roles"]) for x in exported)
    assert ("GET", "/approvals/jwks") in {(r["method"], r["path"]) for r in build_registry(True).export()}
    assert env.client().get("/approvals/jwks", headers=support.bearer(support.app_token("Svc.Workflow"))).status_code == 403


def test_jwks_when_enabled_returns_public_material_only():
    class Signer(support.LocalSigner):
        def public_jwk(self):
            n = support.APPROVAL_KEY.public_key().public_numbers()
            return {"kty": "EC", "crv": "P-256", "kid": support.KID, "x": b64url(n.x.to_bytes(32, "big")), "y": b64url(n.y.to_bytes(32, "big"))}

    e = Env(jwks=True)
    e.deps.signer = Signer()
    resp = e.client().get("/approvals/jwks", headers=support.bearer(support.app_token("Svc.BankSystems")))
    assert resp.status_code == 200 and set(resp.json()["keys"][0]) == {"kty", "crv", "kid", "x", "y"}


# ------------------------------------------------------------------------------------------------------------------------- Key Vault signer
class FakeKey:
    id = support.KID


class FakeKeyClient:
    def __init__(self, fail: bool = False):
        self.calls, self.fail = 0, fail

    def get_key(self, name):
        self.calls += 1
        if self.fail:
            raise RuntimeError("403 Forbidden")
        return FakeKey()


class FakeCrypto:
    """Key Vault `sign`: receives the SHA-256 digest and returns the raw R||S signature."""

    def __init__(self):
        self.digests = []

    def sign(self, algorithm, digest):
        from types import SimpleNamespace

        self.digests.append((str(algorithm), digest))
        r, s = decode_dss_signature(support.APPROVAL_KEY.sign(digest, ec.ECDSA(__import__("cryptography.hazmat.primitives.asymmetric.utils", fromlist=["Prehashed"]).Prehashed(hashes.SHA256()))))
        return SimpleNamespace(signature=r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def test_the_key_vault_signer_sends_a_sha256_digest_and_builds_a_verifiable_jws():
    keys, crypto = FakeKeyClient(), FakeCrypto()
    signer = KeyVaultSigner("https://kv.invalid", key_client=keys, crypto_factory=lambda kid: crypto)
    claims = {"v": 1, "jti": "5a0e7c5e-0c1c-4a5e-9a8f-3f5a7a1e0001", "gate": "G3", "aud": "hold-release", "presentation_ref": "PRS-1", "decision": "release", "evidence_hash": support.EVIDENCE,
              "approver_upn": "c@example.test", "approver_oid": "5a0e7c5e-0c1c-4a5e-9a8f-3f5a7a1e0002", "role": "Compliance.Officer", "nonce": "5a0e7c5e-0c1c-4a5e-9a8f-3f5a7a1e0003",
              "kid": support.KID, "iat": int(support.NOW), "exp": int(support.NOW) + 600, "auth_time": int(support.NOW) - 5}
    compact = sign_jws(signer, claims, kid=signer.key_id())
    header, payload, sig = compact.split(".")
    assert hashlib.sha256(f"{header}.{payload}".encode()).digest() == crypto.digests[0][1] and "es256" in crypto.digests[0][0].lower()
    assert len(base64.urlsafe_b64decode(sig + "==")) == 64
    ApprovalTokenVerifier(StaticPublicKeyProvider({support.KID: support.APPROVAL_KEY.public_key()}), audience="hold-release", clock=lambda: support.NOW).verify(
        compact, presentation_ref="PRS-1", expected_evidence_hash=support.EVIDENCE, gate="G3")
    assert keys.calls == 1                                    # the key version is cached: no Key Vault read per signature


def test_the_signer_keeps_the_version_in_use_when_a_refresh_fails_and_fails_closed_at_first_use():
    clock = {"t": 0.0}
    keys = FakeKeyClient()
    signer = KeyVaultSigner("https://kv.invalid", key_client=keys, crypto_factory=lambda kid: FakeCrypto(), clock=lambda: clock["t"], refresh_seconds=10)
    assert signer.key_id() == support.KID
    clock["t"], keys.fail = 100.0, True
    assert signer.key_id() == support.KID                     # refresh failed: keep working with the known version
    with pytest.raises(SigningUnavailable):
        KeyVaultSigner("https://kv.invalid", key_client=FakeKeyClient(fail=True)).key_id()


def test_a_crypto_failure_is_signing_unavailable():
    class Broken:
        def sign(self, *_):
            raise RuntimeError("keys/sign forbidden")

    signer = KeyVaultSigner("https://kv.invalid", key_client=FakeKeyClient(), crypto_factory=lambda kid: Broken())
    with pytest.raises(SigningUnavailable):
        signer.sign(b"x.y")


def test_no_private_key_material_is_in_the_service_source():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "approval_service"
    text = "\n".join(p.read_text(encoding="utf-8") for p in root.glob("*.py"))
    for marker in ("BEGIN PRIVATE KEY", "BEGIN EC PRIVATE KEY", "private_bytes", "generate_private_key", "from_private_bytes", "load_pem_private_key"):
        assert marker not in text


def test_production_wiring_needs_the_vault_and_builds_without_network(monkeypatch):
    from approval_service import main
    from tfdemo_common.config import ConfigError

    for key in ("TF_KV_URI",):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TF_TENANT_ID", support.TENANT)
    monkeypatch.setenv("TF_PLATFORM_AUDIENCES", support.PLATFORM_CLIENT)
    monkeypatch.setenv("TF_WORKBENCH_AUDIENCES", support.WORKBENCH_CLIENT)
    monkeypatch.setenv("TF_SQL_SERVER", "s.invalid")
    monkeypatch.setenv("TF_SQL_DATABASE", "d")
    with pytest.raises(ConfigError):
        main.create_production_app()
    monkeypatch.setenv("TF_KV_URI", "https://kv.invalid")
    app = main.create_production_app()
    assert TestClient(app).get("/healthz").json() == {"status": "ok"}
    assert TestClient(app).post("/approvals/sign", json={}).status_code == 401
