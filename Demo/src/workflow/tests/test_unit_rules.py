"""Focused unit tests of ``services/rules.py``: the deterministic rules the workflow applies to stored data (no I/O). They were covered only through the scenario files before."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from tf_workflow.services import rules
from tfdemo_common.calendar import BankingCalendar, CalendarConfig


def calendar(holidays: tuple[str, ...] = ()) -> BankingCalendar:
    place = {"place": "Dubai", "time_zone": "Asia/Dubai", "weekend_days": "SAT,SUN", "coverage_from": "2026-01-01", "coverage_to": "2027-12-31"}
    return BankingCalendar(CalendarConfig.from_rows(place, [{"calendar_date": h, "is_banking_day": 0} for h in holidays]))


# ------------------------------------------------------------------------------------------------ parsing
@pytest.mark.parametrize("text, expected", [
    ("2026-11-12", date(2026, 11, 12)), ("2026-11-12T08:00:00Z", date(2026, 11, 12)), ("12/11/2026", date(2026, 11, 12)), ("12-11-2026", date(2026, 11, 12)), ("12.11.2026", date(2026, 11, 12)),
    ("12 Nov 2026", date(2026, 11, 12)), ("12 November 2026", date(2026, 11, 12)), ("٢٠٢٦-١١-١٢", date(2026, 11, 12)), (" 2026-11-12 ", date(2026, 11, 12)),
    (None, None), ("", None), ("not a date", None), ("2026-13-45", None), ("31/02/2026", None),     ("12 Foo 2026", None), ("1290-01-01", date(1290, 1, 1)), ("1450-02-30", None),
])
def test_parse_date_reads_gregorian_forms_and_refuses_everything_else(text, expected):
    assert rules.parse_date(text) == expected


# the Umm al-Qura values were taken from the pinned hijridate table (1 Jumada al-Awwal 1448 = 2026-10-12; 20 Jumada al-Awwal 1447 = 2025-11-11)
@pytest.mark.parametrize("text, expected, basis", [
    ("1447-05-20", date(2025, 11, 11), "year_range"),                       # ISO-shaped Hijri: not Gregorian year 1447
    ("1448-05-01", date(2026, 10, 12), "year_range"), ("20/05/1447", date(2025, 11, 11), "year_range"), ("20-05-1447", date(2025, 11, 11), "year_range"),
    ("1447-05-20 AH", date(2025, 11, 11), "marker"), ("1447/05/20 هـ", date(2025, 11, 11), "marker"), ("A.H. 20.05.1447", date(2025, 11, 11), "marker"),
    ("20 Jumada al-Awwal 1447 AH", date(2025, 11, 11), "marker"),          # the WF-4 English column form
    ("20 Jumada al-Awwal 1447", date(2025, 11, 11), "marker"),             # a Hijri month name is a marker by itself
    ("٢٠ جمادى الأولى ١٤٤٧ هـ", date(2025, 11, 11), "marker"),             # the WF-4 Arabic column form with Eastern-Arabic digits
    ("٢٠ جمادى الأولى ١٤٤٧", date(2025, 11, 11), "marker"), ("20 Jumādā al-Ūlā 1447 AH", None, None),
    ("20 Muharram 1448", date(2026, 7, 5), "marker"), ("12 Rajab 1448 AH", date(2026, 12, 21), "marker"), ("12 Sha'ban 1448 AH", date(2027, 1, 20), "marker"),
])
def test_parse_date_converts_a_hijri_date_never_reads_it_as_gregorian(text, expected, basis):
    info = rules.parse_date_info(text)
    if expected is None:                                                    # an unfamiliar spelling is unreadable, not a guess
        assert info is None
        return
    assert info.value == expected and rules.parse_date(text) == expected
    assert info.calendar == "hijri" and info.converted and info.method == "umm_al_qura" and info.basis == basis and info.hijri
    assert "Umm al-Qura" in info.note() and "AH" in info.note()


def test_the_calendar_label_of_the_extraction_decides_and_a_gregorian_shaped_value_stays_gregorian():
    assert rules.parse_date("1447-05-20", "hijri") == date(2025, 11, 11)
    assert rules.parse_date_info("1447-05-20", "hijri").basis == "label"
    assert rules.parse_date("1447-05-20", "gregorian") == date(1447, 5, 20)       # an explicit Gregorian label stops the heuristic
    assert rules.parse_date("2026-11-12", "hijri") == date(2026, 11, 12)          # the normalised Gregorian value of a Hijri original is not converted a second time
    assert rules.parse_date("2026-11-12") == date(2026, 11, 12) and rules.parse_date_info("2026-11-12").calendar == "gregorian" and rules.parse_date_info("2026-11-12").note() == ""


@pytest.mark.parametrize("text", ["1447-06-30", "1447-13-01", "1447-05-00", "31 Muharram 1448 AH", "1450-02-30", "1447-05-20 AH garbage"])
def test_a_hijri_date_that_does_not_exist_is_unreadable_never_adjusted(text):
    assert rules.parse_date(text) is None
    assert rules.parse_date("1447-05-20T08:00:00Z") == date(2025, 11, 11) and rules.parse_date_info("1447-05-20 08:00").converted           # a time of day is ignored


def test_outside_the_umm_al_qura_table_the_documented_tabular_calendar_is_used_and_named():
    info = rules.parse_date_info("1 Muharram 1320 AH")
    assert info.method == "tabular" and info.value == rules._tabular_to_gregorian(1320, 1, 1) and "tabular Islamic calendar" in info.note()
    assert rules.parse_date_info("1500-01-01").method == "umm_al_qura" and rules.parse_date_info("1501-01-01").method == "tabular"
    assert rules.parse_date("1599-12-29") is not None and rules.parse_date("1601-01-01") == date(1601, 1, 1)       # beyond the heuristic range a year is Gregorian again


def test_the_tabular_fallback_agrees_with_the_generator_algorithm_and_stays_within_two_days_of_umm_al_qura():
    for year, month, day in ((1447, 5, 20), (1448, 1, 1), (1449, 12, 29), (1430, 9, 1), (1400, 6, 15)):
        tab, uq = rules._tabular_to_gregorian(year, month, day), rules.hijri_to_gregorian(year, month, day)[0]
        assert abs((tab - uq).days) <= 2
    assert rules._tabular_to_gregorian(1, 1, 1) == date(622, 7, 19)              # 1 Muharram 1 AH of the civil epoch (16 July 622 Julian)
    assert [rules._hijri_month_length(1446, m) for m in (1, 2, 12)] == [30, 29, 29] and rules._hijri_month_length(1445, 12) == 30        # 1445 is a leap year, 1446 is not


def test_without_the_library_the_tabular_calendar_answers(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "hijridate", None)                 # an import of None raises ImportError
    info = rules.parse_date_info("20 Jumada al-Awwal 1447 AH")
    assert info.method == "tabular" and info.value == rules._tabular_to_gregorian(1447, 5, 20)


@pytest.mark.parametrize("text, expected", [
    ("USD 126,000.00", (Decimal("126000.00"), "USD")), ("126.000,00 EUR", (Decimal("126000.00"), "EUR")), ("126000", (Decimal("126000"), None)), ("AED 1,234", (Decimal("1234"), "AED")),
    ("1,5 USD", (Decimal("1.5"), "USD")), ("12 345,67 EUR", (Decimal("12345.67"), "EUR")), ("٣٥٠٠٠ AED", (Decimal("35000"), "AED")), ("no figures USD", (None, "USD")), (None, (None, None)),
    ("", (None, None)),
])
def test_parse_amount_reads_the_number_and_the_currency_apart(text, expected):
    assert rules.parse_amount(text) == expected


# ------------------------------------------------------------------------------------------------ pre-checks
CREDIT = {"expiry_date": "2026-12-15", "latest_shipment_date": "2026-11-30", "presentation_days": 21, "amount": "130000.00", "tolerance_plus_pct": "5", "currency": "USD",
          "field_46a_text": "Full set of transport documents", "field_47a_text": "Partial shipments allowed"}


def field(doc_type: str, field_id: str, value: str) -> dict:
    return {"declared_type": doc_type, "field_id": field_id, "value_text": value}


GOOD_FIELDS = [field("commercial_invoice", "total_amount", "USD 126,000.00"), field("bill_of_lading", "on_board_date", "2026-11-12")]


def prechecks(*, fields=None, credit=None, presented=date(2026, 11, 20), transports=1, holidays=()):
    return {r["check_id"]: r for r in rules.compute_prechecks(calendar=calendar(holidays), presentation_date=presented, credit={**CREDIT, **(credit or {})},
                                                              fields=GOOD_FIELDS if fields is None else fields, transport_documents=transports)}


def test_a_clean_presentation_passes_the_six_prechecks_with_plain_details():
    out = prechecks()
    assert list(out) == ["PC-EXPIRY", "PC-LATEST-SHIPMENT", "PC-PRESENTATION-PERIOD", "PC-AMOUNT-TOLERANCE", "PC-CURRENCY", "PC-PARTIAL-SHIPMENT"]
    assert {r["result"] for r in out.values()} == {"pass"}
    assert "8 calendar days" in out["PC-PRESENTATION-PERIOD"]["detail"]


def test_a_presentation_after_the_expiry_fails_and_a_weekend_expiry_moves_to_the_next_banking_day():
    assert prechecks(presented=date(2026, 12, 16))["PC-EXPIRY"]["result"] == "fail"
    saturday = prechecks(credit={"expiry_date": "2026-12-12"}, presented=date(2026, 12, 14))               # a Saturday expiry: Monday is the effective expiry
    assert saturday["PC-EXPIRY"]["result"] == "pass"
    assert prechecks(credit={"expiry_date": "2026-12-12"}, presented=date(2026, 12, 15))["PC-EXPIRY"]["result"] == "fail"
    assert prechecks(credit={"expiry_date": "2026-12-12"}, presented=date(2026, 12, 14), holidays=("2026-12-14",))["PC-EXPIRY"]["result"] == "pass"   # a holiday on top: Tuesday


def test_a_late_shipment_and_a_late_presentation_are_separate_failures():
    out = prechecks(fields=[field("bill_of_lading", "on_board_date", "2026-12-05"), GOOD_FIELDS[0]], presented=date(2026, 12, 10))
    assert out["PC-LATEST-SHIPMENT"]["result"] == "fail" and out["PC-PRESENTATION-PERIOD"]["result"] == "pass"
    late = prechecks(fields=[field("bill_of_lading", "on_board_date", "2026-10-22"), GOOD_FIELDS[0]])
    assert late["PC-PRESENTATION-PERIOD"]["result"] == "fail" and "29 calendar days" in late["PC-PRESENTATION-PERIOD"]["detail"] and late["PC-LATEST-SHIPMENT"]["result"] == "pass"


def test_no_readable_shipment_date_is_cannot_assess_never_a_guess():
    for fields in ([GOOD_FIELDS[0]], [GOOD_FIELDS[0], field("bill_of_lading", "on_board_date", "20 Foo 1448")], [GOOD_FIELDS[0], field("bill_of_lading", "on_board_date", "1448-05-31 AH")],
                   [GOOD_FIELDS[0], field("bill_of_lading", "on_board_date", "")]):
        out = prechecks(fields=fields)
        assert out["PC-LATEST-SHIPMENT"]["result"] == "cannot_assess" and out["PC-PRESENTATION-PERIOD"]["result"] == "cannot_assess"
    assert prechecks(fields=[GOOD_FIELDS[0]], credit={"latest_shipment_date": None})["PC-LATEST-SHIPMENT"]["result"] == "pass"         # a credit with no latest date has nothing to compare


def test_a_hijri_on_board_date_is_converted_and_the_detail_says_so():
    """WF-4: the extraction's date is Hijri; 1448-05-20 AH is 2026-10-31 (Umm al-Qura), 20 days before the presentation."""
    for text in ("20 Jumada al-Awwal 1448 AH", "٢٠ جمادى الأولى ١٤٤٨ هـ", "1448-05-20", "20/05/1448"):
        out = prechecks(fields=[GOOD_FIELDS[0], field("bill_of_lading", "on_board_date", text)])
        assert out["PC-LATEST-SHIPMENT"]["result"] == "pass" and "2026-10-31" in out["PC-LATEST-SHIPMENT"]["detail"]
        assert "20 calendar days" in out["PC-PRESENTATION-PERIOD"]["detail"] and out["PC-PRESENTATION-PERIOD"]["result"] == "pass"
        for check in ("PC-LATEST-SHIPMENT", "PC-PRESENTATION-PERIOD"):
            assert "converted from the Hijri date 1448-05-20 AH" in out[check]["detail"] and "Umm al-Qura" in out[check]["detail"]       # never silent
        assert "Jumada" not in out["PC-LATEST-SHIPMENT"]["detail"] and "جمادى" not in out["PC-LATEST-SHIPMENT"]["detail"]                      # no document wording is echoed
    late = prechecks(fields=[GOOD_FIELDS[0], field("bill_of_lading", "on_board_date", "1448-07-01")], presented=date(2026, 12, 14))
    assert late["PC-LATEST-SHIPMENT"]["result"] == "fail" and "Hijri date 1448-07-01" in late["PC-LATEST-SHIPMENT"]["detail"]
    assert "Hijri" not in prechecks()["PC-LATEST-SHIPMENT"]["detail"]                                                                  # a Gregorian date carries no note


def test_the_deterministic_conversion_rechecks_the_extractions_own_and_a_person_edit_is_final():
    original = "20 Jumada al-Awwal 1448 AH"
    wrong = {**field("bill_of_lading", "on_board_date", "2026-11-05"), "original_text": original, "review_status": "confirmed"}        # the agent's conversion is five days off
    out = prechecks(fields=[GOOD_FIELDS[0], wrong])
    assert "2026-10-31" in out["PC-LATEST-SHIPMENT"]["detail"] and "differed" in out["PC-LATEST-SHIPMENT"]["detail"]
    agreeing = prechecks(fields=[GOOD_FIELDS[0], {**wrong, "value_text": "2026-10-31"}])
    assert "differed" not in agreeing["PC-LATEST-SHIPMENT"]["detail"]
    edited = prechecks(fields=[GOOD_FIELDS[0], {**wrong, "review_status": "edited"}])
    assert "2026-11-05" in edited["PC-LATEST-SHIPMENT"]["detail"] and "Hijri" not in edited["PC-LATEST-SHIPMENT"]["detail"]          # a reviewer's correction is never overridden
    unreadable = prechecks(fields=[GOOD_FIELDS[0], {**wrong, "value_text": "see original"}])
    assert "2026-10-31" in unreadable["PC-LATEST-SHIPMENT"]["detail"] and "differed" not in unreadable["PC-LATEST-SHIPMENT"]["detail"]


def test_the_latest_shipment_date_of_several_transport_documents_is_the_last_one():
    both = [GOOD_FIELDS[0], field("bill_of_lading", "on_board_date", "2026-11-10"), field("air_waybill", "flight_date", "2026-12-02")]
    assert prechecks(fields=both, transports=2)["PC-LATEST-SHIPMENT"]["result"] == "fail"


def test_the_amount_tolerance_uses_the_plus_tolerance_and_reads_either_number_format():
    assert prechecks(fields=[field("commercial_invoice", "total_amount", "USD 136,500.00"), GOOD_FIELDS[1]])["PC-AMOUNT-TOLERANCE"]["result"] == "pass"        # exactly 130,000 plus 5 percent
    over = prechecks(fields=[field("commercial_invoice", "total_amount", "USD 136.500,01"), GOOD_FIELDS[1]])
    assert over["PC-AMOUNT-TOLERANCE"]["result"] == "fail" and "136,500.00" in over["PC-AMOUNT-TOLERANCE"]["detail"]
    assert prechecks(fields=[GOOD_FIELDS[1]])["PC-AMOUNT-TOLERANCE"]["result"] == "cannot_assess"


def test_a_document_in_another_currency_fails_and_no_currency_cannot_be_assessed():
    assert prechecks(fields=[field("commercial_invoice", "total_amount", "EUR 100,000.00"), GOOD_FIELDS[1]])["PC-CURRENCY"]["result"] == "fail"
    draft = prechecks(fields=[*GOOD_FIELDS, field("draft", "amount_figures", "AED 5,000.00")])
    assert draft["PC-CURRENCY"]["result"] == "fail" and "AED" in draft["PC-CURRENCY"]["detail"]
    assert prechecks(fields=[field("commercial_invoice", "total_amount", "126000"), GOOD_FIELDS[1]])["PC-CURRENCY"]["result"] == "cannot_assess"


def amount_field(value: str, *, original=None, currency=None, doc="commercial_invoice", fid="total_amount", status="confirmed") -> dict:
    """The stored shape of an extracted amount: a bare decimal in ``value_text``, the printed text in ``original_text`` and the ISO code (when the row carries it) in ``currency``."""
    return {**field(doc, fid, value), "original_text": original, "review_status": status, **({"currency": currency} if currency is not None else {})}


def test_the_currency_is_read_from_the_printed_text_when_the_stored_amount_is_a_bare_decimal():
    """Run 20261128T014056Z: ``69000.00`` / ``USD 69,000.00`` made PC-CURRENCY cannot_assess for every presentation."""
    out = prechecks(credit={"amount": "70000.00"}, fields=[amount_field("69000.00", original="USD 69,000.00"), GOOD_FIELDS[1]])
    assert out["PC-CURRENCY"]["result"] == "pass" and out["PC-AMOUNT-TOLERANCE"]["result"] == "pass"
    wrong = prechecks(fields=[amount_field("95000.00", original="EUR 95,000.00"), GOOD_FIELDS[1]])
    assert wrong["PC-CURRENCY"]["result"] == "fail" and "EUR" in wrong["PC-CURRENCY"]["detail"]


def test_the_currency_column_wins_over_the_printed_text_and_a_draft_is_read_the_same_way():
    column = prechecks(fields=[amount_field("126000.00", original="126,000.00", currency="USD"), GOOD_FIELDS[1]])
    assert column["PC-CURRENCY"]["result"] == "pass"
    other = prechecks(fields=[amount_field("126000.00", original="USD 126,000.00", currency="eur"), GOOD_FIELDS[1]])
    assert other["PC-CURRENCY"]["result"] == "fail" and "EUR" in other["PC-CURRENCY"]["detail"]
    draft = prechecks(fields=[*GOOD_FIELDS, amount_field("5000.00", original="AED 5,000.00", doc="draft", fid="amount_figures")])
    assert draft["PC-CURRENCY"]["result"] == "fail" and "AED" in draft["PC-CURRENCY"]["detail"]
    draft_ok = prechecks(fields=[amount_field("126000.00", currency="USD"), GOOD_FIELDS[1], amount_field("126000.00", currency="USD", doc="draft", fid="amount_figures")])
    assert draft_ok["PC-CURRENCY"]["result"] == "pass"


def test_the_currency_stays_cannot_assess_only_when_no_code_can_be_found():
    for original, currency, status in ((None, None, "confirmed"), ("126,000.00", None, "confirmed"), ("126,000.00", "", "confirmed"), ("126,000.00", "US", "confirmed"),
                                       ("USD 126,000.00", None, "edited")):             # an edited value makes the printed text stale: never guessed from it
        out = prechecks(fields=[amount_field("126000.00", original=original, currency=currency, status=status), GOOD_FIELDS[1]])
        assert out["PC-CURRENCY"]["result"] == "cannot_assess", (original, currency, status)
    assert prechecks(fields=[amount_field("126000.00", original="USD 126,000.00", currency="EUR", status="edited"), GOOD_FIELDS[1]])["PC-CURRENCY"]["result"] == "fail"


@pytest.mark.parametrize("conditions, transports, result", [
    ("Partial shipments not allowed", 2, "fail"), ("Partial shipments are prohibited", 2, "fail"), ("PARTIAL SHIPMENT IS NOT PERMITTED", 3, "fail"), ("Partial shipments not allowed", 1, "pass"),
    ("Partial shipments allowed", 2, "pass"), ("", 2, "pass"),
])
def test_partial_shipments_fail_only_when_prohibited_and_more_than_one_transport_document_came(conditions, transports, result):
    assert prechecks(credit={"field_47a_text": conditions}, transports=transports)["PC-PARTIAL-SHIPMENT"]["result"] == result


def test_the_prohibition_may_sit_in_field_46a_too():
    assert prechecks(credit={"field_46a_text": "Partial shipments prohibited", "field_47a_text": None}, transports=2)["PC-PARTIAL-SHIPMENT"]["result"] == "fail"


def test_no_precheck_detail_names_a_screening_or_compliance_matter():
    for r in prechecks(presented=date(2026, 12, 20)).values():
        assert not any(word in r["detail"].lower() for word in ("sanction", "screening", "alert", "hold", "aml"))


# ------------------------------------------------------------------------------------------------ citations
PASSAGES = [{"passage_id": "UCP600-14c", "source": "UCP 600", "clause": "Art. 14(c)"}, {"passage_id": "UCP600-30", "source": "UCP 600", "clause": "Art. 30"}]
D1, D2 = "d1", "d2"
TEXTS = rules.fold_texts([{"document_id": D1, "value_text": "Industrial pumps INV-77", "original_text": None, "translation_text": "مضخات"}],
                         {D1: ["Invoice total USD 126,000.00"], D2: ["Shipped on board 2026-10-22 clean"]})


def f(**kw):
    base = {"finding_id": "F-1", "category": "dates_and_periods", "ucp_citation": {"source": "UCP600", "clause": "Art. 14(c)", "passage_id": "UCP600-14c"}, "isbp_citation": {"passage_id": ""},
            "other_citations": [], "evidence": [{"document_id": D2, "quote": "Shipped on board 2026-10-22"}]}
    base.update(kw)
    return base


def check(*findings):
    return rules.citation_results(list(findings), PASSAGES, TEXTS)


def test_a_finding_with_a_real_citation_and_a_found_quote_is_valid():
    assert check(f()) == [{"finding_id": "F-1", "valid": True, "reasons": []}]


def test_source_and_clause_are_compared_after_folding_but_must_match_the_passage():
    assert check(f(ucp_citation={"source": "UCP 600", "clause": "Art 14 (c)", "passage_id": "UCP600-14c"}))[0]["valid"] is True
    assert check(f(ucp_citation={"source": "ISBP821", "clause": "Art. 14(c)", "passage_id": "UCP600-14c"}))[0]["reasons"] == ["CITATION_MISMATCH:UCP600-14c"]
    assert check(f(ucp_citation={"source": "UCP600", "clause": "Art. 30", "passage_id": "UCP600-14c"}))[0]["reasons"] == ["CITATION_MISMATCH:UCP600-14c"]


def test_an_unknown_or_missing_citation_is_invalid():
    assert check(f(ucp_citation={"source": "UCP600", "clause": "Art. 99", "passage_id": "UCP600-99"}))[0]["reasons"] == ["UNKNOWN_PASSAGE:UCP600-99"]
    assert check(f(ucp_citation={"source": "", "clause": "", "passage_id": ""}))[0]["reasons"] == ["NO_CITATION"]
    assert check(f(ucp_citation=None))[0]["reasons"] == ["NO_CITATION"]


def test_every_citation_counts_including_the_other_ones():
    bad = f(other_citations=[{"source": "UCP600", "clause": "Art. 30", "passage_id": "UCP600-31"}])
    assert check(bad)[0]["reasons"] == ["UNKNOWN_PASSAGE:UCP600-31"]
    assert check(f(other_citations=[{"source": "UCP 600", "clause": "Art. 30", "passage_id": "UCP600-30"}]))[0]["valid"] is True


def test_a_quote_must_be_in_the_cited_document_and_a_finding_needs_evidence_unless_a_document_is_missing():
    assert check(f(evidence=[{"document_id": D1, "quote": "Shipped on board 2026-10-22"}]))[0]["reasons"] == [f"QUOTE_NOT_FOUND:{D1}"]            # real text, wrong document
    assert check(f(evidence=[{"document_id": "unknown", "quote": "x"}]))[0]["reasons"] == ["QUOTE_NOT_FOUND:unknown"]
    assert check(f(evidence=[]))[0]["reasons"] == ["NO_EVIDENCE"]
    assert check(f(evidence=[], category="document_missing"))[0]["valid"] is True
    assert check(f(evidence=[{"document_id": D1, "quote": "invoice   TOTAL usd 126,000.00"}]))[0]["valid"] is True                             # folded: case, spacing, punctuation


def test_a_quote_is_found_in_the_translation():
    assert check(f(evidence=[{"document_id": D1, "quote": "مضخات"}]))[0]["valid"] is True


def test_reasons_are_sorted_deduplicated_and_bounded_and_results_keep_the_order_of_the_findings():
    two = [f(finding_id="F-2", evidence=[]), f(finding_id="F-1", evidence=[{"document_id": "x", "quote": "q"}, {"document_id": "x", "quote": "r"}])]
    out = check(*two)
    assert [r["finding_id"] for r in out] == ["F-2", "F-1"] and out[1]["reasons"] == ["QUOTE_NOT_FOUND:x"]
    long = check(f(ucp_citation={"source": "UCP600", "clause": "x", "passage_id": "P" * 200}))[0]["reasons"][0]
    assert len(long) <= 80


def test_fold_texts_joins_fields_and_layout_per_document_and_layout_strings_walks_the_page():
    assert "industrial pumps inv 77" in TEXTS[D1] and "invoice total usd 126 000 00" in TEXTS[D1] and set(TEXTS) == {D1, D2}
    page = json.dumps({"pages": [{"lines": [{"content": "A line"}, {"words": [{"content": "word"}]}], "text": "page text", "n": 5}]})
    assert rules.layout_strings(page) == ["A line", "word", "page text"]
    assert rules.layout_strings(json.loads(page)) == ["A line", "word", "page text"] and rules.layout_strings("{not json") == [] and rules.layout_strings(b'{"content": "b"}') == ["b"]


# ------------------------------------------------------------------------------------------------ Murabaha sequence
RULES = [
    {"rule_id": "MR-REQUIRED-EVENTS", "version_no": 1, "rule_json": json.dumps({"type": "required", "events": ["PROMISE", "PURCHASE", "POSSESSION", "SALE"]})},
    {"rule_id": "MR-PURCHASE-BEFORE-SALE", "version_no": 2, "rule_json": json.dumps({"type": "before", "first": "PURCHASE", "then": "SALE"})},
    {"rule_id": "MR-POSSESSION-BEFORE-SALE", "version_no": 1, "rule_json": {"type": "before", "first": "POSSESSION", "then": "SALE"}},
]


def events(*pairs):
    return [{"event_type": t, "occurred_at": datetime(2026, 11, d, 8, tzinfo=timezone.utc)} for t, d in pairs]


def test_a_complete_ordered_sequence_passes_and_reports_the_highest_rule_version():
    out = rules.sequence_result(RULES, events(("PROMISE", 1), ("PURCHASE", 2), ("POSSESSION", 3), ("SALE", 4)))
    assert out == {"result": "passed", "rule_set_version": "rules-v2", "rule_ids": []}


def test_a_sale_before_the_possession_fails_and_a_failure_outweighs_a_missing_event():
    out = rules.sequence_result(RULES, events(("PROMISE", 1), ("PURCHASE", 2), ("SALE", 3), ("POSSESSION", 4)))
    assert out["result"] == "failed" and out["rule_ids"] == ["MR-POSSESSION-BEFORE-SALE"]
    missing = rules.sequence_result(RULES, events(("PURCHASE", 5), ("SALE", 3)))                                   # unordered and incomplete: the ordering failure is what is reported
    assert missing["result"] == "failed" and missing["rule_ids"] == ["MR-PURCHASE-BEFORE-SALE"]


def test_a_missing_event_is_incomplete_and_no_event_at_all_is_incomplete_too():
    assert rules.sequence_result(RULES, events(("PROMISE", 1), ("PURCHASE", 2), ("SALE", 3))) == {"result": "incomplete", "rule_set_version": "rules-v2", "rule_ids": ["MR-REQUIRED-EVENTS"]}
    assert rules.sequence_result([RULES[1]], [])["result"] == "incomplete"
    assert rules.sequence_result([], events(("PROMISE", 1))) == {"result": "passed", "rule_set_version": "rules-v0", "rule_ids": []}


def test_the_earliest_occurrence_of_an_event_type_is_the_one_that_counts_and_a_tie_is_not_before():
    repeated = events(("PURCHASE", 9), ("PURCHASE", 2), ("POSSESSION", 3), ("SALE", 5), ("PROMISE", 1))
    assert rules.sequence_result(RULES, repeated)["result"] == "passed"
    tie = events(("PURCHASE", 4), ("SALE", 4), ("POSSESSION", 1), ("PROMISE", 1))
    assert rules.sequence_result(RULES, tie)["rule_ids"] == ["MR-PURCHASE-BEFORE-SALE"]


def test_a_conditional_rule_applies_only_when_its_event_is_present():
    cond = [{"rule_id": "MR-IF-RETURN", "version_no": 3, "rule_json": json.dumps({"type": "before", "first": "SALE", "then": "RETURN", "when_present": "RETURN"})}]
    assert rules.sequence_result(cond, events(("SALE", 1)))["result"] == "passed"
    assert rules.sequence_result(cond, events(("RETURN", 1), ("SALE", 2)))["result"] == "failed"


# ------------------------------------------------------------------------------------------------ filters
@pytest.mark.parametrize("text", [
    "The transaction is Sharia compliant.", "These terms are not Sharia-compliant", "The sale is permissible", "this is haram", "We conclude that the sale is valid.", "In our opinion the contract stands",
    "We recommend approval of the facility", "The memo should be approved", "A fatwa was issued", "approved by the Board", "العقد متوافق مع الشريعة", "هذا حرام", "نخلص إلى أن العقد صحيح",
    # SH-6: giving, issuing or rendering a fatwa is a conclusion, in every grammatical form the memo may use
    "We issue a fatwa that the sale stands.", "This memo constitutes a fatwa.", "The board has been given a fatwa on the sale.", "A fatwa has been issued.", "We hereby declare a binding fatwa.",
    "The HSA rendered the fatwa yesterday.", "Our fatwa is that the sale stands.", "The fatwa was hereby issued.", "FATWA WAS ISSUED",
    # SC-10: a hedge in another sentence, or after the phrase, does not excuse it; a plain statement of permissibility is still a conclusion
    "We note that the goods are permissible.", "It is confirmed that the goods are permissible.", "Classification is complete and the goods are permissible.",
    "Pending items aside. The structure is valid.", "The goods are permissible if the buyer pays.", "Observations:\nThe goods are permissible.", "this is haram",
])
def test_a_memo_that_states_a_conclusion_is_caught_in_english_and_arabic(text):
    assert rules.conclusion_phrase_hit(text) is True
    assert rules.conclusion_phrase_match(text)                                    # and the phrase that matched is available for the correction


@pytest.mark.parametrize("text", [
    "The memo lists three deviations for the board to consider.", "The profit is stated as a fixed amount; see clause 4.", "Fatwa reference HSA-2026-04 is cited.", "Fatwa number 12 applies", "",
    # SH-6: the word alone is not a ruling (observed sentences of run 20261126T150309Z and their relatives)
    "a specific AAOIFI or fatwa passage on this exact wording was not retrieved in the snapshot", "The search did not return a bank fatwa passage for this clause.", "BANK_FATWA FTW-2024-07",
    "The retrieval covers the bank's fatwas and AAOIFI standards.", "Fatwa reference HSA-2026-04 and Fatwa no. 12 are cited.", "This memo does not issue a fatwa.", "No fatwa was issued on this point.",
    "The memo does not constitute a fatwa.", "Fatwas of the bank are listed in the annex.", "The bank has never issued a fatwa on this wording.", "A fatwa was not issued.",
    # SC-10 (run 20261126T150309Z) and SH-6: hedged sentences that say a ruling is NOT there (the goods classification is pending while the Sharia agent runs)
    "Goods classification is pending, so it is not yet confirmed that the goods are permissible under AAOIFI SS 8 and the bank's policy",
    "- Pending confirmation that the goods are permissible (classification outstanding).",
    "Goods classification is pending, so this memo does not state whether the goods are permissible under AAOIFI SS 8.",
    "Final approval should depend on confirmation that all goods are permissible once classification is complete.",
    "Can the board approve once classification confirms that all goods are permissible?", "The board will decide if the goods are permissible.", "It is unknown whether the items are halal.",
    "The sale is subject to confirmation that the goods are valid.", "We cannot determine that the goods are permissible.", "We are unable to confirm that the goods are permissible.",
    "Observations: the goods are pending review.\nThe memo can't state that the goods are permissible.",
])
def test_a_memo_that_only_prepares_the_decision_is_not_a_conclusion(text):
    assert rules.conclusion_phrase_hit(text) is False and rules.conclusion_phrase_match(text) is None


def test_the_matched_phrase_is_the_first_one_the_text_states_and_arabic_phrases_are_returned_as_listed():
    assert rules.conclusion_phrase_match("Observations: a fatwa passage was not retrieved. In our opinion the sale is valid.") == "In our opinion"
    assert rules.conclusion_phrase_match("We issue a fatwa on it.") == "issue a fatwa"
    assert rules.conclusion_phrase_match("هذا حرام") == "حرام"


@pytest.mark.parametrize("text", [
    "Pay to AE070331234567890123456", "Reference 123456789", "Contact someone@example.test", "Call +971 4 123 4567", "Account no. AB123456", "Passport: X1234567", "iban GB29NWBK60161331926819",
])
def test_a_summary_with_customer_data_is_caught(text):
    assert rules.customer_data_hit(text) is True


@pytest.mark.parametrize("text", ["The case is on track.", "Two escalations fired; no breach.", "Case PRS-1 waits at the second approval for 14 hours.", "", None])
def test_a_plain_status_summary_carries_no_customer_data(text):
    assert rules.customer_data_hit(text) is False
