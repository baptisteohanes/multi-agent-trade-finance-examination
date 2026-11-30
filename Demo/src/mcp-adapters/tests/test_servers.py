"""Handler behaviour of the seven server modules built-T03/P06-T04: data-driven answers, shaping to the contract, pinned corpus snapshot, lease-derived values, tipping-off rules
on the supervisor's answer, and the full-text path of the rulebook search with its keyword fallback."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
import pytest

from conftest import AGENTS, CLOCK, CREDIT, DOC, REF, SNAPSHOT, headers
from mcp_adapters.backends import BackendRefused, BackendUnavailable
from mcp_adapters.data import FULLTEXT_SQL, RulebookStore, SqlReader
from mcp_adapters.lease import Lease
from tfdemo_common import tipping_off
from test_all_tools import EXAMPLES, FINDING

TOOLS = {k.split("/")[1]: k for k in EXAMPLES}


def call(env, tool, body=None, **kw):
    key = TOOLS[tool]
    server = key.split("/")[0]
    return env.client().post(f"/{server}/{tool}", json=body if body is not None else EXAMPLES[key], headers=headers(agent=kw.get("agent", AGENTS[server])))


def ok(env, tool, body=None, **kw):
    r = call(env, tool, body, **kw)
    assert r.status_code == 200, (tool, r.status_code, r.text[:300])
    return r.json()


# ---------------------------------------------------------------------------------------------------------------- examination
def test_credit_terms_resolve_the_presentation_to_its_credit_and_return_only_the_contract(env):
    out = ok(env, "get_credit_terms")
    assert env.tf.calls == [("credit", (CREDIT,))]
    assert set(out) == {"credit_ref", "rules", "applicant_name", "beneficiary_id", "amount", "currency", "tolerance_plus_percent", "tolerance_minus_percent", "expiry_date", "expiry_place", "latest_shipment_date", "untrusted_fields", "amendments"}
    assert out["expiry_place"] == ""                                                                      # None became ""; the free text stays in an untrusted_ field
    assert (out["applicant_name"], out["beneficiary_id"]) == ("Al Noor Foods LLC", "BEN-001")            # A27: the parties of the credit the simulator returns reach the agent
    assert out["untrusted_fields"][0]["untrusted_text"].startswith("SIGNED COMMERCIAL INVOICE")
    for dropped in ("presentation_days", "product", "sharia_clause_flag", "version_no", "status"): assert dropped not in out          # still only the contract


def test_an_unknown_presentation_is_404_and_the_backend_is_not_called(env):
    env.world.execute("DELETE FROM v_case_state")
    r = call(env, "get_credit_terms")
    assert (r.status_code, r.json()) == (404, {"error": "PRESENTATION_NOT_FOUND"}) and env.tf.calls == []


def test_extracted_fields_are_the_reviewed_fields_docs_service_serves(env):
    out = ok(env, "get_extracted_fields")
    assert env.docs.calls == [("fields", (REF, DOC))] and out["blocked_by_pending_fields"] == [] and out["documents"][0]["fields"][0]["review_status"] == "confirmed"
    env.docs.fields_result = {"documents": [], "blocked_by_pending_fields": [{"document_id": DOC, "field_id": "invoice_date"}], "extra": 1}
    assert ok(env, "get_extracted_fields") == {"documents": [], "blocked_by_pending_fields": [{"document_id": DOC, "field_id": "invoice_date"}]}


def test_search_rulebook_uses_the_snapshot_pinned_in_the_lease_and_labels_the_paraphrase(env):
    out = ok(env, "search_rulebook")
    assert out["snapshot_id"] == SNAPSHOT and 1 <= len(out["passages"]) <= 5
    assert "UCP600-20a-ii" in [p["passage_id"] for p in out["passages"]]
    for p in out["passages"]:
        assert set(p) == {"passage_id", "source", "clause", "title", "text", "version", "licence_ref"}
        assert p["source"] in {"UCP600", "ISBP821", "EUCP21", "BANK_POLICY"} and "demo paraphrase" in p["licence_ref"] and p["version"] == "demo-paraphrase-1"


def test_the_model_cannot_choose_the_snapshot_and_a_pinned_snapshot_is_the_only_one_searched(env):
    c = env.client()
    body = dict(EXAMPLES[TOOLS["search_rulebook"]], snapshot_id="rb-other")
    assert c.post("/mcp-tf-examination/search_rulebook", json=body, headers=headers(agent="tf-examination")).status_code == 422           # no such argument
    env.world.execute("INSERT INTO rulebook_passage (snapshot_id, passage_id, corpus, source, clause, title, passage_text, version_no, licence_ref) VALUES "
                      "('rb-other','X-1','rulebook','UCP 600 (demo paraphrase)','UCP 600 Art. 20','On board bill of lading notation other snapshot','on board notation text','v0','original paraphrase')")
    assert [p["passage_id"] for p in ok(env, "search_rulebook")["passages"]] == [p["passage_id"] for p in ok(env, "search_rulebook")["passages"]]
    assert all(p["passage_id"] != "X-1" for p in ok(env, "search_rulebook")["passages"])                        # the lease pins rb-demo-2026-11
    env.leases.leases[(REF, "tf-examination")] = Lease(REF, "S1", "tf-examination", "3", "live", "rb-other")
    pinned = ok(env, "search_rulebook")
    assert pinned["snapshot_id"] == "rb-other" and [p["passage_id"] for p in pinned["passages"]] == ["X-1"]


def test_without_a_pin_the_only_snapshot_is_used_and_two_snapshots_are_refused(env):
    env.leases.leases[(REF, "tf-examination")] = Lease(REF, "S1", "tf-examination", "3", "live", None)
    assert ok(env, "search_rulebook")["snapshot_id"] == SNAPSHOT
    env.world.execute("INSERT INTO rulebook_passage (snapshot_id, passage_id, corpus, source, clause, title, passage_text, version_no, licence_ref) VALUES ('rb-2','X','rulebook','UCP 600 (demo paraphrase)','c','t','p','v','l')")
    r = call(env, "search_rulebook")
    assert (r.status_code, r.json()) == (409, {"error": "NO_CORPUS_SNAPSHOT"})


def test_the_rulebook_corpus_and_the_sharia_corpus_do_not_mix(env):
    rulebook = ok(env, "search_rulebook", {"presentation_ref": REF, "query": "possession of the goods before the sale Murabaha", "sources": "", "top": 8})
    assert all(p["source"] in {"UCP600", "ISBP821", "EUCP21", "BANK_POLICY"} for p in rulebook["passages"]) and not any(p["passage_id"].startswith("AAOIFI") for p in rulebook["passages"])
    sharia = ok(env, "search_sharia_corpus")
    assert "AAOIFI-SS8-3-2-1" in [p["passage_id"] for p in sharia["passages"]] and all(p["source"].startswith(("AAOIFI", "BANK", "HSA")) for p in sharia["passages"])


def test_sources_narrow_the_search_and_bad_arguments_are_refused(env):
    only = ok(env, "search_rulebook", {"presentation_ref": REF, "query": "invoice goods quantity price", "sources": "ISBP821", "top": 8})
    assert only["passages"] and {p["source"] for p in only["passages"]} == {"ISBP821"}
    # the contract now states these limits, so the adapter's own schema check refuses the argument first and names it; the handler's own checks stay as the backstop
    r = call(env, "search_rulebook", {**EXAMPLES[TOOLS["search_rulebook"]], "sources": "AAOIFI_SS8"})
    assert (r.status_code, r.json()) == (422, {"error": "UNKNOWN_SOURCE", "path": "sources", "rule": "enum"})
    for body, path, rule in (({"top": 0}, "top", "minimum"), ({"top": 9}, "top", "maximum"), ({"query": "   "}, "query", "pattern"), ({"query": ""}, "query", "minLength"), ({"query": "x" * 301}, "query", "maxLength"),
                             ({"sources": "UCP600;DROP"}, "sources", "pattern")):
        r = call(env, "search_rulebook", {**EXAMPLES[TOOLS["search_rulebook"]], **body})
        assert (r.status_code, r.json()) == (422, {"error": "INVALID_ARGUMENTS", "path": path, "rule": rule}), body
    assert ok(env, "search_rulebook", {"presentation_ref": REF, "query": "zzzz qqqq", "sources": "", "top": 3})["passages"] == []


def test_the_returned_text_is_the_stored_paraphrase_not_a_canned_answer(env):
    env.world.execute("UPDATE rulebook_passage SET passage_text = 'REPLACED IN THE TABLE' WHERE passage_id = 'UCP600-20a-ii'")
    hit = next(p for p in ok(env, "search_rulebook")["passages"] if p["passage_id"] == "UCP600-20a-ii")
    assert hit["text"] == "REPLACED IN THE TABLE"


def test_check_citations_through_the_tool_uses_layout_text_reviewed_fields_and_the_pinned_snapshot(env):
    env.docs.lines = ["COMMERCIAL INVOICE", "Gross weight 1,250 KGM"]
    out = ok(env, "check_citations", {"presentation_ref": REF, "findings": [
        {**FINDING, "evidence": [{"document_id": DOC, "page": 1, "quote": "gross weight 1,250 kgm"}, {"document_id": DOC, "page": 1, "quote": "INV-2026-77"}]},
        {**FINDING, "finding_id": "F2", "evidence": [{"document_id": DOC, "page": 1, "quote": "not in the document"}]},
        {**FINDING, "finding_id": "F3", "evidence": [{"document_id": "6b0f1c1e-0000-4000-8000-0000000000ff", "page": 1, "quote": "x"}]},
        {**FINDING, "finding_id": "F4", "citations": [{"source": "UCP600", "clause": "UCP 600 Art. 77", "passage_id": "UCP600-77"}]},
    ]})
    assert [(r["finding_id"], r["valid"], [e["code"] for e in r["errors"]]) for r in out["results"]] == [
        ("F1", True, []), ("F2", False, ["QUOTE_NOT_FOUND"]), ("F3", False, ["DOCUMENT_NOT_IN_PRESENTATION"]), ("F4", False, ["CLAUSE_NOT_IN_SNAPSHOT", "MISSING_ISBP"])]
    assert env.docs.calls.count(("layout", (REF, DOC, 1, 2))) == 1                                   # the text of a document is read once per call


def test_a_document_without_readable_text_has_no_findable_quote_and_the_tool_still_answers(env):
    env.docs.refuse = None
    original = env.docs.layout
    env.docs.layout = lambda *a: (_ for _ in ()).throw(BackendRefused(409, "DOCUMENT_QUARANTINED"))
    out = ok(env, "check_citations", {"presentation_ref": REF, "findings": [FINDING]})
    env.docs.layout = original
    assert [e["code"] for e in out["results"][0]["errors"]] == ["QUOTE_NOT_FOUND"]


# ---------------------------------------------------------------------------------------------------------------- sharia
def test_transaction_events_come_from_the_contract_of_the_credit(env):
    out = ok(env, "get_transaction_events")
    assert env.tf.calls == [("contracts", (CREDIT,)), ("events", ("MUR-26-0031",))]
    assert out["murabaha_ref"] == "MUR-26-0031" and [e["type"] for e in out["events"]] == ["PROMISE", "PURCHASE", "POSSESSION", "SALE"]


def test_no_murabaha_contract_means_no_events_and_an_incomplete_sequence(env):
    env.tf.contract_rows = []
    assert ok(env, "get_transaction_events") == {"murabaha_ref": "", "events": []}
    seq = ok(env, "check_murabaha_sequence")
    assert seq["result"] == "incomplete" and any(c["rule_id"] == "MR-REQUIRED-EVENTS" and c["result"] == "incomplete" for c in seq["checks"])


def test_contract_terms_are_assembled_from_events_and_terms_with_numbers_parsed_from_the_dataset_term_text(env):
    out = ok(env, "get_contract_terms")
    assert [(c["contract_type"], c["date"]) for c in out["contracts"]] == [("promise", "2026-10-23"), ("purchase", "2026-10-30"), ("murabaha_sale", "2026-11-17")]
    by = {c["contract_type"]: c for c in out["contracts"]}
    assert [t["clause"] for t in by["purchase"]["untrusted_terms"]] == ["supplier_relationship"] and by["promise"]["untrusted_terms"] == []
    assert {t["clause"] for t in by["murabaha_sale"]["untrusted_terms"]} >= {"cost_price", "profit_amount", "selling_price", "payment_terms", "late_payment_clause"}
    assert "agency" not in by                                                                                  # no agency appointment was recorded
    assert out["sale_figures"] == {"cost": "40000.00", "profit": "2400.00", "sale_price": "42400.00", "currency": "USD"}
    assert out["qualifying_clause_present"] is True
    env.tf.qualifying = False
    assert ok(env, "get_contract_terms")["qualifying_clause_present"] is False


def test_an_agency_appointment_is_its_own_entry_with_the_agency_term(env):
    env.tf.events_list.insert(1, {"event_id": "9", "type": "AGENCY_APPOINTMENT", "date": "2026-10-28T06:00:00Z", "recorded_by_role": "Bank legal", "evidence": [{"document_id": DOC, "page": 2, "untrusted_description": "appointment"}]})
    out = ok(env, "get_contract_terms")
    agency = next(c for c in out["contracts"] if c["contract_type"] == "agency")
    assert agency["date"] == "2026-10-28" and agency["document_id"] == DOC and [t["clause"] for t in agency["untrusted_terms"]] == ["agency"]


def test_the_sale_figures_come_from_the_simulator_only_and_never_from_the_term_text(env):
    """sim-trade-finance fills sale_figures (profit_amount, selling_price terms): the adapter has no fallback of its own any more."""
    env.tf.contract_rows[0]["sale_figures"] = {"cost": "40000.00", "profit": "", "sale_price": ""}
    out = ok(env, "get_contract_terms")
    assert out["sale_figures"] == {"cost": "40000.00", "profit": "", "sale_price": "", "currency": "USD"}      # the terms still list profit_amount and selling_price, and are not parsed for the figures
    assert {t["clause"] for c in out["contracts"] for t in c["untrusted_terms"]} >= {"profit_amount", "selling_price"}


def _murabaha_documents(env, *, skip=(), refuse=()):
    """The presentation holds an invoice and one supporting document per event type, each printing ``Ref: MUR-26-0031/<TYPE>`` on page 1 (what the scenario packs produce)."""
    types = ("PROMISE", "PURCHASE", "POSSESSION", "SALE")
    ids = {t: f"6b0f1c1e-0000-4000-8000-0000000001{n:02d}" for n, t in enumerate(types, 1)}
    listing = [{"document_id": DOC, "declared_type": "commercial_invoice", "language_hint": "en", "page_count": 2, "sha256": "a" * 64, "malware_scan": "clean", "prompt_shields": "clean"}]
    listing += [{"document_id": ids[t], "declared_type": "other", "language_hint": "en", "page_count": 1, "sha256": "b" * 64, "malware_scan": "clean", "prompt_shields": "clean"} for t in types if t not in skip]
    by_id = {v: k for k, v in ids.items()}

    def layout(ref, doc, a, b):
        env.docs.calls.append(("layout", (ref, doc, a, b)))
        if by_id.get(doc) in refuse:
            raise BackendRefused(409, "DOCUMENT_QUARANTINED")
        lines = ["Murabaha document", f"Ref: MUR-26-0031/{by_id[doc]}"]
        return {"document_id": doc, "pages": [{"page": 1, "lines": [{"untrusted_text": t, "bbox": [1.0, 1.0, 2.0, 2.0], "min_word_confidence": 0.9} for t in lines], "tables": [], "selection_marks": []}]}

    env.docs.documents = lambda ref: (env.docs.calls.append(("documents", (ref,))), {"presentation_ref": ref, "documents": listing})[1]
    env.docs.layout = layout
    return ids


def test_events_without_evidence_get_the_supporting_document_found_by_its_printed_reference(env):
    ids = _murabaha_documents(env)
    out = ok(env, "get_transaction_events")
    assert [(e["type"], e["evidence"]) for e in out["events"]] == [
        (t, [{"document_id": ids[t], "page": 1, "untrusted_description": f"Ref: MUR-26-0031/{t}"}]) for t in ("PROMISE", "PURCHASE", "POSSESSION", "SALE")]
    read = [c[1][1] for c in env.docs.calls if c[0] == "layout"]
    assert DOC not in read and sorted(read) == sorted(ids.values())                 # only the `other` documents are read, page 1 of each, never the invoice
    assert all(c[1][2:] == (1, 1) for c in env.docs.calls if c[0] == "layout")


def test_the_contract_terms_name_the_supporting_document_of_each_entry(env):
    ids = _murabaha_documents(env)
    out = ok(env, "get_contract_terms")
    assert {c["contract_type"]: c["document_id"] for c in out["contracts"]} == {"promise": ids["PROMISE"], "purchase": ids["PURCHASE"], "murabaha_sale": ids["SALE"]}


def test_an_event_with_no_registered_document_keeps_an_empty_evidence_list_and_nothing_is_invented(env):
    ids = _murabaha_documents(env, skip=("POSSESSION",), refuse=("PURCHASE",))
    out = ok(env, "get_transaction_events")
    by = {e["type"]: e["evidence"] for e in out["events"]}
    assert by["POSSESSION"] == [] and by["PURCHASE"] == []                          # no document registered / the document could not be read
    assert [x["document_id"] for x in by["PROMISE"] + by["SALE"]] == [ids["PROMISE"], ids["SALE"]]
    assert {c["contract_type"]: c["document_id"] for c in ok(env, "get_contract_terms")["contracts"]}["purchase"] == ""


def test_evidence_the_simulator_holds_is_kept_and_docs_service_is_not_called_when_no_event_needs_it(env):
    env.tf.events_list = [{**e, "evidence": [{"document_id": DOC, "page": 2, "untrusted_description": "recorded"}]} for e in env.tf.events_list]
    ids = _murabaha_documents(env)
    out = ok(env, "get_transaction_events")
    assert all(e["evidence"] == [{"document_id": DOC, "page": 2, "untrusted_description": "recorded"}] for e in out["events"])
    assert not [c for c in env.docs.calls if c[0] in ("documents", "layout")] and ids


def test_the_sequence_check_reads_the_events_as_recorded_and_does_not_call_docs_service(env):
    _murabaha_documents(env)
    assert ok(env, "check_murabaha_sequence")["result"] == "passed"
    assert [c for c in env.docs.calls if c[0] in ("documents", "layout")] == []


def test_the_sharia_corpus_has_hsa_and_bank_fatwa_passages_the_agent_can_cite(env):
    hsa = ok(env, "search_sharia_corpus", {"presentation_ref": REF, "query": "sale concluded before possession referred to the HSA", "sources": "HSA", "top": 8})
    assert "HSA-DEMO-1" in [p["passage_id"] for p in hsa["passages"]] and {p["source"] for p in hsa["passages"]} == {"HSA"}
    fatwa = ok(env, "search_sharia_corpus", {"presentation_ref": REF, "query": "deviation referred not approved", "sources": "BANK_FATWA", "top": 8})
    assert "FATWA-DEMO-3" in [p["passage_id"] for p in fatwa["passages"]] and {p["source"] for p in fatwa["passages"]} == {"BANK_FATWA"}
    assert all("demo paraphrase" in p["licence_ref"] for p in hsa["passages"] + fatwa["passages"])
    rulebook = ok(env, "search_rulebook", {"presentation_ref": REF, "query": "sale concluded before possession referred to the HSA", "sources": "", "top": 8})
    assert not any(p["passage_id"].startswith(("HSA", "FATWA")) for p in rulebook["passages"])                 # the examination corpus does not get them


def test_the_murabaha_rules_are_read_from_tfs_murabaha_rule_with_the_p11_grammar():
    from mcp_adapters.data import RuleStore

    class Reader:
        sql: list[str] = []

        def query(self, sql, params=()):
            self.sql.append(sql)
            return [{"rule_id": "MR-A", "version_no": 1, "description": "d", "rule_json": '{"type": "before", "first": "POSSESSION", "then": "SALE", "on_violation": "failed"}'}]

    reader = Reader()
    rules = RuleStore(reader).murabaha_rules()
    assert len(reader.sql) == 1 and "FROM tfs.murabaha_rule" in reader.sql[0] and "active = 1" in reader.sql[0]
    assert rules == [{"rule_id": "MR-A", "version_no": 1, "description": "d", "rule": {"type": "before", "first": "POSSESSION", "then": "SALE", "on_violation": "failed"}}]


def test_the_finding_counts_are_read_from_the_narrow_view_only():
    from mcp_adapters.data import CaseStateStore

    class Reader:
        sql: list[str] = []

        def query(self, sql, params=()):
            self.sql.append(sql)
            return []

    reader = Reader()
    assert CaseStateStore(reader).finding_counts("PRS-1") == {"proposed": 0, "accepted": 0, "edited": 0, "rejected": 0}
    assert reader.sql and all("wf.v_case_findings" in s for s in reader.sql)
    assert not any(t in s for s in reader.sql for t in ("finding_decision", "agent_proposal"))


def test_the_sequence_check_follows_the_recorded_events_and_the_rule_rows(env):
    assert ok(env, "check_murabaha_sequence")["result"] == "passed"
    env.tf.events_list = [e for e in env.tf.events_list if e["type"] != "POSSESSION"]
    out = ok(env, "check_murabaha_sequence")
    assert out["result"] == "incomplete" and [c["rule_id"] for c in out["checks"] if c["result"] != "passed"] == ["MR-REQUIRED-EVENTS"]
    env.tf.events_list = [dict(e) for e in env.tf.events_list] + [{"event_id": "7", "type": "POSSESSION", "date": "2026-11-18T06:00:00Z", "recorded_by_role": "x", "evidence": []}]
    failed = ok(env, "check_murabaha_sequence")
    assert failed["result"] == "failed" and [c["rule_id"] for c in failed["checks"] if c["result"] == "failed"] == ["MR-POSSESSION-BEFORE-SALE"]
    version = failed["rule_set_version"]
    env.world.execute("UPDATE murabaha_rule SET active = 0 WHERE rule_id = 'MR-POSSESSION-BEFORE-SALE'")                        # the rules are rows
    changed = ok(env, "check_murabaha_sequence")
    assert changed["result"] == "passed" and changed["rule_set_version"] != version and "MR-POSSESSION-BEFORE-SALE" not in [c["rule_id"] for c in changed["checks"]]


def test_only_the_highest_version_of_an_active_rule_is_used(env):
    env.world.execute("INSERT INTO murabaha_rule VALUES ('MR-PROMISE-FIRST', 2, 'v2', '{\"type\": \"before\", \"first\": \"PURCHASE\", \"then\": \"PROMISE\", \"on_violation\": \"failed\"}', 1)")
    out = ok(env, "check_murabaha_sequence")
    check = next(c for c in out["checks"] if c["rule_id"] == "MR-PROMISE-FIRST")
    assert check["description"] == "v2" and check["result"] == "failed" and out["result"] == "failed" and out["rule_set_version"].startswith("murabaha-rules-v2-")


def test_goods_classification_is_the_simulators_stored_result(env):
    out = ok(env, "get_goods_classification")
    assert env.scr.calls == [("goods", (REF,))] and out["status"] == "complete" and out["goods"][0]["untrusted_description_excerpt"] == "pumps"


# ---------------------------------------------------------------------------------------------------------------- screening, actions, release
def test_screening_tools_forward_their_arguments_and_drop_everything_the_contract_does_not_name(env):
    out = ok(env, "submit_screening")
    assert env.scr.calls[0][0] == "submit" and env.scr.calls[0][1][0]["presentation_ref"] == REF
    assert "overall_outcome" not in out and "moment" not in out and out["status"] == "complete"                                    # extras of the simulator never leave through a tool
    assert ok(env, "read_reference_data")["records"][0]["record_id"] == "R1" and env.scr.calls[-1] == ("reference", ("country_risk", "XQ"))
    assert ok(env, "classify_goods")["goods"][0]["goods_ref"] == "G1"


def test_action_tools_forward_exactly_the_arguments_and_nothing_else(env):
    hold = ok(env, "place_hold")
    alert = ok(env, "raise_aml_alert")
    assert hold == {"hold_ref": "hold-1", "placed_at": "2026-11-23T06:30:00Z", "clocks_started": True} and alert == {"alert_ref": "alert-1", "raised_at": "2026-11-23T06:30:00Z"}
    assert env.cbs.calls == [("place_hold", (EXAMPLES[TOOLS["place_hold"]],)), ("raise_alert", (EXAMPLES[TOOLS["raise_aml_alert"]],))]
    pay = ok(env, "submit_payment_instruction")
    assert pay["status"] == "accepted" and env.pay.calls == [("submit", (EXAMPLES[TOOLS["submit_payment_instruction"]],))]


def test_a_refusal_of_a_simulator_reaches_the_caller_as_its_code_only(env):
    env.cbs.refuse = BackendRefused(409, "RUN_NOT_MATCHED")
    r = call(env, "place_hold")
    assert (r.status_code, r.json()) == (409, {"error": "RUN_NOT_MATCHED"})


def test_release_reads_are_the_trade_finance_views_without_extra_keys(env):
    case = ok(env, "get_approved_case")
    assert "internal_note" not in case and case["hold_status"] == "none" and case["above_second_approval_limit"] is False and env.tf.calls == [("approved_case", (REF,))]
    assert case["credit_ref"] == "LC-001"            # the release agent builds the remittance information from it (credit number + presentation reference); an unlisted field would be dropped
    assert case["untrusted_credit_charges"] == "ALL CHARGES ARE FOR THE APPLICANT'S ACCOUNT"      # field 71D of the credit: the release agent derives the charge_bearer from it (an unlisted field would be dropped)
    fees = ok(env, "get_sharia_fees")
    assert fees["total"] == "50.00" and env.tf.calls[-1] == ("fee_quote", (REF, f"STL-{REF}"))


def test_a_refused_payment_is_a_normal_answer(env):
    env.pay.submit = lambda body: {"submission_ref": "pay-2", "status": "refused", "refusal_reason_code": "OPEN_HOLD", "refusal_detail": "the instruction was refused"}
    assert ok(env, "submit_payment_instruction")["status"] == "refused"


# ---------------------------------------------------------------------------------------------------------------- supervisor
def seed_gates(env, *rows):
    for gate, status, role, opened, decision in rows:
        env.world.execute("INSERT INTO v_gate_status VALUES (?,?,?,?,?,?,?,?,?,?,?)", ("g-" + gate, REF, gate, status, role, opened, None, None, decision, None, None))


def test_case_state_clocks_are_computed_from_the_calendar_the_workflow_uses(env):
    out = ok(env, "get_case_state")
    # presentation Wednesday 2026-11-18 = day 0; now Monday 2026-11-23 10:30 Dubai: banking days Thu 19, Fri 20, Mon 23
    assert out["state"] == "UNDER_EXAMINATION" and out["banking_day"] == 3 and out["banking_days_left"] == 2
    assert out["deadline_at"] == "2026-11-25T13:00:00.000Z"
    assert out["escalations"] == [{"level": 2, "sent_at": "2026-11-20T05:00:00.000Z"}, {"level": 3, "sent_at": "2026-11-23T05:00:00.000Z"}]
    assert out["elapsed_minutes"] == int((CLOCK - datetime(2026, 11, 17, 20, 0, tzinfo=timezone.utc)).total_seconds() // 60)


def test_case_state_gates_findings_reviews_and_steps(env):
    seed_gates(env, ("G1", "signed", "Examiner", "2026-11-20 09:00:00", "compliant"), ("G2", "open", "ShariaBoard", "2026-11-21 08:00:00", None))
    # wf.v_case_findings (ext/p07): one row per finding of the newest examination proposal with the examiner's LATEST decision (none for an undecided finding)
    for finding, decision in (("F1", "accept"), ("F2", "reject"), ("F3", None), ("F4", "edit")):
        env.world.execute("INSERT INTO v_case_findings VALUES (?,?,?,?,?,?)", (REF, finding, "DISC_AMOUNT", "major", decision, "2026-11-21 09:00:00" if decision else None))
    env.docs.pending_fields = 7
    out = ok(env, "get_case_state")
    by = {g["gate"]: g for g in out["gates"]}
    assert by["G1"]["status"] == "approved" and by["G2"]["status"] == "pending" and by["G2"]["waiting_since"] == "2026-11-21T08:00:00.000Z" and by["G2"]["role"] == "ShariaBoard"
    assert out["findings"] == {"proposed": 4, "accepted": 1, "edited": 1, "rejected": 1}                    # the latest decision of each finding counts; F3 is undecided
    assert out["field_reviews_pending"] == 7 and env.docs.calls[-1] == ("review_status", (REF,))
    assert {s["agent"] for s in out["agent_steps"]} == set()                                                # no lease rows in the table: the fake lease store is not the table


def test_case_state_agent_steps_come_from_the_lease_table(env):
    env.world.execute("INSERT INTO step_lease VALUES (?,?,?,?,?,?,?,?,?)", (REF, "S1", "tf-extraction", "3", "live", None, "2026-11-19 08:00:00", "2026-11-19 09:00:00", "2026-11-19 08:12:00"))
    out = ok(env, "get_case_state")
    assert out["agent_steps"] == [{"agent": "tf-extraction", "status": "closed", "started_at": "2026-11-19T08:00:00.000Z", "ended_at": "2026-11-19T08:12:00.000Z"}]


def test_case_state_never_carries_hold_screening_or_alert_wording_or_a_person(env):
    env.world.execute("UPDATE v_case_state SET hold_overlay = 1, supervisor_risk = 'high', state = 'AWAITING_DECISIONS'")
    seed_gates(env, ("G1", "signed", "Examiner", "2026-11-20 09:00:00", "compliant"), ("G3", "open", "Compliance.Officer", "2026-11-22 09:00:00", None))
    out = ok(env, "get_case_state")
    blob = json.dumps(out).lower()
    for word in ("hold", "screen", "sanction", "alert", "aml", "match", "investigat", "overlay", "risk", "customer"):
        assert word not in blob, word
    texts = [v for g in out["gates"] for k, v in g.items() if isinstance(v, str) and k != "role"] + [out["state"]]
    assert all(not tipping_off.find_terms(t) for t in texts), texts                                        # state, gate and step names pass the multilingual filter
    assert next(g for g in out["gates"] if g["gate"] == "G3") == {"gate": "G3", "applicable": True, "status": "pending", "waiting_since": "2026-11-22T09:00:00.000Z", "role": "Compliance.Officer"}


def test_case_state_refusals(env):
    env.world.execute("DELETE FROM v_case_state")
    assert call(env, "get_case_state").status_code == 404


def test_case_state_outside_the_calendar_coverage_is_a_503_not_a_guess(env):
    env.world.execute("UPDATE v_case_state SET presentation_date = '2025-01-06'")
    r = call(env, "get_case_state")
    assert (r.status_code, r.json()) == (503, {"error": "CALENDAR_NOT_COVERED"})
    env.world.execute("UPDATE v_case_state SET presentation_date = '2026-11-18', place = 'Nowhere'")
    assert call(env, "get_case_state").status_code == 503


def test_case_state_settings_change_the_clocks(env):
    env.world.execute("UPDATE app_setting SET setting_value = '3,4,5' WHERE setting_key = 'ESCALATION_BANKING_DAYS'")
    out = ok(env, "get_case_state")
    assert out["escalations"] == [{"level": 3, "sent_at": "2026-11-23T05:00:00.000Z"}]


# ---------------------------------------------------------------------------------------------------------------- full-text path
class FulltextReader(SqlReader):
    """Routes the FREETEXTTABLE statement to a canned ranking (SQLite has no full-text) and everything else to the SQLite world."""

    def __init__(self, world, ranking=None, fail=None):
        super().__init__(world.connect)
        self.ranking, self.fail, self.seen = ranking or [], fail, []

    def query(self, sql, params=()):
        if "FREETEXTTABLE" in sql:
            self.seen.append((sql, tuple(params)))
            if self.fail:
                raise self.fail
            return [{"passage_key": k, "rank": r} for k, r in self.ranking]
        return super().query(sql, params)


def keys(world, *ids):
    return {r[1]: r[0] for r in world.raw.execute("SELECT passage_key, passage_id FROM rulebook_passage")} if not ids else [world.raw.execute("SELECT passage_key FROM rulebook_passage WHERE passage_id = ?", (i,)).fetchone()[0] for i in ids]


def test_the_full_text_statement_is_parameterised_and_its_ranking_orders_the_answer(env, caplog):
    a, b, c = keys(env.world, "UCP600-18c", "UCP600-14a", "ISBP821-C")
    reader = FulltextReader(env.world, ranking=[(a, 300), (b, 900), (c, 100)])
    store = RulebookStore(reader, fulltext=True)
    got = store.search(SNAPSHOT, "rulebook", frozenset({"UCP600"}), "any query", 8)
    assert [p["passage_id"] for p in got] == ["UCP600-14a", "UCP600-18c"]                          # ranked by the full-text rank; ISBP821-C is outside the requested sources
    sql, params = reader.seen[0]
    assert sql == FULLTEXT_SQL and params == ("any query", 50, SNAPSHOT, "rulebook") and "FREETEXTTABLE(tfs.rulebook_passage, (title, passage_text), ?, ?)" in sql
    assert store.last_mode == "fulltext"


def test_when_full_text_fails_the_search_falls_back_to_ranked_keywords_and_records_it(env, caplog):
    reader = FulltextReader(env.world, fail=BackendUnavailable("OperationalError"))
    store = RulebookStore(reader, fulltext=True)
    with caplog.at_level(logging.INFO, logger="tfdemo.adapters"):
        got = store.search(SNAPSHOT, "sharia", frozenset({"AAOIFI_SS8"}), "Murabaha sale before possession of goods", 3)
    assert "AAOIFI-SS8-3-2-1" in [p["passage_id"] for p in got] and store.last_mode == "keyword_fallback"
    text = " ".join(r.getMessage() + json.dumps(getattr(r, "__dict__", {}), default=str) for r in caplog.records)
    assert "rulebook_fulltext_unavailable" in text and "keyword_fallback" in text


def test_full_text_off_by_configuration_uses_the_keyword_search_and_says_so(env):
    store = RulebookStore(env.world.reader(), fulltext=False)
    assert store.search(SNAPSHOT, "rulebook", frozenset({"UCP600"}), "banking day", 3) and store.last_mode == "keyword"
