"""``schema`` mode: apply the numbered schema files, then ``ext/<phase>/*.sql`` in phase order. Idempotent, with a per-file SHA-256 record.

Rules (interfaces.md section 20.3; P04 question Q-P04-1):
* base files are EVERY ``NNN_*.sql`` of ``/payload/schema`` in name order (not only ``001_*``): ``tfdemo_common.sqlscript.iter_numbered_files`` is the rule;
* then ``/payload/schema/ext/<phase>/*.sql`` per phase (``p05`` before ``p06`` ... ``p11``; lexical order inside a phase);
* each file is split on ``GO`` lines (``tfdemo_common.sqlscript.split_batches``) and every batch runs on an autocommit connection;
* ``dbo.schema_migration`` records ``file_name`` and the SHA-256 of the LF-normalised text; a file that is already applied with the SAME hash is skipped, a file that is already
  applied with a DIFFERENT hash fails with exit 4 (the schema files are append-only: a change goes into a new file).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tfdemo_common.sqlscript import SqlScriptError, iter_numbered_files, split_batches

from .context import ArgumentError, SqlError

MIGRATION_TABLE_DDL = (
    "IF OBJECT_ID(N'dbo.schema_migration', N'U') IS NULL "
    "CREATE TABLE dbo.schema_migration ("
    "file_name nvarchar(260) NOT NULL CONSTRAINT pk_schema_migration PRIMARY KEY, "
    "sha256 char(64) NOT NULL, "
    "batches int NOT NULL, "
    "applied_utc datetime2(0) NOT NULL CONSTRAINT df_schema_migration_applied DEFAULT (SYSUTCDATETIME()))"
)
_PHASE = re.compile(r"^p(\d{2})$")


@dataclass(frozen=True)
class SchemaFile:
    key: str  # 'NNN_name.sql' or 'ext/pNN/NNN_name.sql'
    path: Path


def normalize(text: str) -> str:
    """LF line ends, no BOM: the hash must not depend on the checkout's line endings (Windows autocrlf)."""
    return text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def sha256_of(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def discover(schema_dir: Path, phases: list[str] | None = None) -> list[SchemaFile]:
    """Base files first (every NNN_*.sql in name order), then each ext phase in phase order."""
    if not schema_dir.is_dir():
        raise ArgumentError("the schema folder is not part of the image")
    files = [SchemaFile(n, schema_dir / n) for n in iter_numbered_files([p.name for p in schema_dir.iterdir() if p.is_file()])]
    ext = schema_dir / "ext"
    if ext.is_dir():
        wanted = None
        if phases is not None:
            for p in phases:
                if not _PHASE.match(p):
                    raise ArgumentError(f"phase '{p}' is not of the form pNN")
            wanted = set(phases)
        folders = sorted((d for d in ext.iterdir() if d.is_dir() and _PHASE.match(d.name)), key=lambda d: int(_PHASE.match(d.name).group(1)))  # type: ignore[union-attr]
        for d in folders:
            if wanted is not None and d.name not in wanted:
                continue
            for f in sorted(x for x in d.iterdir() if x.is_file() and x.suffix.lower() == ".sql"):
                files.append(SchemaFile(f"ext/{d.name}/{f.name}", f))
    return files


def _applied_hash(cursor: Any, key: str) -> str | None:
    cursor.execute("SELECT sha256 FROM dbo.schema_migration WHERE file_name = ?", key)
    row = cursor.fetchone()
    return str(row[0]).strip() if row else None


def apply_schema(conn: Any, schema_dir: Path, phases: list[str] | None = None, *, check_time: Any = None, log: Any = None) -> dict[str, int]:
    """Apply every file not yet applied. Returns counts (files, applied, skipped, batches). Raises SqlError (exit 4) on a SQL error or a changed applied file."""
    files = discover(schema_dir, phases)
    counts = {"files": len(files), "applied": 0, "skipped": 0, "batches": 0}
    cursor = conn.cursor()
    try:
        cursor.execute(MIGRATION_TABLE_DDL)
    except Exception as exc:  # noqa: BLE001
        raise SqlError(f"cannot create dbo.schema_migration: {type(exc).__name__}") from None
    for f in files:
        if check_time:
            check_time()
        text = f.path.read_text(encoding="utf-8-sig")
        digest = sha256_of(text)
        try:
            batches = split_batches(normalize(text))
        except SqlScriptError as exc:
            raise SqlError(f"{f.key}: {exc}") from None
        done = _applied_hash(cursor, f.key)
        if done is not None:
            if done != digest:
                raise SqlError(f"{f.key} is already applied with a different content (sha256 differs). Schema files are append-only: put the change in a new file.")
            counts["skipped"] += 1
            if log:
                log(f"{f.key}: already applied")
            continue
        for i, batch in enumerate(batches, 1):
            try:
                cursor.execute(batch)
            except Exception as exc:  # noqa: BLE001
                raise SqlError(f"{f.key} batch {i} of {len(batches)} failed: {type(exc).__name__}: {str(exc)[:160]}") from None
            counts["batches"] += 1
        try:
            cursor.execute("INSERT INTO dbo.schema_migration (file_name, sha256, batches) VALUES (?, ?, ?)", f.key, digest, len(batches))
        except Exception as exc:  # noqa: BLE001
            raise SqlError(f"{f.key}: cannot record the migration: {type(exc).__name__}") from None
        counts["applied"] += 1
        if log:
            log(f"{f.key}: applied {len(batches)} batch(es)")
    return counts
