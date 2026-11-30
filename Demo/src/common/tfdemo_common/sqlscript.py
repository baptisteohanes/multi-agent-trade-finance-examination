"""``GO`` batch splitter for the schema scripts.

The ops-runner ``schema`` mode and the unit tests use the same rule: a line holding only ``GO`` (any case, optional trailing
``--`` comment) ends a batch. ``GO`` inside a ``/* ... */`` block comment is ignored. ``GO <count>`` is refused.
"""

from __future__ import annotations

import re
from typing import Iterable, Protocol

_GO = re.compile(r"^\s*GO\s*(?:--.*)?$", re.IGNORECASE)
_GO_COUNT = re.compile(r"^\s*GO\s+\d+", re.IGNORECASE)


class SqlScriptError(ValueError):
    pass


def split_batches(script: str) -> list[str]:
    """Split a T-SQL script into non-empty batches."""
    batches: list[str] = []
    current: list[str] = []
    in_block = False
    for line in script.splitlines():
        if not in_block and _GO_COUNT.match(line):
            raise SqlScriptError("GO <count> is not supported")
        if not in_block and _GO.match(line):
            batch = "\n".join(current).strip()
            if batch:
                batches.append(batch)
            current = []
            continue
        current.append(line)
        # track block comments on this line (good enough for hand-written schema files)
        i = 0
        while i < len(line):
            if not in_block and line.startswith("/*", i):
                in_block = True
                i += 2
            elif in_block and line.startswith("*/", i):
                in_block = False
                i += 2
            else:
                i += 1
    tail = "\n".join(current).strip()
    if in_block:
        raise SqlScriptError("unterminated block comment")
    if tail:
        batches.append(tail)
    return [b for b in batches if _has_statement(b)]


def _has_statement(batch: str) -> bool:
    """False for a batch that holds only comments."""
    stripped = re.sub(r"/\*.*?\*/", "", batch, flags=re.DOTALL)
    stripped = re.sub(r"--[^\n]*", "", stripped)
    return bool(stripped.strip())


class _Cursor(Protocol):
    def execute(self, sql: str, *params: object) -> object: ...


def apply_script(cursor: _Cursor, script: str) -> int:
    """Execute every batch of ``script`` on ``cursor``; return the batch count. The caller owns the connection and the commit."""
    batches = split_batches(script)
    for batch in batches:
        cursor.execute(batch)
    return len(batches)


def render_template(template: str, values: dict[str, str]) -> str:
    """Replace ``{{NAME}}`` placeholders; a placeholder left without a value is an error (never emit a half-rendered script)."""

    def sub(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise SqlScriptError(f"no value for placeholder {{{{{name}}}}}")
        value = values[name]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", value):
            raise SqlScriptError(f"value for {{{{{name}}}}} contains characters that are not allowed in an identifier")
        return value

    return re.sub(r"\{\{([A-Z_]+)\}\}", sub, template)


def iter_numbered_files(names: Iterable[str]) -> list[str]:
    """The base schema files in apply order: ``NNN_*.sql`` sorted by name."""
    return sorted(n for n in names if re.fullmatch(r"\d{3}_[A-Za-z0-9_]+\.sql", n))
