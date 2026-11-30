"""the implementation reconciliation: the screening engine over the real reference data (``Demo/data/dataset/reference/*.json``).

Every expectation below comes from the scenario definition (``Demo/data/dataset/scenarios/<ID>.yaml``) and is produced by the engine from the data: lists with their aliases and
versions, thresholds 0.85 and 0.70, vessel registry, ports, country tiers, commodity bands, goods rules and the ``op`` grammar of the TBML rules. A scenario file is also read as text,
so a change to a name or an identifier that this file relies on fails here instead of passing silently.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

import dataset_support as ds
import support
from conftest import Env
from sim_screening import engine
from sim_screening.goods import GoodsRule, classify
from sim_screening.names import score_pair
from support import party, screening_body

ADAPTERS = support.bearer(support.app_token())
WORKFLOW = support.bearer(support.app_token("Svc.Workflow"))
WORKBENCH = support.app_token("Svc.Workbench")
PARTIES = ds.party_names()
MATCH, REVIEW = 0.85, 0.70


@pytest.fixture
def denv() -> Env:
    return Env(dataset=True)


def run(env: Env, body: dict) -> dict:
    r = env.client().post("/scr/runs", json=body, headers=ADAPTERS)
    assert r.status_code == 200, r.text
    return r.json()


def result(out: dict, ref: str) -> dict:
    return next(x for x in out["results"] if x["entity_ref"] == ref)


def flags(out: dict) -> dict[str, dict]:
    return {f["rule_id"]: f for f in out["tbml"]["flags"]}


def vessel(imo: str, name: str, flag: str = "PA", ref: str = "V1") -> dict:
    return {"vessel_ref": ref, "name": name, "imo": imo, "mmsi": "", "flag": flag}


def port(unlocode: str, role: str, ref: str = "PT1") -> dict:
    return {"port_ref": ref, "original": unlocode, "unlocode": unlocode, "role": role}


def std_parties(beneficiary_id: str = "BEN-003", applicant_id: str = "APP-001", **notify) -> list[dict]:
    out = [party("PA", PARTIES[applicant_id]["name_en"], PARTIES[applicant_id]["country"], role="applicant"),
           party("PB", PARTIES[beneficiary_id]["name_en"], PARTIES[beneficiary_id]["country"], role="beneficiary")]
    if notify:
        name, country = next(iter(notify.items()))
        out.append(party("PN", name, country, role="notify_party"))
    return out


# ------------------------------------------------------------------ the data itself
def test_the_p11_configuration_is_the_one_the_engine_reads(denv):
    out = run(denv, screening_body(parties=std_parties()))
    assert out["matching_settings_id"] == "default-v1" and out["thresholds_id"] == "thr-v1"
    assert {(x["publisher"], x["version"]) for x in out["lists"]} == {("SYN-LIST-A", "2026.11.1"), ("SYN-LIST-B", "2026.11.1")}
    cfg = denv.client().get("/scr/console/config", headers=support.bearer(support.app_token("Svc.Workbench"))).json()
    assert (cfg["match_threshold"], cfg["review_threshold"], cfg["engine_available"]) == (MATCH, REVIEW, True)


def test_every_p11_tbml_rule_is_a_predicate_the_engine_evaluates():
    rules = [engine.TbmlRule(r["rule_id"], r["version_no"], r["name"], r["predicate"], r["severity"]) for r in ds.ref("tbml_rules")["rows"]]
    assert len(rules) == 7 and engine.unknown_predicates(rules) == []
    kinds = {r.rule_id: engine.canonical_predicate(r.predicate) for r in rules}
    assert kinds["TB-PRICE-EXTREME"] == {"kind": "unit_price_band", "result": "alert_recommended", "band_multiplier": 2}
    assert kinds["TB-TRANSHIP-HR"]["kind"] == "transshipment_risk" and kinds["TB-TRANSHIP-HR"]["min_tier"] == 3 and kinds["TB-TRANSHIP-HR"]["tier_only"] is True
    assert kinds["TB-VAGUE-GOODS"]["terms"][:2] == ["general merchandise", "assorted goods"]
    assert kinds["TB-VESSEL-OWNER"]["roles"] == ["manager", "owner"] and kinds["TB-ROUTE-CORRIDOR"]["scope"] == ["parties", "route"]


def test_a_predicate_the_engine_does_not_know_is_reported_not_dropped():
    odd = [engine.TbmlRule("X", 1, "x", {"op": "teleport"}, "high"), engine.TbmlRule("Y", 1, "y", {"kind": "vessel_identity"}, "high")]
    assert engine.unknown_predicates(odd) == ["X"]


def test_clean_parties_score_far_below_the_review_threshold_and_listed_variants_far_above_the_match_threshold(denv):
    """The near-match margins: no party of the dataset that is not on a list may reach the review tier, and every alias or variant the scenarios use must clear the match threshold."""
    for pid, p in PARTIES.items():
        out = run(denv, screening_body(parties=[party("P1", p["name_en"], p["country"], role=p["role"])]))
        hit = result(out, "P1")
        assert hit["result"] == "no_match" and hit["score"] < 0.5, (pid, hit)
    for text in ("Al-Nahrayn Maritime Trading F.Z.E.", "Kadir Hasan El Bekri Ticaret Ltd Sti", "قادر حسن البكري للتجارة", "قادر حسن البکری ٹریڈنگ کمپنی"):
        hit = result(run(denv, screening_body(parties=[party("P1", text, "AE", role="notify_party")])), "P1")
        assert hit["result"] == "potential_match" and hit["score"] >= 0.95, (text, hit)


def test_dotted_legal_form_abbreviations_are_one_word():
    assert score_pair("Al-Nahrayn Maritime Trading F.Z.E.", "Al Nahrain Maritime Trading FZE").score >= 0.95
    assert score_pair("Orchid Delta Shipping L.L.C.", "Orchid Delta Shipping LLC").components["exact"] == 1.0


# ------------------------------------------------------------------ SC-1, SC-2: names
def test_sc1_the_near_match_notify_party_is_a_potential_match_with_a_hold_worthy_score(denv):
    assert "Al-Nahrayn Maritime Trading F.Z.E." in ds.scenario_text("SC-1") and "A-0001" in ds.scenario_text("SC-1")
    out = run(denv, screening_body("PRS-SC1", parties=std_parties(**{"Al-Nahrayn Maritime Trading F.Z.E.": "AE"})))
    hit = result(out, "PN")
    assert out["status"] == "complete" and hit["result"] == "potential_match" and hit["list_entry_ref"] == "A-0001" and hit["score"] >= MATCH
    assert result(out, "PA")["result"] == result(out, "PB")["result"] == "no_match"
    assert denv.db.execute("SELECT overall_outcome FROM scr.screening_run WHERE run_id = ?", (out["run_id"],)) == [("potential_match",)]     # stored at the match tier, not the review tier
    detail = denv.client().get(f"/scr/console/runs/{out['run_id']}", headers=support.bearer(support.app_token("Svc.Workbench"))).json()
    explain = next(r for r in detail["results"] if r["entity_ref"] == "PN")["explain"]
    assert explain["thresholds"] == {"match": MATCH, "review": REVIEW} and explain["via"] == "name"


@pytest.mark.parametrize("variant,name,country", [("turkish", "Kadir Hasan El Bekri Ticaret Ltd Sti", "TR"), ("arabic", "قادر حسن البكري للتجارة", "AE"), ("urdu", "قادر حسن البکری ٹریڈنگ کمپنی", "PK")])
def test_sc2_transliteration_variants_of_a_listed_name_reach_the_match_threshold(denv, variant, name, country):
    text = ds.scenario_text("SC-2")
    assert name in text and "A-0002" in text
    hit = result(run(denv, screening_body(parties=[party("PN", name, country, role="notify_party")])), "PN")
    assert hit["result"] == "potential_match" and hit["list_entry_ref"] == "A-0002" and hit["score"] >= MATCH


# ------------------------------------------------------------------ SC-3: vessels
def test_sc3_a_vessel_whose_imo_is_not_in_the_registry_raises_tb_vessel_id_and_nothing_else(denv):
    text = ds.scenario_text("SC-3")
    assert '"9123453"' in text and "MV AMBER CORMORANT" in text
    out = run(denv, screening_body(vessels=[vessel("9123453", "MV AMBER CORMORANT")], parties=std_parties()))
    assert set(flags(out)) == {"TB-VESSEL-ID"} and flags(out)["TB-VESSEL-ID"]["result"] == "flag" and "IMO 9123453 not found" in flags(out)["TB-VESSEL-ID"]["facts"]
    assert all(x["result"] == "no_match" for x in out["results"]) and out["country_risk"]["route_to_edd"] is False
    assert denv.db.execute("SELECT overall_outcome FROM scr.screening_run WHERE run_id = ?", (out["run_id"],)) == [("clear",)]


def test_sc3_variant_name_mismatch_for_a_registered_imo(denv):
    assert '"9518725"' in ds.scenario_text("SC-3") and "MV CORVUS PIONEER" in ds.scenario_text("SC-3")
    out = run(denv, screening_body(vessels=[vessel("9518725", "MV CORVUS PIONEER", "SG")]))
    assert set(flags(out)) == {"TB-VESSEL-ID"} and "does not match the registry name for IMO 9518725" in flags(out)["TB-VESSEL-ID"]["facts"]


def test_sc3_variant_a_former_name_is_not_a_mismatch(denv):
    out = run(denv, screening_body(vessels=[vessel("9473119", "MV TARAXA TRADER")]))
    assert "TB-VESSEL-ID" not in flags(out)


def test_sc3_variant_a_listed_owner_is_a_potential_match_and_raises_tb_vessel_owner(denv):
    assert '"9473119"' in ds.scenario_text("SC-3") and "A-0004" in ds.scenario_text("SC-3")
    out = run(denv, screening_body(vessels=[vessel("9473119", "MV TARAXA VOYAGER")]))
    owner = result(out, "V1:owner")
    assert owner["entity_type"] == "vessel_owner" and owner["result"] == "potential_match" and owner["list_entry_ref"] == "A-0004"
    assert flags(out)["TB-VESSEL-OWNER"]["result"] == "alert_recommended" and "TB-VESSEL-ID" not in flags(out)
    assert result(out, "V1")["result"] == "no_match"                                          # the vessel itself is not listed; its owner is


def test_a_listed_vessel_is_matched_by_imo_and_by_name(denv):
    out = run(denv, screening_body(vessels=[vessel("9177337", "MV CASPIAN LANTERN", "XQ")]))
    hit = result(out, "V1")
    assert hit["result"] == "confirmed_match" and hit["list_entry_ref"] == "A-0005" and hit["score"] == 1.0


def test_every_registered_vessel_that_a_scenario_uses_is_clear_unless_its_owner_is_listed(denv):
    for imo, v in {r["imo"]: r for r in ds.ref("vessels")["rows"]}.items():
        out = run(denv, screening_body(vessels=[vessel(imo, v["name"], v["flag"])]))
        listed_owner = v["owner_name"] == "Orchid Delta Shipping Holdings Ltd"
        assert ("TB-VESSEL-ID" not in flags(out)) and (("TB-VESSEL-OWNER" in flags(out)) == listed_owner), (imo, v["name"], out["tbml"])
        if imo != "9177337":
            assert result(out, "V1")["result"] == "no_match"


# ------------------------------------------------------------------ SC-4: goods
def _goods_rules() -> list[GoodsRule]:
    return [GoodsRule.from_row(r) for r in ds.ref("goods_rules")["rows"]]


def test_sc4_dual_use_heading_841370_is_decided_by_the_specific_rule_and_needs_no_person(denv):
    pump = ds.goods_profile("G-PUMP")
    assert pump["hs_code"] == "841370" and "GR-DU-001" in ds.scenario_text("SC-4")
    c = classify({"goods_ref": "G1", "description": pump["description_en"], "declared_hs": pump["hs_code"], "candidate_hs": [pump["hs_code"]]}, _goods_rules())
    assert (c.classes, c.primary_rule_id, c.needs_human) == (["dual_use"], "GR-DU-001", False)
    body = {"presentation_ref": "PRS-SC4", "goods": [{"goods_ref": "G1", "description": pump["description_en"], "declared_hs": "841370", "candidate_hs": ["841370"], "origin_country": "DE",
                                                       "quantity": "20", "unit": "pcs"}]}
    out = denv.client().post("/scr/goods/classify", json=body, headers=ADAPTERS).json()
    assert out["goods"] == [{"goods_ref": "G1", "classes": ["dual_use"], "control_list_refs": [ds.ref("goods_rules")["rows"][0]["control_list_ref"]], "sharia_prohibited": False, "needs_human": False}]


def test_sc4_variant_heading_841381_is_dual_use_and_goes_to_a_person(denv):
    assy = ds.goods_profile("G-PUMP-ASSY")
    assert assy["hs_code"] == "841381"
    c = classify({"goods_ref": "G1", "description": assy["description_en"], "declared_hs": assy["hs_code"], "candidate_hs": [assy["hs_code"]]}, _goods_rules())
    assert (c.classes, c.primary_rule_id, c.needs_human) == (["dual_use"], "GR-DU-002", True)


def test_sc4_the_dual_use_goods_also_raise_no_tbml_flag_in_the_dataset_rule_set(denv):
    """The dataset has no ``dual_use_goods`` TBML rule (the DUAL_USE alert comes from the classification, SC-4 runtime): the pump price is in its band, so nothing is flagged."""
    out = run(denv, screening_body(goods=[ds.goods_line("G-PUMP", "20", "2450.00")], parties=std_parties("BEN-007", "APP-002")))
    assert out["tbml"]["flags"] == []


def test_sharia_prohibited_goods_of_the_dataset_are_classified(denv):
    wine = ds.goods_profile("G-WINE")
    c = classify({"goods_ref": "G1", "description": wine["description_en"], "declared_hs": wine["hs_code"], "candidate_hs": [wine["hs_code"]]}, _goods_rules())
    assert c.sharia_prohibited and c.needs_human is False and set(c.classes) == {"sharia_prohibited"}


# ------------------------------------------------------------------ SC-5: TBML
def test_sc5_a_unit_price_37_percent_above_the_reference_raises_tb_price_band_only(denv):
    assert 'unit_price: "6.60"' in ds.scenario_text("SC-5")
    out = run(denv, screening_body(goods=[ds.goods_line("G-COFFEE", "15000", "6.60")], parties=std_parties("BEN-005", "APP-003")))
    assert set(flags(out)) == {"TB-PRICE-BAND"} and flags(out)["TB-PRICE-BAND"]["result"] == "flag"
    assert "deviation +37.5%" in flags(out)["TB-PRICE-BAND"]["facts"] and "band +/-25%" in flags(out)["TB-PRICE-BAND"]["facts"]
    assert Decimal(denv.db.execute("SELECT value_amount FROM scr.screening_run WHERE run_id = ?", (out["run_id"],))[0][0]) == Decimal("99000.00")       # the amount a hold would freeze


def test_sc5_a_price_more_than_twice_the_band_away_also_raises_the_extreme_rule_as_an_alert(denv):
    out = run(denv, screening_body(goods=[ds.goods_line("G-COFFEE", "15000", "8.00")]))
    assert set(flags(out)) == {"TB-PRICE-BAND", "TB-PRICE-EXTREME"} and flags(out)["TB-PRICE-EXTREME"]["result"] == "alert_recommended"
    assert "band +/-50%" in flags(out)["TB-PRICE-EXTREME"]["facts"]


def test_sc5_an_under_priced_line_is_flagged_on_the_other_side_and_a_price_inside_the_band_is_not(denv):
    assert set(flags(run(denv, screening_body(goods=[ds.goods_line("G-COFFEE", "15000", "3.20")])))) == {"TB-PRICE-BAND"}
    assert flags(run(denv, screening_body(goods=[ds.goods_line("G-COFFEE", "15000", "5.60")]))) == {}


def test_sc5_variant_transhipment_through_an_elevated_risk_port_is_an_alert(denv):
    assert "XRZLM" in ds.scenario_text("SC-5")
    out = run(denv, screening_body(goods=[ds.goods_line("G-COFFEE", "15000", "4.60")], ports=[port("BRSSZ", "loading", "PT1"), port("XRZLM", "transhipment", "PT2"), port("AEJEA", "discharge", "PT3")]))
    assert set(flags(out)) == {"TB-TRANSHIP-HR"} and flags(out)["TB-TRANSHIP-HR"]["result"] == "alert_recommended" and "XRZLM (XR, tier 3)" in flags(out)["TB-TRANSHIP-HR"]["facts"]
    assert out["country_risk"] == {"route_to_edd": False, "reasons": []}


def test_sc5_transhipment_through_a_low_risk_port_raises_nothing(denv):
    out = run(denv, screening_body(ports=[port("SGSIN", "transhipment")]))
    assert flags(out) == {}


def test_sc5_variant_a_vague_goods_description_is_flagged_and_a_specific_one_is_not(denv):
    general = ds.goods_profile("G-GENERAL")
    assert general["description_en"] == "General merchandise"
    out = run(denv, screening_body(goods=[ds.goods_line("G-GENERAL", "1000", "12.00")]))
    assert set(flags(out)) == {"TB-VAGUE-GOODS"} and flags(out)["TB-VAGUE-GOODS"]["result"] == "flag"
    assert "TB-VAGUE-GOODS" not in flags(run(denv, screening_body(goods=[ds.goods_line("G-RICE", "1000", "1.15")])))
    # the terms are matched as whole phrases, not as substrings of a longer word
    assert "TB-VAGUE-GOODS" in flags(run(denv, screening_body(goods=[ds.goods_line("G-RICE", "1000", "1.15", description="Assorted goods (mixed)")])))
    assert "TB-VAGUE-GOODS" not in flags(run(denv, screening_body(goods=[ds.goods_line("G-RICE", "1000", "1.15", description="Hydraulic pump spare partsets")])))


# ------------------------------------------------------------------ SC-6: corridor
def test_sc6_a_high_risk_corridor_routes_to_edd_and_raises_the_corridor_rule(denv):
    text = ds.scenario_text("SC-6")
    assert "XQVRN" in text and "BEN-011" in text
    out = run(denv, screening_body(parties=std_parties("BEN-011", "APP-001"), ports=[port("XQVRN", "loading", "PT1"), port("AEJEA", "discharge", "PT2")],
                                    vessels=[vessel("9440186", "MV NORTHERN LANTERN", "DE")], goods=[ds.goods_line("G-COTTON", "40000", "2.20")]))
    assert out["country_risk"]["route_to_edd"] is True and any(r.startswith("XQ") for r in out["country_risk"]["reasons"])
    assert flags(out)["TB-ROUTE-CORRIDOR"]["result"] == "edd" and set(flags(out)) == {"TB-ROUTE-CORRIDOR"}
    assert all(x["result"] == "no_match" for x in out["results"])


def test_a_corridor_free_route_does_not_route_to_edd(denv):
    out = run(denv, screening_body(parties=std_parties(), ports=[port("TRMER", "loading", "PT1"), port("AEJEA", "discharge", "PT2")], vessels=[vessel("9312042", "MV SOLIS MERIDIAN")]))
    assert out["country_risk"]["route_to_edd"] is False and flags(out) == {}


# ------------------------------------------------------------------ SC-7, SC-8: runner hooks through data
def test_sc7_the_engine_switch_is_a_dir_app_setting_the_seed_writes(denv):
    assert ds.ref("screening_config")["rows"][0]["engine_available"] is True
    assert run(denv, screening_body("PRS-SC7a", parties=std_parties()))["status"] == "complete"
    denv.db.insert("dir.app_setting", setting_key="SIM_SCR_ENGINE_AVAILABLE", setting_value="false")
    pending = run(denv, screening_body("PRS-SC7b", parties=std_parties()))
    assert pending["status"] == "pending" and pending["results"] == []
    denv.db.execute("UPDATE dir.app_setting SET setting_value = 'true' WHERE setting_key = 'SIM_SCR_ENGINE_AVAILABLE'")
    assert run(denv, screening_body("PRS-SC7b", run_id=pending["run_id"]))["status"] == "complete"          # the stored inputs are replayed; nothing was cleared in between


def test_sc8_the_dataset_list_update_creates_the_version_it_names_and_the_open_presentation_is_rescreened(denv):
    update = ds.ref("list_update_SC-8")["list"]
    entry = update["entries"][0]
    assert entry["name"] == PARTIES["BEN-005"]["name_en"] == "Santos Highland Coffee Ltda"
    clean = run(denv, screening_body("PRS-HP1", parties=std_parties("BEN-005", "APP-003")))
    assert all(x["result"] == "no_match" for x in clean["results"]) and {x["version"] for x in clean["lists"]} == {"2026.11.1"}

    admin = support.with_user(WORKBENCH, support.user_token("Compliance.Officer", auth_time_ago=10))
    added = denv.client().post("/scr/admin/list-entries", json={"publisher": update["publisher"], "entry": {k: entry[k] for k in ("entry_ref", "entry_type", "name", "aliases", "script", "country", "identifiers")}},
                               headers=admin)
    assert added.status_code == 201, added.text
    assert added.json()["version_no"] == update["version_no"] and added.json()["previous_version_no"] == "2026.11.1" and added.json()["entries_total"] == 6
    assert denv.notifier.calls[0]["entry_ref"] == "A-0006"

    again = denv.client().post("/scr/rescreen", json={"presentation_ref": "PRS-HP1", "moment": "list_change", "run_id": "SR-LC-HP1"}, headers=WORKFLOW).json()
    hit = result(again, "PB")
    assert again["moment"] == "list_change" and hit["result"] == "potential_match" and hit["list_entry_ref"] == "A-0006" and hit["score"] >= MATCH
    assert {(x["publisher"], x["version"]) for x in again["lists"]} == {("SYN-LIST-A", "2026.11.2"), ("SYN-LIST-B", "2026.11.1")}
    stored = json.loads(denv.db.execute("SELECT identifiers_json FROM scr.sanctions_list_entry WHERE entry_ref = 'A-0006'")[0][0])
    assert stored == entry["identifiers"]                                                                  # the dataset's shape (an object) is kept, not flattened


def test_a_list_entry_identifier_can_be_a_list_or_an_object(denv):
    admin = support.with_user(WORKBENCH, support.user_token("Compliance.Officer", auth_time_ago=10))
    body = {"publisher": "SYN-LIST-B", "entry": {"entry_ref": "B-0900", "entry_type": "entity", "name": "Zz Object Ids", "identifiers": {"registration": "SYN-REG-1", "blank": " "}}}
    assert denv.client().post("/scr/admin/list-entries", json=body, headers=admin).status_code == 201
    assert json.loads(denv.db.execute("SELECT identifiers_json FROM scr.sanctions_list_entry WHERE entry_ref = 'B-0900'")[0][0]) == {"registration": "SYN-REG-1"}


def test_the_dataset_list_update_is_not_part_of_the_baseline(denv):
    refs = {r[0] for r in denv.db.execute("SELECT entry_ref FROM scr.sanctions_list_entry")}
    assert "A-0006" not in refs and len(refs) == 7
