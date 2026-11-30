"""Shared fixtures: build every pack once per session for a fixed run date (a Monday inside the holiday-table coverage)."""

from __future__ import annotations

from datetime import date

import pytest

from tfdemo_dataset import packs
from tfdemo_dataset.bankcal import BankingCalendar
from tfdemo_dataset.deal import deep_merge, load_scenarios
from tfdemo_dataset.fx import FxTable

RUN_DATE = date(2026, 11, 23)

# Details section 11: the 52 catalogue scenarios and the 23 demo-critical ones (council C9a).
CATALOGUE_IDS = (
    ["HP-1", "HP-2", "HP-3", "HP-4"]
    + [f"RJ-{n}" for n in range(1, 13)]
    + [f"SH-{n}" for n in range(1, 9)]
    + [f"SC-{n}" for n in range(1, 11)]
    + ["RL-1", "RL-1b", "RL-2", "RL-3", "RL-4", "RL-5"]
    + ["WF-1", "WF-1b", "WF-2", "WF-2b", "WF-3", "WF-4", "WF-5", "WF-6", "WF-7", "WF-8"]
    + ["INT-1", "INT-2"]
)
CRITICAL_IDS = ["HP-1", "HP-2", "HP-4", "RJ-1", "RJ-9", "RJ-12", "SH-1", "SH-6", "SH-7", "SC-1", "SC-9", "SC-10", "RL-1b", "RL-4", "RL-5", "WF-1b", "WF-2", "WF-2b",
                "WF-3", "WF-5", "WF-6", "WF-8", "INT-1"]


@pytest.fixture(scope="session")
def cal() -> BankingCalendar:
    return BankingCalendar()


@pytest.fixture(scope="session")
def fx() -> FxTable:
    return FxTable()


@pytest.fixture(scope="session")
def scenarios() -> dict:
    return load_scenarios()


@pytest.fixture(scope="session")
def built(cal, fx) -> dict:
    """pack_id -> Pack (resolved + rendered) for RUN_DATE."""
    out = {}
    for res in packs.scenario_packs(RUN_DATE, None, cal, fx):
        out[res.pack_id] = packs.build_pack(res)
    return out


def expected_for(scenarios: dict, pack_id: str) -> dict:
    """The oracle-verifiable expectations of a pack; a variant's own ``expected`` block overrides the scenario's."""
    sid, _, variant = pack_id.partition("~")
    sc = scenarios[sid]
    if variant:
        sc = deep_merge(sc, sc["variants"][variant])
    return sc["expected"].get("verified_by_oracle", {})
