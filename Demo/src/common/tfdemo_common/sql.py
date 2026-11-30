"""SQL access with an Entra access token (interfaces section 10.1).

Every app, the Function app and the ops-runner job connect with ``pyodbc`` and the Microsoft ODBC Driver 18, passing an access token for
``https://database.windows.net/.default`` through ``SQL_COPT_SS_ACCESS_TOKEN`` with ``Encrypt=yes``. ``python-tds`` is not used.

Health and liveness routes must never call this module: a query keeps the serverless database awake and costs money.
Only request paths that genuinely need data connect, and warm-up is the explicit ``sql-ping`` of the ops-runner.
"""

from __future__ import annotations

import struct
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Sequence

SQL_COPT_SS_ACCESS_TOKEN = 1256
SQL_SCOPE = "https://database.windows.net/.default"
DEFAULT_DRIVER = "ODBC Driver 18 for SQL Server"

# Error numbers and states that mean "the serverless database is resuming or briefly unavailable".
_TRANSIENT_MARKERS = ("40613", "40197", "40501", "49918", "49919", "49920", "10928", "10929", "Login timeout expired", "HYT00", "08S01")


class SqlConnectionError(RuntimeError):
    pass


def token_struct(token: str) -> bytes:
    """The ``SQL_COPT_SS_ACCESS_TOKEN`` attribute value: 4-byte little-endian length then the UTF-16-LE token."""
    raw = token.encode("utf-16-le")
    return struct.pack(f"<I{len(raw)}s", len(raw), raw)


def build_connection_string(server: str, database: str, *, driver: str = DEFAULT_DRIVER, timeout_seconds: int = 30) -> str:
    """Connection string without credentials: encryption on, certificate validated, no ``Authentication`` keyword (the token is the credential)."""
    if not server or not database:
        raise ValueError("server and database are required")
    for part in (server, database, driver):
        if ";" in part or "{" in part or "}" in part:
            raise ValueError("connection string part contains a forbidden character")
    return (
        f"Driver={{{driver}}};Server=tcp:{server},1433;Database={database};"
        f"Encrypt=yes;TrustServerCertificate=no;Connection Timeout={int(timeout_seconds)}"
    )


def is_transient(error: BaseException) -> bool:
    text = " ".join(str(a) for a in getattr(error, "args", ())) or str(error)
    return any(marker in text for marker in _TRANSIENT_MARKERS)


def build_credential(client_id: str | None = None) -> Any:
    """``DefaultAzureCredential`` bound to the app's user-assigned identity (``AZURE_CLIENT_ID``). Imported lazily."""
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential(managed_identity_client_id=client_id) if client_id else DefaultAzureCredential()


class SqlConnectionFactory:
    """Opens connections with a fresh Entra token. ``credential`` and ``pyodbc_module`` are injectable for tests."""

    def __init__(
        self,
        server: str,
        database: str,
        *,
        client_id: str | None = None,
        credential: Any = None,
        pyodbc_module: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._conn_str = build_connection_string(server, database)
        self._client_id = client_id
        self._credential = credential
        self._pyodbc = pyodbc_module
        self._sleep = sleep
        self._clock = clock

    def _cred(self) -> Any:
        if self._credential is None:
            self._credential = build_credential(self._client_id)
        return self._credential

    def _driver(self) -> Any:
        if self._pyodbc is None:
            import pyodbc

            self._pyodbc = pyodbc
        return self._pyodbc

    def connect(self, *, max_wait_seconds: float = 120.0, retry_delay_seconds: float = 5.0) -> Any:
        """Connect, retrying transient errors (serverless resume takes up to about two minutes). Autocommit is off."""
        driver = self._driver()
        deadline = self._clock() + max_wait_seconds
        attempt = 0
        while True:
            attempt += 1
            token = self._cred().get_token(SQL_SCOPE).token
            try:
                return driver.connect(self._conn_str, attrs_before={SQL_COPT_SS_ACCESS_TOKEN: token_struct(token)}, autocommit=False)
            except Exception as exc:  # pyodbc.Error and subclasses
                if not is_transient(exc) or self._clock() + retry_delay_seconds >= deadline:
                    raise SqlConnectionError(f"SQL connection failed after {attempt} attempt(s): {type(exc).__name__}") from exc
                self._sleep(retry_delay_seconds)


@contextmanager
def transaction(connection: Any) -> Iterator[Any]:
    """Cursor inside one transaction: commit on success, rollback on any exception. The acting systems record the nonce here."""
    cursor = connection.cursor()
    try:
        yield cursor
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()
    finally:
        try:
            cursor.close()
        except Exception:
            pass


def rows_as_dicts(cursor: Any) -> list[dict[str, Any]]:
    columns: Sequence[str] = [c[0] for c in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def is_integrity_error(error: BaseException) -> bool:
    """Primary-key or unique-constraint violation, for pyodbc (SQLSTATE 23000) and sqlite3 (used by the unit tests)."""
    if type(error).__name__ == "IntegrityError":
        return True
    args = getattr(error, "args", ())
    return bool(args) and str(args[0]) == "23000"
