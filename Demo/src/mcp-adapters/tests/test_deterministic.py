"""Deterministic modules against the reference data (loaded from ``Demo/data/dataset``): Murabaha sequence rules and scenario expectations, rulebook passages and source
codes, ranked keyword search, citation checker rules, and the case-state computation."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import DATASET
from mcp_adapters.data import RULEBOOK_CODES, SHARIA_CODES, Passage, keyword_rank, source_code, terms
from mcp_adapters.deterministic import casestate, citations, murabaha

RULES_FILE = json.loads((DATASET / "reference" / "murabaha_rules.json").read_text(encoding="utf-8"))
PASSAGES_FILE = json.loads((DATASET / "rulebook" / "passages.json").read_text(encoding="utf-8"))
SCENARIOS = DATASET / "scenarios"
RULES = [{"rule_id": r["rule_id"], "version_no": r["version_no"], "description": r["description"], "rule": r["rule_json"]} for r in RULES_FILE["rows"] if r["active"]]
DAY0 = date(2026, 11, 18)


def events_from(offsets: list[tuple[str, int]]) -> list[dict]:
    return [{"event_id": str(i), "type": t, "date": (DAY0 + timedelta(days=n)).isoformat() + "T06:00:00Z", "recorded_by_role": "r", "evidence": []} for i, (t, n) in enumerate(offsets, 1)]


def parse_event_blocks(text: str) -> list[list[tuple[str, int]]]:
    """Groups of consecutive ``- {type: X, date: {offset_days: n}}`` lines of a scenario file (the base deal, a scenario's own events or a variant's)."""
    blocks, current = [], []
    for line in text.splitlines():
        m = re.search(r"- \{type: (\w+),\s*date: \{offset_days: (-?\d+)\}\}", line)
        if m:
            current.append((m.group(1), int(m.group(2))))
        elif current:
            blocks.append(current)
            current = []
    return blocks + ([current] if current else [])


BASE_EVENTS = parse_event_blocks((SCENARIOS / "_bases" / "murabaha.yaml").read_text(encoding="utf-8"))[0]


# ---------------------------------------------------------------------------------------------------------------- Murabaha sequence
def test_the_dataset_grammar_is_what_the_check_reads():
    kinds = {r["rule"]["type"] for r in RULES}
    assert kinds == {"required", "before"} and len(RULES) == 6
    assert all(r["rule"]["on_violation"] in ("incomplete", "failed") for r in RULES)


def test_the_base_deal_passes_every_rule():
    out = murabaha.evaluate(RULES, events_from(BASE_EVENTS))
    assert out["result"] == "passed" and [c["result"] for c in out["checks"]] == ["passed"] * 6
    assert {c["rule_id"] for c in out["checks"]} == {r["rule_id"] for r in RULES}


@pytest.mark.parametrize("scenario", ["SH-1", "SH-2"])
def test_the_dataset_scenarios_with_a_runtime_expectation_get_exactly_that_result_and_those_rule_ids(scenario):
    text = (SCENARIOS / f"{scenario}.yaml").read_text(encoding="utf-8")
    expected = re.search(r"check_murabaha_sequence: \{result: (\w+), rule_ids: \[(.*?)\]\}", text)
    assert expected, scenario
    result, rule_ids = expected.group(1), [x.strip() for x in expected.group(2).split(",") if x.strip()]
    out = murabaha.evaluate(RULES, events_from(parse_event_blocks(text)[0]))
    assert out["result"] == result
    assert sorted(c["rule_id"] for c in out["checks"] if c["result"] != "passed") == sorted(rule_ids)


def test_a_missing_event_is_incomplete_and_only_the_required_rule_reports_it():
    out = murabaha.evaluate(RULES, events_from([e for e in BASE_EVENTS if e[0] != "POSSESSION"]))
    reported = {c["rule_id"]: c for c in out["checks"]}
    assert out["result"] == "incomplete" and reported["MR-REQUIRED-EVENTS"]["result"] == "incomplete" and "POSSESSION" in reported["MR-REQUIRED-EVENTS"]["detail"]
    assert reported["MR-POSSESSION-BEFORE-SALE"]["detail"].startswith("not evaluated")


def test_the_agency_rule_applies_only_when_an_agency_event_is_recorded_and_checks_the_order():
    agency = [("PROMISE", -26), ("AGENCY_APPOINTMENT", -21), ("PURCHASE", -19), ("POSSESSION", -7), ("SALE", -1)]
    assert murabaha.evaluate(RULES, events_from(agency))["result"] == "passed"
    late_agency = [("PROMISE", -26), ("AGENCY_APPOINTMENT", -18), ("PURCHASE", -19), ("POSSESSION", -7), ("SALE", -1)]
    out = murabaha.evaluate(RULES, events_from(late_agency))
    assert out["result"] == "failed" and [c["rule_id"] for c in out["checks"] if c["result"] == "failed"] == ["MR-AGENCY-BEFORE-ACT"]
    not_applicable = next(c for c in murabaha.evaluate(RULES, events_from(BASE_EVENTS))["checks"] if c["rule_id"] == "MR-AGENCY-BEFORE-ACT")
    assert not_applicable["detail"].startswith("not applicable")


def test_the_same_day_is_not_before_and_the_event_ids_of_the_rule_are_listed():
    same_day = [("PROMISE", -26), ("PURCHASE", -19), ("POSSESSION", -1), ("SALE", -1)]
    out = murabaha.evaluate(RULES, events_from(same_day))
    failed = next(c for c in out["checks"] if c["rule_id"] == "MR-POSSESSION-BEFORE-SALE")
    assert out["result"] == "failed" and failed["result"] == "failed" and failed["events"] == ["3", "4"]


def test_the_rules_are_data_removing_the_rule_that_catches_the_ordering_lets_the_sequence_pass_and_changes_the_version():
    sale_early = [("PROMISE", -26), ("PURCHASE", -19), ("SALE", -8), ("POSSESSION", -7)]
    without = [r for r in RULES if r["rule_id"] != "MR-POSSESSION-BEFORE-SALE"]
    assert murabaha.evaluate(RULES, events_from(sale_early))["result"] == "failed"
    assert murabaha.evaluate(without, events_from(sale_early))["result"] == "passed"
    assert murabaha.rule_set_version(without) != murabaha.rule_set_version(RULES)
    bumped = [dict(r, version_no=2) if r["rule_id"] == "MR-PROMISE-FIRST" else r for r in RULES]
    assert murabaha.rule_set_version(bumped).startswith("murabaha-rules-v2-") and murabaha.rule_set_version(RULES).startswith("murabaha-rules-v1-")
    assert murabaha.rule_set_version(RULES) == murabaha.rule_set_version(list(reversed(sorted(RULES, key=lambda r: r["rule_id"]))))


def test_an_unreadable_or_unknown_rule_never_passes_and_no_rules_is_incomplete():
    assert murabaha.evaluate([{"rule_id": "X", "version_no": 1, "description": "d", "rule": None}], events_from(BASE_EVENTS))["result"] == "incomplete"
    assert murabaha.evaluate([{"rule_id": "X", "version_no": 1, "description": "d", "rule": {"type": "after"}}], events_from(BASE_EVENTS))["result"] == "incomplete"
    empty = murabaha.evaluate([], events_from(BASE_EVENTS))
    assert empty["result"] == "incomplete" and empty["checks"][0]["rule_id"] == "NO-RULES"
    assert murabaha.evaluate(RULES, [])["result"] == "incomplete"


def test_a_before_rule_alone_with_a_missing_event_does_not_pass_the_sequence():
    only_before = [r for r in RULES if r["rule_id"] == "MR-POSSESSION-BEFORE-SALE"]
    assert murabaha.evaluate(only_before, events_from([("SALE", -1)]))["result"] == "incomplete"


# ---------------------------------------------------------------------------------------------------------------- source codes and rulebook data
def test_every_passage_of_the_dataset_maps_to_a_citation_code_of_its_corpus():
    for p in PASSAGES_FILE["passages"]:
        code = source_code(p["source"])
        assert code, p["passage_id"]
        assert code in (RULEBOOK_CODES if p["corpus"] == "rulebook" else SHARIA_CODES), (p["passage_id"], code)


def test_source_labels_map_to_the_codes_the_agents_cite():
    expected = {"UCP 600 (demo paraphrase)": "UCP600", "ISBP 821 (demo paraphrase)": "ISBP821", "AAOIFI Shari'ah Standard 8 Murabahah (demo paraphrase)": "AAOIFI_SS8",
                "AAOIFI Shari'ah Standard 14 Documentary credit (demo paraphrase)": "AAOIFI_SS14", "AAOIFI Shari'ah Standard 3 Default in payment (demo paraphrase)": "AAOIFI_OTHER",
                "Demo bank examination policy (demo paraphrase)": "BANK_POLICY", "Demo Sharia goods policy (demo paraphrase)": "BANK_POLICY", "eUCP 2.1": "EUCP21", "HSA resolution": "HSA",
                "Bank fatwa 12": "BANK_FATWA", "UCP600": "UCP600", "Something else": ""}
    assert {k: source_code(k) for k in expected} == expected


def passages(corpus: str | None = None) -> list[Passage]:
    out = []
    for p in PASSAGES_FILE["passages"]:
        if corpus and p["corpus"] != corpus:
            continue
        row = Passage(passage_key=len(out) + 1, snapshot_id=PASSAGES_FILE["snapshot_id"], passage_id=p["passage_id"], corpus=p["corpus"], source=p["source"], clause=p["clause"], title=p["title"],
                      passage_text=p["passage_text"], version_no=PASSAGES_FILE["version_no"], licence_ref=PASSAGES_FILE["licence_ref"])
        row["code"] = source_code(p["source"])
        out.append(row)
    return out


@pytest.mark.parametrize("query, corpus, expected_in_top3", [
    ("bill of lading on board notation shipment date", "rulebook", "UCP600-20a-ii"),
    ("documents presented within 21 days after shipment", "rulebook", "UCP600-14c"),
    ("insurance document dated after shipment", "rulebook", "UCP600-28e"),
    ("invoice goods description must correspond to the credit", "rulebook", "UCP600-18c"),
    ("partial shipment allowed unless prohibited", "rulebook", "UCP600-31a"),
    ("five banking days to examine the documents", "rulebook", "UCP600-14b"),
    ("Murabaha sale before possession of goods", "sharia", "AAOIFI-SS8-3-2-1"),
    ("late payment charge payable to the bank", "sharia", "AAOIFI-SS3-late"),
    ("interest on documentary credit", "sharia", "AAOIFI-SS14-interest"),
    ("sharia qualifying clause in the credit", "sharia", "AAOIFI-SS14-clause"),
])
def test_ranked_keyword_search_finds_the_passage_a_specific_query_is_about(query, corpus, expected_in_top3):
    ranked = keyword_rank(passages(corpus), query)
    assert expected_in_top3 in [p["passage_id"] for p in ranked[:3]], [p["passage_id"] for p in ranked[:5]]
    assert all(p["corpus"] == corpus for p in ranked)


def test_keyword_search_returns_nothing_for_a_query_with_no_matching_term_and_is_deterministic():
    assert keyword_rank(passages(), "zzzz qqqq") == [] and keyword_rank(passages(), "") == []
    a = [p["passage_id"] for p in keyword_rank(passages(), "banking day")]
    assert a == [p["passage_id"] for p in keyword_rank(passages(), "banking day")] and a
    assert terms("The Documents were Presented") == ["document", "present"]


# ---------------------------------------------------------------------------------------------------------------- citation checker
SNAP = passages()
TEXT = {"d1": citations.fold("COMMERCIAL INVOICE No. INV-2026-77\nGoods: 10 centrifugal pumps\nشركة النور للأغذية"), "d2": citations.fold("BILL OF LADING shipped on board 2026-11-09")}


def check(finding, docs=("d1", "d2")):
    return citations.check([finding], SNAP, docs, lambda d: TEXT[d])["results"][0]


def finding(citations_=None, evidence=None):
    return {"finding_id": "F1", "citations": citations_ if citations_ is not None else [
        {"source": "UCP600", "clause": "UCP 600 Art. 14(d)", "passage_id": "UCP600-14d"}, {"source": "ISBP821", "clause": "ISBP 821 Section C", "passage_id": "ISBP821-C"}],
        "evidence": evidence if evidence is not None else [{"document_id": "d1", "page": 1, "quote": "INV-2026-77"}]}


def codes(result):
    return sorted(e["code"] for e in result["errors"])


def test_a_finding_with_real_clauses_and_a_real_quote_is_valid():
    assert check(finding()) == {"finding_id": "F1", "valid": True, "errors": []}


def test_clause_and_passage_errors():
    assert codes(check(finding([{"source": "UCP600", "clause": "UCP 600 Art. 99", "passage_id": "UCP600-99"}, {"source": "ISBP821", "clause": "ISBP 821 Section C", "passage_id": "ISBP821-C"}]))) == ["CLAUSE_NOT_IN_SNAPSHOT"]
    assert codes(check(finding([{"source": "UCP600", "clause": "UCP 600 Art. 14(d)", "passage_id": "UCP600-14e"}, {"source": "ISBP821", "clause": "ISBP 821 Section C", "passage_id": "ISBP821-C"}]))) == ["PASSAGE_CLAUSE_MISMATCH"]
    assert codes(check(finding([{"source": "UCP600", "clause": "UCP 600 Art. 14(d)", "passage_id": "UCP600-14d"}, {"source": "ISBP821", "clause": "UCP 600 Art. 14(d)", "passage_id": "UCP600-14d"}]))) == ["CLAUSE_NOT_IN_SNAPSHOT"]
    assert codes(check(finding([{"source": "UCP600", "clause": "UCP 600 Art. 14(d)", "passage_id": "ISBP821-C"}, {"source": "ISBP821", "clause": "ISBP 821 Section C", "passage_id": "ISBP821-C"}]))) == ["PASSAGE_CLAUSE_MISMATCH"]


def test_a_clause_with_two_passages_is_valid_under_either_passage_id_and_matching_ignores_case_and_spacing_of_the_clause():
    for pid in ("ISBP821-A", "ISBP821-A-dates"):
        assert check(finding([{"source": "UCP600", "clause": "ucp 600   art. 14(d)", "passage_id": "UCP600-14d"}, {"source": "ISBP821", "clause": "ISBP 821 Section A", "passage_id": pid}]))["valid"]


def test_missing_ucp_and_isbp_citations():
    only_ucp = check(finding([{"source": "UCP600", "clause": "UCP 600 Art. 14(d)", "passage_id": "UCP600-14d"}]))
    assert codes(only_ucp) == ["MISSING_ISBP"]
    only_policy = check(finding([{"source": "BANK_POLICY", "clause": "Demo examination policy EP-1", "passage_id": "POLICY-EXAM-1"}]))
    assert codes(only_policy) == ["MISSING_ISBP", "MISSING_UCP"]
    assert codes(check(finding([]))) == ["MISSING_ISBP", "MISSING_UCP"]


def test_quote_checks_fold_case_space_and_bidi_marks_but_not_digits_or_words():
    assert check(finding(evidence=[{"document_id": "d1", "page": 1, "quote": "  commercial   INVOICE no. inv-2026-77 "}]))["valid"]
    assert check(finding(evidence=[{"document_id": "d1", "page": 1, "quote": "\u200fشركة النور للأغذية\u200e"}]))["valid"]
    assert codes(check(finding(evidence=[{"document_id": "d1", "page": 1, "quote": "INV-2026-78"}]))) == ["QUOTE_NOT_FOUND"]
    assert codes(check(finding(evidence=[{"document_id": "d1", "page": 1, "quote": "10 centrifugal PUMPS and spares"}]))) == ["QUOTE_NOT_FOUND"]
    assert check(finding(evidence=[{"document_id": "d1", "page": 1, "quote": ""}]))["valid"]                              # an absence has no quote
    assert codes(check(finding(evidence=[{"document_id": "d2", "page": 1, "quote": "INV-2026-77"}]))) == ["QUOTE_NOT_FOUND"]      # the quote is in another document


def test_evidence_must_name_a_document_of_the_presentation_and_details_do_not_repeat_the_quote():
    r = check(finding(evidence=[{"document_id": "other-doc", "page": 1, "quote": "SECRET WORDS"}]))
    assert codes(r) == ["DOCUMENT_NOT_IN_PRESENTATION"]
    r = check(finding(evidence=[{"document_id": "d1", "page": 1, "quote": "SECRET WORDS"}]))
    assert "SECRET" not in json.dumps(r)


def test_every_finding_gets_its_own_result_in_order():
    out = citations.check([finding(), dict(finding([]), finding_id="F2")], SNAP, ("d1",), lambda d: TEXT[d])["results"]
    assert [(r["finding_id"], r["valid"]) for r in out] == [("F1", True), ("F2", False)]


# ---------------------------------------------------------------------------------------------------------------- case state
def test_gate_status_vocabulary():
    assert casestate.gate_status(None) == "not_started"
    assert casestate.gate_status({"status": "open"}) == "pending"
    assert casestate.gate_status({"status": "cancelled"}) == "pending" and casestate.gate_status({"status": "expired"}) == "pending"
    assert casestate.gate_status({"status": "signed", "decision": "approve"}) == "approved"
    assert casestate.gate_status({"status": "signed", "decision": "compliant"}) == "approved"
    assert casestate.gate_status({"status": "signed", "decision": "refer_to_HSA"}) == "referred"
    assert casestate.gate_status({"status": "signed", "decision": "rejected"}) == "rejected"


def test_gates_are_listed_in_a_fixed_order_with_the_role_and_the_waiting_instant_of_open_gates_only():
    rows = [{"gate": "G2", "status": "open", "required_role": "ShariaBoard", "opened_at": "2026-11-20 08:00:00", "decision": None},
            {"gate": "G1", "status": "signed", "required_role": "Examiner", "opened_at": "2026-11-19 09:00:00", "decision": "compliant"},
            {"gate": "G2", "status": "cancelled", "required_role": "ShariaBoard", "opened_at": "2026-11-19 12:00:00", "decision": None}]
    gates = casestate.build_gates(rows)
    assert [g["gate"] for g in gates] == ["G1", "G2", "HSA", "G3", "G4"]
    by = {g["gate"]: g for g in gates}
    assert by["G1"] == {"gate": "G1", "applicable": True, "status": "approved", "waiting_since": "", "role": "Examiner"}
    assert by["G2"]["status"] == "pending" and by["G2"]["waiting_since"] == "2026-11-20T08:00:00.000Z" and by["G2"]["role"] == "ShariaBoard"     # the latest gate of a kind is the current one
    assert by["G3"] == {"gate": "G3", "applicable": False, "status": "not_started", "waiting_since": "", "role": ""}


def test_agent_steps_from_leases():
    now = datetime(2026, 11, 23, 6, 30, tzinfo=timezone.utc)
    rows = [{"agent_name": "tf-extraction", "opened_at": "2026-11-19 08:00:00", "expires_at": "2026-11-19 09:00:00", "closed_at": "2026-11-19 08:10:00"},
            {"agent_name": "tf-examination", "opened_at": "2026-11-23 06:00:00", "expires_at": "2026-11-23 07:00:00", "closed_at": None},
            {"agent_name": "tf-sharia", "opened_at": "2026-11-23 04:00:00", "expires_at": "2026-11-23 05:00:00", "closed_at": None}]
    assert [(s["agent"], s["status"], s["ended_at"]) for s in casestate.build_steps(rows, now)] == [
        ("tf-extraction", "closed", "2026-11-19T08:10:00.000Z"), ("tf-examination", "running", ""), ("tf-sharia", "expired", "")]
