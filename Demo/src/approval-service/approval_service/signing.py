"""ES256 compact JWS through Key Vault (ADR-005): the service holds ``keys/sign/action`` on ``tf-approval-signing`` and never sees key material.

``Signer`` is the narrow interface the rules use: the key id of the signing version and the signature of the JWS signing input. :class:`KeyVaultSigner` calls Key Vault with the
service's managed identity (it sends the SHA-256 of the signing input; Key Vault returns the raw 64-byte ``R || S`` signature that JWS ES256 uses). The signing version is the
newest enabled version of the key, re-read at most once an hour, so a rotation takes effect without a restart; a token names its version in ``kid`` and stays verifiable by the
public key of that version until it expires.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from typing import Any, Callable, Mapping, Protocol

from tfdemo_common.approval import SIGNING_KEY_NAME


class SigningUnavailable(RuntimeError):
    """Key Vault could not sign (outage, missing role, disabled key). Nothing is recorded when this is raised."""


class Signer(Protocol):
    def key_id(self) -> str:
        """The versioned Key Vault key id (``https://<vault>/keys/tf-approval-signing/<32 hex>``): the ``kid`` of the token."""

    def sign(self, signing_input: bytes) -> bytes:
        """The 64-byte ``R || S`` ES256 signature of ``signing_input``."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def compact_json(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, sort_keys=False).encode("utf-8")


def sign_jws(signer: Signer, claims: Mapping[str, Any], *, kid: str) -> str:
    """``header.payload.signature`` with header ``{"alg":"ES256","typ":"JWT","kid":kid}``."""
    header = {"alg": "ES256", "typ": "JWT", "kid": kid}
    signing_input = f"{b64url(compact_json(header))}.{b64url(compact_json(claims))}".encode("ascii")
    signature = signer.sign(signing_input)
    if len(signature) != 64:
        raise SigningUnavailable("unexpected signature length")
    return f"{signing_input.decode('ascii')}.{b64url(signature)}"


class KeyVaultSigner:
    def __init__(self, vault_uri: str, key_name: str = SIGNING_KEY_NAME, *, credential: Any = None, key_client: Any = None, crypto_factory: Callable[[str], Any] | None = None,
                 clock: Callable[[], float] = time.monotonic, refresh_seconds: float = 3600.0) -> None:
        self._vault = vault_uri.rstrip("/")
        self._name = key_name
        self._credential = credential
        self._key_client = key_client
        self._crypto_factory = crypto_factory
        self._clock = clock
        self._refresh = refresh_seconds
        self._kid: str | None = None
        self._read_at = 0.0
        self._crypto: dict[str, Any] = {}

    def _cred(self) -> Any:
        if self._credential is None:
            from tfdemo_common.sql import build_credential

            self._credential = build_credential()
        return self._credential

    def key_id(self) -> str:
        now = self._clock()
        if self._kid is None or now - self._read_at > self._refresh:
            try:
                if self._key_client is None:
                    from azure.keyvault.keys import KeyClient

                    self._key_client = KeyClient(vault_url=self._vault, credential=self._cred())
                key = self._key_client.get_key(self._name)
            except Exception as exc:
                if self._kid is not None:
                    return self._kid               # a refresh that fails keeps the version already in use
                raise SigningUnavailable(type(exc).__name__) from None
            self._kid, self._read_at = str(key.id), now
        return self._kid

    def public_jwk(self) -> dict[str, Any]:
        """Public JWK of the signing version (ADR-005 alternative, ``GET /approvals/jwks``). Public material only."""
        self.key_id()
        key = self._key_client.get_key(self._name).key
        return {"kty": "EC", "crv": "P-256", "use": "sig", "alg": "ES256", "kid": self._kid, "x": b64url(bytes(key.x)), "y": b64url(bytes(key.y))}

    def _client(self, kid: str) -> Any:
        if kid not in self._crypto:
            if self._crypto_factory is not None:
                self._crypto[kid] = self._crypto_factory(kid)
            else:
                from azure.keyvault.keys.crypto import CryptographyClient

                self._crypto[kid] = CryptographyClient(kid, credential=self._cred())
        return self._crypto[kid]

    def sign(self, signing_input: bytes) -> bytes:
        kid = self.key_id()
        try:
            from azure.keyvault.keys.crypto import SignatureAlgorithm

            result = self._client(kid).sign(SignatureAlgorithm.es256, hashlib.sha256(signing_input).digest())
        except Exception as exc:
            raise SigningUnavailable(type(exc).__name__) from None
        return bytes(result.signature)
