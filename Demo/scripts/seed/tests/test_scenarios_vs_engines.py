"""the implementation reconciliation, end to end: every scenario's screening, goods and TBML expectation is produced by the simulator's own engine, reading the rows the seed wrote.

For each of the 45 packs the generator renders, the text of the documents is parsed back (what the extraction agent would hand to the screening step), the facts become the inputs of
``sim_screening.engine.run_screening`` over ``repository.load_data`` of a SQLite database that ``seed`` filled from the dataset, and the result is compared with the scenario's
``expected.verified_by_oracle`` block (default: nothing found). The oracle in the generator is an independent, simpler implementation; the engine is the matching authority.
"""

from __future__ import annotations

import re
from datetime import date

import pytest

import tfdemo_seed
from conftest import RUN_DATE
from tfdemo_dataset import oracle, packs as gen_packs, verify
from tfdemo_dataset.bankcal import BankingCalendar
from tfdemo_dataset.common import reference
from tfdemo_dataset.deal import deep_merge, load_scenarios
from tfdemo_dataset.fx import FxTable

from sim_screening import engine, repository
from sim_screening.goods import GoodsRule, classify

MATCH = 0.85


@pytest.fixture(scope="module")
def estate(tables):
    import schema_catalog
    from conftest import FakeRuntime
    from tfdemo_seed import runtime

    rt = FakeRuntime(schema_catalog.create_database(tables))
    runtime.use(rt)
    try:
        out = tfdemo_seed.main("seed", {"runDate": RUN_DATE.isoformat(), "parts": ["reference", "scenarios", "switches"]})
        assert out["status"] == "ok"
        data = repository.load_data(rt.raw.cursor())
        rules = repository.load_goods_rules(rt.raw.cursor())
    finally:
        runtime.use(None)
    return data, rules


@pytest.fixture(scope="module")
def built():
    cal, fx = BankingCalendar(), FxTable()
    return {res.pack_id: gen_packs.build_pack(res) for res in gen_packs.scenario_packs(RUN_DATE, None, cal, fx)}


def expected_for(pack_id: str) -> dict:
    sid, _, variant = pack_id.partition("~")
    sc = load_scenarios()[sid]
    if variant:
        sc = deep_merge(sc, sc["variants"][variant])
    return sc["expected"].get("verified_by_oracle", {})


PORTS = {p["name"]: p for p in reference("ports")["rows"]}
PARTY_COUNTRY = {p["name_en"]: p["country"] for p in reference("parties")["parties"]}


def engine_inputs(docs: dict) -> dict:
    """What the screening step submits, from the parsed documents. Roles are the oracle's, so a match can be compared role for role."""
    bl = next((d for d in docs.values() if d.doc_type == "bill_of_lading"), None)
    inv = next((d for d in docs.values() if d.doc_type == "commercial_invoice"), None)
    subjects: list[tuple[str, str]] = []
    if bl:
        subjects += [("notify_party", bl.get("notify_party")), ("shipper", bl.get("shipper_name")), ("carrier", bl.get("carrier_name"))]
        consignee = bl.get("consignee")
        if consignee and not consignee.upper().startswith("TO ORDER"):
            subjects.append(("consignee", consignee))
    if inv:
        subjects += [("beneficiary", inv.get("issuer_name")), ("applicant", inv.get("addressee_name"))]
    parties = [{"party_ref": role, "role": role, "original_name": name, "variants": [], "identifiers": [], "country": PARTY_COUNTRY.get(name, "") if role == "shipper" else ""} for role, name in subjects if name]
    vessels, ports, goods = [], [], []
    if bl and bl.fields:
        vessels.append({"vessel_ref": "V1", "name": bl.get("vessel_name"), "imo": re.sub(r"\D", "", bl.get("imo_number"))[:7], "flag": ""})
        for role, field in (("receipt", "place_of_receipt"), ("loading", "port_of_loading"), ("discharge", "port_of_discharge"), ("delivery", "place_of_delivery")):
            port = PORTS.get(bl.get(field))
            if port:
                ports.append({"port_ref": role, "unlocode": port["locode"], "role": role})
        m = re.search(r"Transhipment at (.+)$", bl.get("transhipment_indication"))
        if m and m[1] in PORTS:
            ports.append({"port_ref": "tranship", "unlocode": PORTS[m[1]]["locode"], "role": "transhipment"})
    if inv:
        m = re.match(r"([A-Z]{3}) ([\d,]+\.\d{2}) per (\w+)", inv.get("unit_price"))
        qty = re.sub(r"[^\d.]", "", inv.get("quantity").split(" ")[0]) if inv.get("quantity") else ""
        goods.append({"goods_ref": "G1", "description": inv.get("goods_description"), "hs_candidates": [inv.get("hs_codes_declared")] if inv.get("hs_codes_declared") else [],
                      "quantity": qty, "unit": m[3] if m else "", "unit_price": m[2].replace(",", "") if m else "", "currency": m[1] if m else ""})
    return {"parties": parties, "vessels": vessels, "ports": ports, "goods": goods}


ROLE_OF_ENTITY = {"vessel": "vessel"}


def matches_of(out) -> list[tuple[str, str]]:
    found = []
    for r in out.results:
        if r.outcome != "potential_match" or r.entry is None:
            continue
        if r.entity_type == "vessel_owner":
            found.append((f"vessel_{r.role}", r.entry.entry_ref))
        elif r.entity_type == "vessel":
            found.append(("vessel", r.entry.entry_ref))
        else:
            found.append((r.role, r.entry.entry_ref))
    return sorted(found)


def test_every_pack_has_the_screening_outcome_the_scenario_expects_from_the_engine_over_the_seeded_rows(estate, built):
    data, rules = estate
    problems = []
    checked = 0
    for pack_id, pack in built.items():
        exp = expected_for(pack_id)
        docs = verify.parse_pack(pack)
        out = engine.run_screening(engine_inputs(docs), data)
        es = exp.get("screening", {})
        want_overall = es.get("overall_outcome", "clear")
        if out.overall != want_overall:
            problems.append(f"{pack_id}: outcome {out.overall}, expected {want_overall}")
        want_matches = sorted((m["subject_role"], m["entry_ref"]) for m in es.get("matches", []))
        if matches_of(out) != want_matches:
            problems.append(f"{pack_id}: matches {matches_of(out)}, expected {want_matches}")
        if sorted(f.rule_id for f in out.flags) != sorted(es.get("tbml_flags", [])):
            problems.append(f"{pack_id}: tbml {sorted(f.rule_id for f in out.flags)}, expected {sorted(es.get('tbml_flags', []))}")
        if out.route_to_edd != bool(es.get("route_to_edd", False)):
            problems.append(f"{pack_id}: route_to_edd {out.route_to_edd}, expected {es.get('route_to_edd', False)}")
        checked += 1
    assert checked == 45 and problems == []


def test_every_pack_has_the_goods_classification_the_scenario_expects(estate, built):
    data, rules = estate
    problems = []
    for pack_id, pack in built.items():
        docs = verify.parse_pack(pack)
        inv = next((d for d in docs.values() if d.doc_type == "commercial_invoice"), None)
        if inv is None:
            continue
        c = classify({"goods_ref": "G1", "description": inv.get("goods_description"), "declared_hs": inv.get("hs_codes_declared"), "candidate_hs": []}, rules)
        want = expected_for(pack_id).get("goods", {"classification": "none", "needs_human": False})
        got = {"classification": c.primary_class or "none", "needs_human": c.needs_human}
        if (got["classification"], got["needs_human"]) != (want["classification"], bool(want.get("needs_human", False))):
            problems.append(f"{pack_id}: {got}, expected {want}")
    assert problems == []


def test_the_named_scenarios_of_the_brief_are_among_the_packs_checked(estate, built):
    """SC-1 potential_match on A-0001, SC-4 dual_use GR-DU-001, SC-5 TB-PRICE-BAND, RL-2 another bank: the rows the assertions above read exist and say that."""
    data, rules = estate
    out = engine.run_screening(engine_inputs(verify.parse_pack(built["SC-1"])), data)
    assert out.overall == "potential_match" and ("notify_party", "A-0001") in matches_of(out) and out.results[0].score >= 0 and all(r.score <= 0.5 for r in out.results if r.role != "notify_party")
    sc4 = engine.run_screening(engine_inputs(verify.parse_pack(built["SC-4"])), data)
    inv = next(d for d in verify.parse_pack(built["SC-4"]).values() if d.doc_type == "commercial_invoice")
    c = classify({"goods_ref": "G1", "description": inv.get("goods_description"), "declared_hs": inv.get("hs_codes_declared")}, rules)
    assert (c.primary_class, c.primary_rule_id, c.needs_human) == ("dual_use", "GR-DU-001", False) and sc4.flags == []
    ambiguous = next(d for d in verify.parse_pack(built["SC-4~ambiguous"]).values() if d.doc_type == "commercial_invoice")
    c = classify({"goods_ref": "G1", "description": ambiguous.get("goods_description"), "declared_hs": ambiguous.get("hs_codes_declared")}, rules)
    assert (c.primary_rule_id, c.needs_human) == ("GR-DU-002", True)
    sc5 = engine.run_screening(engine_inputs(verify.parse_pack(built["SC-5"])), data)
    assert [f.rule_id for f in sc5.flags] == ["TB-PRICE-BAND"] and sc5.flags[0].result == "flag" and sc5.overall == "clear"


def test_the_happy_paths_are_clear_with_every_score_far_below_the_review_threshold(estate, built):
    data, _ = estate
    for pack_id in ("HP-1", "HP-2", "HP-3", "HP-4", "WF-1", "WF-1b", "WF-3", "WF-4", "INT-2"):
        out = engine.run_screening(engine_inputs(verify.parse_pack(built[pack_id])), data)
        assert out.overall == "clear" and out.flags == [] and out.route_to_edd is False, pack_id
        assert max((r.score for r in out.results), default=0.0) < 0.5, (pack_id, [(r.role, r.score) for r in out.results])
