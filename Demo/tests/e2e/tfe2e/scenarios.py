"""Scenario definitions (``Demo/data/dataset/scenarios/*.yaml``) and the prepared packs they register."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import yaml

from .config import DEMO_ROOT, SCENARIO_DIR

ID_RE = re.compile(r"^[A-Z]{2,3}-\d{1,2}[a-z]?$")


@dataclass
class Scenario:
    id: str
    seq: int
    title: str
    tier: str
    family: str
    pack: Any                                   # "own" or {"from": "<scenario id>"}
    actions: list[dict[str, Any]]
    expected: dict[str, Any]
    variants: dict[str, Any] = field(default_factory=dict)
    simulator_settings: dict[str, Any] = field(default_factory=dict)
    reference_data_update: dict[str, Any] = field(default_factory=dict)
    path: Path | None = None
    _origin: "Scenario | None" = field(default=None, repr=False, compare=False)

    @property
    def critical(self) -> bool:
        return self.tier == "critical"

    @property
    def pack_id(self) -> str:
        return self.pack["from"] if isinstance(self.pack, dict) else self.id

    @property
    def runtime(self) -> dict[str, Any]:
        return self.expected.get("runtime") or {}

    @property
    def oracle(self) -> dict[str, Any]:
        """What the independent oracle computed for the pack: the scenario's own block, else the block of the scenario whose pack it reuses (``pack: {from: X}``)."""
        own = self.expected.get("verified_by_oracle") or {}
        if own or self._origin is None:
            return own
        return self._origin.oracle


def load_scenario(path: Path) -> Scenario:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    sid = data["id"]
    if not ID_RE.match(sid):
        raise ValueError(f"{path.name}: bad scenario id {sid!r}")
    return Scenario(
        id=sid, seq=int(data.get("seq", 0)), title=str(data.get("title", "")), tier=str(data.get("tier", "best-effort")), family=str(data.get("family", sid.split("-")[0])),
        pack=data.get("pack", "own"), actions=list(data.get("actions") or []), expected=dict(data.get("expected") or {}), variants=dict(data.get("variants") or {}),
        simulator_settings=dict(data.get("simulator_settings") or {}), reference_data_update=dict(data.get("reference_data_update") or {}), path=path,
    )


def load_scenarios(directory: Path | None = None, *, ids: Iterable[str] | None = None, critical_only: bool = False) -> list[Scenario]:
    """All scenario files in catalogue order (``seq``), optionally filtered. An unknown id in ``ids`` is an error, never a silent skip."""
    directory = directory or SCENARIO_DIR
    found = [load_scenario(p) for p in sorted(directory.glob("*.yaml")) if not p.name.startswith("_")]
    found.sort(key=lambda s: (s.seq, s.id))
    by_id = {s.id: s for s in found}
    for s in found:                                         # a scenario that reuses another's pack reads that scenario's oracle
        if isinstance(s.pack, dict) and s.pack.get("from") in by_id:
            s._origin = by_id[s.pack["from"]]
    if ids:
        wanted = [i.strip() for i in ids if i.strip()]
        known = {s.id for s in found}
        unknown = [i for i in wanted if i not in known]
        if unknown:
            raise KeyError(f"unknown scenario id(s): {', '.join(unknown)}")
        found = [s for s in found if s.id in set(wanted)]
    if critical_only:
        found = [s for s in found if s.critical]
    return found


BASELINE_PERSONAS = ("tradeops", "auditor")     # every presentation is registered by the trade-ops officer and read back through the auditor ("system" and "runner" actors read through the auditor)


def personas_needed(scenarios: Iterable[Scenario], *, everyone: bool = False) -> list[str]:
    """The personas that will sign in for these scenarios: every ``actor`` of their actions and variants, plus the baseline, plus the personas the end-of-run snapshot reads for them (the recipients'
    notice feeds, payments operations: ``evidence.snapshot_plan``). They are known before the run, so a missing Temporary Access Pass fails before anything starts. ``everyone`` (the security suite) adds all 11."""
    from .evidence import snapshot_plan
    from .personas import PERSONAS

    found: set[str] = set(PERSONAS) if everyone else set(BASELINE_PERSONAS)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            actor = node.get("actor")
            if isinstance(actor, str) and actor in PERSONAS:
                found.add(actor)
            for v in node.values():
                walk(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                walk(v)

    for s in scenarios:
        walk(s.actions)
        walk(s.variants)
        found.update(p for p in snapshot_plan(s.runtime).personas if p in PERSONAS)
    return sorted(found)


# ---------------------------------------------------------------------------------------------------------------- packs
@dataclass
class PackDoc:
    blob_name: str
    filename: str
    declared_type: str
    language_hint: str | None
    raw: bool = False                           # a withheld raw file (the EICAR test file of INT-1) unless the seed ran with -IncludeEicar


@dataclass
class PackInfo:
    pack_id: str
    scenario_id: str
    credit_ref: str
    presentation_date: str | None
    amount: str
    currency: str
    place: str
    documents: list[PackDoc]
    charges_clause: str | None = None           # the credit's field 71D (MT700 charges clause); None = a credit silent on charges
    charge_bearer: str | None = None            # what the dataset oracle derives from that clause (SHAR, CRED, DEBT); None = the clause cannot be mapped

    def to_json(self) -> dict[str, Any]:
        return {"pack_id": self.pack_id, "scenario_id": self.scenario_id, "credit_ref": self.credit_ref, "presentation_date": self.presentation_date, "amount": self.amount,
                "currency": self.currency, "place": self.place, "charges_clause": self.charges_clause, "charge_bearer": self.charge_bearer,
                "documents": [{"blob_name": d.blob_name, "file": d.filename, "declared_type": d.declared_type, "language_hint": d.language_hint, "raw": d.raw} for d in self.documents]}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "PackInfo":
        return cls(d["pack_id"], d.get("scenario_id", d["pack_id"]), d["credit_ref"], d.get("presentation_date"), str(d["amount"]), d["currency"], d.get("place", "Dubai"),
                   [PackDoc(x["blob_name"], x.get("file", x["blob_name"].split("/")[-1]), x["declared_type"], x.get("language_hint"), bool(x.get("raw"))) for x in d["documents"]],
                   d.get("charges_clause"), d.get("charge_bearer"))


class PackCatalog:
    def __init__(self, run_date: str, packs: dict[str, PackInfo]) -> None:
        self.run_date = run_date
        self._packs = packs

    def get(self, pack_id: str) -> PackInfo:
        try:
            return self._packs[pack_id]
        except KeyError:
            raise KeyError(f"no prepared pack '{pack_id}' for run date {self.run_date}") from None

    def has(self, pack_id: str) -> bool:
        return pack_id in self._packs

    def ids(self) -> list[str]:
        return sorted(self._packs)

    def to_json(self) -> dict[str, Any]:
        return {"schema": "tfe2e-pack-catalog-v1", "run_date": self.run_date, "packs": [p.to_json() for p in self._packs.values()]}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "PackCatalog":
        return cls(data["run_date"], {p["pack_id"]: PackInfo.from_json(p) for p in data["packs"]})

    @classmethod
    def from_file(cls, path: Path) -> "PackCatalog":
        return cls.from_json(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_generator(cls, run_date: str, generator_root: Path | None = None, scenarios: list[Scenario] | None = None) -> "PackCatalog":
        """The same resolution the seed performs in the job (``tfdemo_dataset.packs.scenario_packs`` is deterministic for a run date), without rendering any PDF."""
        root = generator_root or (DEMO_ROOT / "data" / "generator")
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        try:
            from tfdemo_dataset.packs import scenario_packs          # type: ignore[import-not-found]
            from tfdemo_dataset.oracle import charge_bearer          # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                f"the dataset generator could not be imported ({exc}). Install its lock into the e2e environment: "
                "uv pip install --python Demo/.build/e2e-venv/Scripts/python.exe --require-hashes -r Demo/data/generator/requirements-dev.lock, "
                "or pass --pack-catalog <file> made on a machine that has it (python -m tfe2e packs --run-date ... --out file)") from exc
        oracle_limit: dict[str, dict[str, Any]] = {}
        for s in (scenarios if scenarios is not None else load_scenarios()):
            lim = (s.oracle or {}).get("limit")
            if lim and s.pack == "own":
                oracle_limit[s.id] = lim
        d = date.fromisoformat(run_date)
        packs: dict[str, PackInfo] = {}
        for res in scenario_packs(d):
            origin = res.pack_id.split("~")[0]
            lim = oracle_limit.get(origin) or {}
            amount = str(lim.get("amount") or res.lc_master["amount"])
            currency = str(lim.get("currency") or res.lc_master["currency"])
            amount = format(Decimal(amount).normalize(), "f")         # "46000.0000" and "46000.00" are the same amount; the API takes at most four decimals
            docs = [PackDoc(f"{res.pack_id}/{x.filename}", x.filename, x.declared_type, x.language_hint or None, raw=(x.variant == "raw")) for x in res.documents]
            clause = res.lc_master.get("field_71d_text")
            packs[res.pack_id] = PackInfo(res.pack_id, res.scenario_id, res.credit["credit_ref"], res.presentation_date.isoformat() if res.presentation_date else None,
                                          amount, currency, str((res.scenario.get("presentation") or {}).get("place", "Dubai")), docs, clause, charge_bearer(clause))
        return cls(run_date, packs)
