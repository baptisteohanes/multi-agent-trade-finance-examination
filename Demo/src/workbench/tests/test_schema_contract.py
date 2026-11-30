"""Schema contract: every column the workbench reads exists in the real DDL of ``Demo/data/schema`` (base files and ``ext/`` ALTERs), the workbench never selects what it must not, and the implementation
schema extension follows the rules of the schema README."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from workbench_api.repository import READS

SCHEMA = Path(__file__).resolve().parents[3] / "data" / "schema"
SKIP = ("CONSTRAINT", "INDEX", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK")


def split_top_level(body: str) -> list[str]:
    parts, depth, current = [], 0, []
    for ch in body:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


def ddl_views() -> dict[str, set[str]]:
    """``CREATE [OR ALTER] VIEW x.y AS SELECT <alias>.<col> ... FROM`` of the schema files: the column names a view exposes (alias-qualified ``t.col`` or ``col AS name`` items)."""
    views: dict[str, set[str]] = {}
    for path in sorted(SCHEMA.rglob("*.sql")):
        if "templates" in path.parts:
            continue
        text = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        for m in re.finditer(r"CREATE\s+(?:OR\s+ALTER\s+)?VIEW\s+(\w+\.\w+)\s+AS\s+SELECT\s+(.*?)\s+FROM\b", text, re.S | re.I):
            names = set()
            for item in split_top_level(m.group(2)):
                alias = re.search(r"\bAS\s+(\w+)\s*$", item, re.I)
                names.add((alias.group(1) if alias else item.split(".")[-1].split()[-1]).strip("[]").lower())
            views[m.group(1).lower()] = names
    return views


def ddl_columns() -> dict[str, set[str]]:
    tables: dict[str, set[str]] = {}
    for path in sorted(SCHEMA.rglob("*.sql")):
        if "templates" in path.parts:
            continue
        text = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        for m in re.finditer(r"CREATE TABLE\s+(\w+\.\w+)\s*\((.*?)\n\s*\)\s*(?:WITH\s*\(.*?\)\s*)?;", text, re.S | re.I):
            cols = tables.setdefault(m.group(1).lower(), set())
            for item in split_top_level(m.group(2)):
                first = item.split()[0]
                if first.upper() not in SKIP:
                    cols.add(first.strip("[]").lower())
        for m in re.finditer(r"ALTER TABLE\s+(\w+\.\w+)\s+ADD\b(.*?);", text, re.S | re.I):
            cols = tables.setdefault(m.group(1).lower(), set())
            for item in split_top_level(m.group(2)):
                first = item.split()[0]
                if first.upper() not in SKIP:
                    cols.add(first.strip("[]").lower())
    for view, names in ddl_views().items():
        tables.setdefault(view, set()).update(names)
    return tables


def test_the_ddl_parser_finds_the_tables():
    tables = ddl_columns()
    assert {"wf.presentation", "apr.approval_token", "doc.extracted_field", "wf.finding_decision"} <= set(tables)
    assert {"present", "value_type", "transliteration"} <= tables["doc.extracted_field"]            # ext/p06 ALTER
    assert "state" in tables["tf.agent_switch"] and "token_jws" in tables["apr.approval_token"]
    assert "apr.v_token_public" in tables and "token_jws" not in tables["apr.v_token_public"]       # ext/p09 view


@pytest.mark.parametrize("table", sorted(READS))
def test_every_column_read_exists_in_the_real_schema(table):
    tables = ddl_columns()
    assert table in tables, f"{table} is not created by any schema file"
    missing = {c.lower() for c in READS[table]} - tables[table]
    assert not missing, f"{table}: columns read but not in the schema: {sorted(missing)}"


def test_the_workbench_never_reads_the_signed_jws_the_nonce_or_the_key_id():
    for table, cols in READS.items():
        assert not ({"token_jws", "nonce", "kid"} & set(cols)), table
    assert "apr.approval_token" not in READS and "apr.v_token_public" in READS           # the ledger is read through the public view only (grants.template.sql denies the table)
    assert "doc.field_review" in READS and "new_value" not in READS["doc.field_review"] and "note" not in READS["doc.field_review"]


def test_reads_only_touch_tables_the_workbench_may_select():
    """Grants (grants.template.sql): SELECT on wf, tf, apr (the public token view, never the ledger table), doc and the whole dir schema; nothing on tfs, cbs, aml, scr, pay (those go through the console routes of the systems)."""
    assert {t.split(".")[0] for t in READS} <= {"wf", "tf", "apr", "doc", "dir"}


# ---------------------------------------------------------------------- the schema extension
EXT = SCHEMA / "ext" / "p09"


def test_p09_extension_is_idempotent_insert_if_absent_and_has_no_scenario_data():
    files = sorted(EXT.glob("*.sql"))
    assert [f.name for f in files] == ["001_workbench_settings.sql", "002_apr_token_public_view.sql"]
    text = files[0].read_text(encoding="utf-8")
    code = re.sub(r"--[^\n]*", "", text)
    assert "WHERE NOT EXISTS" in code and "INSERT INTO dir.app_setting" in code
    assert not re.search(r"\b(DROP|DELETE|UPDATE|TRUNCATE)\b", code, re.I)
    assert not re.search(r"user_directory|holiday_calendar|lc_master|sanctions_list_entry", code)        # scenario data is the implementation's
    keys = set(re.findall(r"\(N'([A-Z_]+)',", code))
    assert keys == {"WORKBENCH_LIST_LIMIT", "NOTICE_FEED_LIMIT"}       # the low-confidence threshold belongs to the document service (TF_LOW_CONFIDENCE_THRESHOLD)
    # the schema is owned by the workbench (interfaces section 10.1: owner of dir), so no grant is needed for the new rows
    assert "GRANT" not in code.upper()


def test_p09_token_view_exposes_only_what_the_workbench_reads_and_nothing_secret():
    view = re.sub(r"--[^\n]*", "", (EXT / "002_apr_token_public_view.sql").read_text(encoding="utf-8"))
    assert re.search(r"CREATE OR ALTER VIEW apr\.v_token_public\s+AS", view) and view.rstrip().endswith("GO")
    assert not re.search(r"\b(GRANT|DENY|DROP|DELETE|UPDATE|INSERT|TRUNCATE)\b|SELECT\s+\*", view, re.I)
    exposed = ddl_views()["apr.v_token_public"]
    assert set(READS["apr.v_token_public"]) == exposed                       # exactly the columns the repository selects
    assert not ({"token_jws", "nonce", "kid", "evidence_hash"} & exposed)
    grants = re.sub(r"--[^\n]*", "", (SCHEMA / "templates" / "grants.template.sql").read_text(encoding="utf-8"))
    assert "DENY SELECT ON OBJECT::apr.approval_token TO [id-workbench-{{ENV}}]" in grants
    assert re.search(r"IF OBJECT_ID\(N'apr\.v_token_public'\) IS NOT NULL\s+GRANT SELECT ON OBJECT::apr\.v_token_public TO \[id-workbench-\{\{ENV\}\}\]", grants)
    # every apr object the repository reads is granted by object (the schema-wide grant on apr is gone)
    assert "GRANT SELECT ON SCHEMA::apr TO [id-workbench-{{ENV}}]" not in grants
    for table in (t for t in READS if t.startswith("apr.")):
        assert f"GRANT SELECT ON OBJECT::{table} TO [id-workbench-{{{{ENV}}}}]" in grants, table
