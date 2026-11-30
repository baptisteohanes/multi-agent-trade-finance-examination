"""Reference data, rulebook paraphrase and seed tables: labelling, keys, and the mapping to the P04 schema (and the P05 ``ext`` tables when they exist)."""

from __future__ import annotations

import json
import re
from datetime import date

import pytest

from conftest import RUN_DATE
from tfdemo_dataset import seedtables
from tfdemo_dataset.bankcal import CalendarCoverageError
from tfdemo_dataset.common import DATA_DIR, REFERENCE_DIR, RULEBOOK_DIR, load_json

SCHEMA_DIR = DATA_DIR / "schema"


# ---------------------------------------------------------------------------------------------------------------- labelling
def test_every_reference_file_is_labelled_synthetic():
    for p in sorted(REFERENCE_DIR.glob("*.json")):
        data = load_json(p)
        label = str(data.get("label", ""))
        assert label and re.search(r"synthetic|fictional|invented|estimate", label, re.I), f"{p.name} has no synthetic label"
        assert "maps_to" in data or p.name in ("goods_catalogue.json",), p.name


def test_sanctions_entries_and_company_names_are_fictional():
    lists = load_json(REFERENCE_DIR / "sanctions_lists.json")
    assert "fictional" in lists["label"].lower()
    parties = load_json(REFERENCE_DIR / "parties.json")
    assert "fictional" in parties["label"].lower()
    refs = [e["entry_ref"] for lst in lists["lists"] for e in lst["entries"]]
    assert len(refs) == len(set(refs)) and len(refs) >= 7
    for lst in lists["lists"]:
        assert lst["publisher"].startswith("SYN-")


def test_imo_numbers_have_valid_check_digits_and_unique_names():
    rows = load_json(REFERENCE_DIR / "vessels.json")["rows"]
    for r in rows:
        digits = [int(c) for c in r["imo"]]
        assert len(digits) == 7 and sum(d * w for d, w in zip(digits[:6], (7, 6, 5, 4, 3, 2))) % 10 == digits[6], r["imo"]
    assert len({r["imo"] for r in rows}) == len(rows) and len({r["name"] for r in rows}) == len(rows)


def test_every_certificate_issuer_is_named_as_a_chamber_of_commerce():
    """The credit asks for a certificate of origin 'ISSUED BY A CHAMBER OF COMMERCE' (deal.py, field 46A). An issuer such as 'Santos Commerce Association' invited a model-dependent
    finding on the clean HP-1 pack (CS22 HP-1 release diagnosis, defect 3), so every issuer says what it is, in English and in Arabic. A scenario that wants a wrong issuer must say so in its own file."""
    parties = [p for p in load_json(REFERENCE_DIR / "parties.json")["parties"] if p["role"] == "certificate_issuer"]
    assert len(parties) >= 9
    for p in parties:
        assert "chamber of commerce" in p["name_en"].lower(), p["party_id"]
        assert "غرفة" in p["name_ar"] and "تجار" in p["name_ar"], p["party_id"]


def test_the_clean_packs_show_a_chamber_of_commerce_on_the_certificate_of_origin(built):
    from tfdemo_dataset import verify
    for sid in ("HP-1", "HP-2", "HP-3", "HP-4"):
        doc = verify.parse_pack(built[sid])["certificate_of_origin"]
        assert "chamber of commerce" in str(doc.get("issuer_name")).lower(), (sid, doc.get("issuer_name"))


def test_goods_ports_and_prices_are_consistent():
    goods = load_json(REFERENCE_DIR / "goods_catalogue.json")["goods"]
    ports = {p["locode"] for p in load_json(REFERENCE_DIR / "ports.json")["rows"]}
    vessels = {v["imo"] for v in load_json(REFERENCE_DIR / "vessels.json")["rows"]}
    parties = {p["party_id"] for p in load_json(REFERENCE_DIR / "parties.json")["parties"]}
    prices = {(r["hs_code"], r["unit"]) for r in load_json(REFERENCE_DIR / "commodity_prices.json")["rows"]}
    countries = {r["iso2"] for r in load_json(REFERENCE_DIR / "country_risk.json")["rows"]}
    for gid, g in goods.items():
        assert g["port_of_loading"] in ports and g["vessel_imo"] in vessels and g["supplier"] in parties and g["chamber"] in parties, gid
        if gid not in ("G-GENERAL", "G-PUMP-ASSY"):
            assert (g["hs_code"], g["unit"]) in prices, gid
    for p in load_json(REFERENCE_DIR / "ports.json")["rows"]:
        assert p["country"] in countries, p
    for p in load_json(REFERENCE_DIR / "parties.json")["parties"]:
        assert p["country"] in countries, p["party_id"]


# ---------------------------------------------------------------------------------------------------------------- rulebook
def test_rulebook_is_an_original_labelled_paraphrase_with_real_clause_keys():
    rb = load_json(RULEBOOK_DIR / "passages.json")
    assert rb["label"].startswith("DEMO PARAPHRASE") and "NOT the text" in rb["label"]
    ids = [p["passage_id"] for p in rb["passages"]]
    assert len(ids) == len(set(ids)) and len(ids) >= 55
    for p in rb["passages"]:
        assert "demo paraphrase" in p["source"].lower(), p["passage_id"]
        assert p["corpus"] in ("rulebook", "sharia") and len(p["passage_text"]) < 600 and len(p["passage_text"]) > 60
        assert re.match(r"^(UCP 600 Art\. \d+(\([a-z]\))?(\([ivx]+\))?|ISBP 821 (Section [A-E][a-z ]*|C7)|AAOIFI SS \d+ .+|HSA Demo Resolution \d+|Bank Sharia Committee Demo Fatwa \d+|Demo examination policy EP-\d)$", p["clause"]), p["clause"]
    clauses = {p["clause"] for p in rb["passages"]}
    for needed in ("UCP 600 Art. 14(c)", "UCP 600 Art. 14(d)", "UCP 600 Art. 20(a)(iii)", "UCP 600 Art. 28(e)", "UCP 600 Art. 30", "UCP 600 Art. 16(c)", "ISBP 821 C7",
                   "AAOIFI SS 8 3/1/1", "AAOIFI SS 8 3/2/1"):
        assert needed in clauses
    sharia = [p for p in rb["passages"] if p["corpus"] == "sharia"]
    assert sharia and all(p["clause"].startswith("AAOIFI") for p in sharia if "Demo" not in p["source"])


def test_the_sharia_corpus_has_synthetic_hsa_and_bank_fatwa_passages_for_the_referral_scenarios():
    """CS22 run 2: the Sharia agent found no HSA or bank-fatwa passage to cite for the SH-1, SH-6 and SH-7 sequence deviation. Six clearly synthetic demo passages fill the gap."""
    rb = load_json(RULEBOOK_DIR / "passages.json")
    by_id = {p["passage_id"]: p for p in rb["passages"]}
    for pid in ("HSA-DEMO-1", "HSA-DEMO-2", "HSA-DEMO-3", "FATWA-DEMO-1", "FATWA-DEMO-2", "FATWA-DEMO-3"):
        p = by_id[pid]
        assert p["corpus"] == "sharia" and "Demo synthetic" in p["passage_text"] and "demo paraphrase" in p["source"].lower()
    assert all(by_id[i]["source"].startswith("HSA") for i in ("HSA-DEMO-1", "HSA-DEMO-2", "HSA-DEMO-3"))
    assert all("fatwa" in by_id[i]["source"].lower() for i in ("FATWA-DEMO-1", "FATWA-DEMO-2", "FATWA-DEMO-3"))
    assert "refers the case to the HSA" in by_id["HSA-DEMO-1"]["passage_text"]               # the sale-before-possession deviation of SH-1 (the pack of SH-6 and SH-7)


def test_every_expected_clause_exists_in_the_rulebook(scenarios):
    clauses = {p["clause"] for p in load_json(RULEBOOK_DIR / "passages.json")["passages"]}
    seen = set()
    for sid, sc in scenarios.items():
        blocks = [sc["expected"].get("verified_by_oracle", {})] + [v.get("expected", {}).get("verified_by_oracle", {}) for v in (sc.get("variants") or {}).values()]
        for blk in blocks:
            for f in blk.get("documentary_findings", []):
                for c in f["clauses"]:
                    assert c in clauses, f"{sid}: {c} is not in the rulebook"
                    seen.add(c)
    assert len(seen) >= 10


def test_paraphrase_does_not_reuse_long_runs_of_the_official_wording():
    """A cheap guard: no passage may contain the well-known opening phrases of the licensed text verbatim."""
    banned = ["Documentary Credit Practices", "international standard banking practice or other expression", "ICC Uniform Customs and Practice for Documentary Credits"]
    for p in load_json(RULEBOOK_DIR / "passages.json")["passages"]:
        for b in banned:
            assert b.lower() not in p["passage_text"].lower()


def test_murabaha_rules_cover_the_sequence_the_skill_describes():
    rules = {r["rule_id"]: r for r in load_json(REFERENCE_DIR / "murabaha_rules.json")["rows"]}
    assert rules["MR-POSSESSION-BEFORE-SALE"]["rule_json"] == {"type": "before", "first": "POSSESSION", "then": "SALE", "on_violation": "failed", "basis": "AAOIFI SS 8 3/1/1, 3/2/1"}
    assert set(rules["MR-REQUIRED-EVENTS"]["rule_json"]["events"]) == {"PROMISE", "PURCHASE", "POSSESSION", "SALE"}


# ---------------------------------------------------------------------------------------------------------------- seed tables and schema mapping
def _schema_tables() -> dict[str, dict[str, bool]]:
    """schema.table -> {column: required} parsed from the P04 files and any ext/ files (required = NOT NULL without DEFAULT, not IDENTITY)."""
    tables: dict[str, dict[str, bool]] = {}
    files = sorted(SCHEMA_DIR.glob("0*.sql")) + sorted(SCHEMA_DIR.glob("ext/*/*.sql"))
    for f in files:
        text = f.read_text(encoding="utf-8")
        for m in re.finditer(r"CREATE TABLE\s+([a-z]+\.[a-z_]+)\s*\(", text):
            depth, i = 1, m.end()
            while depth:
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
            body = re.sub(r"--[^\n]*", "", text[m.end():i - 1])          # comments may contain commas
            body = re.sub(r"'[^']*'", "''", body)                          # string literals too (a DEFAULT 'SAT,SUN')
            parts, buf, d = [], "", 0
            for ch in body:
                d += {"(": 1, ")": -1}.get(ch, 0)
                if ch == "," and d == 0:
                    parts.append(buf)
                    buf = ""
                else:
                    buf += ch
            parts.append(buf)
            cols: dict[str, bool] = {}
            for part in parts:
                line = re.sub(r"--.*", "", part).strip()
                if not line or re.match(r"(CONSTRAINT|INDEX|PRIMARY|UNIQUE|FOREIGN)\b", line, re.I):
                    continue
                name = line.split()[0]
                cols[name] = bool(re.search(r"\bNOT NULL\b", line, re.I)) and not re.search(r"\bDEFAULT\b|IDENTITY", line, re.I)
            tables[m[1]] = cols
        for m in re.finditer(r"ALTER TABLE\s+([a-z]+\.[a-z_]+)\s+ADD\s+([a-z_0-9]+)\s+([^\n;]*)", text):        # columns added by later phases (ext/pNN); names may hold digits (field_71d_text)
            tables.setdefault(m[1], {})[m[2]] = bool(re.search(r"\bNOT NULL\b", m[3], re.I)) and not re.search(r"\bDEFAULT\b", m[3], re.I)
    return tables


def test_seed_tables_fit_the_p04_schema():
    schema = _schema_tables()
    tables = seedtables.build_seed_tables(RUN_DATE)
    assert [t for t in tables if not t.startswith("_")] == seedtables.LOAD_ORDER
    for name in seedtables.LOAD_ORDER:
        assert name in schema, f"{name} is not defined in Demo/data/schema"
        rows = tables[name]
        assert rows, f"{name} has no rows"
        for r in rows:
            unknown = set(r) - set(schema[name])
            assert not unknown, f"{name}: columns {unknown} are not in the schema"
            required = {c for c, req in schema[name].items() if req}
            assert required <= set(r), f"{name}: required columns missing: {required - set(r)}"
            for col, val in r.items():
                if col.endswith("_json") and val is not None:
                    json.loads(val)


def test_keys_are_unique_and_foreign_keys_resolve():
    t = seedtables.build_seed_tables(RUN_DATE)
    for name, key in seedtables.TABLE_KEYS.items():
        keys = [tuple(r[k] for k in key) for r in t[name]]
        assert len(keys) == len(set(keys)), f"{name}: duplicate keys"
    ben = {r["beneficiary_id"] for r in t["tfs.beneficiary_record"]}
    lc = {r["credit_ref"] for r in t["tfs.lc_master"]}
    assert {r["beneficiary_id"] for r in t["tfs.lc_master"]} <= ben
    assert {r["credit_ref"] for r in t["tfs.contract"]} <= lc
    assert {r["contract_id"] for r in t["tfs.murabaha_event"]} <= {r["contract_id"] for r in t["tfs.contract"]}
    assert {r["contract_id"] for r in t["tfs.contract_term"]} <= {r["contract_id"] for r in t["tfs.contract"]}
    lv = {(r["publisher"], r["version_no"]) for r in t["scr.list_version"]}
    assert {(r["publisher"], r["version_no"]) for r in t["scr.sanctions_list_entry"]} <= lv
    assert {r["place"] for r in t["dir.holiday_calendar"]} == {r["place"] for r in t["dir.calendar_place"]} == {"Dubai"}


def test_scenario_index_and_lc_master_dates_are_relative_to_the_run_date():
    t = seedtables.build_seed_tables(RUN_DATE)
    index = {r["scenario_id"]: r for r in t["_scenario_index"]}
    assert len(index) == 52 and index["RJ-12"]["pack_id"] == "RJ-1" and index["RJ-12"]["own_pack"] is False and index["RJ-1"]["own_pack"] is True
    assert index["SC-3"]["variants"] == ["SC-3~name-mismatch", "SC-3~owner-listed"]
    later = seedtables.build_seed_tables(date(2026, 12, 14))
    first = {r["credit_ref"]: r for r in t["tfs.lc_master"]}
    second = {r["credit_ref"]: r for r in later["tfs.lc_master"]}
    assert first.keys() == second.keys()                       # the same credit references on every seed
    assert first["DLC-26-00001"]["expiry_date"] != second["DLC-26-00001"]["expiry_date"]
    assert all(r["field_46a_text"] and r["status"] == "active" for r in t["tfs.lc_master"])


def test_no_credit_asks_for_more_originals_or_copies_than_the_one_document_a_pack_presents():
    """A pack presents one of each document, so a 46A that asks for 'IN 3 ORIGINALS' / 'IN 3 COPIES' makes the clean happy path raise a material originals_and_copies finding (HP-1)."""
    import re
    t = seedtables.build_seed_tables(RUN_DATE)
    counts = {int(n) for r in t["tfs.lc_master"] for n in re.findall(r"\bIN (\d+) (?:ORIGINALS?|COPIES|COPY)\b", r["field_46a_text"])}
    assert counts == {1}
    assert all(re.search(r"SIGNED COMMERCIAL INVOICE IN 1 ORIGINAL\b", r["field_46a_text"]) for r in t["tfs.lc_master"] if "COMMERCIAL INVOICE" in r["field_46a_text"])


def test_seed_fails_fast_outside_the_calendar_coverage():
    with pytest.raises(CalendarCoverageError):
        seedtables.build_seed_tables(date(2026, 8, 30))
    with pytest.raises(CalendarCoverageError):
        seedtables.build_seed_tables(date(2027, 5, 3))


def test_fx_and_g4_rows_match_the_schema_defaults():
    t = seedtables.build_seed_tables(RUN_DATE)
    sql = (SCHEMA_DIR / "012_defaults.sql").read_text(encoding="utf-8")
    assert {r["currency"]: r["units_per_usd"] for r in t["dir.fx_rate"]} == {"USD": "1.00000000", "AED": "3.67250000", "EUR": "0.92000000"}
    assert "3.67250000" in sql and "0.92000000" in sql and "100000" in sql
    assert t["dir.app_setting"] == [{"setting_key": "G4_LIMIT_USD", "setting_value": "100000", "description": t["dir.app_setting"][0]["description"]}]


# ---------------------------------------------------------------------------------------------------------------- the credit's charges clause (MT700 field 71D, CS22 HP-1 RELEASE_NOT_SUBMITTED)
CHARGE_VECTORS = load_json(REFERENCE_DIR / "charge_clauses.json")


@pytest.mark.parametrize("row", CHARGE_VECTORS["rows"], ids=[r["id"] for r in CHARGE_VECTORS["rows"]])
def test_the_oracle_maps_every_shared_charge_vector_like_the_product_rule(row):
    """``tfdemo_common.charges`` (the product rule) is tested against the same file, so the oracle and the product cannot drift apart."""
    from tfdemo_dataset import oracle

    assert oracle.charge_bearer(row["clause"]) == row["bearer"]


def test_the_seeded_credits_carry_a_realistic_mix_of_charges_clauses():
    from tfdemo_dataset import oracle

    t = seedtables.build_seed_tables(RUN_DATE)
    lcs = t["tfs.lc_master"]
    assert all("field_71d_text" in r for r in lcs)                                    # the column is always written (None = silent), so every row has the same keys
    by_bearer: dict[str, list[str]] = {}
    for r in lcs:
        by_bearer.setdefault(str(oracle.charge_bearer(r["field_71d_text"])), []).append(r["credit_ref"])
    assert "None" not in by_bearer, "a seeded clause that cannot be mapped would park every release for a person"
    assert set(by_bearer) == {"SHAR", "CRED", "DEBT"}
    assert len(by_bearer["SHAR"]) > len(lcs) // 2                                     # most credits are shared-style
    assert len(by_bearer["CRED"]) >= 1 and len(by_bearer["DEBT"]) >= 1
    assert any(r["field_71d_text"] is None for r in lcs)                              # at least one silent credit (the stated default, not an ambiguity)
    shared = [r["field_71d_text"] for r in lcs if r["field_71d_text"] and oracle.charge_bearer(r["field_71d_text"]) == "SHAR"]
    assert shared and all("OUTSIDE THE ISSUING BANK'S COUNTRY" in s for s in shared)
    assert all(len(r["field_71d_text"]) <= 500 for r in lcs if r["field_71d_text"])  # the column is nvarchar(500)


def test_the_happy_paths_cover_each_bearer_and_the_silent_credit():
    t = seedtables.build_seed_tables(RUN_DATE)
    clause = {r["credit_ref"]: r["field_71d_text"] for r in t["tfs.lc_master"]}
    index = {r["scenario_id"]: r["credit_ref"] for r in t["_scenario_index"]}
    from tfdemo_dataset import oracle

    assert [oracle.charge_bearer(clause[index[s]]) for s in ("HP-1", "HP-2", "HP-3", "HP-4")] == ["SHAR", "DEBT", "CRED", "SHAR"]
    assert clause[index["HP-1"]] and clause[index["HP-4"]] is None                    # HP-1: a shared clause; HP-4: no clause at all


def test_the_schema_adds_the_charges_column_in_a_new_file_and_never_edits_an_applied_one():
    ext = (SCHEMA_DIR / "ext" / "p05" / "002_lc_charges_clause.sql").read_text(encoding="utf-8")
    assert "COL_LENGTH(N'tfs.lc_master', N'field_71d_text')" in ext and "ADD field_71d_text nvarchar(500) NULL" in ext
    view = (SCHEMA_DIR / "ext" / "p07" / "004_wf_credit_terms_charges.sql").read_text(encoding="utf-8")
    assert "CREATE OR ALTER VIEW wf.v_credit_terms" in view and view.rstrip().rstrip("GO").rstrip().endswith("field_71d_text\nFROM tfs.lc_master;")
    for applied in ("007_tfs_trade_finance.sql", "ext/p05/001_bank_systems_support.sql", "ext/p07/002_wf_gates_holds_views.sql"):
        assert "field_71d_text" not in (SCHEMA_DIR / applied).read_text(encoding="utf-8"), applied
