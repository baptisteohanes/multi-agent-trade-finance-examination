"""docs-service configuration (interfaces section 14 plus the service-specific keys below). Identifiers and limits only; nothing secret."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping

from tfdemo_common.config import ConfigError, Settings

DEFAULT_MAX_UPLOAD_BYTES = 20 * 1024 * 1024      # below the ClamAV default StreamMaxLength (25 MiB) so the daemon never truncates a scan
DEFAULT_DI_API_VERSION = "2024-11-30"             # proven by PR-03 (Document Intelligence prebuilt-layout through the Foundry AIServices endpoint)
DEFAULT_SHIELD_API_VERSION = "2024-09-01"         # proven by PR-06 (Content Safety text:shieldPrompt)


@dataclass(frozen=True)
class DocsConfig:
    settings: Settings
    foundry_endpoint: str
    clamav_host: str = "127.0.0.1"                # the sidecar shares the replica's network namespace
    clamav_port: int = 3310
    clamav_timeout_seconds: float = 120.0
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    di_api_version: str = DEFAULT_DI_API_VERSION
    di_poll_seconds: float = 2.0
    di_timeout_seconds: float = 240.0
    shield_api_version: str = DEFAULT_SHIELD_API_VERSION
    shield_max_calls: int = 20                    # 9,000 characters per call; a longer text is reported as an error and routed to the examiner
    catalogue_path: str = "/app/contract/field-catalogue.json"
    layout_container: str = "layout"
    docs_container: str = "docs"
    pack_container: str = "scenario-packs"
    low_confidence_threshold: float = 0.85         # review screen only: a field below it is highlighted; no value is ever confirmed because of its confidence

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "DocsConfig":
        env = os.environ if env is None else env
        settings = Settings.from_env(env)
        endpoint = (env.get("TF_FOUNDRY_ENDPOINT") or "").strip().rstrip("/")
        if not endpoint.startswith("https://"):
            raise ConfigError("TF_FOUNDRY_ENDPOINT is missing or not an https URL (Document Intelligence and Content Safety go through it)")
        if not settings.storage_account:
            raise ConfigError("TF_STORAGE_ACCOUNT is not set")
        if not (settings.sql_server and settings.sql_database):
            raise ConfigError("TF_SQL_SERVER and TF_SQL_DATABASE are required")
        return cls(
            settings=settings,
            foundry_endpoint=endpoint,
            clamav_host=env.get("TF_CLAMAV_HOST", "127.0.0.1"),
            clamav_port=int(env.get("TF_CLAMAV_PORT", "3310")),
            max_upload_bytes=int(env.get("TF_UPLOAD_MAX_BYTES", str(DEFAULT_MAX_UPLOAD_BYTES))),
            catalogue_path=env.get("TF_FIELD_CATALOGUE_PATH", "/app/contract/field-catalogue.json"),
            low_confidence_threshold=float(env.get("TF_LOW_CONFIDENCE_THRESHOLD", "0.85")),
        )
