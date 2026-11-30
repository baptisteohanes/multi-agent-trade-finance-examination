"""The ext/p07 schema file follows the folder rules (data/schema/README.md) and matches the contracts it implements."""

from __future__ import annotations

import re
from pathlib import Path

from tfdemo_common.sqlscript import split_batches

SCHEMA = Path(__file__).resolve().parents[3] / "data" / "schema"
FILE = SCHEMA / "ext" / "p07" / "001_wf_nonce_decision_views.sql"


def test_file_is_guarded_go_split_and_owns_only_the_p07_objects():
    text = FILE.read_text(encoding="utf-8")
    assert re.match(r"^\d{3}_[a-z0-9_]+\.sql$", FILE.name) and text.rstrip().endswith("GO")
    batches = split_batches(text)
    created = []
    for batch in batches:
        code = "\n".join(line.split("--")[0] for line in batch.splitlines())
        if re.search(r"\bCREATE\s+TABLE\b", code, re.I):
            assert re.search(r"IF\s+OBJECT_ID\(", code, re.I), "unguarded CREATE TABLE"
        if re.search(r"\bCREATE\s+OR\s+ALTER\s+VIEW\b", code, re.I):
            assert code.strip().upper().startswith("CREATE OR ALTER VIEW"), "a view must be alone in its batch"
        assert not re.search(r"\b(DROP|TRUNCATE|DELETE|UPDATE|INSERT)\b", code, re.I)
        created += re.findall(r"(?:TABLE|VIEW)\s+((?:wf|apr)\.\w+)", code, re.I)
    assert sorted(created) == ["apr.v_gate_status", "wf.finding_decision", "wf.used_nonce", "wf.v_case_state"]


def test_used_nonce_has_exactly_the_columns_of_cbs_used_nonce():
    def columns(text: str, table: str) -> list[tuple[str, str]]:
        batch = next(b for b in split_batches(text) if re.search(rf"CREATE TABLE {table}\b", b))
        body = batch.split("(", 1)[1].rsplit(")", 1)[0]
        cols = []
        for line in body.splitlines():
            m = re.match(r"\s*(\w+)\s+(uniqueidentifier|varchar\(\d+\)|datetime2\(\d\))", line)
            if m:
                cols.append((m.group(1), m.group(2)))
        return cols

    cbs = columns((SCHEMA / "008_cbs_aml.sql").read_text(encoding="utf-8"), r"cbs\.used_nonce")
    wf = columns(FILE.read_text(encoding="utf-8"), r"wf\.used_nonce")
    assert cbs and wf == cbs and [c for c, _ in wf] == ["nonce", "token_id", "presentation_ref", "gate", "used_at"]


def test_finding_decision_models_the_maker_of_g1_maker_checker():
    text = FILE.read_text(encoding="utf-8")
    batch = next(b for b in split_batches(text) if "CREATE TABLE wf.finding_decision" in b)
    for col in ("presentation_ref", "finding_id", "action", "editor_oid", "editor_upn", "decided_at"):
        assert re.search(rf"\b{col}\b", batch)
    assert "'accept','edit','reject'" in batch.replace(" ", "")


def test_views_expose_no_token_and_no_approver_identity():
    text = FILE.read_text(encoding="utf-8")
    gate = next(b for b in split_batches(text) if b.lstrip().upper().startswith("CREATE OR ALTER VIEW APR.V_GATE_STATUS"))
    for forbidden in ("token_jws", "approver_oid", "approver_upn", "nonce", "evidence_hash"):
        assert forbidden not in gate
    case = next(b for b in split_batches(text) if b.lstrip().upper().startswith("CREATE OR ALTER VIEW WF.V_CASE_STATE"))
    assert "registered_by_oid" not in case and "amount" not in case


def test_every_table_the_workflow_writes_exists_in_the_schema_files():
    sql = "\n".join(p.read_text(encoding="utf-8") for p in SCHEMA.glob("*.sql")) + FILE.read_text(encoding="utf-8") + EXT2.read_text(encoding="utf-8")
    for table in ("wf.presentation", "wf.workflow_state", "wf.workflow_event", "wf.clock", "wf.journal", "tf.step_lease", "tf.agent_conversation", "tf.tool_approval_log", "tf.agent_proposal",
                  "tf.agent_switch", "dir.app_setting", "dir.calendar_place", "dir.holiday_calendar", "wf.used_nonce", "wf.gate_context", "wf.hold_clock", "wf.refusal_submission",
                  "wf.notice", "wf.decision_record", "wf.finding_decision"):
        assert re.search(rf"CREATE TABLE {re.escape(table)}\b", sql), table
    src = "\n".join(p.read_text(encoding="utf-8") for p in (Path(__file__).resolve().parents[1]).rglob("*.py") if "tests" not in p.parts and ".venv" not in p.parts and "tfdemo_common" not in p.parts)
    for written in set(re.findall(r"(?:INSERT INTO|UPDATE|DELETE FROM)\s+((?:wf|tf|dir)\.\w+)", src)):
        assert written in ("wf.presentation", "wf.workflow_state", "wf.workflow_event", "wf.clock", "wf.journal", "tf.step_lease", "tf.agent_conversation", "tf.tool_approval_log",
                           "tf.agent_proposal", "tf.agent_switch", "wf.gate_context", "wf.hold_clock", "wf.refusal_submission", "wf.notice", "wf.decision_record",
                           "wf.finding_decision"), written                      # no write outside the workflow's own schemas


EXT2 = SCHEMA / "ext" / "p07" / "002_wf_gates_holds_views.sql"


def test_ext_002_is_guarded_go_split_and_adds_only_p07_objects():
    text = EXT2.read_text(encoding="utf-8")
    assert re.match(r"^\d{3}_[a-z0-9_]+\.sql$", EXT2.name) and text.rstrip().endswith("GO")
    created, altered = [], []
    for batch in split_batches(text):
        code = "\n".join(line.split("--")[0] for line in batch.splitlines())
        if re.search(r"\bCREATE\s+TABLE\b", code, re.I):
            assert re.search(r"IF\s+OBJECT_ID\(", code, re.I), "unguarded CREATE TABLE"
        if re.search(r"\bALTER\s+TABLE\b", code, re.I):
            assert re.search(r"IF\s+COL_LENGTH\(", code, re.I), "unguarded ALTER TABLE"
            altered += re.findall(r"ALTER TABLE\s+((?:wf|apr)\.\w+)", code, re.I)
        if re.search(r"\bCREATE\s+OR\s+ALTER\s+VIEW\b", code, re.I):
            assert code.strip().upper().startswith("CREATE OR ALTER VIEW"), "a view must be alone in its batch"
        assert not re.search(r"\b(DROP|TRUNCATE|DELETE|UPDATE|INSERT)\b", code, re.I)
        created += re.findall(r"(?:TABLE|VIEW)\s+((?:wf)\.\w+)", re.sub(r"ALTER TABLE", "ALTERED", code), re.I)
    assert altered == ["apr.approval_gate"]
    assert sorted(set(created)) == sorted(["wf.gate_context", "wf.hold_clock", "wf.refusal_submission", "wf.v_credit_terms", "wf.v_extracted_field", "wf.v_layout_page", "wf.v_screening_result",
                                           "wf.v_aml_alert", "wf.v_goods_class", "wf.v_murabaha_event", "wf.v_murabaha_rule", "wf.v_rulebook_passage", "wf.v_approved_case", "wf.v_fee_quote"])


EXT3 = SCHEMA / "ext" / "p07" / "003_wf_case_findings_view.sql"


def test_ext_003_is_two_idempotent_views_each_alone_in_its_batch_and_exposes_no_text_or_identity():
    text = EXT3.read_text(encoding="utf-8")
    assert re.match(r"^\d{3}_[a-z0-9_]+\.sql$", EXT3.name) and text.rstrip().endswith("GO")
    views = []
    for batch in split_batches(text):
        code = "\n".join(line.split("--")[0] for line in batch.splitlines())
        assert code.strip().upper().startswith("CREATE OR ALTER VIEW"), "only views, each alone in its batch"
        assert not re.search(r"\b(DROP|TRUNCATE|DELETE|UPDATE|INSERT|ALTER\s+TABLE|CREATE\s+TABLE)\b", code, re.I)
        views += re.findall(r"CREATE OR ALTER VIEW\s+(wf\.\w+)", code, re.I)
        if "v_case_findings" in code.split("AS", 1)[0]:
            select = code.split("AS", 1)[1].split("FROM", 1)[0]
            for forbidden in ("notice_text", "edited_text", "reasoning", "evidence", "editor_oid", "editor_upn", "token", "approver", "output_json"):
                assert forbidden not in select, forbidden                     # ids, category, severity, decision and its time only
    assert views == ["wf.v_case_findings", "wf.v_case_state"]
    assert "fields_locked" in text and "GRANT SELECT ON OBJECT::wf.v_case_findings TO [id-mcp-adapters-{{ENV}}]" in text


def test_the_views_expose_no_token_no_approver_and_no_nonce():
    text = EXT2.read_text(encoding="utf-8")
    for batch in split_batches(text):
        if batch.lstrip().upper().startswith("CREATE OR ALTER VIEW"):
            for forbidden in ("token_jws", "approver_oid", "approver_upn", "nonce", "apr."):
                assert forbidden not in batch, (forbidden, batch[:60])


def test_every_view_the_workflow_reads_is_defined_and_every_column_it_selects_is_in_the_view():
    """casedata and facts select from wf.v_* views: each name exists in ext/p07 and every selected column is one the view exposes (a later file's CREATE OR ALTER replaces an earlier definition:
    004 adds field_71d_text to wf.v_credit_terms)."""
    views = {}
    for batch in [b for ext in (EXT2, EXT4) for b in split_batches(ext.read_text(encoding="utf-8"))]:
        m = re.match(r"\s*CREATE OR ALTER VIEW (wf\.\w+)\s+AS\s+SELECT(.*?)\bFROM\b", re.sub(r"(?m)^\s*--.*$", "", batch), re.S | re.I)
        if m:
            cols = []
            for part in re.split(r",\s*(?![^()]*\))", re.sub(r"--.*", "", m.group(2))):
                token = part.strip().split()
                if token:
                    cols.append(token[-1].split(".")[-1])
            views[m.group(1)] = set(cols)
    src = (Path(__file__).resolve().parents[1] / "tf_workflow" / "services" / "casedata.py").read_text(encoding="utf-8")
    for select, view in re.findall(r'"SELECT ([^"]+?) FROM (wf\.v_\w+)', src.replace('"\n                        "', " ")):
        selected = {c.strip().split(".")[-1] for c in select.split(",")} - {"1"}
        assert view in views, view
        assert selected <= views[view], (view, selected - views[view])


EXT4 = SCHEMA / "ext" / "p07" / "004_wf_credit_terms_charges.sql"


def test_ext_004_re_creates_only_the_credit_terms_view_with_the_charges_column_appended_and_edits_no_applied_file():
    text = EXT4.read_text(encoding="utf-8")
    assert re.match(r"^\d{3}_[a-z0-9_]+\.sql$", EXT4.name) and text.rstrip().endswith("GO")
    batches = [b for b in split_batches(text) if re.search(r"\bCREATE\b", "\n".join(line.split("--")[0] for line in b.splitlines()), re.I)]
    assert len(batches) == 1
    code = "\n".join(line.split("--")[0] for line in batches[0].splitlines()).strip()
    assert code.upper().startswith("CREATE OR ALTER VIEW WF.V_CREDIT_TERMS") and not re.search(r"\b(DROP|TRUNCATE|DELETE|UPDATE|INSERT|ALTER\s+TABLE|CREATE\s+TABLE)\b", code, re.I)
    old = re.search(r"CREATE OR ALTER VIEW wf\.v_credit_terms\s+AS\s+SELECT(.*?)\bFROM\b", EXT2.read_text(encoding="utf-8"), re.S | re.I)[1]
    new = re.search(r"CREATE OR ALTER VIEW wf\.v_credit_terms\s+AS\s+SELECT(.*?)\bFROM\b", text, re.S | re.I)[1]
    columns = lambda s: [c.strip() for c in re.sub(r"--.*", "", s).replace("\n", " ").split(",") if c.strip()]       # noqa: E731
    assert columns(new) == columns(old) + ["field_71d_text"]                                    # appended at the end: every existing reader keeps working
    assert "field_71d_text" not in EXT2.read_text(encoding="utf-8")                              # the applied file is untouched (the job refuses a changed file)


EXT5 = SCHEMA / "ext" / "p07" / "005_drop_daily_ceiling.sql"


def test_ext_005_drops_the_daily_counter_and_its_setting_idempotently_and_edits_no_applied_file():
    text = EXT5.read_text(encoding="utf-8")
    assert re.match(r"^\d{3}_[a-z0-9_]+\.sql$", EXT5.name) and text.rstrip().endswith("GO")
    batches = ["\n".join(line.split("--")[0] for line in b.splitlines()).strip() for b in split_batches(text)]
    assert [b for b in batches if b] == [
        "IF OBJECT_ID(N'dir.daily_counter', N'U') IS NOT NULL DROP TABLE dir.daily_counter;",
        "DELETE FROM dir.app_setting WHERE setting_key = N'MAX_PRESENTATIONS_PER_DAY';",
    ]
    assert "daily_counter" in (SCHEMA / "002_dir_reference.sql").read_text(encoding="utf-8")       # the applied base files are untouched (the job refuses a changed file)
    assert "MAX_PRESENTATIONS_PER_DAY" in (SCHEMA / "012_defaults.sql").read_text(encoding="utf-8")