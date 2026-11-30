"""The classification of every table, the reset order against the foreign keys, and the SQL writes."""

from __future__ import annotations

import pytest

import schema_catalog
from tfdemo_seed import plan
from tfdemo_seed.errors import SqlError
from tfdemo_seed.store import Store


# ------------------------------------------------------------------ classification
def test_every_table_of_the_schema_files_is_classified_exactly_once(tables):
    classified = list(plan.ALL_CLASSIFIED)
    assert len(classified) == len(set(classified)), sorted(t for t in classified if classified.count(t) > 1)
    assert sorted(set(tables) - set(classified)) == [], "a table the reset and the seed do not know"
    assert sorted(set(classified) - set(tables)) == [], "a classified table that no schema file creates"


def test_the_ledger_tables_are_exactly_the_ones_the_schema_declares_append_only(tables):
    assert sorted(t.name for t in tables.values() if t.ledger) == sorted(plan.LEDGER) == ["apr.approval_token", "wf.journal"]


def test_a_ledger_table_is_never_in_the_reset_plan():
    assert not set(plan.LEDGER) & set(plan.RUNTIME)
    assert not set(plan.LEDGER) & (set(plan.RETAINED) | set(plan.SCENARIO) | set(plan.REFERENCE_SEEDED))


def test_the_reset_deletes_children_before_parents(tables):
    order = {t: i for i, t in enumerate(plan.RUNTIME)}
    assert len(order) == len(plan.RUNTIME)
    for t in plan.RUNTIME:
        for _cols, parent in tables[t].fks:
            if parent in order:
                assert order[t] < order[parent], f"{t} must be deleted before {parent}"
            else:
                assert parent in set(plan.REFERENCE_SEEDED) | set(plan.SCENARIO) | set(plan.RETAINED), f"{t} references {parent}, which the reset keeps for no declared reason"


def test_nothing_that_survives_a_reset_references_a_table_the_reset_empties(tables):
    runtime = set(plan.RUNTIME)
    for t in tables.values():
        if t.name in runtime:
            continue
        for _cols, parent in t.fks:
            assert parent not in runtime, f"{t.name} would be left pointing at emptied {parent}"


def test_replay_protection_and_the_kill_switches_survive_a_reset():
    assert {"cbs.used_nonce", "pay.used_nonce", "tfs.used_nonce", "wf.used_nonce", "tf.agent_switch"} <= set(plan.RETAINED)
    assert "dir.user_directory" in plan.DIRECTORY and "dir.user_directory" not in plan.RUNTIME


def test_the_switches_have_defaults_that_validate():
    for name, sw in plan.SWITCHES.items():
        assert name.startswith("SIM_") and sw.validate(sw.default) == sw.default
    with pytest.raises(ValueError):
        plan.SWITCHES["SIM_SCR_ENGINE_AVAILABLE"].validate("maybe")
    with pytest.raises(ValueError):
        plan.SWITCHES["SIM_TF_FEE_QUOTE_TTL_MINUTES"].validate("-1")
    assert plan.SWITCHES["SIM_TF_FEE_QUOTE_TTL_MINUTES"].validate("0") == "0"
    assert plan.SWITCHES["SIM_SCR_ENGINE_AVAILABLE"].validate(" FALSE ") == "false"


def test_every_switch_is_a_key_a_simulator_reads():
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[3] / "src"
    text = "\n".join(p.read_text(encoding="utf-8") for p in src.glob("sim-*/sim_*/*.py"))
    for name in plan.SWITCHES:
        assert re.search(rf'"{name}"', text), f"no simulator reads {name}"


# ------------------------------------------------------------------ the SQL text
class Spy:
    def __init__(self):
        self.calls = []
        self.rowcount = 3

    def cursor(self):
        return self

    def execute(self, sql, params):
        self.calls.append((sql, params))

    def fetchone(self):
        return (1,)

    def close(self):
        pass


def test_the_tsql_upsert_is_one_parameterised_batch_that_orders_its_parameters():
    spy = Spy()
    Store(spy).upsert("scr.country_risk", ["iso2"], {"iso2": "AE", "tier": 1, "route_to_edd": False, "label": "United Arab Emirates"})
    ((sql, params),) = spy.calls
    assert sql == ("IF EXISTS (SELECT 1 FROM scr.country_risk WHERE iso2 = ?) UPDATE scr.country_risk SET tier = ?, route_to_edd = ?, label = ? WHERE iso2 = ? "
                   "ELSE INSERT INTO scr.country_risk (iso2, tier, route_to_edd, label) VALUES (?, ?, ?, ?)")
    assert params == ["AE", 1, 0, "United Arab Emirates", "AE", "AE", 1, 0, "United Arab Emirates"]


def test_a_table_that_is_all_key_is_inserted_if_absent():
    spy = Spy()
    Store(spy).upsert("tfs.contract_term", ["contract_id", "term_key"], {"contract_id": "C1", "term_key": "k"})
    assert spy.calls[0][0] == "IF NOT EXISTS (SELECT 1 FROM tfs.contract_term WHERE contract_id = ? AND term_key = ?) INSERT INTO tfs.contract_term (contract_id, term_key) VALUES (?, ?)"


@pytest.mark.parametrize("bad", ["scr", "scr.x;drop", "SCR.Table", "a.b.c", "scr.tbl--"])
def test_table_names_are_validated(bad):
    with pytest.raises(ValueError):
        Store(Spy()).upsert(bad, ["a"], {"a": 1})


def test_column_names_are_validated_and_values_are_never_in_the_text():
    spy = Spy()
    with pytest.raises(ValueError):
        Store(spy).upsert("scr.port_code", ["locode"], {"locode": "X", "name; DROP TABLE x": "y"})
    Store(spy).upsert("scr.port_code", ["locode"], {"locode": "AEJEA'; --", "name": "Jebel Ali", "country": "AE"})
    assert "AEJEA" not in spy.calls[0][0] and "Jebel" not in spy.calls[0][0]


def test_the_store_refuses_any_write_to_a_ledger_table_in_any_form():
    spy = Spy()
    store = Store(spy)
    for sql in ("DELETE FROM apr.approval_token", "delete from wf.journal where 1=1", "UPDATE wf.journal SET actor = 'x'", "TRUNCATE TABLE apr.approval_token", "INSERT INTO wf.journal (a) VALUES (1)",
                "DROP TABLE apr.approval_token", "ALTER TABLE wf.journal ADD c int"):
        with pytest.raises(SqlError):
            store.execute(sql)
    with pytest.raises(SqlError):
        store.delete_all("wf.journal")
    with pytest.raises(SqlError):
        store.delete_in("apr.approval_token", "token_id", ["x"])
    assert spy.calls == []
    store.execute("SELECT COUNT(*) FROM apr.approval_token")                      # a read is fine
    assert len(spy.calls) == 1


def test_a_driver_failure_is_reported_by_type_only():
    class Boom(Spy):
        def execute(self, sql, params):
            raise RuntimeError("Conversion failed for value 'secret-value'")

    with pytest.raises(SqlError) as err:
        Store(Boom()).execute("SELECT 1")
    assert "secret-value" not in str(err.value) and "RuntimeError" in str(err.value)


# ------------------------------------------------------------------ behaviour on SQLite
@pytest.fixture
def store(tables):
    raw = schema_catalog.create_database(tables)

    class Conn:
        def cursor(self):
            return raw.cursor()

        def close(self):
            pass

    s = Store(Conn(), "sqlite")
    s.raw = raw
    return s


def test_an_upsert_inserts_then_updates_then_changes_nothing(store):
    row = {"iso2": "XQ", "tier": 4, "route_to_edd": 1, "label": "Qarvenia"}
    store.upsert("scr.country_risk", ["iso2"], row)
    store.upsert("scr.country_risk", ["iso2"], row)
    assert store.rows("SELECT iso2, tier, route_to_edd, label FROM scr.country_risk") == [("XQ", 4, 1, "Qarvenia")]
    store.upsert("scr.country_risk", ["iso2"], {**row, "tier": 3, "label": "changed"})
    assert store.rows("SELECT tier, label FROM scr.country_risk") == [(3, "changed")]


def test_a_composite_key_and_an_all_key_row(store):
    store.upsert("dir.holiday_calendar", ["place", "calendar_date"], {"place": "Dubai", "calendar_date": "2026-12-02", "name": "National Day", "is_banking_day": 0})
    store.upsert("dir.holiday_calendar", ["place", "calendar_date"], {"place": "Dubai", "calendar_date": "2026-12-03", "name": "x", "is_banking_day": 0})
    store.upsert("dir.holiday_calendar", ["place", "calendar_date"], {"place": "Dubai", "calendar_date": "2026-12-02", "name": "renamed", "is_banking_day": 0})
    assert store.rows("SELECT calendar_date, name FROM dir.holiday_calendar ORDER BY calendar_date") == [("2026-12-02", "renamed"), ("2026-12-03", "x")]
    store.upsert("tfs.contract_term", ["contract_id", "term_key"], {"contract_id": "C", "term_key": "k", "term_value": "v"})
    store.upsert("tfs.contract_term", ["contract_id", "term_key"], {"contract_id": "C", "term_key": "k", "term_value": "v"})
    assert store.scalar("SELECT COUNT(*) FROM tfs.contract_term") == 1


def test_insert_if_absent_never_overwrites(store):
    row = {"catalogue_version": "fields-v1", "field_id": "f", "document_type": "d", "label": "mine", "data_type": "text", "required": 0}
    store.insert_if_absent("doc.field_catalogue", ["catalogue_version", "field_id", "document_type"], row)
    store.insert_if_absent("doc.field_catalogue", ["catalogue_version", "field_id", "document_type"], {**row, "label": "other"})
    assert store.rows("SELECT label FROM doc.field_catalogue") == [("mine",)]


def test_delete_in_chunks_and_delete_not_in(store):
    for i in range(1000):
        store.upsert("tfs.contract_term", ["contract_id", "term_key"], {"contract_id": f"C{i}", "term_key": "k", "term_value": "v"})
    assert store.delete_in("tfs.contract_term", "contract_id", [f"C{i}" for i in range(900)]) == 900
    assert store.scalar("SELECT COUNT(*) FROM tfs.contract_term") == 100
    assert store.delete_not_in("tfs.contract_term", {"term_key": "k"}, "contract_id", ["C950", "C951"]) == 98
    assert store.delete_not_in("tfs.contract_term", {"term_key": "k"}, "contract_id", []) == 2


def test_delete_all_reports_a_missing_table_as_none(store):
    store.upsert("tfs.sim_fault_state", ["fault_key"], {"fault_key": "SIM_TF_REFUSAL_FAULT", "calls_served": 4})
    assert store.delete_all("tfs.sim_fault_state") == 1 and store.delete_all("tfs.sim_fault_state") == 0
    store.raw.execute("DROP TABLE tfs.sim_fault_state")
    assert store.delete_all("tfs.sim_fault_state") is None
