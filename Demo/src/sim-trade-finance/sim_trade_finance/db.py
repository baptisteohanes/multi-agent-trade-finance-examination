"""Small SQL helpers shared by the repositories of sim-trade-finance (portable SQL: ``?`` parameters, GUIDs and instants generated in Python, no T-SQL specific syntax).

The same statements run against SQL Server through pyodbc and, in the unit tests, against SQLite with the same schema-qualified names (attached databases).
No health or liveness route calls any of this.
"""

from __future__ import annotations

import json
import re
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Iterator

from tfdemo_common.sql import transaction


def stamp(at: datetime) -> str:
    """UTC instant as ``YYYY-MM-DD HH:MM:SS.ffffff`` (accepted by ``datetime2``; sorts as text in the tests)."""
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


_INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?")


def to_dt(value: Any) -> datetime | None:
    """A ``datetime2`` value (pyodbc: ``datetime``; SQLite: text) or an ISO 8601 instant as an aware UTC ``datetime``.

    Text is ``YYYY-MM-DD[T ]HH:MM:SS[.f{1,6}]`` followed by an optional ``Z`` or ``+HH:MM``/``-HH:MM`` offset (the workflow emits ``+00:00``, ``datetime.isoformat()``); an offset is converted to UTC.
    A value without an offset (stored ``datetime2`` text, naive ``datetime``) is UTC, as before. A date-only value or anything else is ``ValueError("unrecognised instant")``."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    text = str(value).strip()
    if not _INSTANT.fullmatch(text):
        raise ValueError("unrecognised instant")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValueError("unrecognised instant") from None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def iso(value: Any) -> str | None:
    dt = to_dt(value)
    return None if dt is None else dt.isoformat().replace("+00:00", "Z")


def to_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def iso_date(value: Any) -> str | None:
    d = to_date(value)
    return None if d is None else d.isoformat()


def guid(value: Any) -> str:
    return str(value).lower()


def dec(value: Any) -> Decimal:
    return Decimal(str(value))


def money(value: Any) -> str:
    """Amount as a string with four decimals (decimal(19,4) columns), for JSON output and hashing."""
    return f"{dec(value):.4f}"


def jloads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def new_id() -> str:
    return str(uuid.uuid4())


class Db:
    """One connection per unit of work, one transaction per ``tx()``: commit on success, rollback on any exception."""

    def __init__(self, connect: Callable[[], Any], *, clock: Callable[[], datetime] | None = None) -> None:
        self._connect = connect
        self.clock = clock or (lambda: datetime.now(timezone.utc))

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

    def now(self) -> datetime:
        return self.clock()


def rows(cursor: Any, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cursor.execute(sql, params)
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, r)) for r in cursor.fetchall()]


def one(cursor: Any, sql: str, params: tuple = ()) -> dict[str, Any] | None:
    result = rows(cursor, sql, params)
    return result[0] if result else None
