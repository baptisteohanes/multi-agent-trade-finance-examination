"""Screening engine through the HTTP routes: every outcome is computed from the seeded rows (SC-1 to SC-8 behaviour)."""

from __future__ import annotations

import json

import pytest

import support
from conftest import Env
from support import party, screening_body

RICE = {"goods_ref": "G1", "description": "Basmati rice 25 kg bags", "hs_candidates": ["100630"], "quantity": "1000", "unit": "kg", "unit_price": "0.80", "currency": "USD"}


def run(client, headers, body):
    r = client.post("/scr/runs", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def by_ref(result, ref):
    return next(x for x in result["results"] if x["entity_ref"] == ref)


def test_clean_presentation_is_no_match_with_list_versions_and_no_flags(client, adapters):
    out = run(client, adapters, screening_body(parties=[party("P1", "Baltic Marine Supplies Ltd"), party("P2", "Delta Foods Trading", role="beneficiary")], goods=[RICE]))
    assert out["status"] == "complete"
    assert [x["result"] for x in out["results"]] == ["no_match", "no_match"]
    assert out["lists"] == [{"publisher": "SYN-LIST", "version": "v1", "retrieved_at": "2027-01-01T00:00:00Z", "sha256": "a" * 64}]
    assert out["matching_settings_id"] == "SET-1" and out["thresholds_id"] == "THR-1"
    assert out["tbml"]["flags"] == [] and out["country_risk"] == {"route_to_edd": False, "reasons": []}


def test_sc1_near_name_match_is_a_potential_match_with_the_entry_reference(client, adapters):
    out = run(client, adapters, screening_body(parties=[party("P1", "Qasr Al-Noor Trading FZE", role="notify_party")]))
    hit = by_ref(out, "P1")
    assert hit["result"] == "potential_match" and hit["list_entry_ref"] == "SYN-E1" and hit["score"] >= 0.9


def test_sc2_arabic_and_turkish_variants_reach_the_threshold_through_the_skeleton(client, adapters):
    out = run(client, adapters, screening_body(parties=[party("P1", "محمد حسن الزهراني", "SA"), party("P2", "Mehmet Hasan Zahrani", "TR")]))
    for ref in ("P1", "P2"):
        assert by_ref(out, ref)["result"] == "potential_match" and by_ref(out, ref)["list_entry_ref"] == "SYN-I1"


def test_a_submitted_variant_and_a_list_alias_both_count(client, adapters, env):
    out = run(client, adapters, screening_body(parties=[party("P1", "Totally Different Name", variants=["Qasr Alnoor Commercial FZE"])]))
    assert by_ref(out, "P1")["result"] == "potential_match"
    detail = client.get(f"/scr/console/runs/{out['run_id']}", headers=support.bearer(support.app_token("Svc.Workbench"))).json()
    explain = next(r for r in detail["results"] if r["entity_ref"] == "P1")["explain"]
    assert explain["via"] in ("alias", "variant") and explain["components"]["exact"] == 1.0


def test_an_identifier_equal_to_a_list_identifier_is_a_confirmed_match(client, adapters):
    out = run(client, adapters, screening_body(parties=[party("P1", "Unrelated Name Co", identifiers=["REG: AE-998877"])]))
    hit = by_ref(out, "P1")
    assert hit["result"] == "confirmed_match" and hit["score"] == 1.0 and hit["list_entry_ref"] == "SYN-E1"


def test_thresholds_are_data_not_code():
    near = party("P1", "Qasr Noor Tradin")
    strict, lenient = Env(match="0.9999", review="0.9990"), Env(match="0.8000", review="0.7000")
    out_strict = run(strict.client(), support.bearer(support.app_token()), screening_body(parties=[near]))
    out_lenient = run(lenient.client(), support.bearer(support.app_token()), screening_body(parties=[near]))
    assert by_ref(out_strict, "P1")["result"] == "no_match"
    assert by_ref(out_lenient, "P1")["result"] == "potential_match"


def test_the_review_tier_is_stored_as_review_and_reported_as_potential(client, adapters, env):
    env.db.execute("UPDATE scr.screening_config SET match_threshold = '0.9999', review_threshold = '0.8000'")
    out = run(client, adapters, screening_body(parties=[party("P1", "Qasr Noor Tradin")]))
    assert by_ref(out, "P1")["result"] == "potential_match"
    assert env.db.execute("SELECT overall_outcome FROM scr.screening_run WHERE run_id = ?", (out["run_id"],)) == [("review",)]


def test_sc3_vessel_identity_flags_and_a_listed_owner(client, adapters):
    vessels = [
        {"vessel_ref": "V1", "name": "Ghost Ship", "imo": "9999999", "mmsi": "", "flag": "PA"},
        {"vessel_ref": "V2", "name": "Cape Falcon", "imo": "9333333", "mmsi": "", "flag": "LR"},
        {"vessel_ref": "V3", "name": "Ocean Lark", "imo": "9222222", "mmsi": "", "flag": "MT"},
    ]
    out = run(client, adapters, screening_body(vessels=vessels))
    flags = {f["rule_id"]: f for f in out["tbml"]["flags"]}
    assert "V1: IMO 9999999 not found" in flags["TBML-VESSEL"]["facts"] and "V2: name 'Cape Falcon' does not match" in flags["TBML-VESSEL"]["facts"]
    assert flags["TBML-VESSEL"]["result"] == "alert_recommended"
    owner = by_ref(out, "V3:owner")
    assert owner["entity_type"] == "vessel_owner" and owner["result"] == "potential_match" and owner["list_entry_ref"] == "SYN-E2"
    assert "TBML-OWNER" in flags and "V3: registered owner" in flags["TBML-OWNER"]["facts"]


def test_listed_vessel_by_imo_is_a_confirmed_match_and_a_former_name_is_not_a_mismatch(client, adapters):
    out = run(client, adapters, screening_body(vessels=[{"vessel_ref": "V1", "name": "Blue Heron", "imo": "9123456", "mmsi": "", "flag": "PA"}]))
    assert by_ref(out, "V1")["result"] == "confirmed_match"
    assert not [f for f in out["tbml"]["flags"] if f["rule_id"] == "TBML-VESSEL"]


def test_sc4_dual_use_goods_are_classified_and_raise_a_tbml_flag(client, adapters):
    pump = {"goods_ref": "G1", "description": "Centrifugal pumps", "hs_candidates": ["841350"], "quantity": "10", "unit": "pcs", "unit_price": "1200.00", "currency": "USD"}
    out = run(client, adapters, screening_body(goods=[pump]))
    flag = next(f for f in out["tbml"]["flags"] if f["rule_id"] == "TBML-DUAL")
    assert flag["result"] == "alert_recommended" and "G1: classified dual_use" in flag["facts"]
    cls = client.post("/scr/goods/classify", headers=adapters, json={"presentation_ref": "PRS-1", "goods": [
        {"goods_ref": "G1", "description": "Centrifugal pumps", "declared_hs": "841350", "candidate_hs": ["841350"], "origin_country": "DE", "quantity": "10", "unit": "pcs"}]}).json()
    assert cls["goods"] == [{"goods_ref": "G1", "classes": ["dual_use"], "control_list_refs": ["SYN-CL-2B"], "sharia_prohibited": False, "needs_human": False}]
    assert cls["classification_version"].startswith("goods-rules-")


def test_sc4_ambiguous_evidence_needs_a_human(client, adapters):
    body = {"presentation_ref": "PRS-1", "goods": [
        {"goods_ref": "G1", "description": "Pressure valve assembly", "declared_hs": "730719", "candidate_hs": ["730719"], "origin_country": "IT", "quantity": "5", "unit": "pcs"},
        {"goods_ref": "G2", "description": "Pressure valve assembly", "declared_hs": "", "candidate_hs": [], "origin_country": "IT", "quantity": "5", "unit": "pcs"},
        {"goods_ref": "G3", "description": "Pumps", "declared_hs": "841350", "candidate_hs": ["841350", "230990"], "origin_country": "DE", "quantity": "5", "unit": "pcs"}]}
    goods = {g["goods_ref"]: g for g in client.post("/scr/goods/classify", headers=adapters, json=body).json()["goods"]}
    assert goods["G1"]["needs_human"] is True and goods["G1"]["classes"] == ["controlled"]       # keyword says controlled, the HS code says nothing
    assert goods["G2"]["needs_human"] is True                                                    # a keyword alone is never confirmed
    assert goods["G3"]["needs_human"] is True and goods["G3"]["classes"] == ["dual_use"]         # the submitted HS codes disagree


def test_sh4_sharia_prohibited_goods_and_the_stored_classification(client, adapters):
    assert client.get("/scr/goods/PRS-1", headers=adapters).json() == {"status": "pending", "classification_version": "", "goods": []}
    client.post("/scr/goods/classify", headers=adapters, json={"presentation_ref": "PRS-1", "goods": [
        {"goods_ref": "G1", "description": "Red wine, 12 cases", "declared_hs": "220421", "candidate_hs": ["220421"], "origin_country": "FR", "quantity": "12", "unit": "case"}]})
    stored = client.get("/scr/goods/PRS-1", headers=adapters).json()
    assert stored["status"] == "complete" and stored["goods"][0]["sharia_prohibited"] is True
    assert stored["goods"][0]["untrusted_description_excerpt"] == "Red wine, 12 cases"
    # a second classification of the same line updates the row instead of adding one
    client.post("/scr/goods/classify", headers=adapters, json={"presentation_ref": "PRS-1", "goods": [
        {"goods_ref": "G1", "description": "Red wine, 12 cases", "declared_hs": "220421", "candidate_hs": ["220421"], "origin_country": "FR", "quantity": "12", "unit": "case"}]})
    assert len(client.get("/scr/goods/PRS-1", headers=adapters).json()["goods"]) == 1


def test_sc5_price_band_transhipment_and_vague_description(client, adapters):
    goods = [dict(RICE, unit_price="1.50"), {"goods_ref": "G2", "description": "goods", "hs_candidates": [], "quantity": "1", "unit": "lot", "unit_price": "10", "currency": "USD"}]
    ports = [{"port_ref": "PT1", "original": "Freeport", "unlocode": "XXFTZ", "role": "transhipment"}]
    out = run(client, adapters, screening_body(goods=goods, ports=ports))
    flags = {f["rule_id"]: f for f in out["tbml"]["flags"]}
    assert "deviation +87.5%" in flags["TBML-PRICE"]["facts"] and flags["TBML-PRICE"]["result"] == "flag"
    assert flags["TBML-TRANSHIP"]["result"] == "alert_recommended" and "XXFTZ" in flags["TBML-TRANSHIP"]["facts"]
    assert "G2: description has 1 word" in flags["TBML-VAGUE"]["facts"]
    assert out["tbml"]["rule_set_version"].startswith("tbml-")


def test_a_price_inside_the_band_raises_no_price_flag(client, adapters):
    out = run(client, adapters, screening_body(goods=[dict(RICE, unit_price="0.85")]))
    assert not [f for f in out["tbml"]["flags"] if f["rule_id"] == "TBML-PRICE"]


@pytest.mark.parametrize("unit", ["KGM", "kgm", "KG", " kg ", "KGS"])
def test_a_un_ece_unit_code_matches_the_reference_unit(client, adapters, unit):
    """SC-5: the extraction normalises the unit to ``KGM``; the reference table says ``kg``. Same unit, so the price band applies."""
    out = run(client, adapters, screening_body(goods=[dict(RICE, unit=unit, unit_price="1.50")]))
    flags = {f["rule_id"]: f for f in out["tbml"]["flags"]}
    assert "deviation +87.5%" in flags["TBML-PRICE"]["facts"] and flags["TBML-PRICE"]["result"] == "flag"


def test_unit_aliases_map_every_reference_unit_and_a_tonne_is_not_a_kilogram():
    from sim_screening.engine import normalise_unit
    assert [normalise_unit(u) for u in ("KGM", "PCE", "H87", "MTR", "MTK", "LTR", "kg", "pcs", "m", "m2", "l")] == ["kg", "pcs", "pcs", "m", "m2", "l", "kg", "pcs", "m", "m2", "l"]
    assert normalise_unit("TNE") == "tne" and normalise_unit(None) == ""


def test_pieces_in_a_un_ece_code_and_a_missing_or_different_unit(client, adapters):
    pump = {"goods_ref": "G1", "description": "Centrifugal pumps", "hs_candidates": ["841350"], "quantity": "10", "unit": "PCE", "unit_price": "2400.00", "currency": "USD"}
    base = lambda **kw: [f for f in run(client, adapters, screening_body(goods=[dict(pump, **kw)]))["tbml"]["flags"] if f["rule_id"] == "TBML-PRICE"]
    assert len(base(unit_price="1500.00")) == 1 and base(unit_price="1200.00") == []    # reference 1200 per piece, band 20 percent, fixture rows
    assert base(unit="", unit_price="1500.00") == [] and base(unit="TNE", unit_price="1500.00") == []     # no unit, or a unit with no alias and no equal reference unit: the line is skipped, never guessed


def test_sc6_a_high_risk_corridor_routes_to_edd(client, adapters):
    out = run(client, adapters, screening_body(ports=[{"port_ref": "PT1", "original": "Freeport", "unlocode": "XXFTZ", "role": "discharge"}]))
    assert out["country_risk"]["route_to_edd"] is True and out["country_risk"]["reasons"] == ["XX (tier 4) via discharge port XXFTZ"]
    assert next(f for f in out["tbml"]["flags"] if f["rule_id"] == "TBML-EDD")["result"] == "edd"


def test_sc7_engine_unavailable_returns_pending_never_a_pass(client, adapters, env):
    env.db.execute("UPDATE scr.screening_config SET engine_available = 0")
    out = run(client, adapters, screening_body(parties=[party("P1", "Baltic Marine Supplies Ltd")]))
    assert out["status"] == "pending" and out["results"] == []
    assert env.db.execute("SELECT status, overall_outcome FROM scr.screening_run") == [("running", None)]


def test_the_engine_switch_can_also_be_flipped_through_dir_app_setting(client, adapters, env):
    env.db.insert("dir.app_setting", setting_key="SIM_SCR_ENGINE_AVAILABLE", setting_value="false")
    assert run(client, adapters, screening_body())["status"] == "pending"


def test_a_pending_run_completes_when_the_engine_is_back_and_keeps_its_inputs(client, adapters, env):
    env.db.execute("UPDATE scr.screening_config SET engine_available = 0")
    pending = run(client, adapters, screening_body(parties=[party("P1", "Qasr Al-Noor Trading FZE")]))
    env.db.execute("UPDATE scr.screening_config SET engine_available = 1")
    done = run(client, adapters, screening_body(run_id=pending["run_id"]))             # the empty body is irrelevant: the stored inputs are replayed
    assert done["run_id"] == pending["run_id"] and done["status"] == "complete" and by_ref(done, "P1")["result"] == "potential_match"


def test_submit_screening_is_idempotent_on_run_id(client, adapters, env):
    first = run(client, adapters, screening_body(parties=[party("P1", "Qasr Al-Noor Trading FZE")]))
    again = run(client, adapters, screening_body(run_id=first["run_id"], parties=[party("P1", "Something Else Entirely")]))
    assert again == first
    assert env.db.execute("SELECT COUNT(*) FROM scr.screening_run") == [(1,)]
    assert env.db.execute("SELECT COUNT(*) FROM scr.screening_result WHERE run_id = ?", (first["run_id"],)) == [(2,)]     # one entity row and one route row


def test_unknown_run_id_is_404_and_a_run_of_another_presentation_is_409(client, adapters):
    assert client.post("/scr/runs", json=screening_body(run_id="SR-nope"), headers=adapters).json() == {"error": "RUN_NOT_FOUND"}
    first = run(client, adapters, screening_body("PRS-1"))
    other = client.post("/scr/runs", json=screening_body("PRS-2", run_id=first["run_id"]), headers=adapters)
    assert other.status_code == 409 and other.json() == {"error": "RUN_PRESENTATION_MISMATCH"}


def test_the_hold_amount_is_the_value_screened(client, adapters, env):
    out = run(client, adapters, screening_body(goods=[dict(RICE, quantity="1000", unit_price="0.80")]))
    assert env.db.execute("SELECT value_amount, value_currency FROM scr.screening_run WHERE run_id = ?", (out["run_id"],)) == [("800.0000", "USD")]


def test_reference_data_by_key(client, adapters):
    vessel = client.get("/scr/reference/vessel_registry", params={"key": "9123456"}, headers=adapters).json()
    assert vessel["dataset"] == "vessel_registry" and vessel["dataset_version"].startswith("ref-")
    assert {a["name"]: a["value"] for a in vessel["records"][0]["attributes"]}["owner_name"] == "Harbour Point Shipping"
    assert [r["record_id"] for r in client.get("/scr/reference/vessel_registry", params={"key": "blue heron"}, headers=adapters).json()["records"]] == ["9123456"]
    assert client.get("/scr/reference/port_codes", params={"key": "aejea"}, headers=adapters).json()["records"][0]["record_id"] == "AEJEA"
    country = client.get("/scr/reference/country_risk", params={"key": "XX"}, headers=adapters).json()["records"][0]
    assert {a["name"]: a["value"] for a in country["attributes"]}["route_to_edd"] == "true"
    prices = client.get("/scr/reference/commodity_prices", params={"key": "100630"}, headers=adapters).json()["records"]
    assert prices[0]["record_id"] == "1006/kg" and {a["name"]: a["value"] for a in prices[0]["attributes"]}["reference_price"] == "0.8000"
    assert client.get("/scr/reference/port_codes", params={"key": "nowhere"}, headers=adapters).json()["records"] == []
    assert client.get("/scr/reference/port_codes", headers=adapters).status_code == 422 and client.get("/scr/reference/secrets", params={"key": "x"}, headers=adapters).status_code == 422


def test_an_unknown_field_is_refused_without_echoing_the_input(client, adapters):
    body = screening_body()
    body["note"] = "Qasr secret value"
    r = client.post("/scr/runs", json=body, headers=adapters)
    assert r.status_code == 422 and r.json() == {"error": "INVALID_ARGUMENTS", "path": "note", "rule": "extra_forbidden"} and "secret" not in r.text


@pytest.mark.parametrize("name", ["", "   "])
def test_an_empty_name_never_matches_anything(client, adapters, name):
    out = run(client, adapters, screening_body(parties=[party("P1", name)]))
    assert by_ref(out, "P1")["result"] == "no_match"


def test_every_stored_result_keeps_the_explanation(client, adapters, env):
    out = run(client, adapters, screening_body(parties=[party("P1", "Qasr Al-Noor Trading FZE")]))
    explain = json.loads(env.db.execute("SELECT explain_json FROM scr.screening_result WHERE run_id = ? AND entity_ref = 'P1'", (out["run_id"],))[0][0])
    assert explain["components"]["exact"] == 1.0 and explain["matched_text"] == "Qasr Al Noor Trading LLC" and explain["thresholds"] == {"match": 0.9, "review": 0.8}
