"""A Key Vault ``KeyClient`` double that answers like the real one: the SDK's own ``JsonWebKey`` with ``KeyType`` / ``KeyCurveName`` enums (``str(KeyType.ec)`` is ``'KeyType.ec'``, not ``'EC'``)
and ``bytes`` coordinates. HP-1 failed live with ``UNKNOWN_KID`` because the verifier compared ``str(enum)``; the doubles of the earlier tests returned plain strings and hid it.
"""

from __future__ import annotations

from typing import Any

from azure.keyvault.keys import JsonWebKey, KeyCurveName, KeyType

VAULT = "https://kv.invalid"


class SdkKeyClient:
    def __init__(self, private_key: Any, *, kty: Any = KeyType.ec, crv: Any = KeyCurveName.p_256) -> None:
        numbers = private_key.public_key().public_numbers()
        self.calls: list[tuple[str, str]] = []
        self.jwk = JsonWebKey(kty=kty, crv=crv, x=numbers.x.to_bytes(32, "big"), y=numbers.y.to_bytes(32, "big"))

    def get_key(self, name: str, version: str) -> Any:
        self.calls.append((name, version))
        return type("KeyVaultKey", (), {"key": self.jwk})()


def sdk_key_provider(private_key: Any, **kw: Any) -> Any:
    """The production ``KeyVaultPublicKeyProvider`` over the SDK-shaped client (what ``create_production_app`` / ``build_container`` wire with a real ``KeyClient``)."""
    from tfdemo_common.approval import KeyVaultPublicKeyProvider

    return KeyVaultPublicKeyProvider(VAULT, client=SdkKeyClient(private_key, **kw))
