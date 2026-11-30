"""Grants template and the token view (integration follow-ups of the demo): every cross-schema read the units declared is granted, conditional objects are granted only when they exist, the
workbench cannot read the signed JWS, the nonce or the key id, and every granted object is created by a schema file. Stdlib only (the SQL is read as text).

Run:  python -B -m unittest discover -s Demo/scripts/hooks/tests -p "test_*.py"
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

DEMO = Path(__file__).resolve().parents[3]
SCHEMA = DEMO / "data" / "schema"
TEMPLATE = (SCHEMA / "templates" / "grants.template.sql").read_text(encoding="utf-8")
GRANT = re.compile(r"\b(GRANT|DENY)\s+([A-Z, ]+?)\s+ON\s+(SCHEMA|OBJECT)::([\w.]+)\s+TO\s+\[id-([a-z-]+)-\{\{ENV\}\}\]", re.I)


def code_only(sql: str) -> str:
    return re.sub(r"--[^\n]*", "", sql)


def statements() -> list[tuple[str, set[str], str, str, str]]:
    out = []
    for verb, privileges, kind, target, service in GRANT.findall(code_only(TEMPLATE)):
        out.append((verb.upper(), {p.strip().upper() for p in privileges.split(",")}, kind.upper(), target.lower(), service))
    return out


def reads(service: str) -> set[str]:
    return {t for v, p, k, t, s in statements() if v == "GRANT" and s == service and p == {"SELECT"}}


def conditional_objects() -> set[str]:
    """Objects whose GRANT sits behind ``IF OBJECT_ID(N'<object>'...) IS NOT NULL``."""
    code = code_only(TEMPLATE)
    return {m.group(1).lower() for m in re.finditer(r"IF\s+OBJECT_ID\(N'([\w.]+)'[^)]*\)\s+IS\s+NOT\s+NULL\s+GRANT", code, re.I)}


def created_objects() -> set[str]:
    created = set()
    for path in SCHEMA.rglob("*.sql"):
        if "templates" in path.parts:
            continue
        code = code_only(path.read_text(encoding="utf-8"))
        created |= {m.group(2).lower() for m in re.finditer(r"CREATE\s+(OR\s+ALTER\s+)?(?:TABLE|VIEW)\s+([\w]+\.[\w]+)", code, re.I)}
    return created


class CrossSchemaReads(unittest.TestCase):
    def test_sim_payment_hub_reads_the_approved_case_and_the_credit_data_it_rests_on(self):
        self.assertGreaterEqual(reads("sim-payment-hub"), {"tfs.approved_case", "tfs.lc_master", "tfs.beneficiary_record", "tfs.fee_quote", "dir.calendar_place", "dir.holiday_calendar", "dir.fx_rate", "cbs.hold", "apr.approval_token"})

    def test_sim_trade_finance_reads_its_calendar(self):
        self.assertGreaterEqual(reads("sim-trade-finance"), {"dir.calendar_place", "dir.holiday_calendar", "dir.fx_rate", "cbs.hold", "apr.approval_token"})

    def test_sim_core_banking_reads_the_screening_run_and_results_a_hold_rests_on(self):
        self.assertGreaterEqual(reads("sim-core-banking"), {"scr.screening_run", "scr.screening_result", "scr.goods_classification_result"})

    def test_mcp_adapters_read_the_murabaha_rules_and_use_the_narrow_findings_view_not_the_tables(self):
        r = reads("mcp-adapters")
        self.assertIn("tfs.murabaha_rule", r)
        self.assertIn("wf.v_case_findings", r)
        self.assertNotIn("wf.finding_decision", r)
        self.assertNotIn("tf.agent_proposal", r)

    def test_no_service_other_than_the_ledger_owner_and_the_acting_systems_reads_the_token_ledger(self):
        readers = {s for v, p, k, t, s in statements() if v == "GRANT" and t == "apr.approval_token"}
        self.assertEqual(readers, {"workflow", "sim-payment-hub", "sim-core-banking", "sim-trade-finance"})


class WorkbenchAndTheTokenLedger(unittest.TestCase):
    def test_the_workbench_is_denied_the_ledger_table_and_granted_the_public_view(self):
        s = statements()
        self.assertIn(("DENY", {"SELECT"}, "OBJECT", "apr.approval_token", "workbench"), s)
        self.assertIn(("GRANT", {"SELECT"}, "OBJECT", "apr.v_token_public", "workbench"), s)
        self.assertIn("apr.v_token_public", conditional_objects())

    def test_the_workbench_reads_the_approval_domain_by_object_and_holds_no_schema_wide_grant_on_apr(self):
        s = statements()
        self.assertIn(("GRANT", {"SELECT"}, "OBJECT", "apr.approval_gate", "workbench"), s)
        self.assertFalse([x for x in s if x[0] == "GRANT" and x[4] == "workbench" and x[3] == "apr" and x[2] == "SCHEMA"])
        self.assertEqual({t for v, p, k, t, sv in s if v == "GRANT" and sv == "workbench" and t.startswith("apr.")}, {"apr.approval_gate", "apr.v_token_public"})

    def test_nothing_grants_the_workbench_the_ledger_table(self):
        self.assertFalse([x for x in statements() if x[0] == "GRANT" and x[4] == "workbench" and x[3] == "apr.approval_token"])

    def test_the_view_hides_the_jws_the_nonce_the_key_id_and_the_evidence_hash(self):
        text = code_only((SCHEMA / "ext" / "p09" / "002_apr_token_public_view.sql").read_text(encoding="utf-8"))
        self.assertRegex(text, r"CREATE OR ALTER VIEW apr\.v_token_public\s+AS")
        self.assertRegex(text, r"FROM apr\.approval_token")
        columns = set(re.findall(r"\bt\.(\w+)", text))
        self.assertTrue({"token_id", "gate_id", "presentation_ref", "gate", "aud", "decision", "approver_oid", "approver_upn", "role", "signed_at"} <= columns)
        self.assertFalse(columns & {"token_jws", "nonce", "kid", "evidence_hash"}, columns)
        self.assertNotRegex(text, r"(?i)\bSELECT\s+\*|\bt\.\*")
        self.assertNotRegex(text, r"(?i)\b(GRANT|DENY|INSERT|UPDATE|DELETE)\b")

    def test_the_view_is_alone_in_its_batch_and_the_file_ends_with_go(self):
        text = (SCHEMA / "ext" / "p09" / "002_apr_token_public_view.sql").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"(?m)^GO\s*$", text)), 1)
        self.assertTrue(text.rstrip().endswith("GO"))


class P07Views(unittest.TestCase):
    P07_BANK_VIEWS = {"wf.v_credit_terms", "wf.v_extracted_field", "wf.v_layout_page", "wf.v_screening_result", "wf.v_aml_alert", "wf.v_goods_class", "wf.v_murabaha_event",
                      "wf.v_murabaha_rule", "wf.v_rulebook_passage", "wf.v_approved_case", "wf.v_fee_quote"}

    def test_the_workbench_is_denied_every_p07_bank_view_and_the_nonce_table_that_its_wf_schema_grant_would_expose(self):
        denied = {t for v, p, k, t, s in statements() if v == "DENY" and s == "workbench" and p == {"SELECT"} and k == "OBJECT"}
        self.assertGreaterEqual(denied, self.P07_BANK_VIEWS | {"wf.used_nonce"})
        defined = set()
        for path in (SCHEMA / "ext" / "p07").glob("002_*.sql"):
            defined |= {m.group(1).lower() for m in re.finditer(r"CREATE\s+(?:OR\s+ALTER\s+)?VIEW\s+(wf\.\w+)", code_only(path.read_text(encoding="utf-8")), re.I)}
        self.assertEqual(defined, self.P07_BANK_VIEWS, "a new p07 bank view needs its DENY for the workbench in the template")

    def test_each_workbench_deny_on_a_later_phase_object_runs_only_when_the_object_exists(self):
        code = code_only(TEMPLATE)
        for obj in sorted(self.P07_BANK_VIEWS | {"wf.used_nonce"}):
            self.assertRegex(code, rf"IF\s+OBJECT_ID\(N'{re.escape(obj)}'[^)]*\)\s+IS\s+NOT\s+NULL\s+DENY\s+SELECT\s+ON\s+OBJECT::{re.escape(obj)}\s+TO\s+\[id-workbench-\{{\{{ENV\}}\}}\]", obj)

    def test_the_workbench_denies_never_hit_an_object_its_repository_reads(self):
        repository = (DEMO / "src" / "workbench" / "workbench_api" / "repository.py").read_text(encoding="utf-8")
        read = set(re.findall(r"\bwf\.\w+", repository))
        denied = {t for v, p, k, t, s in statements() if v == "DENY" and s == "workbench"}
        self.assertFalse(read & denied, read & denied)
        self.assertFalse({t for t in read if t.startswith("wf.v_")}, "the workbench repository must stay off the wf views")

    def test_no_service_other_than_workflow_and_workbench_holds_a_schema_wide_grant_on_wf(self):
        self.assertEqual({s for v, p, k, t, s in statements() if v == "GRANT" and k == "SCHEMA" and t == "wf"}, {"workflow", "workbench"})

    def test_docs_service_reads_the_case_state_view_for_the_review_lock_only_when_it_exists(self):
        self.assertIn("wf.v_case_state", reads("docs-service"))
        self.assertIn("wf.v_case_state", conditional_objects())
        self.assertFalse([x for x in statements() if x[4] == "docs-service" and x[3].startswith("wf.") and x[3] != "wf.v_case_state"])

    def test_the_workflow_reads_p07_bank_views_through_its_wf_schema_grant_and_holds_no_grant_on_bank_tables(self):
        views = set()
        for path in (SCHEMA / "ext" / "p07").glob("*.sql"):
            views |= {m.group(1).lower() for m in re.finditer(r"CREATE\s+(?:OR\s+ALTER\s+)?VIEW\s+(wf\.\w+)", code_only(path.read_text(encoding="utf-8")), re.I)}
        self.assertTrue({"wf.v_credit_terms", "wf.v_approved_case", "wf.v_fee_quote", "wf.v_murabaha_rule", "wf.v_case_findings"} <= views)
        self.assertIn(("GRANT", {"SELECT", "INSERT", "UPDATE", "DELETE"}, "SCHEMA", "wf", "workflow"), statements())          # covers every view in wf
        owner = {m.group(1) for m in re.finditer(r"CREATE SCHEMA (\w+) AUTHORIZATION (\w+)", (SCHEMA / "001_schemas.sql").read_text(encoding="utf-8")) if m.group(2) == "dbo"}
        self.assertTrue({"wf", "tfs", "scr", "aml", "cbs", "doc", "apr", "tf"} <= owner, "ownership chaining needs one owner (dbo) for every schema")
        bank = ("tfs.", "scr.", "aml.", "cbs.", "pay.", "doc.")
        self.assertFalse([x for x in statements() if x[4] == "workflow" and x[3].startswith(bank)])

    def test_the_p07_views_expose_no_token_nonce_key_or_approver_identity(self):
        text = code_only((SCHEMA / "ext" / "p07" / "002_wf_gates_holds_views.sql").read_text(encoding="utf-8"))
        views = re.findall(r"CREATE OR ALTER VIEW (wf\.v_\w+)(.*?)\nGO", text, re.S | re.I)
        self.assertGreaterEqual(len(views), 11)
        for name, body in views:
            self.assertNotRegex(body, r"(?i)token_jws|\bnonce\b|\bkid\b|approver_upn|approver_oid", name)


class WorkbenchIsReadOnly(unittest.TestCase):
    """the workbench has no write privilege anywhere, and on dir it reads exactly what its code reads (interfaces 10.1: no workbench route writes a setting or a switch)."""

    def test_the_workbench_holds_no_write_grant_on_any_schema_or_object(self):
        writes = [x for x in statements() if x[0] == "GRANT" and x[4] == "workbench" and x[1] & {"INSERT", "UPDATE", "DELETE", "ALTER", "CONTROL", "EXECUTE"}]
        self.assertEqual(writes, [])

    def test_insert_update_and_delete_are_denied_on_dir_and_on_every_schema_it_reads(self):
        s = statements()
        for schema in ("dir", "wf", "tf", "doc", "apr"):
            self.assertIn(("DENY", {"INSERT", "UPDATE", "DELETE"}, "SCHEMA", schema, "workbench"), s, schema)

    def test_the_dir_objects_granted_are_exactly_those_the_repository_reads(self):
        repository = (DEMO / "src" / "workbench" / "workbench_api" / "repository.py").read_text(encoding="utf-8")
        used = set(re.findall(r"\bdir\.\w+", repository))
        granted = {t for v, p, k, t, s in statements() if v == "GRANT" and s == "workbench" and t.startswith("dir")}
        self.assertEqual(granted, used)
        self.assertEqual(used, {"dir.app_setting", "dir.calendar_place", "dir.holiday_calendar", "dir.fx_rate"})
        self.assertFalse([x for x in statements() if x[0] == "GRANT" and x[4] == "workbench" and x[3] == "dir" and x[2] == "SCHEMA"])

    def test_the_directory_is_denied_to_the_workbench_when_it_exists(self):
        code = code_only(TEMPLATE)
        obj = "dir.user_directory"
        self.assertRegex(code, rf"IF\s+OBJECT_ID\(N'{re.escape(obj)}'[^)]*\)\s+IS\s+NOT\s+NULL\s+DENY\s+SELECT\s+ON\s+OBJECT::{re.escape(obj)}\s+TO\s+\[id-workbench-\{{\{{ENV\}}\}}\]", obj)

    def test_the_workbench_defaults_are_inserted_by_the_schema_mode_not_by_the_workbench(self):
        ext = code_only((SCHEMA / "ext" / "p09" / "001_workbench_settings.sql").read_text(encoding="utf-8"))
        self.assertIn("WHERE NOT EXISTS", ext)                                   # insert-if-absent, run by the ops-runner administrator
        self.assertNotRegex(ext, r"(?i)\b(GRANT|DENY)\b")
        workbench_sources = "\n".join(p.read_text(encoding="utf-8") for p in (DEMO / "src" / "workbench" / "workbench_api").glob("*.py"))
        self.assertNotRegex(workbench_sources, r"(?i)\b(INSERT\s+INTO|UPDATE\s+\w+\.\w+\s+SET|DELETE\s+FROM|MERGE\s+INTO)\b")


class EveryGrantedObjectExists(unittest.TestCase):
    def test_each_granted_object_is_created_by_a_schema_file_or_is_a_conditional_grant(self):
        created = created_objects()
        conditional = conditional_objects()
        missing = sorted({t for v, p, k, t, s in statements() if v == "GRANT" and k == "OBJECT" and t not in created and t not in conditional})
        self.assertEqual(missing, [], f"objects granted but created by no schema file: {missing}")

    def test_every_conditional_object_exists_in_the_schema_folder_today(self):
        self.assertLessEqual(conditional_objects() - created_objects(), set(), "a conditional grant names an object no ext file creates")

    def test_only_the_env_placeholder_is_used(self):
        self.assertEqual(set(re.findall(r"\{\{(\w+)\}\}", TEMPLATE)), {"ENV"})


if __name__ == "__main__":
    unittest.main()
