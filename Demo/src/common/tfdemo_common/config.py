"""Environment loader (interfaces section 14). Holds identifiers and URLs only; no key in this module or in the environment is a secret."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Mapping

_GUID = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")


class ConfigError(RuntimeError):
    """A required configuration value is missing or malformed. Services fail to start rather than run unauthenticated."""


def parse_audiences(raw: str | None) -> frozenset[str]:
    """Comma-separated audience set ``{clientId, appIdUri}`` (interfaces section 2). Empty is an error: the validator would accept nothing."""
    values = frozenset(part.strip() for part in (raw or "").split(",") if part.strip())
    if not values:
        raise ConfigError("audience set is empty")
    return values


@dataclass(frozen=True)
class Settings:
    tenant_id: str
    client_id: str | None = None
    platform_audiences: frozenset[str] = frozenset()
    workbench_audiences: frozenset[str] = frozenset()
    platform_scope: str | None = None
    sql_server: str | None = None
    sql_database: str | None = None
    storage_account: str | None = None
    service_urls: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, require_platform_audiences: bool = True) -> "Settings":
        env = os.environ if env is None else env
        tenant = (env.get("TF_TENANT_ID") or "").strip()
        if not _GUID.match(tenant):
            raise ConfigError("TF_TENANT_ID is missing or not a GUID")
        platform = frozenset()
        if require_platform_audiences or env.get("TF_PLATFORM_AUDIENCES"):
            platform = parse_audiences(env.get("TF_PLATFORM_AUDIENCES"))
        workbench = parse_audiences(env["TF_WORKBENCH_AUDIENCES"]) if env.get("TF_WORKBENCH_AUDIENCES") else frozenset()
        urls = {k[len("TF_URL_"):].lower(): v for k, v in env.items() if k.startswith("TF_URL_") and v}
        return cls(
            tenant_id=tenant,
            client_id=env.get("AZURE_CLIENT_ID") or None,
            platform_audiences=platform,
            workbench_audiences=workbench,
            platform_scope=env.get("TF_PLATFORM_SCOPE") or None,
            sql_server=env.get("TF_SQL_SERVER") or None,
            sql_database=env.get("TF_SQL_DATABASE") or None,
            storage_account=env.get("TF_STORAGE_ACCOUNT") or None,
            service_urls=urls,
        )

    def url(self, service: str) -> str:
        """Base URL of a callee, from ``TF_URL_<SERVICE>`` (for example ``approval``, ``docs``, ``tf``, ``cbs``, ``scr``, ``pay``, ``workflow``)."""
        try:
            return self.service_urls[service.lower()].rstrip("/")
        except KeyError:
            raise ConfigError(f"TF_URL_{service.upper()} is not set") from None
