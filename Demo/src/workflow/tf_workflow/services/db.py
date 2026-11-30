"""Database helper: one transaction per unit of work, a connection per call (pyodbc pools connections). No health or timer path uses it."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator

from tfdemo_common.sql import transaction


class Db:
    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect

    @contextmanager
    def tx(self) -> Iterator[Any]:
        """A cursor inside one transaction (commit on success, rollback on any exception); the connection is closed afterwards."""
        connection = self._connect()
        try:
            with transaction(connection) as cursor:
                yield cursor
        finally:
            try:
                connection.close()
            except Exception:
                pass
