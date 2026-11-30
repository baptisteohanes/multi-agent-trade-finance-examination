"""Test-only helper: the real schema files (``Demo/data/schema/*.sql`` and ``ext/*/*.sql``) parsed into tables, columns, keys and foreign keys, and turned into an in-memory SQLite database
with one attached database per schema name. The seed is therefore tested against the columns the schema really has, not against a hand-written copy of them.

SQLite is a stand-in for the behaviour of the writes (idempotency, replacement, order); it cannot prove the T-SQL itself, which is listed as unavailable in the change record.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "data" / "schema"
SCHEMAS = ("tf", "wf", "doc", "tfs", "cbs", "aml", "scr", "pay", "apr", "dir")
_INT_TYPES = {"bit", "int", "bigint", "smallint", "tinyint"}
_TABLE_LEVEL = ("CONSTRAINT", "INDEX", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK")


@dataclass
class Table:
    name: str
    columns: dict[str, str] = field(default_factory=dict)             # column -> sql type word
    identity: set[str] = field(default_factory=set)
    pk: list[str] = field(default_factory=list)
    unique: list[list[str]] = field(default_factory=list)
    fks: list[tuple[list[str], str]] = field(default_factory=list)     # (columns, parent table)
    ledger: bool = False


def sql_files() -> list[Path]:
    numbered = sorted(p for p in SCHEMA_DIR.glob("*.sql"))
    ext = sorted(SCHEMA_DIR.glob("ext/*/*.sql"), key=lambda p: (p.parent.name, p.name))
    return numbered + ext


def _strip_comments(text: str) -> str:
    return "\n".join(re.sub(r"--.*$", "", line) for line in text.splitlines())


def _matching(text: str, open_at: int) -> int:
    depth = 0
    for i in range(open_at, len(text)):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("unbalanced parentheses")


def _split_top(body: str) -> list[str]:
    parts, depth, cur, quoted = [], 0, [], False
    for ch in body:
        if ch == "'":
            quoted = not quoted
        elif not quoted and ch == "(":
            depth += 1
        elif not quoted and ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not quoted:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _names(group: str) -> list[str]:
    return [c.strip().lower() for c in group.split(",") if c.strip()]


def parse_schema() -> dict[str, Table]:
    tables: dict[str, Table] = {}
    for path in sql_files():
        text = _strip_comments(path.read_text(encoding="utf-8"))
        for m in re.finditer(r"CREATE TABLE\s+([a-z]+\.[a-z_0-9]+)\s*\(", text, re.IGNORECASE):
            name = m.group(1).lower()
            end = _matching(text, m.end() - 1)
            t = Table(name)
            t.ledger = "LEDGER = ON" in text[end:end + 80].upper()
            for item in _split_top(text[m.end():end]):
                word = item.split(None, 1)[0].upper()
                if word in _TABLE_LEVEL:
                    pk = re.search(r"PRIMARY KEY\s*\(([^)]*)\)", item, re.IGNORECASE)
                    fk = re.search(r"FOREIGN KEY\s*\(([^)]*)\)\s*REFERENCES\s+([a-z]+\.[a-z_0-9]+)", item, re.IGNORECASE)
                    uq = re.search(r"UNIQUE\s*\(([^)]*)\)", item, re.IGNORECASE)
                    if pk:
                        t.pk = _names(pk.group(1))
                    if fk:
                        t.fks.append((_names(fk.group(1)), fk.group(2).lower()))
                    if uq and word != "INDEX":
                        t.unique.append(_names(uq.group(1)))
                    continue
                cm = re.match(r"([a-z_0-9]+)\s+([a-z0-9]+)", item, re.IGNORECASE)
                if not cm or re.search(r"\bAS\s*\(", item, re.IGNORECASE):          # a computed column holds no data
                    continue
                col = cm.group(1).lower()
                t.columns[col] = cm.group(2).lower()
                if "IDENTITY" in item.upper():
                    t.identity.add(col)
                if re.search(r"PRIMARY KEY", item, re.IGNORECASE):
                    t.pk = [col]
                elif re.search(r"\bUNIQUE\b", item, re.IGNORECASE):
                    t.unique.append([col])
            tables[name] = t
        for m in re.finditer(r"ALTER TABLE\s+([a-z]+\.[a-z_0-9]+)\s+ADD\s+(?!CONSTRAINT)([a-z_0-9]+)\s+([a-z0-9]+)", text, re.IGNORECASE):
            tables[m.group(1).lower()].columns[m.group(2).lower()] = m.group(3).lower()
        for m in re.finditer(r"DROP TABLE\s+([a-z]+\.[a-z_0-9]+)", text, re.IGNORECASE):     # a later file drops it again (ext/p07/005: dir.daily_counter)
            tables.pop(m.group(1).lower(), None)
    return tables


def create_database(tables: dict[str, Table] | None = None) -> sqlite3.Connection:
    tables = tables or parse_schema()
    raw = sqlite3.connect(":memory:", check_same_thread=False)
    for s in SCHEMAS:
        raw.execute(f"ATTACH DATABASE ':memory:' AS {s}")
    for t in tables.values():
        defs = []
        auto = {c for c in t.identity if t.pk == [c]}
        for col, typ in t.columns.items():
            if col in auto:
                defs.append(f"{col} INTEGER PRIMARY KEY AUTOINCREMENT")
            else:
                defs.append(f"{col} {'INTEGER' if typ in _INT_TYPES else 'TEXT'}")
        if t.pk and not auto:
            defs.append(f"PRIMARY KEY ({', '.join(t.pk)})")
        for u in t.unique:
            defs.append(f"UNIQUE ({', '.join(u)})")
        raw.execute(f"CREATE TABLE {t.name} ({', '.join(defs)})")
    raw.commit()
    return raw
