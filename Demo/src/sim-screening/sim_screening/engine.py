"""The deterministic screening engine: list matching, TBML rules, country risk. Pure functions over data loaded by the repository (nothing is read or written here).

The engine is the only matching authority (FR-SCR-15): an agent submits names and facts and receives scores, rule results and the list versions used. Thresholds come from
``scr.screening_config``; TBML rules are rows of ``scr.tbml_rule`` whose ``predicate_json`` selects one of the predicate kinds below and carries its parameters.

TBML predicate kinds (``predicate_json.kind``) and parameters
  ``unit_price_band``     goods whose unit price deviates from ``scr.commodity_price`` (matching HS prefix and unit, same currency) by more than the row's ``band_pct``;
                          optional ``direction`` (``both`` | ``over`` | ``under``)
  ``transshipment_risk``  a transhipment port in a country with tier >= ``min_tier`` (default 3) or flagged ``route_to_edd``
  ``vague_description``   a goods description with fewer than ``min_words`` (default 3) words, or made only of ``generic_terms``
  ``vessel_identity``     a vessel with no IMO, an IMO absent from ``scr.vessel_registry``, or a name that is neither the registry name nor a former name
  ``vessel_owner_listed`` the registered owner or manager of a vessel matches a list entry at or above the review threshold
  ``high_risk_corridor``  a party, port or flag country flagged ``route_to_edd``
  ``dual_use_goods``      a goods line classified ``dual_use`` or ``controlled`` by the goods rules
  ``description_terms``   a goods description that contains any of ``terms`` as a whole phrase (normalised like the goods rules: case, accents and punctuation ignored)
The result of a flag is the predicate's ``result`` (``flag`` | ``alert_recommended`` | ``edd``) or, when absent, ``alert_recommended`` for severity ``high`` and ``flag`` otherwise.

The dataset grammar (``Demo/data/dataset/reference/tbml_rules.json``) names the same predicates ``{"op": ..., "params": {...}, "reads": [...], "result": ...}``. ``canonical_predicate``
maps it to the kinds above, so a rule row seeded from the dataset and a rule row written in the kind grammar behave the same:

  ``unit_price_outside_band``         -> ``unit_price_band``       (``params.band_multiplier`` widens the band, ``params.direction`` limits the side)
  ``route_leg_country_tier_at_least`` -> ``transshipment_risk``    (``params.leg`` names the route leg, ``params.tier`` the minimum tier; the tier alone decides, the EDD flag does not)
  ``description_contains_any``        -> ``description_terms``     (``params.terms``)
  ``vessel_not_confirmed``            -> ``vessel_identity``       (``params.checks``: ``imo_not_found`` and ``name_imo_mismatch``)
  ``vessel_party_on_list``            -> ``vessel_owner_listed``   (``params.parties``: ``owner_name`` and ``manager_name``)
  ``any_country_route_to_edd``        -> ``high_risk_corridor``    (``params.scope``: ``parties``, ``route``, ``vessels``)

A predicate that names neither a known ``kind`` nor a known ``op`` produces no flag, and ``unknown_predicates`` lists it so a seed check can fail instead of silently dropping a rule.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from tfdemo_common.hashing import evidence_hash

from . import names
from .goods import GoodsClassification, GoodsRule, classify, description_words, hs_digits

ENTRY_TYPES_FOR = {"party": ("individual", "entity"), "vessel": ("vessel",), "vessel_owner": ("individual", "entity")}
TOOL_RESULT = {"clear": "no_match", "review": "potential_match", "potential_match": "potential_match"}
OUTCOME_RANK = {"clear": 0, "review": 1, "potential_match": 2}


# ------------------------------------------------------------------ data
@dataclass(frozen=True)
class ListEntry:
    publisher: str
    version_no: str
    entry_ref: str
    entry_type: str
    name: str
    aliases: tuple[str, ...]
    country: str | None
    identifiers: frozenset[str]


@dataclass(frozen=True)
class ListVersion:
    publisher: str
    version_no: str
    retrieved_at: str
    sha256: str


@dataclass(frozen=True)
class EngineConfig:
    settings_id: str
    thresholds_id: str
    match_threshold: float
    review_threshold: float
    engine_available: bool


@dataclass(frozen=True)
class TbmlRule:
    rule_id: str
    version_no: int
    name: str
    predicate: Mapping[str, Any]
    severity: str


@dataclass
class ScreeningData:
    config: EngineConfig
    versions: list[ListVersion]
    entries: list[ListEntry]
    tbml_rules: list[TbmlRule]
    vessels: Mapping[str, Mapping[str, Any]]            # imo -> registry row
    ports: Mapping[str, Mapping[str, Any]]              # unlocode -> row
    countries: Mapping[str, Mapping[str, Any]]          # iso2 -> row
    prices: list[Mapping[str, Any]]
    goods_rules: list[GoodsRule]

    def rule_set_version(self) -> str:
        return "tbml-" + evidence_hash(sorted((r.rule_id, r.version_no) for r in self.tbml_rules))[:12]


@dataclass
class EntityResult:
    entity_ref: str
    entity_type: str                     # party | vessel | vessel_owner
    role: str
    name: str
    outcome: str                         # clear | review | potential_match
    score: float
    entry: names.EntryMatch | None = None
    confirmed: bool = False

    @property
    def tool_result(self) -> str:
        if self.outcome == "clear":
            return "no_match"
        return "confirmed_match" if self.confirmed else "potential_match"


@dataclass
class TbmlFlag:
    rule_id: str
    title: str
    result: str
    facts: str


@dataclass
class RunOutcome:
    results: list[EntityResult]
    flags: list[TbmlFlag]
    route_to_edd: bool
    edd_reasons: list[str]
    classifications: list[GoodsClassification]
    value_amount: Decimal
    value_currency: str
    rule_set_version: str

    @property
    def overall(self) -> str:
        return max((r.outcome for r in self.results), key=lambda o: OUTCOME_RANK[o], default="clear")


# ------------------------------------------------------------------ list matching
def _entry_names(entry: ListEntry) -> list[tuple[str, str]]:
    return [("name", entry.name), *[("alias", a) for a in entry.aliases]]


def match_subject(
    *, entity_type: str, names_in: Sequence[tuple[str, str]], identifiers: Sequence[str], country: str | None, data: ScreeningData
) -> tuple[names.EntryMatch | None, float, bool]:
    """Best entry for a submitted subject: ``(match, score, confirmed)``. ``match`` is ``None`` when nothing scored above zero."""
    allowed = ENTRY_TYPES_FOR[entity_type]
    keys = names.identifier_keys(identifiers)
    best: names.EntryMatch | None = None
    for entry in data.entries:
        if entry.entry_type not in allowed:
            continue
        identifier_hit = bool(keys and keys & entry.identifiers)
        found = names.best_name_match([n for n in names_in if n[1]], _entry_names(entry))
        score, via, components, submitted, matched_text = 0.0, "name", {}, "", ""
        if found:
            score, via, pair, submitted, matched_text = found
            components = dict(pair.components)
        components["identifier"] = 1.0 if identifier_hit else 0.0
        if identifier_hit:
            score, via = 1.0, "identifier"
        if score <= 0:
            continue
        country_match = None if not (country and entry.country) else country.upper() == entry.country.upper()
        candidate = names.EntryMatch(
            entry.entry_ref, entry.publisher, entry.version_no, entry.name, round(score, 4), via, components, matched_text, submitted, identifier_hit, country_match,
        )
        if best is None or candidate.score > best.score or (candidate.score == best.score and candidate.identifier_match and not best.identifier_match):
            best = candidate
    if best is None:
        return None, 0.0, False
    return best, best.score, best.identifier_match


def outcome_for(score: float, config: EngineConfig) -> str:
    if score >= config.match_threshold:
        return "potential_match"
    if score >= config.review_threshold:
        return "review"
    return "clear"


def _decimal(value: Any) -> Decimal | None:
    try:
        d = Decimal(str(value).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


# ------------------------------------------------------------------ the run
def run_screening(inputs: Mapping[str, Any], data: ScreeningData) -> RunOutcome:
    cfg = data.config
    results: list[EntityResult] = []
    owner_hits: list[tuple[str, str, EntityResult]] = []     # (vessel_ref, role, result)

    for party in inputs.get("parties") or []:
        names_in = [("name", party.get("original_name") or ""), ("name", party.get("normalised_name") or "")]
        names_in += [("variant", v) for v in party.get("variants") or []]
        match, score, confirmed = match_subject(entity_type="party", names_in=names_in, identifiers=party.get("identifiers") or [], country=party.get("country"), data=data)
        outcome = outcome_for(score, cfg)
        results.append(EntityResult(str(party.get("party_ref") or ""), "party", str(party.get("role") or ""), str(party.get("original_name") or ""), outcome, score,
                                    match, confirmed and outcome != "clear"))

    for vessel in inputs.get("vessels") or []:
        ids = [f"IMO:{vessel['imo']}"] if vessel.get("imo") else []
        match, score, confirmed = match_subject(entity_type="vessel", names_in=[("name", vessel.get("name") or "")], identifiers=ids, country=vessel.get("flag"), data=data)
        outcome = outcome_for(score, cfg)
        results.append(EntityResult(str(vessel.get("vessel_ref") or ""), "vessel", "vessel", str(vessel.get("name") or ""), outcome, score, match, confirmed and outcome != "clear"))
        registry = data.vessels.get(str(vessel.get("imo") or ""))
        if registry:
            for role, key in (("owner", "owner_name"), ("manager", "manager_name")):
                owner = registry.get(key)
                if not owner:
                    continue
                o_match, o_score, o_conf = match_subject(entity_type="vessel_owner", names_in=[("name", owner)], identifiers=[], country=registry.get("flag"), data=data)
                o_outcome = outcome_for(o_score, cfg)
                if o_outcome != "clear":
                    res = EntityResult(f"{vessel.get('vessel_ref')}:{role}", "vessel_owner", role, str(owner), o_outcome, o_score, o_match, False)
                    results.append(res)
                    owner_hits.append((str(vessel.get("vessel_ref") or ""), role, res))

    classifications = [classify(g, data.goods_rules) for g in _goods_for_classification(inputs)]
    value, currency = _value_screened(inputs)
    flags = _evaluate_tbml(inputs, data, owner_hits, classifications)
    route_to_edd, reasons = _country_risk(inputs, data)
    return RunOutcome(results, flags, route_to_edd, reasons, classifications, value, currency, data.rule_set_version())


def _goods_for_classification(inputs: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"goods_ref": g.get("goods_ref"), "description": g.get("description"), "declared_hs": None, "candidate_hs": g.get("hs_candidates") or []} for g in inputs.get("goods") or []]


def _value_screened(inputs: Mapping[str, Any]) -> tuple[Decimal, str]:
    total, currency = Decimal("0"), ""
    for g in inputs.get("goods") or []:
        q, p = _decimal(g.get("quantity")), _decimal(g.get("unit_price"))
        if q is not None and p is not None and q >= 0 and p >= 0:
            total += q * p
            currency = currency or str(g.get("currency") or "").upper()
    return total.quantize(Decimal("0.0001")), (currency or "USD")


# ------------------------------------------------------------------ country risk
def _countries(inputs: Mapping[str, Any], data: ScreeningData, scope: Sequence[str] = ("parties", "route", "vessels")) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    if "parties" in scope:
        for p in inputs.get("parties") or []:
            if p.get("country"):
                found.append((str(p["country"]).upper(), f"party {p.get('party_ref')}"))
    if "route" in scope:
        for pt in inputs.get("ports") or []:
            row = data.ports.get(str(pt.get("unlocode") or "").upper())
            if row:
                found.append((str(row["country"]).upper(), f"{pt.get('role')} port {pt.get('unlocode')}"))
    if "vessels" in scope:
        for v in inputs.get("vessels") or []:
            if v.get("flag"):
                found.append((str(v["flag"]).upper(), f"vessel {v.get('vessel_ref')} flag"))
    return found


def _country_risk(inputs: Mapping[str, Any], data: ScreeningData) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    for iso, where in _countries(inputs, data):
        row = data.countries.get(iso)
        if row and bool(row.get("route_to_edd")):
            reasons.append(f"{iso} (tier {row.get('tier')}) via {where}")
    return bool(reasons), sorted(set(reasons))


# ------------------------------------------------------------------ TBML
KNOWN_KINDS = frozenset({"unit_price_band", "transshipment_risk", "vague_description", "vessel_identity", "vessel_owner_listed", "high_risk_corridor", "dual_use_goods", "description_terms"})
OP_TO_KIND = {
    "unit_price_outside_band": "unit_price_band",
    "route_leg_country_tier_at_least": "transshipment_risk",
    "description_contains_any": "description_terms",
    "vessel_not_confirmed": "vessel_identity",
    "vessel_party_on_list": "vessel_owner_listed",
    "any_country_route_to_edd": "high_risk_corridor",
}
TRANSHIP_ROLES = frozenset({"transhipment", "transshipment"})
VESSEL_CHECKS = ("imo_not_found", "name_imo_mismatch")
OWNER_PARTIES = {"owner_name": "owner", "manager_name": "manager"}
CORRIDOR_SCOPES = ("parties", "route", "vessels")


def canonical_predicate(predicate: Mapping[str, Any]) -> dict[str, Any]:
    """The predicate in the kind grammar. A kind-grammar predicate is returned as it is; a dataset predicate (``op`` and ``params``) is mapped (see the module docstring)."""
    if predicate.get("kind"):
        return dict(predicate)
    op = str(predicate.get("op") or "")
    kind = OP_TO_KIND.get(op)
    if kind is None:
        return {"kind": ""}
    params = predicate.get("params") or {}
    out: dict[str, Any] = {"kind": kind}
    if predicate.get("result"):
        out["result"] = predicate["result"]
    if kind == "unit_price_band":
        if params.get("direction"):
            out["direction"] = params["direction"]
        out["band_multiplier"] = params.get("band_multiplier", 1)
        if params.get("band_pct") is not None:
            out["band_pct"] = params["band_pct"]
    elif kind == "transshipment_risk":
        leg = str(params.get("leg") or "transhipment")
        out["roles"] = sorted(TRANSHIP_ROLES if leg in TRANSHIP_ROLES else {leg})
        out["min_tier"] = int(params.get("tier") or 3)
        out["tier_only"] = True
    elif kind == "description_terms":
        out["terms"] = list(params.get("terms") or [])
    elif kind == "vessel_identity":
        out["checks"] = [c for c in (params.get("checks") or VESSEL_CHECKS) if c in VESSEL_CHECKS]
    elif kind == "vessel_owner_listed":
        out["roles"] = sorted(OWNER_PARTIES[p] for p in (params.get("parties") or OWNER_PARTIES) if p in OWNER_PARTIES)
    elif kind == "high_risk_corridor":
        out["scope"] = [s for s in (params.get("scope") or ["parties", "route"]) if s in CORRIDOR_SCOPES]
    return out


def unknown_predicates(rules: Sequence[TbmlRule]) -> list[str]:
    """Ids of the rules whose predicate the engine cannot evaluate (neither a known ``kind`` nor a known ``op``)."""
    return sorted(r.rule_id for r in rules if canonical_predicate(r.predicate).get("kind") not in KNOWN_KINDS)


def _result_for(rule: TbmlRule) -> str:
    chosen = rule.predicate.get("result")
    if chosen in ("flag", "alert_recommended", "edd"):
        return str(chosen)
    return "alert_recommended" if rule.severity == "high" else "flag"


UNIT_ALIASES = {                                   # UN/ECE Recommendation 20 codes (what the extraction normalises to) and plain spellings of the units of ``scr.commodity_price``
    "kg": "kg", "kgm": "kg", "kgs": "kg",
    "pcs": "pcs", "pce": "pcs", "h87": "pcs", "nar": "pcs", "c62": "pcs", "ea": "pcs",
    "m": "m", "mtr": "m",
    "m2": "m2", "mtk": "m2", "sqm": "m2",
    "l": "l", "ltr": "l", "lt": "l",
}


def normalise_unit(unit: Any) -> str:
    """The unit of the reference-price table for a unit as stored or printed (``KGM`` gives ``kg``). A unit with no alias is compared as it is, so it matches only an equal reference unit: a tonne is
    not silently read as a kilogram (the price would be off by 1000)."""
    text = str(unit or "").strip().lower()
    return UNIT_ALIASES.get(text, text)


def _price_row(data: ScreeningData, hs_codes: Sequence[str], unit: str) -> Mapping[str, Any] | None:
    best: Mapping[str, Any] | None = None
    wanted = normalise_unit(unit)
    for row in data.prices:
        code = hs_digits(row["hs_code"])
        if normalise_unit(row["unit"]) != wanted:
            continue
        if any(c.startswith(code) or code.startswith(c) for c in hs_codes if c):
            if best is None or len(code) > len(hs_digits(best["hs_code"])):
                best = row
    return best


def _evaluate_tbml(inputs: Mapping[str, Any], data: ScreeningData, owner_hits: list[tuple[str, str, EntityResult]], classes: Sequence[GoodsClassification]) -> list[TbmlFlag]:
    flags: list[TbmlFlag] = []
    for rule in sorted(data.tbml_rules, key=lambda r: (r.rule_id, r.version_no)):
        pred = canonical_predicate(rule.predicate)
        kind = str(pred.get("kind") or "")
        result = _result_for(rule)
        facts: list[str] = []
        if kind == "unit_price_band":
            direction = str(pred.get("direction") or "both")
            multiplier = _decimal(pred.get("band_multiplier")) or Decimal(1)
            for g in inputs.get("goods") or []:
                price, qty = _decimal(g.get("unit_price")), _decimal(g.get("quantity"))
                codes = [hs_digits(c) for c in g.get("hs_candidates") or []]
                row = _price_row(data, codes, str(g.get("unit") or "")) if price is not None and qty is not None else None
                if row is None or str(row.get("currency") or "").upper() != str(g.get("currency") or "").upper() or _decimal(row["reference_price"]) in (None, Decimal(0)):
                    continue
                ref = _decimal(row["reference_price"])
                deviation = (price - ref) / ref * 100
                band = (_decimal(pred.get("band_pct")) or _decimal(row["band_pct"]) or Decimal(0)) * multiplier
                outside = abs(deviation) > band and (direction == "both" or (direction == "over" and deviation > 0) or (direction == "under" and deviation < 0))
                if outside:
                    facts.append(f"{g.get('goods_ref')}: unit price {price} {g.get('currency')}/{g.get('unit')} against reference {ref} (band +/-{band.normalize():f}%): deviation {deviation:+.1f}%")
        elif kind == "transshipment_risk":
            min_tier = int(pred.get("min_tier") or 3)
            roles = set(pred.get("roles") or TRANSHIP_ROLES)
            for pt in inputs.get("ports") or []:
                if pt.get("role") not in roles:
                    continue
                port = data.ports.get(str(pt.get("unlocode") or "").upper())
                country = data.countries.get(str(port["country"]).upper()) if port else None
                if country and (int(country["tier"]) >= min_tier or (not pred.get("tier_only") and bool(country.get("route_to_edd")))):
                    facts.append(f"transhipment via {pt.get('unlocode')} ({port['country']}, tier {country['tier']})")
        elif kind == "vague_description":
            min_words = int(pred.get("min_words") or 3)
            generic = {description_words(t) for t in pred.get("generic_terms") or []}
            for g in inputs.get("goods") or []:
                words = description_words(str(g.get("description") or ""))
                if len(words.split()) < min_words or words in generic:
                    facts.append(f"{g.get('goods_ref')}: description has {len(words.split())} word(s), not specific enough to classify")
        elif kind == "description_terms":
            terms = [t for t in (description_words(str(t)) for t in pred.get("terms") or []) if t]
            for g in inputs.get("goods") or []:
                words = description_words(str(g.get("description") or ""))
                hit = next((t for t in terms if re.search(rf"(?:^| ){re.escape(t)}(?: |$)", words)), None)
                if hit:
                    facts.append(f"{g.get('goods_ref')}: description contains the non-specific term '{hit}'")
        elif kind == "vessel_identity":
            checks = set(pred.get("checks") or VESSEL_CHECKS)
            for v in inputs.get("vessels") or []:
                imo = str(v.get("imo") or "")
                row = data.vessels.get(imo)
                if not imo:
                    if "imo_not_found" in checks:
                        facts.append(f"{v.get('vessel_ref')}: no IMO number submitted")
                elif row is None:
                    if "imo_not_found" in checks:
                        facts.append(f"{v.get('vessel_ref')}: IMO {imo} not found in the registry")
                elif "name_imo_mismatch" in checks:
                    known = {names.normalise_name(row["name"])} | {names.normalise_name(n) for n in (row.get("former_names") or [])}
                    if names.normalise_name(str(v.get("name") or "")) not in known:
                        facts.append(f"{v.get('vessel_ref')}: name '{v.get('name')}' does not match the registry name for IMO {imo}")
        elif kind == "vessel_owner_listed":
            roles = set(pred.get("roles") or OWNER_PARTIES.values())
            for vessel_ref, role, res in owner_hits:
                if role in roles:
                    facts.append(f"{vessel_ref}: registered {role} matches list entry {res.entry.entry_ref if res.entry else '?'} (score {res.score:.4f})")
        elif kind == "high_risk_corridor":
            for iso, where in _countries(inputs, data, tuple(pred.get("scope") or CORRIDOR_SCOPES)):
                row = data.countries.get(iso)
                if row and bool(row.get("route_to_edd")):
                    facts.append(f"{iso} (tier {row['tier']}) via {where}")
        elif kind == "dual_use_goods":
            for c in classes:
                if "dual_use" in c.classes or "controlled" in c.classes:
                    facts.append(f"{c.goods_ref}: classified {', '.join(c.classes)}")
        if facts:
            flags.append(TbmlFlag(rule.rule_id, rule.name, result, "; ".join(sorted(set(facts)))[:900]))
    return flags


