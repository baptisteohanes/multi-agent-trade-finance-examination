"""SQL of approval-service: portable statements (``?`` parameters, GUIDs and instants generated in Python) that run on SQL Server through pyodbc and, in the unit tests, on SQLite with
attached databases named like the schemas. No health or liveness route calls any of this."""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

from tfdemo_common.sql import transaction


def stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def to_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).replace("T", " ").replace("Z", "")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError("unrecognised instant")


def iso(value: Any) -> str | None:
    dt = to_dt(value)
    return None if dt is None else dt.isoformat().replace("+00:00", "Z")


def guid(value: Any) -> str:
    return str(value).lower()


def new_id() -> str:
    return str(uuid.uuid4())


class Db:
    """One connection per unit of work, one transaction per ``tx()``: commit on success, rollback on any exception."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    @contextmanager
    def tx(self) -> Iterator[Any]:
        connection = self._connect()
        try:
            with transaction(connection) as cursor:
                yield cursor
        finally:
            try:
                connection.close()
            except Exception:
                pass


def rows(cursor: Any, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cursor.execute(sql, params)
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, r)) for r in cursor.fetchall()]


def one(cursor: Any, sql: str, params: tuple = ()) -> dict[str, Any] | None:
    found = rows(cursor, sql, params)
    return found[0] if found else None


def jdump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
