"""Name matcher: documented normalisation, transliteration, skeleton and the score components."""

from __future__ import annotations

import pytest

from sim_screening.names import aligned_similarity, identifier_keys, jaro_winkler, normalise_name, score_pair, skeleton, skeleton_name


def test_jaro_winkler_reference_values():
    assert jaro_winkler("MARTHA", "MARHTA") == pytest.approx(0.9611, abs=1e-4)
    assert jaro_winkler("abc", "abc") == 1.0
    assert jaro_winkler("abc", "xyz") == 0.0
    assert jaro_winkler("", "x") == 0.0


def test_normalisation_drops_legal_forms_particles_accents_and_punctuation():
    assert normalise_name("Qasr Al-Noor Trading FZE") == "qasr noor trading"
    assert normalise_name("  ŞİRKET   Ünal  Ltd. ") == "sirket unal"
    assert normalise_name("Ibn  Sina & Co") == "sina"
    assert normalise_name("") == ""


def test_arabic_script_is_transliterated_and_the_glued_article_is_detached():
    assert normalise_name("الزهراني") == "zhrany"
    assert normalise_name("محمد حسن") == "mhmd hsn"


def test_skeleton_collapses_vowel_and_voicing_variants_of_one_name():
    forms = ["Mohammed", "Muhammad", "Mohamed", "Mehmet", "محمد"]
    assert len({skeleton_name(f) for f in forms}) == 1
    assert skeleton(normalise_name("Mohammed")) == skeleton_name("Mohammed")


def test_arabic_letters_never_form_a_latin_digraph():
    assert skeleton_name("الزهراني") == skeleton_name("Zahrani") == "shrn"


def test_arabic_spelling_matches_the_latin_spelling():
    pair = score_pair("محمد حسن الزهراني", "Mohammed Hassan Al-Zahrani")
    assert pair.score >= 0.95
    assert pair.components["skeleton_jw"] == pytest.approx(0.97, abs=0.001)
    assert pair.query_normalised == "mhmd hsn zhrany"


def test_turkish_spelling_matches_through_the_skeleton_not_the_plain_string():
    pair = score_pair("Mehmet Hasan Zahrani", "Mohammed Hassan Al-Zahrani")
    assert pair.components["token_jw"] < pair.components["skeleton_jw"]
    assert pair.score >= 0.95


def test_word_order_and_legal_form_do_not_change_the_score():
    assert score_pair("Trading Noor Qasr FZCO", "Qasr Noor Trading LLC").components["exact"] == 1.0


def test_unrelated_names_score_low():
    assert score_pair("Baltic Marine Supplies Ltd", "Qasr Al Noor Trading LLC").score < 0.7


def test_subset_of_a_longer_name_is_reported_below_an_exact_match():
    pair = score_pair("Ali Hassan", "Ali Hassan Mahmoud Zahrani")
    assert pair.components["subset"] == 0.88
    assert pair.components["exact"] == 0.0


def test_a_short_skeleton_is_not_trusted():
    assert score_pair("Ali", "Ola").components["skeleton_jw"] is None


def test_identifier_keys_use_the_whole_value_and_the_part_after_the_label():
    assert identifier_keys(["REG: AE-998877", "IMO:9123456", ""]) == {"REGAE998877", "AE998877", "IMO9123456", "9123456"}


def test_unrelated_names_of_similar_length_score_near_zero_not_near_the_review_threshold():
    """Whole-string Jaro-Winkler gave 0.84 for these two (the words 'quality' and 'gold' even share a consonant skeleton); the aligned score counts only words that match."""
    pair = score_pair("Alpine Quality Surveyors Ltd", "Sahrawi Gold Refining LLC")
    assert pair.score < 0.3
    assert score_pair("Falcon Ridge Trading LLC", "Sahrawi Gold Refining LLC").score < 0.3


def test_aligned_similarity_pairs_words_one_to_one_and_ignores_word_order():
    assert aligned_similarity(["alpha", "beta"], ["beta", "alpha"]) == 1.0
    assert aligned_similarity(["alpha", "beta"], ["alpha"]) == pytest.approx(5 / 9, abs=1e-6)      # an unmatched word lowers the score by its share of the longer name
    assert aligned_similarity(["alpha"], ["omega"]) == 0.0                                          # below TOKEN_FLOOR: a different word, however similar in length
    assert aligned_similarity(["trading"], ["tradin"]) > 0.85 and aligned_similarity([], ["x"]) == 0.0


def test_dotted_legal_form_abbreviations_are_joined_before_the_legal_forms_are_dropped():
    assert normalise_name("Al-Nahrayn Maritime Trading F.Z.E.") == "nahrayn maritime trading"
    assert normalise_name("Falcon L.L.C") == "falcon"
    assert normalise_name("X.Y. Trading") == "xy trading"          # not a legal form: joined, kept
    assert normalise_name("Kadir Hasan Ticaret Ltd Sti") == "kadir hasan ticaret"
