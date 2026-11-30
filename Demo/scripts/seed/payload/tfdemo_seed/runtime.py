"""Access to the job's SQL connection, Blob containers and log, and to the generator package. One seam, so unit tests substitute an in-memory double without touching the payload code.

In the job ``ops_runner.context`` provides ``sql_connection()``, ``blob_container(name)`` (only ``scenario-packs`` and ``layout``) and ``logger``; nothing else reaches a data plane.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .errors import PayloadError

_override: Any = None


class JobRuntime:
    """The runner's own context module, used as it is."""

    dialect = "tsql"

    def __init__(self) -> None:
        from ops_runner import context

        self._ctx = context

    def sql_connection(self) -> Any:
        return self._ctx.sql_connection()

    def blob_container(self, name: str) -> Any:
        return self._ctx.blob_container(name)

    def log(self, message: str) -> None:
        self._ctx.logger.info("%s", message)

    def check_time(self) -> None:
        try:
            self._ctx.current().check_time()
        except RuntimeError:
            pass


def use(runtime: Any) -> None:
    """Tests install a double here (``None`` restores the job runtime)."""
    global _override
    _override = runtime


def get() -> Any:
    return _override if _override is not None else JobRuntime()


def payload_dir() -> Path:
    return Path(os.environ.get("OPS_PAYLOAD_DIR", "/payload"))


def now() -> datetime:
    """UTC now; a test double may provide its own clock."""
    rt = get()
    return rt.now() if hasattr(rt, "now") else datetime.now(timezone.utc)


def load_generator() -> Any:
    """Imports ``tfdemo_dataset`` (the generator: seed tables, packs, reference data). The job image must install ``Demo/data/generator/requirements.lock`` for it."""
    if "tfdemo_dataset" not in sys.modules:
        gen = payload_dir() / "generator"
        if gen.is_dir() and str(gen) not in sys.path:
            sys.path.insert(0, str(gen))
    try:
        import tfdemo_dataset
        from tfdemo_dataset import bankcal, common, deal, packs, seedtables
    except ModuleNotFoundError as exc:
        raise PayloadError(f"the seed payload cannot import {exc.name}: the job image must contain the generator and its locked dependencies (Demo/data/generator/requirements.lock)") from None
    return SimpleNamespace(bankcal=bankcal, common=common, deal=deal, packs=packs, seedtables=seedtables, version=getattr(tfdemo_dataset, "__version__", ""))
