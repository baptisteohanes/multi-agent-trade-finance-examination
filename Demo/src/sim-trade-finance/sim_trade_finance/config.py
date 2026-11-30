"""sim-trade-finance configuration (interfaces section 14 plus the keys below). Identifiers and switches only; nothing secret."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from tfdemo_common.approval import SIGNING_KEY_NAME
from tfdemo_common.config import ConfigError, Settings

TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class TradeFinanceConfig:
    settings: Settings
    kv_uri: str                                 # vault of the approval signing key (verifiers read the public key only)
    signing_key_name: str = SIGNING_KEY_NAME
    console_user_scope: bool = False            # also require the forwarded persona on the console routes (the workbench enforces the role scope as well)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "TradeFinanceConfig":
        env = os.environ if env is None else env
        kv = (env.get("TF_KV_URI") or "").strip()
        if not kv:
            raise ConfigError("TF_KV_URI is not set: the refusal intake cannot verify approval tokens")
        return cls(settings=Settings.from_env(env), kv_uri=kv, signing_key_name=env.get("TF_SIGNING_KEY_NAME") or SIGNING_KEY_NAME,
                   console_user_scope=str(env.get("TF_CONSOLE_USER_SCOPE", "")).strip().lower() in TRUE)
