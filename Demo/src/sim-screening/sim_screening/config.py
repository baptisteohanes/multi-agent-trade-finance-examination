"""sim-screening configuration (interfaces section 14 plus the keys below). Identifiers and switches only; nothing secret."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from tfdemo_common.config import Settings

TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ScreeningConfig:
    settings: Settings
    # When true the console routes also require the forwarded user token of an allowed persona (role scope enforced here as well as in the workbench).
    console_user_scope: bool = False
    max_reference_records: int = 25
    notify_timeout_seconds: float = 5.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ScreeningConfig":
        env = os.environ if env is None else env
        return cls(
            settings=Settings.from_env(env),
            console_user_scope=str(env.get("TF_CONSOLE_USER_SCOPE", "")).strip().lower() in TRUE,
        )
