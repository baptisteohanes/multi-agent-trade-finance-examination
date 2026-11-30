"""Fixtures: the seed payload against an in-memory SQLite database built from the real schema files, a dict-backed Blob double and a recording connection.

Generating a pack renders PDFs (about a second each). The output is deterministic, so ``tfdemo_dataset.packs.build_pack`` is wrapped with a session cache: the logic under test (what is
uploaded, replaced, deleted) runs every time, the rendering does not.
"""

from __future__ import annotations

import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
for p in (HERE, HERE.parent / "payload"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import schema_catalog  # noqa: E402
from tfdemo_seed import runtime  # noqa: E402

RUN_DATE = date(2026, 11, 23)                         # a Monday inside the holiday-table coverage
NOW = datetime(2026, 11, 23, 9, 30, tzinfo=timezone.utc)


class RecordingCursor:
    def __init__(self, cur: Any, log: list[tuple[str, list]]) -> None:
        self._cur, self._log = cur, log

    def execute(self, sql: str, params: Any = ()) -> "RecordingCursor":
        self._log.append((sql, list(params)))
        self._cur.execute(sql, list(params))
        return self

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> Any:
        return self._cur.fetchall()


class RecordingConn:
    def __init__(self, raw: Any, log: list[tuple[str, list]]) -> None:
        self._raw, self._log = raw, log

    def cursor(self) -> RecordingCursor:
        return RecordingCursor(self._raw.cursor(), self._log)

    def close(self) -> None:
        pass


class FakeContainer:
    def __init__(self, store: dict[str, tuple[bytes, str]]) -> None:
        self.store = store

    def put(self, name: str, data: bytes, content_type: str = "application/octet-stream") -> int:
        if name.startswith("/") or ".." in name.split("/"):
            raise ValueError("bad blob name")
        self.store[name] = (data, content_type)
        return 201


class FakeRuntime:
    dialect = "sqlite"

    def __init__(self, raw: Any) -> None:
        self.raw = raw
        self.statements: list[tuple[str, list]] = []
        self.blobs: dict[str, dict[str, tuple[bytes, str]]] = {"scenario-packs": {}, "layout": {}}
        self.logs: list[str] = []
        self.clock = NOW

    def sql_connection(self) -> RecordingConn:
        return RecordingConn(self.raw, self.statements)

    def blob_container(self, name: str) -> FakeContainer:
        if name not in self.blobs:
            raise ValueError(f"container {name!r} is not allowed")
        return FakeContainer(self.blobs[name])

    def log(self, message: str) -> None:
        self.logs.append(message)

    def now(self) -> datetime:
        return self.clock

    def check_time(self) -> None:
        pass

    # helpers of the tests
    def rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        return self.raw.execute(sql, params).fetchall()

    def count(self, table: str) -> int:
        return self.raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def dump(self, table: str) -> list[tuple]:
        return sorted(self.raw.execute(f"SELECT * FROM {table}").fetchall(), key=repr)


_PACK_CACHE: dict[tuple[str, str], Any] = {}


@pytest.fixture(scope="session", autouse=True)
def cached_packs() -> None:
    from tfdemo_dataset import packs

    real = packs.build_pack

    def cached(res: Any) -> Any:
        key = (res.pack_id, res.run_date.isoformat())
        if key not in _PACK_CACHE:
            _PACK_CACHE[key] = real(res)
        return _PACK_CACHE[key]

    packs.build_pack = cached
    yield
    packs.build_pack = real


@pytest.fixture(scope="session")
def tables() -> dict[str, schema_catalog.Table]:
    return schema_catalog.parse_schema()


@pytest.fixture
def rt(tables):
    r = FakeRuntime(schema_catalog.create_database(tables))
    runtime.use(r)
    yield r
    runtime.use(None)


def statement_tables(statements: list[tuple[str, list]]) -> set[str]:
    """Every schema.table a recorded statement writes (INSERT, UPDATE, DELETE)."""
    out: set[str] = set()
    for sql, _ in statements:
        for m in re.finditer(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+([a-z]+\.[a-z_0-9]+)", sql, re.IGNORECASE):
            out.add(m.group(1).lower())
    return out
