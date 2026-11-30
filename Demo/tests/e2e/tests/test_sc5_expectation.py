"""SC-5 (gpt6sol-enh-platform-dev): the runtime expectation of the base pack asks for what the base pack triggers, and only that.

The pack is coffee at USD 6.60 per kg against a reference of 4.80 (band 25 percent): ``TB-PRICE-BAND`` and nothing else. ``TB-TRANSHIP-HR`` and ``TB-VAGUE-GOODS`` belong to the ``tranship`` and
``vague`` variants (not part of the base run); expecting them on the base pack failed the check whatever the agent did (diagnosis ``cs22-demo-gpt6sol-besteffort-diagnosis.md``)."""

from __future__ import annotations

from tfe2e.scenarios import load_scenarios


def test_the_base_pack_expects_only_the_price_band_the_oracle_computes():
    (sc5,) = load_scenarios(ids=["SC-5"])
    oracle_flags = set(sc5.oracle["screening"]["tbml_flags"])
    assert oracle_flags == {"TB-PRICE-BAND"}
    assert sc5.runtime["tbml_result"] == {"TB-PRICE-BAND": "flag"}
    assert set(sc5.runtime["tbml_result"]) == oracle_flags                      # every runtime flag is one the oracle computes for this pack
    assert sc5.runtime["edd_routing_considered"] is True                       # a TBML flag alone counts for that check


def test_the_variants_keep_their_own_flags():
    (sc5,) = load_scenarios(ids=["SC-5"])
    assert sc5.variants["tranship"]["expected"]["verified_by_oracle"]["screening"]["tbml_flags"] == ["TB-TRANSHIP-HR"]
    assert sc5.variants["vague"]["expected"]["verified_by_oracle"]["screening"]["tbml_flags"] == ["TB-VAGUE-GOODS"]
