"""Static checks of the SQL schema files under ``Demo/data/schema`` (no SQL Server is available offline).

They prove what can be proved without an engine: file order and ``GO``-split compatibility, idempotency guards, the table inventory of Details
section 4 per schema owner, append-only ledger tables, the full-text index, the per-service grants template, and that the seed settings agree with
``tfdemo_common`` defaults. The T-SQL itself is linted with sqlglot (best effort; ledger and GRANT statements are outside its dialect and are
checked by pattern). Applying the files to a real database is the job of the ops-runner `schema` mode (proven by the walking skeleton).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from tfdemo_common.calendar import ClockParams
from tfdemo_common.fx import DEFAULT_RATES
from tfdemo_common.sqlscript import render_template, split_batches

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "data" / "schema"
pytestmark = pytest.mark.skipif(not SCHEMA_DIR.is_dir(), reason="schema folder is not part of this build context")

# Details section 4, the implementation-owned tables. Not here by design (ext/): wf.used_nonce, wf.finding_decision, tfs.used_nonce.
EXPECTED_TABLES = {
    "tf": {"step_lease", "agent_conversation", "tool_approval_log", "agent_proposal", "agent_switch"},
    "wf": {"presentation", "workflow_state", "workflow_event", "clock", "notice", "journal", "decision_record"},
    "doc": {"document", "layout_page", "field_catalogue", "extraction_result", "extracted_field", "field_review"},
    "tfs": {"lc_master", "lc_amendment", "contract", "contract_term", "murabaha_event", "murabaha_rule", "fee_rule", "fee_quote", "beneficiary_record", "refusal_package", "refusal_ack", "approved_case", "rulebook_passage"},
    "cbs": {"hold", "hold_clock", "used_nonce"},
    "aml": {"aml_alert"},
    "scr": {"list_version", "sanctions_list_entry", "screening_config", "tbml_rule", "vessel_registry", "port_code", "country_risk", "commodity_price", "goods_classification_rule", "goods_classification_result", "screening_run", "screening_result"},
    "pay": {"payment_instruction", "used_nonce", "exception_item"},
    "apr": {"approval_gate", "approval_token", "signer_history"},
    "dir": {"user_directory", "holiday_calendar", "fx_rate", "app_setting", "daily_counter", "calendar_place"},   # calendar_place is the one addition; daily_counter is dropped again by ext/p07/005
}
FILES = sorted(p for p in SCHEMA_DIR.glob("*.sql")) if SCHEMA_DIR.is_dir() else []
ALL_SQL = {p.name: p.read_text(encoding="utf-8") for p in FILES}
CREATE_TABLE = re.compile(r"CREATE\s+TABLE\s+(\w+)\.(\w+)", re.IGNORECASE)


def code_only(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return re.sub(r"--[^\n]*", "", sql)


# ------------------------------------------------------------------ layout and GO compatibility
def test_numbered_files_are_contiguous_and_named():
    names = [p.name for p in FILES]
    assert all(re.fullmatch(r"\d{3}_[a-z0-9_]+\.sql", n) for n in names), names
    assert [int(n[:3]) for n in names] == list(range(1, len(names) + 1))
    assert names[0] == "001_schemas.sql"


def test_the_schema_folder_holds_only_p04_files_besides_ext_and_templates():
    entries = {p.name for p in SCHEMA_DIR.iterdir()}
    assert entries - set(ALL_SQL) <= {"templates", "ext", "README.md"}


@pytest.mark.parametrize("name", list(ALL_SQL))
def test_files_split_into_go_batches(name):
    text = ALL_SQL[name]
    batches = split_batches(text)
    assert batches, "file has no executable batch"
    assert text.rstrip().endswith("GO"), "the last batch must be closed with GO"
    for b in batches:
        assert not any(re.fullmatch(r"\s*GO\s*", line, re.IGNORECASE) for line in b.splitlines())
        assert not re.search(r"^\s*USE\s+", b, re.IGNORECASE | re.MULTILINE)       # the job connects to the database; scripts never switch it


# ------------------------------------------------------------------ idempotency
def test_every_create_table_is_guarded_in_its_own_batch():
    for name, text in ALL_SQL.items():
        for batch in split_batches(text):
            tables = CREATE_TABLE.findall(code_only(batch))
            if tables:
                assert len(tables) == 1, f"{name}: one CREATE TABLE per batch"
                schema, table = tables[0]
                assert re.match(rf"\s*(?:--[^\n]*\n\s*)*IF\s+OBJECT_ID\(N'{schema}\.{table}',\s*N'U'\)\s+IS\s+NULL", batch, re.IGNORECASE), f"{name}: {schema}.{table} is not guarded"


def test_indexes_schemas_and_fulltext_are_guarded():
    for name, text in ALL_SQL.items():
        for batch in split_batches(text):
            body = code_only(batch).strip()
            if re.match(r"CREATE\s+(?:UNIQUE\s+)?(?:NONCLUSTERED\s+)?INDEX", body, re.IGNORECASE):
                raise AssertionError(f"{name}: unguarded CREATE INDEX")
            if re.search(r"\bCREATE\s+(SCHEMA|FULLTEXT)", body, re.IGNORECASE):
                assert re.match(r"IF\s+(?:NOT\s+EXISTS|SCHEMA_ID)", body, re.IGNORECASE), f"{name}: unguarded {body[:40]}"


def test_no_destructive_or_unguarded_data_statements():
    for name, text in ALL_SQL.items():
        code = code_only(text)
        assert not re.search(r"\b(DROP|TRUNCATE|DELETE|UPDATE|ALTER)\b", code, re.IGNORECASE), f"{name} contains a destructive statement"
        if name != "012_defaults.sql":
            assert not re.search(r"\bINSERT\b", code, re.IGNORECASE), f"{name} inserts data; seed data belongs"
        assert not re.search(r"CREATE\s+TRIGGER|sp_add_job|WAITFOR|sp_procoption", code, re.IGNORECASE), f"{name}: nothing may poll or schedule"


def test_default_inserts_never_overwrite():
    for batch in split_batches(ALL_SQL["012_defaults.sql"]):
        if re.search(r"\bINSERT\b", batch, re.IGNORECASE):
            assert re.search(r"WHERE\s+NOT\s+EXISTS", batch, re.IGNORECASE), batch[:80]


# ------------------------------------------------------------------ inventory per schema owner (Details section 4)
def test_table_inventory_matches_details_section_4():
    found: dict[str, set[str]] = {}
    for text in ALL_SQL.values():
        for schema, table in CREATE_TABLE.findall(code_only(text)):
            found.setdefault(schema.lower(), set()).add(table.lower())
    assert found == EXPECTED_TABLES
    assert not any("used_nonce" in found.get(s, set()) for s in ("wf", "tfs"))      # created in ext/
    assert "finding_decision" not in found["wf"]


def test_every_schema_is_created_first():
    created = re.findall(r"CREATE SCHEMA (\w+)", ALL_SQL["001_schemas.sql"])
    assert set(created) == set(EXPECTED_TABLES)


def test_pack_runtime_tables_keep_the_pack_columns():
    pack = ALL_SQL["003_tf_runtime.sql"]
    for column in ("presentation_ref", "step_id", "agent_name", "agent_version", "corpus_snapshot", "thresholds_version", "mode", "opened_at", "expires_at", "closed_at"):
        assert re.search(rf"\b{column}\b", pack)
    for column in ("conversation_id", "approval_request_id", "arguments_sha256", "approved", "instructions_sha256", "output_json", "post_checks_json", "enabled", "changed_by", "reason"):
        assert re.search(rf"\b{column}\b", pack)


# ------------------------------------------------------------------ append-only ledger tables
@pytest.mark.parametrize("table", ["apr.approval_token", "wf.journal"])
def test_append_only_ledger(table):
    schema, name = table.split(".")
    for text in ALL_SQL.values():
        for batch in split_batches(text):
            if re.search(rf"CREATE\s+TABLE\s+{schema}\.{name}\b", batch, re.IGNORECASE):
                assert re.search(r"WITH\s*\(\s*LEDGER\s*=\s*ON\s*\(\s*APPEND_ONLY\s*=\s*ON\s*\)\s*\)", batch, re.IGNORECASE)
                assert "FOREIGN KEY" not in batch.upper()
                return
    raise AssertionError(f"{table} not found")


def test_token_ledger_columns_cover_the_contract():
    batch = next(b for b in split_batches(ALL_SQL["004_apr_approvals.sql"]) if "CREATE TABLE apr.approval_token" in b)
    for column in ("token_id", "gate_id", "presentation_ref", "gate", "aud", "decision", "evidence_hash", "approver_oid", "approver_upn", "role", "nonce", "kid", "iat_utc", "exp_utc", "auth_time_utc", "token_jws"):
        assert re.search(rf"\b{column}\b", batch), column
    assert "UNIQUE" in batch.upper()                                                  # nonce unique at the issuer too
    assert "'workflow','notice','hold-release','payment'" in batch


def test_journal_columns_match_the_hash_chain():
    batch = next(b for b in split_batches(ALL_SQL["005_wf_workflow.sql"]) if "CREATE TABLE wf.journal" in b)
    for column in ("seq", "presentation_ref", "event_type", "actor", "payload_hash", "prev_hash", "entry_hash", "at", "foundry_run_id"):
        assert re.search(rf"\b{column}\b", batch), column
    assert "PRIMARY KEY (presentation_ref, seq)" in batch


@pytest.mark.parametrize("table", ["cbs.used_nonce", "pay.used_nonce"])
def test_used_nonce_tables_have_the_columns_sqlnoncestore_writes(table):
    schema, name = table.split(".")
    batch = next(b for text in ALL_SQL.values() for b in split_batches(text) if re.search(rf"CREATE TABLE {schema}\.{name}\b", b))
    assert re.search(r"nonce\s+uniqueidentifier\s+NOT NULL\s+CONSTRAINT\s+\w+\s+PRIMARY KEY", batch)
    for column in ("token_id", "presentation_ref", "gate", "used_at"):
        assert re.search(rf"\b{column}\b", batch)


# ------------------------------------------------------------------ search, settings, limits
def test_rulebook_full_text_index_has_a_unique_single_column_key():
    table = next(b for b in split_batches(ALL_SQL["007_tfs_trade_finance.sql"]) if "CREATE TABLE tfs.rulebook_passage" in b)
    assert re.search(r"passage_key\s+int\s+IDENTITY", table) and "UNIQUE (passage_key)" in table
    ft = ALL_SQL["011_fulltext.sql"]
    assert "CREATE FULLTEXT CATALOG ft_tfdemo" in ft and "ON tfs.rulebook_passage" in ft and "KEY INDEX uq_tfs_rulebook_passage_key" in ft
    assert "title" in ft and "passage_text" in ft


def settings_from_defaults() -> dict[str, str]:
    return dict(re.findall(r"\(N'([A-Z0-9_]+)',\s+N'([^']*)'", ALL_SQL["012_defaults.sql"]))


def test_limits_are_seeded():
    s = settings_from_defaults()
    assert s["G4_LIMIT_USD"] == "100000" and s["DEFAULT_PLACE"] == "Dubai"


def test_seeded_clock_settings_equal_the_library_defaults():
    assert ClockParams.from_settings(settings_from_defaults()) == ClockParams()


def test_seeded_fx_rates_equal_the_library_table():
    rows = dict(re.findall(r"\('([A-Z]{3})',\s*CAST\(([0-9.]+) AS decimal", ALL_SQL["012_defaults.sql"]))
    assert {k: float(v) for k, v in rows.items()} == {k: float(v) for k, v in DEFAULT_RATES.items()}


def test_kill_switch_rows_are_seeded_once_and_never_reset():
    text = ALL_SQL["012_defaults.sql"]
    batch = next(b for b in split_batches(text) if "tf.agent_switch" in b)
    for agent in ("extraction", "examination", "sharia", "screening", "release", "supervisor"):
        assert f"('{agent}')" in batch
    assert "WHERE NOT EXISTS" in batch and not re.search(r"\bUPDATE\b|\bMERGE\b", batch, re.IGNORECASE)


# ------------------------------------------------------------------ T-SQL lint (best effort)
def test_tsql_parses():
    sqlglot = pytest.importorskip("sqlglot")
    logging.getLogger("sqlglot").setLevel(logging.CRITICAL)
    failures = []
    for name, text in ALL_SQL.items():
        for i, batch in enumerate(split_batches(text)):
            code = re.sub(r"\)\s*WITH\s*\(\s*LEDGER\s*=\s*ON\s*\(\s*APPEND_ONLY\s*=\s*ON\s*\)\s*\)", ")", batch, flags=re.IGNORECASE)   # outside sqlglot's dialect
            if re.search(r"\bEXEC\s*\(", code, re.IGNORECASE):
                continue
            try:
                sqlglot.parse(code, read="tsql", error_level=sqlglot.ErrorLevel.RAISE)
            except Exception as exc:
                failures.append(f"{name} batch {i}: {str(exc).splitlines()[0][:100]}")
    assert not failures, failures


# ------------------------------------------------------------------ grants template (renders it)
GRANTS = (SCHEMA_DIR / "templates" / "grants.template.sql") if SCHEMA_DIR.is_dir() else None
OWNED = {      # schemas a service may WRITE through the template (the workbench owns `dir` on paper but its code only reads, so it has no write grant; its dir defaults are inserted by the schema mode)
    "workflow": {"tf", "wf"}, "approval-service": {"apr"}, "docs-service": {"doc"}, "sim-trade-finance": {"tfs"},
    "sim-core-banking": {"cbs", "aml"}, "sim-screening": {"scr"}, "sim-payment-hub": {"pay"}, "workbench": set(), "mcp-adapters": set(),
}
GRANT = re.compile(r"GRANT\s+([A-Z, ]+?)\s+ON\s+(SCHEMA|OBJECT)::([\w.]+)\s+TO\s+\[id-([a-z-]+)-\{\{ENV\}\}\]", re.IGNORECASE)
DENY = re.compile(r"DENY\s+([A-Z, ]+?)\s+ON\s+(SCHEMA|OBJECT)::([\w.]+)\s+TO\s+\[id-([a-z-]+)-\{\{ENV\}\}\]", re.IGNORECASE)


def test_the_workbench_has_no_write_grant_and_is_denied_writes_on_dir_and_the_schemas_it_reads():
    """no INSERT, UPDATE or DELETE for the workbench anywhere; a schema-wide DENY on dir, wf, tf, doc and apr keeps a compromised workbench from changing a setting or a switch."""
    assert not [x for x in grants() if x[3] == "workbench" and x[0] & {"INSERT", "UPDATE", "DELETE"}]
    denied = {(frozenset(re.split(r",\s*", p.strip().upper())), kind.upper(), target.lower()) for p, kind, target, svc in DENY.findall(code_only(GRANTS.read_text(encoding="utf-8"))) if svc == "workbench"}
    for schema in ("dir", "wf", "tf", "doc", "apr"):
        assert (frozenset({"INSERT", "UPDATE", "DELETE"}), "SCHEMA", schema) in denied, schema
    assert {t for p, k, t, s in grants() if s == "workbench" and t.startswith("dir")} == {"dir.app_setting", "dir.calendar_place", "dir.holiday_calendar", "dir.fx_rate"}


def grants():
    text = code_only(GRANTS.read_text(encoding="utf-8"))
    return [(set(re.split(r",\s*", p.strip().upper())), kind.upper(), target.lower(), svc) for p, kind, target, svc in GRANT.findall(text)]


def test_grants_template_covers_every_service_and_uses_one_placeholder():
    raw = GRANTS.read_text(encoding="utf-8")
    assert set(re.findall(r"\{\{(\w+)\}\}", raw)) == {"ENV"}
    assert {svc for *_, svc in grants()} == set(OWNED)
    rendered = render_template(raw, {"ENV": "dev1"})
    assert "{{" not in rendered and len(split_batches(rendered)) == len(OWNED)
    assert "[id-workflow-dev1]" in rendered


def test_write_privileges_only_on_the_owners_own_schema():
    for privileges, kind, target, svc in grants():
        writes = privileges & {"INSERT", "UPDATE", "DELETE"}
        if not writes:
            continue
        if kind == "SCHEMA":
            assert target in OWNED[svc], f"{svc} may not write schema {target}"
        else:
            raise AssertionError(f"unexpected object write {svc} -> {target}")
    for _, kind, target, svc in grants():
        if kind == "SCHEMA" and target in OWNED["mcp-adapters"]:
            raise AssertionError("mcp-adapters owns no schema")


def test_every_service_owns_exactly_its_schemas():
    for svc, schemas in OWNED.items():
        full = {t for p, k, t, s in grants() if s == svc and k == "SCHEMA" and {"INSERT", "UPDATE", "DELETE", "SELECT"} <= p}
        assert full == schemas, svc


def test_cross_schema_reads_are_the_documented_demo_shortcuts():
    reads = {(svc, target) for p, k, target, svc in grants() if p == {"SELECT"}}
    for expected in (
        ("workflow", "apr.approval_token"), ("sim-payment-hub", "apr.approval_token"), ("sim-core-banking", "apr.approval_token"), ("sim-trade-finance", "apr.approval_token"),
        ("sim-payment-hub", "cbs.hold"), ("mcp-adapters", "tf.step_lease"), ("mcp-adapters", "tfs.rulebook_passage"), ("approval-service", "wf.finding_decision"),
        ("mcp-adapters", "wf.v_case_state"), ("mcp-adapters", "apr.v_gate_status"), ("workbench", "wf"), ("workbench", "tf"), ("workbench", "apr.approval_gate"), ("workbench", "apr.v_token_public"), ("workbench", "doc"),
    ):
        assert expected in reads, expected
    # the workbench reads the approval domain by object (gates and the public token view), never schema-wide: no `SCHEMA::apr`, no grant on the ledger table
    assert ("workbench", "apr") not in reads
    assert not {(svc, target) for p, k, target, svc in grants() if svc == "workbench" and target in {"apr", "apr.approval_token"}}
    # the token ledger is readable only by the acting systems, the workbench (replay) and its own writer
    ledger_readers = {svc for svc, target in reads if target == "apr.approval_token"}
    assert ledger_readers == {"workflow", "sim-payment-hub", "sim-core-banking", "sim-trade-finance"}


def test_objects_created_by_later_phases_are_granted_only_when_they_exist():
    raw = code_only(GRANTS.read_text(encoding="utf-8"))
    for obj in ("wf.finding_decision", "apr.v_gate_status", "wf.v_case_state"):
        assert re.search(rf"IF\s+OBJECT_ID\(N'{re.escape(obj)}'[^)]*\)\s+IS\s+NOT\s+NULL\s+GRANT[^;]*{re.escape(obj)}", raw, re.IGNORECASE | re.DOTALL), obj


def test_no_excess_privileges_in_the_template():
    raw = code_only(GRANTS.read_text(encoding="utf-8"))
    for forbidden in ("WITH GRANT OPTION", "db_owner", "db_datawriter", "CONTROL", "ALTER", "EXECUTE AS", "IMPERSONATE", "CREATE TABLE", "DROP "):
        assert forbidden.lower() not in raw.lower(), forbidden
    assert "DENY UPDATE, DELETE ON OBJECT::apr.approval_token" in raw
