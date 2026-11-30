"""The charges clause (MT700 field 71D) -> ``charge_bearer`` rule, against the shared vectors of the dataset (the oracle is tested against the same file)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tfdemo_common import charges

VECTORS = Path(__file__).resolve().parents[3] / "data" / "dataset" / "reference" / "charge_clauses.json"
ROWS = json.loads(VECTORS.read_text(encoding="utf-8"))["rows"]


@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_every_shared_vector_maps_to_its_bearer_and_basis(row):
    got = charges.charge_bearer_for_clause(row["clause"])
    assert (got.bearer, got.basis) == (row["bearer"], row["basis"])


def test_the_vectors_cover_every_bearer_the_silent_default_and_an_unmappable_clause():
    assert {r["bearer"] for r in ROWS} == {"SHAR", "CRED", "DEBT", None}
    assert {r["basis"] for r in ROWS} >= {"split", "beneficiary_account", "applicant_account", "absent_default", "contradictory", "unmappable"}
    assert json.loads(VECTORS.read_text(encoding="utf-8"))["default_when_absent"] == charges.DEFAULT_BEARER == "SHAR"


def test_a_missing_clause_is_the_stated_default_not_an_ambiguity():
    for silent in (None, "", "  \n "):
        got = charges.charge_bearer_for_clause(silent)
        assert got.bearer == "SHAR" and got.mappable and got.defaulted


def test_an_unmappable_clause_is_not_defaulted_it_needs_a_person():
    got = charges.charge_bearer_for_clause("ALL CHARGES ARE FOR THE APPLICANT'S ACCOUNT EXCEPT THE BENEFICIARY'S BANK CHARGES")
    assert got.bearer is None and not got.mappable and not got.defaulted


def test_only_the_three_iso_codes_are_ever_returned():
    assert {charges.charge_bearer_for_clause(r["clause"]).bearer for r in ROWS} <= {*charges.BEARERS, None}


def test_the_normaliser_folds_case_apostrophes_spaces_and_the_final_stop():
    assert charges.normalise_clause("  All  charges\nare for the beneficiary\u2019s account. ") == "ALL CHARGES ARE FOR THE BENEFICIARY'S ACCOUNT"
    assert charges.normalise_clause(None) == ""
