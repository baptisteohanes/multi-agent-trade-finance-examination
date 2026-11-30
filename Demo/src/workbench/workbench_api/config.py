"""Configuration of the workbench from the environment (interfaces section 14). Identifiers and URLs only; nothing here is a secret.

The browser needs three public values to sign in (tenant, the workbench client ID and the API scope). They are derived from ``TF_WORKBENCH_AUDIENCES`` (``{client ID, App ID URI}``)
and served as ``/config.json`` by the gateway. A scope override exists for a tenant-qualified App ID URI.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from tfdemo_common.config import ConfigError, Settings

_GUID = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
DEFAULT_MAX_UPLOAD_BYTES = 20 * 1024 * 1024      # equals docs-service (below the ClamAV stream limit); the server there enforces it again
SCOPE_NAME = "access_as_user"


@dataclass(frozen=True)
class WorkbenchConfig:
    settings: Settings
    client_id: str                  # workbench app registration (the SPA's client ID and a token audience)
    app_id_uri: str | None
    scope: str                      # delegated scope the SPA requests, e.g. api://tf-workbench-demo/access_as_user
    static_dir: Path
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    evidence_container: str = "evidence"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "WorkbenchConfig":
        env = os.environ if env is None else env
        settings = Settings.from_env(env, require_platform_audiences=False)
        if not settings.workbench_audiences:
            raise ConfigError("TF_WORKBENCH_AUDIENCES is required: the workbench validates user tokens against it")
        client_id = next((a for a in sorted(settings.workbench_audiences) if _GUID.match(a)), None)
        if client_id is None:
            raise ConfigError("TF_WORKBENCH_AUDIENCES must contain the workbench client ID (a GUID): a v2 access token carries the client ID as aud")
        uri = next((a for a in sorted(settings.workbench_audiences) if a.startswith("api://")), None)
        scope = (env.get("TF_WORKBENCH_SCOPE") or f"{uri or 'api://' + client_id}/{SCOPE_NAME}").strip()
        return cls(
            settings=settings,
            client_id=client_id,
            app_id_uri=uri,
            scope=scope,
            static_dir=Path(env.get("TF_WORKBENCH_STATIC_DIR") or "/app/web"),
            max_upload_bytes=int(env.get("TF_UPLOAD_MAX_BYTES") or DEFAULT_MAX_UPLOAD_BYTES),
        )

    def spa_config(self) -> dict[str, str]:
        """What the browser needs to sign in (public values; served as ``/config.json``)."""
        return {
            "tenantId": self.settings.tenant_id,
            "clientId": self.client_id,
            "authority": f"https://login.microsoftonline.com/{self.settings.tenant_id}",
            "scope": self.scope,
        }
