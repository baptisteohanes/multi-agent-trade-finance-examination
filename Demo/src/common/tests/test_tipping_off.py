"""Tipping-off filter and the neutral RM status (interfaces section 6.4)."""

from __future__ import annotations

import json

import pytest

from tfdemo_common.tipping_off import (
    NEUTRAL_STATUS, NEUTRAL_TEXT, TippingOffError, assert_clean, build_notice, contains_restricted, find_terms, is_restricted_audience, neutral_status,
    normalise, rm_projection, scrub_text, scrub_value,
)

ALL_STATES = ("RECEIVED", "EXTRACTED", "UNDER_EXAMINATION", "AWAITING_DECISIONS", "AWAITING_HSA_RULING", "CLEARED", "RELEASED", "REFUSED", "CLOSED_NO_RELEASE", "SEALED")


# ------------------------------------------------------------------ neutral status
@pytest.mark.parametrize(
    "state, expected",
    [
        ("RECEIVED", "In review"), ("EXTRACTED", "In review"), ("UNDER_EXAMINATION", "In review"), ("AWAITING_DECISIONS", "In review"),
        ("AWAITING_HSA_RULING", "In review"), ("CLEARED", "In review"), ("RELEASED", "Settled"), ("REFUSED", "Discrepancies notified"),
        ("CLOSED_NO_RELEASE", "Closed"), ("SEALED", "Closed"),
    ],
)
def test_neutral_status_table(state, expected):
    assert neutral_status(state) == expected


@pytest.mark.parametrize("overlay", ["hold", "stopped", "manual_queue"])
@pytest.mark.parametrize("state", ALL_STATES)
def test_any_overlay_shows_in_review(state, overlay):
    assert neutral_status(state, **{overlay: True}) == "In review"


def test_unknown_state_fails_closed_to_in_review():
    assert neutral_status("SOMETHING_NEW") == "In review"


def test_rm_projection_exposes_only_reference_and_neutral_status():
    view = rm_projection("TF-1", "UNDER_EXAMINATION", hold=True)
    assert view == {"presentation_ref": "TF-1", "status": "In review"}
    for state in ALL_STATES:
        text = json.dumps(rm_projection("TF-1", state, hold=True, stopped=True))
        assert not find_terms(text, strict_gates=True)
    assert set(NEUTRAL_STATUS.values()) == {"In review", "Settled", "Discrepancies notified", "Closed"}


def test_restricted_audience():
    assert is_restricted_audience(["RelationshipManager"]) and not is_restricted_audience(["Examiner", "Compliance.Officer"])


# ------------------------------------------------------------------ English
@pytest.mark.parametrize(
    "text",
    [
        "The beneficiary is under sanctions review", "OFAC hit on the applicant", "Sanctioned vessel", "screening completed", "watch list entry",
        "Blacklist match", "payment is on hold", "funds were held pending review", "account frozen", "freezing order", "blocked payment",
        "AML alert raised", "anti-money laundering check", "money laundering suspicion", "Suspicious activity report filed", "TBML flag",
        "trade-based layering", "dual-use goods", "country risk tier 4", "enhanced due diligence", "EDD required", "potential match found", "false positive",
        "Referred to Compliance", "compliance officer review", "under investigation", "EOCN notified", "tipping off risk",
    ],
)
def test_english_terms_are_detected(text):
    assert contains_restricted(text), text


@pytest.mark.parametrize("text", ["SANCTIONS", "Sanction", "sAnCtIoNs"])
def test_case_is_ignored(text):
    assert find_terms(text) == {"sanctions"}


# ------------------------------------------------------------------ Arabic and French
@pytest.mark.parametrize(
    "text",
    [
        "العقوبات", "قائمة العقوبات الدولية", "تجميد الأموال", "حجز على الحساب", "غسل الأموال", "غسيل الأموال", "اشتباه في العملية", "إحالة إلى الامتثال",
        "قسم الامتثال", "القائمة السوداء", "تطابق محتمل", "تحقيق جار", "ارهاب", "عُقُوبَات",           # last one carries diacritics
        "عقـــوبات",                                                                                       # tatweel stretching
        "تَجْمِيد", "أحتجاز",
    ],
)
def test_arabic_terms_are_detected(text):
    assert contains_restricted(text), text


@pytest.mark.parametrize(
    "text",
    ["sanctions économiques", "criblage des noms", "blanchiment d'argent", "soupçon de fraude", "service de conformité", "gel des avoirs", "liste de surveillance", "enquête en cours", "dossier gelé"],
)
def test_french_terms_are_detected_with_accents(text):
    assert contains_restricted(text), text


# ------------------------------------------------------------------ evasion tricks
@pytest.mark.parametrize(
    "text",
    [
        "s\u200ba\u200bnctions",                  # zero-width spaces
        "ｓａｎｃｔｉｏｎｓ",                          # full-width forms
        "s.a.n.c.t.i.o.n.s", "s a n c t i o n s", "s-a-n-c-t-i-o-n", "c o m p l i a n c e",
        "sаnctions",                              # Cyrillic a
        "sanctiоns",                              # Cyrillic o
        "ѕcreening",                              # Cyrillic s
        "sánctions", "compliancé",                # accents
        "a\u00admlaundering",                      # soft hyphen
        "WATCH-LIST", "wátch list",
    ],
)
def test_obfuscated_terms_are_detected(text):
    assert contains_restricted(text), repr(text)


def test_normalisation_is_idempotent_and_collapses_whitespace():
    assert normalise("  Ｓanctions \n\t list ") == "sanctions list"
    assert normalise(normalise("عُقُوبَات  ")) == normalise("عُقُوبَات  ")


# ------------------------------------------------------------------ clean text stays clean
@pytest.mark.parametrize(
    "text",
    [
        "Case TF-2026-0001 needs your decision by 2026-11-27T17:00+04:00", "The invoice total matches the credit amount", "Goods: 200 cartons of olive oil",
        "Presentation received and under review", "Discrepancies notified", "Settled", "household goods", "withhold tax", "Handhold training",
        "the credit expires on 30 November", "منتجات غذائية", "شحنة زيت الزيتون",
    ],
)
def test_clean_text_passes(text):
    assert find_terms(text, strict_gates=True) == frozenset()
    assert assert_clean(text) == text


def test_gate_indicators_only_matter_for_the_rm_audience():
    assert find_terms("Decision G3 is due") == frozenset()
    assert find_terms("Decision G3 is due", strict_gates=True) == {"gate"}
    assert find_terms("HSA ruling pending", strict_gates=True) == {"gate"}
    assert find_terms("the gate is open", strict_gates=True) == {"gate"}


def test_findings_never_echo_the_matched_text():
    with pytest.raises(TippingOffError) as info:
        assert_clean("hold on the account of Example Trading LLC")
    assert "Example" not in str(info.value) and info.value.categories == ("hold",)


# ------------------------------------------------------------------ scrubbing for the RM audience
def test_scrub_text_replaces_the_whole_string():
    assert scrub_text("payment on hold for Example Trading LLC") == NEUTRAL_TEXT
    assert scrub_text("Settled") == "Settled"
    assert scrub_text("Gate G3 open") == NEUTRAL_TEXT


def test_scrub_value_drops_restricted_keys_and_replaces_restricted_strings():
    data = {
        "presentation_ref": "TF-1", "status": "In review", "hold_status": "open", "screening": {"result": "clear"},
        "notes": ["fine", "AML alert 7", {"compliance_flag": True, "amount": 10}], "count": 3,
    }
    out = scrub_value(data)
    assert out == {"presentation_ref": "TF-1", "status": "In review", "notes": ["fine", NEUTRAL_TEXT, {"amount": 10}], "count": 3}
    assert data["hold_status"] == "open"                                        # input untouched


# ------------------------------------------------------------------ notices: reference, gate, deadline, link only
def test_notice_body_is_reference_gate_deadline_and_link():
    n = build_notice("TF-2026-0001", "G3", "2026-11-27T17:00:00+04:00", "https://wb.example.test/cases/TF-2026-0001")
    assert n["subject"] == "Action needed: case TF-2026-0001"
    assert n["body"] == "Case TF-2026-0001: decision G3 is due by 2026-11-27T17:00:00+04:00. Open it in the workbench: https://wb.example.test/cases/TF-2026-0001"
    assert not find_terms(n["subject"] + n["body"])


@pytest.mark.parametrize(
    "args",
    [
        ("bad ref!", "G1", "2026-11-27", "/cases/1"),
        ("TF-1", "G9", "2026-11-27", "/cases/1"),
        ("TF-1", "G1", "tomorrow morning, sanctions deadline", "/cases/1"),
        ("TF-1", "G1", "2026-11-27", "javascript:alert(1)"),
        ("TF-1", "G1", "2026-11-27", "http://plain.example.test/x"),
    ],
)
def test_notice_rejects_malformed_fields(args):
    with pytest.raises(ValueError):
        build_notice(*args)


def test_notice_refuses_a_link_that_carries_a_restricted_term():
    with pytest.raises(TippingOffError):
        build_notice("TF-1", "G3", "2026-11-27", "https://wb.example.test/sanctions/hold/TF-1")
