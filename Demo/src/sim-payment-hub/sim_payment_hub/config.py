"""sim-payment-hub configuration (interfaces section 14 plus the keys below). Identifiers and switches only; nothing secret."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from tfdemo_common.approval import SIGNING_KEY_NAME
from tfdemo_common.config import ConfigError, Settings

TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class PaymentHubConfig:
    settings: Settings
    kv_uri: str                                 # vault of the approval signing key (verifiers read the public key only)
    screening_url: str                          # sim-screening base URL (TF_URL_SCR): the final re-screen of the payment message
    platform_scope: str                         # TF_PLATFORM_SCOPE: the hub calls sim-screening with its own identity (role Svc.BankSystems)
    signing_key_name: str = SIGNING_KEY_NAME
    console_user_scope: bool = False            # also require the forwarded persona on the console routes (the workbench enforces the role scope as well)
    screening_timeout_seconds: float = 30.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "PaymentHubConfig":
        env = os.environ if env is None else env
        settings = Settings.from_env(env)
        kv = (env.get("TF_KV_URI") or "").strip()
        if not kv:
            raise ConfigError("TF_KV_URI is not set: the payment hub cannot verify approval tokens")
        if not settings.platform_scope:
            raise ConfigError("TF_PLATFORM_SCOPE is not set: the payment hub cannot call the screening engine")
        return cls(settings=settings, kv_uri=kv, screening_url=settings.url("scr"), platform_scope=settings.platform_scope,
                   signing_key_name=env.get("TF_SIGNING_KEY_NAME") or SIGNING_KEY_NAME, console_user_scope=str(env.get("TF_CONSOLE_USER_SCOPE", "")).strip().lower() in TRUE)
