"""The notify party of the bill of lading: field 46A states it (``credit.bl_notify``), the oracle checks the B/L against it, and ``verify`` refuses a scenario that changes the B/L without saying so."""

from __future__ import annotations

import copy

import pytest

from conftest import RUN_DATE, expected_for
from tfdemo_dataset import oracle, packs, verify
from tfdemo_dataset.deal import _bl_notify, deep_merge, resolve

BL_APPLICANT = "FULL SET 3/3 CLEAN SHIPPED ON BOARD BILLS OF LADING TO ORDER OF AL MAJLIS GULF BANK PJSC NOTIFY APPLICANT"
ART_14D = {"category": "data_conflict_with_credit", "clauses": ["UCP 600 Art. 14(d)"], "documents": ["bill_of_lading"], "severity": "material"}


def _examine(res, docs, lc, cal, fx):
    return oracle.examine(lc, [f.declared_type for f in res.files], docs, res.resolved.presentation_date, cal, fx)


def test_default_46a_text_is_unchanged_for_credits_that_do_not_override_it(built):
    third_party = {"SC-1", "SC-10", "SC-2", "SC-2~arabic", "SC-2~urdu"}
    with_bl = 0
    for pid, pack in built.items():
        res = pack.resolved
        text = res.lc_master["field_46a_text"]
        assert "{" not in text, pid
        if pid in third_party:
            continue
        assert res.credit["bl_notify"] == "APPLICANT", pid
        if "BILLS OF LADING" in text:
            with_bl += 1
            assert f"+{BL_APPLICANT} +" in text, pid
    assert with_bl >= 30


@pytest.mark.parametrize("raw, want", [(None, "APPLICANT"), ("", "APPLICANT"), ("  ", "APPLICANT"), ("applicant", "APPLICANT"), (" APPLICANT ", "APPLICANT"),
                                       (" Al-Nahrayn Maritime Trading F.Z.E. ", "Al-Nahrayn Maritime Trading F.Z.E.")])
def test_bl_notify_defaults_to_applicant_and_keeps_a_party_name_exactly(raw, want):
    assert _bl_notify(raw) == want


@pytest.mark.parametrize("pid", ["SC-1", "SC-10", "SC-2", "SC-2~arabic", "SC-2~urdu"])
def test_bl_notify_naming_the_third_party_the_bl_shows_gives_no_finding(built, scenarios, cal, fx, pid):
    pack = built[pid]
    docs = verify.parse_pack(pack)
    shown = docs["bill_of_lading"].get("notify_party")
    assert pack.resolved.credit["bl_notify"] == shown != pack.resolved.lc_master["applicant_name"]
    assert f"BILLS OF LADING TO ORDER OF AL MAJLIS GULF BANK PJSC NOTIFY {shown} +" in pack.resolved.lc_master["field_46a_text"]
    assert oracle.credit_view(pack.resolved.lc_master)["bl_notify"] == shown                    # the oracle reads it from the 46A text
    actual = verify.evaluate(pack, cal, fx)
    assert actual["documentary_findings"] == [] and actual["notify_conflicts"] == []
    assert verify.compare(expected_for(scenarios, pid), actual) == []
    assert actual["screening"]["overall_outcome"] == "potential_match"                       # the screening hit on the notify party is preserved


def test_notify_party_that_is_not_the_one_the_credit_requires_is_a_material_finding(built, cal, fx):
    """The defect of SC-1: a B/L naming a third party against a credit that says NOTIFY APPLICANT (UCP 600 Art. 14(d))."""
    pack = built["SC-1"]
    docs = verify.parse_pack(pack)
    old_credit = dict(pack.resolved.lc_master, field_46a_text=pack.resolved.lc_master["field_46a_text"].replace(
        f"NOTIFY {pack.resolved.credit['bl_notify']} +", "NOTIFY APPLICANT +"))
    assert BL_APPLICANT in old_credit["field_46a_text"]
    found = _examine(pack, docs, old_credit, cal, fx)
    conflicts = [f for f in found if f.category == "data_conflict_with_credit"]
    assert [(f.clauses, f.documents, f.severity) for f in conflicts] == [(("UCP 600 Art. 14(d)",), ("bill_of_lading",), "material")]
    assert oracle.notify_mismatch(oracle.credit_view(old_credit), docs["bill_of_lading"])


def test_notify_party_naming_another_third_party_than_the_credit_is_a_finding(built, cal, fx):
    pack = built["SC-1"]
    docs = verify.parse_pack(pack)
    lc = dict(pack.resolved.lc_master, field_46a_text=pack.resolved.lc_master["field_46a_text"].replace("NOTIFY Al-Nahrayn Maritime Trading F.Z.E. +", "NOTIFY Falcon Ridge Logistics LLC +"))
    assert [f.category for f in _examine(pack, docs, lc, cal, fx)] == ["data_conflict_with_credit"]


def test_notify_applicant_matches_a_bl_that_names_the_applicant_and_other_credits_are_untouched(built, cal, fx):
    pack = built["HP-1"]
    docs = verify.parse_pack(pack)
    assert docs["bill_of_lading"].get("notify_party") == pack.resolved.lc_master["applicant_name"]
    assert oracle.credit_view(pack.resolved.lc_master)["bl_notify"] == "APPLICANT"
    assert not oracle.notify_mismatch(oracle.credit_view(pack.resolved.lc_master), docs["bill_of_lading"])
    assert _examine(pack, docs, pack.resolved.lc_master, cal, fx) == []
    for pid, p in built.items():                                    # no pack of the catalogue has a notify conflict
        assert verify.evaluate(p, cal, fx)["notify_conflicts"] == [], pid


def test_credit_without_a_46a_notify_clause_is_not_checked(built):
    pack = built["HP-1"]
    docs = verify.parse_pack(pack)
    lc = dict(pack.resolved.lc_master, field_46a_text=pack.resolved.lc_master["field_46a_text"].replace(" NOTIFY APPLICANT", ""))
    assert oracle.credit_view(lc)["bl_notify"] is None
    assert not oracle.notify_mismatch(oracle.credit_view(lc), docs["bill_of_lading"])


def test_verify_guard_catches_a_scenario_that_changes_the_notify_party_without_bl_notify(scenarios, cal, fx):
    sc = copy.deepcopy(scenarios["SC-1"])
    del sc["credit"]["bl_notify"]                                     # what SC-1 looked like before: B/L names a third party, the credit says NOTIFY APPLICANT
    res = resolve(sc, RUN_DATE, cal, fx, int(sc["seq"]))
    assert res.credit["bl_notify"] == "APPLICANT" and "NOTIFY APPLICANT" in res.lc_master["field_46a_text"]
    pack = packs.build_pack(res)
    actual = verify.evaluate(pack, cal, fx)
    assert actual["notify_conflicts"] == ["bill_of_lading"]
    assert [f for f in actual["documentary_findings"] if f["category"] == "data_conflict_with_credit"] == [ART_14D]
    problems = verify.compare(sc["expected"]["verified_by_oracle"], actual)
    assert any("credit.bl_notify" in p for p in problems), problems
    assert any("documentary findings differ" in p for p in problems), problems
    # a scenario may expect the conflict on purpose: the guard then stays quiet about it
    exp = deep_merge(sc["expected"]["verified_by_oracle"], {})
    exp["documentary_findings"] = [{"id": "F-X", "category": "data_conflict_with_credit", "clauses": ["UCP 600 Art. 14(d)"], "documents": ["bill_of_lading"], "severity": "material"}]
    assert verify.compare(exp, actual) == []


def test_every_scenario_that_changes_the_bl_notify_party_sets_bl_notify(scenarios):
    """Static guard on the definitions: the credit must name the notify party the B/L shows, in the scenario and in each variant."""
    def overrides(sc):
        return ((sc.get("documents") or {}).get("patch") or {}).get("bill_of_lading", {}).get("overrides", {}).get("notify_party")

    checked = []
    for sid, sc in scenarios.items():
        for variant in [None, *(sc.get("variants") or {})]:
            eff = deep_merge(sc, sc["variants"][variant]) if variant else sc
            shown = overrides(eff)
            if shown is not None:
                checked.append((sid, variant))
                assert _bl_notify(eff["credit"].get("bl_notify")) == shown.strip(), f"{sid}{'~' + variant if variant else ''}: set credit.bl_notify to {shown!r}"
    assert {s for s, _ in checked} == {"SC-1", "SC-10", "SC-2"}
