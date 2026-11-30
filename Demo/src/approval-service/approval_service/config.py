"""approval-service configuration (interfaces section 14). Identifiers and limits only; nothing secret."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from tfdemo_common.approval import SIGNING_KEY_NAME
from tfdemo_common.config import ConfigError, Settings

TRUE = {"1", "true", "yes", "on"}
DEFAULT_TOKEN_TTL_SECONDS = 1800        # a signed approval is spent by the workflow within minutes; the acting systems also check ``exp``
MAX_TOKEN_TTL_SECONDS = 3600
STEP_UP_SECONDS = 300                   # auth_time at most 5 minutes old (Details section 6)


@dataclass(frozen=True)
class ApprovalConfig:
    settings: Settings
    kv_uri: str
    signing_key_name: str = SIGNING_KEY_NAME
    token_ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS
    jwks_enabled: bool = False          # the alternative of ADR-005: off by default (verifiers read the public key from Key Vault)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ApprovalConfig":
        env = os.environ if env is None else env
        kv = (env.get("TF_KV_URI") or "").strip()
        if not kv:
            raise ConfigError("TF_KV_URI is not set: nothing can be signed")
        ttl = int(env.get("TF_APPROVAL_TOKEN_TTL_SECONDS") or DEFAULT_TOKEN_TTL_SECONDS)
        if not 60 <= ttl <= MAX_TOKEN_TTL_SECONDS:
            raise ConfigError("TF_APPROVAL_TOKEN_TTL_SECONDS must be between 60 and 3600")
        return cls(
            settings=Settings.from_env(env), kv_uri=kv, signing_key_name=env.get("TF_SIGNING_KEY_NAME") or SIGNING_KEY_NAME,
            token_ttl_seconds=ttl, jwks_enabled=str(env.get("TF_APPROVAL_JWKS", "")).strip().lower() in TRUE,
        )
