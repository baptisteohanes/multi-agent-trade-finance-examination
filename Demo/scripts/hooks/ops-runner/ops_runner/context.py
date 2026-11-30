"""Context of one ops-runner execution: settings from the job's static environment, redacting output, SQL and Blob access with the job identity.

Contract (interfaces.md section 20.5): payload modes receive connections ONLY from here: ``sql_connection()`` (Entra token of the job identity, through the private endpoint),
``blob_container(name)`` (only ``scenario-packs`` and ``layout``) and ``logger`` (redacting). Nothing here reads a secret: there is none in the environment.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

try:  # the image puts /payload/common on PYTHONPATH; unit tests add Demo/src/common
    from tfdemo_common.redact import redact_text, redact_value
except ImportError:  # pragma: no cover - the image always has the package; this keeps output safe if it ever does not
    def redact_text(text: str) -> str:
        return re.sub(r"(?i)(eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*|bearer\s+\S+|(password|secret|token|key)\s*[:=]\s*\S+)", "[REDACTED]", text)

    def redact_value(value: Any, key: object = None, _depth: int = 0) -> Any:
        if isinstance(value, str):
            return redact_text(value)
        if isinstance(value, Mapping):
            return {str(k): redact_value(v, k) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [redact_value(v) for v in value]
        return value


class OpsError(Exception):
    """An error with the exit code of interfaces.md section 20.4. The message is safe to print (names and counts only)."""

    exit_code = 1

    def __init__(self, message: str) -> None:
        super().__init__(redact_text(message))


class ArgumentError(OpsError):
    exit_code = 2


class DependencyError(OpsError):
    exit_code = 3


class SqlError(OpsError):
    exit_code = 4


class BlobError(OpsError):
    exit_code = 5


class PayloadError(OpsError):
    exit_code = 6


class JobTimeout(OpsError):
    exit_code = 7


ALLOWED_CONTAINERS = ("scenario-packs", "layout")
STORAGE_SCOPE = "https://storage.azure.com/.default"
BLOB_API_VERSION = "2023-11-03"
_GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


@dataclass
class Settings:
    sql_server: str = ""
    sql_database: str = ""
    storage_account: str = ""
    client_id: str = ""
    payload_dir: str = "/payload"
    work_dir: str = "/tmp/ops-out"  # noqa: S108 - scratch space of one execution inside the container
    timeout_seconds: int = 1500  # below the job's replicaTimeout of 1800 s

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env
        return cls(
            sql_server=e.get("TF_SQL_SERVER", ""),
            sql_database=e.get("TF_SQL_DATABASE", ""),
            storage_account=e.get("TF_STORAGE_ACCOUNT", ""),
            client_id=e.get("AZURE_CLIENT_ID", ""),
            payload_dir=e.get("OPS_PAYLOAD_DIR", "/payload"),
            work_dir=e.get("OPS_WORK_DIR", "/tmp/ops-out"),  # noqa: S108
            timeout_seconds=int(e.get("OPS_TIMEOUT_SECONDS", "1500")),
        )


class BlobContainer:
    """Minimal Blob client (REST, managed-identity token, private endpoint). Only the two allow-listed containers can be opened."""

    def __init__(self, account: str, container: str, token_provider: Callable[[], str], opener: Callable[..., Any] | None = None) -> None:
        if container not in ALLOWED_CONTAINERS:
            raise BlobError(f"container '{container}' is not allowed (allow-list: {', '.join(ALLOWED_CONTAINERS)})")
        if not re.fullmatch(r"[a-z0-9]{3,24}", account or ""):
            raise BlobError("TF_STORAGE_ACCOUNT is missing or not a storage account name")
        self.account = account
        self.container = container
        self._token = token_provider
        self._open = opener or urllib.request.urlopen

    def _url(self, blob_name: str) -> str:
        if not blob_name or blob_name.startswith("/") or ".." in blob_name.split("/"):
            raise BlobError("blob name must be a relative path without '..'")
        return f"https://{self.account}.blob.core.windows.net/{self.container}/{urllib.parse.quote(blob_name, safe='/')}"

    def put(self, blob_name: str, data: bytes, content_type: str = "application/octet-stream") -> int:
        req = urllib.request.Request(
            self._url(blob_name),
            data=data,
            method="PUT",
            headers={
                "Authorization": f"Bearer {self._token()}",
                "x-ms-version": BLOB_API_VERSION,
                "x-ms-blob-type": "BlockBlob",
                "Content-Type": content_type,
            },
        )
        try:
            with self._open(req, timeout=120) as resp:  # noqa: S310 - https URL built above
                return int(resp.status)
        except urllib.error.HTTPError as exc:
            raise BlobError(f"blob put failed: HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError) as exc:
            raise DependencyError(f"blob endpoint unreachable: {type(exc).__name__}") from None


class Context:
    """Everything a mode needs. ``emit`` prints one JSON line; ``credential`` and ``connection_factory`` are injectable for tests."""

    def __init__(
        self,
        settings: Settings,
        run_id: str,
        *,
        out: Any = None,
        credential: Any = None,
        connection_factory: Any = None,
        blob_opener: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not _GUID.match(run_id):
            raise ArgumentError("run id must be a GUID")
        self.settings = settings
        self.run_id = run_id
        self._out = out if out is not None else sys.stdout
        self._credential = credential
        self._factory = connection_factory
        self._blob_opener = blob_opener
        self._clock = clock
        self.started = clock()

    # -- output ---------------------------------------------------------------------------------------------------------
    def emit(self, obj: Mapping[str, Any]) -> None:
        line = json.dumps(redact_value(dict(obj)), separators=(",", ":"), default=str)
        print(line, file=self._out, flush=True)

    def log(self, mode: str, message: str) -> None:
        self.emit({"ops": "log", "runId": self.run_id, "mode": mode, "message": str(message)[:300]})

    # -- time budget ----------------------------------------------------------------------------------------------------
    def check_time(self) -> None:
        if self._clock() - self.started > self.settings.timeout_seconds:
            raise JobTimeout("the execution exceeded its own time budget")

    # -- identity and connections ---------------------------------------------------------------------------------------
    def credential(self) -> Any:
        if self._credential is None:
            from azure.identity import DefaultAzureCredential

            self._credential = DefaultAzureCredential(managed_identity_client_id=self.settings.client_id or None)
        return self._credential

    def sql_connection(self, max_wait_seconds: float = 120.0) -> Any:
        """Autocommit connection as the job identity (the SQL Entra administrator), through the private endpoint, retrying while serverless resumes."""
        if not self.settings.sql_server or not self.settings.sql_database:
            raise ArgumentError("TF_SQL_SERVER and TF_SQL_DATABASE are not set in the job environment")
        if self._factory is None:
            from tfdemo_common.sql import SqlConnectionFactory

            self._factory = SqlConnectionFactory(self.settings.sql_server, self.settings.sql_database, client_id=self.settings.client_id or None, credential=self._credential)
        try:
            conn = self._factory.connect(max_wait_seconds=max_wait_seconds)
        except Exception as exc:  # SqlConnectionError and driver errors: the dependency is unreachable
            raise DependencyError(f"SQL connection failed: {type(exc).__name__}") from None
        try:
            conn.autocommit = True  # DDL such as CREATE FULLTEXT CATALOG cannot run inside a user transaction
        except Exception:  # noqa: BLE001
            pass
        return conn

    def blob_container(self, name: str) -> BlobContainer:
        def token() -> str:
            return str(self.credential().get_token(STORAGE_SCOPE).token)

        return BlobContainer(self.settings.storage_account, name, token, self._blob_opener)


# ---- module-level API of the payload contract (interfaces.md section 20.5) -----------------------------------------------------------
# The seed payload (P11, package ``tfdemo_seed``) imports these three names. They delegate to the Context of the running execution.
_current: Context | None = None


def set_current(ctx: Context | None) -> None:
    global _current
    _current = ctx


def current() -> Context:
    if _current is None:
        raise RuntimeError("no ops-runner execution is active")
    return _current


def sql_connection() -> Any:
    """Autocommit connection as the job identity (the SQL administrator), through the private endpoint."""
    return current().sql_connection()


def blob_container(name: str) -> BlobContainer:
    """Only ``scenario-packs`` and ``layout`` can be opened."""
    return current().blob_container(name)


class _Logger:
    """Redacting logger: lines carry names and counts only."""

    def _emit(self, level: str, message: str, *args: Any) -> None:
        text = message % args if args else message
        current().emit({"ops": "log", "runId": current().run_id, "level": level, "message": str(text)[:300]})

    def info(self, message: str, *args: Any) -> None:
        self._emit("info", message, *args)

    def warning(self, message: str, *args: Any) -> None:
        self._emit("warning", message, *args)

    def error(self, message: str, *args: Any) -> None:
        self._emit("error", message, *args)


logger = _Logger()
