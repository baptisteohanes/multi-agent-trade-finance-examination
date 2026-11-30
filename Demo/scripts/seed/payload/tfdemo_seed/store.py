"""Idempotent SQL writes for the seed. Table and column names come from constants and are validated; every value is a parameter.

Two dialects share one interface: ``tsql`` (the job, Azure SQL) and ``sqlite`` (the unit tests, with one attached database per schema name). The T-SQL form is one batch per row,
``IF EXISTS (...) UPDATE ... ELSE INSERT ...``, so the parameters take their types from the target columns.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

from .errors import SqlError
from .plan import LEDGER

_IDENT = re.compile(r"^[a-z][a-z0-9_]*$")
_CHUNK = 400
_LEDGER_WRITE = re.compile(r"\b(?:DELETE\s+FROM|UPDATE|TRUNCATE\s+TABLE|DROP\s+TABLE|ALTER\s+TABLE|INSERT\s+INTO)\s+(?:" + "|".join(re.escape(t) for t in LEDGER) + r")\b", re.IGNORECASE)


def _table(name: str) -> str:
    parts = name.split(".")
    if len(parts) != 2 or not all(_IDENT.match(p) for p in parts):
        raise ValueError(f"not a schema.table name: {name!r}")
    return name


def _cols(names: Iterable[str]) -> list[str]:
    out = list(names)
    for c in out:
        if not _IDENT.match(c):
            raise ValueError(f"not a column name: {c!r}")
    return out


def param(value: Any) -> Any:
    """Plain Python value for a bound parameter."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


class Store:
    def __init__(self, conn: Any, dialect: str = "tsql") -> None:
        if dialect not in ("tsql", "sqlite"):
            raise ValueError(dialect)
        self._conn = conn
        self.dialect = dialect

    # ------------------------------------------------------------------ plumbing
    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        if _LEDGER_WRITE.search(sql):
            raise SqlError("a statement against an append-only ledger table was refused")
        cur = self._conn.cursor()
        try:
            cur.execute(sql, [param(p) for p in params])
        except SqlError:
            raise
        except Exception as exc:  # noqa: BLE001 - never print the driver text (it can carry values); the type name is enough
            raise SqlError(f"SQL statement failed: {type(exc).__name__}") from None
        return cur

    def scalar(self, sql: str, params: Sequence[Any] = ()) -> Any:
        row = self.execute(sql, params).fetchone()
        return row[0] if row else None

    def rows(self, sql: str, params: Sequence[Any] = ()) -> list[tuple]:
        return [tuple(r) for r in self.execute(sql, params).fetchall()]

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001
            pass

    def table_exists(self, table: str) -> bool:
        schema, name = _table(table).split(".")
        if self.dialect == "sqlite":
            return bool(self.scalar(f"SELECT COUNT(*) FROM {schema}.sqlite_master WHERE type = 'table' AND name = ?", (name,)))
        return bool(self.scalar("SELECT CASE WHEN OBJECT_ID(?, N'U') IS NULL THEN 0 ELSE 1 END", (table,)))

    # ------------------------------------------------------------------ writes
    def upsert(self, table: str, keys: Sequence[str], row: Mapping[str, Any]) -> None:
        """Insert the row or update the non-key columns of the row with the same key."""
        _table(table)
        cols = _cols(row)
        keys = _cols(keys)
        missing = [k for k in keys if k not in row]
        if missing:
            raise ValueError(f"{table}: key column(s) {missing} missing from the row")
        values = [row[c] for c in cols]
        key_values = [row[k] for k in keys]
        where = " AND ".join(f"{k} = ?" for k in keys)
        rest = [c for c in cols if c not in keys]
        update = f"UPDATE {table} SET " + ", ".join(f"{c} = ?" for c in rest) + f" WHERE {where}" if rest else ""
        insert_cols = ", ".join(cols)
        if self.dialect == "tsql":
            if rest:
                sql = (f"IF EXISTS (SELECT 1 FROM {table} WHERE {where}) {update} "
                       f"ELSE INSERT INTO {table} ({insert_cols}) VALUES ({', '.join('?' for _ in cols)})")
                self.execute(sql, [*key_values, *[row[c] for c in rest], *key_values, *values])
            else:
                self.execute(f"IF NOT EXISTS (SELECT 1 FROM {table} WHERE {where}) INSERT INTO {table} ({insert_cols}) VALUES ({', '.join('?' for _ in cols)})", [*key_values, *values])
            return
        if rest:
            self.execute(update, [*[row[c] for c in rest], *key_values])
        self.execute(f"INSERT INTO {table} ({insert_cols}) SELECT {', '.join('?' for _ in cols)} WHERE NOT EXISTS (SELECT 1 FROM {table} WHERE {where})", [*values, *key_values])

    def insert_if_absent(self, table: str, keys: Sequence[str], row: Mapping[str, Any]) -> None:
        _table(table)
        cols, keys = _cols(row), _cols(keys)
        where = " AND ".join(f"{k} = ?" for k in keys)
        marks = ", ".join("?" for _ in cols)
        key_values = [row[k] for k in keys]
        if self.dialect == "tsql":
            self.execute(f"IF NOT EXISTS (SELECT 1 FROM {table} WHERE {where}) INSERT INTO {table} ({', '.join(cols)}) VALUES ({marks})", [*key_values, *[row[c] for c in cols]])
        else:
            self.execute(f"INSERT INTO {table} ({', '.join(cols)}) SELECT {marks} WHERE NOT EXISTS (SELECT 1 FROM {table} WHERE {where})", [*[row[c] for c in cols], *key_values])

    def delete_in(self, table: str, column: str, values: Sequence[Any], *, also: str = "", also_params: Sequence[Any] = ()) -> int:
        """``DELETE FROM table WHERE column IN (values) [AND also]``, in chunks. Returns the number of rows deleted."""
        self._refuse_ledger(table)
        _table(table)
        (column,) = _cols([column])
        total = 0
        for i in range(0, len(values), _CHUNK):
            chunk = list(values[i:i + _CHUNK])
            sql = f"DELETE FROM {table} WHERE {column} IN ({', '.join('?' for _ in chunk)})" + (f" AND {also}" if also else "")
            total += max(int(self.execute(sql, [*chunk, *also_params]).rowcount or 0), 0)
        return total

    def delete_not_in(self, table: str, equals: Mapping[str, Any], column: str, values: Sequence[Any]) -> int:
        """``DELETE FROM table WHERE <equals> AND column NOT IN (values)``; with no values, every row matching ``equals`` goes."""
        self._refuse_ledger(table)
        _table(table)
        eq_cols = _cols(equals)
        (column,) = _cols([column])
        where = " AND ".join(f"{c} = ?" for c in eq_cols)
        params: list[Any] = [equals[c] for c in eq_cols]
        if values:
            where += f" AND {column} NOT IN ({', '.join('?' for _ in values)})"
            params += list(values)
        return max(int(self.execute(f"DELETE FROM {table} WHERE {where}", params).rowcount or 0), 0)

    def delete_all(self, table: str) -> int | None:
        """Deletes every row of a runtime table; ``None`` when the table does not exist (an older schema)."""
        self._refuse_ledger(table)
        if not self.table_exists(table):
            return None
        return max(int(self.execute(f"DELETE FROM {_table(table)}").rowcount or 0), 0)

    @staticmethod
    def _refuse_ledger(table: str) -> None:
        if table in LEDGER:
            raise SqlError(f"{table} is an append-only ledger table: nothing here deletes or updates it")
