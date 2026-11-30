"""Evaluate a generated pack with the oracle and compare it with the scenario's ``expected.verified_by_oracle`` block."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from . import oracle
from .bankcal import BankingCalendar
from .fx import FxTable
from .packs import Pack


def parse_pack(pack: Pack) -> dict[str, oracle.ParsedDoc]:
    return {f.key: oracle.parse_document(f.key, f.declared_type, f.variant, f.data) for f in pack.files if f.variant != "raw"}


def evaluate(pack: Pack, cal: BankingCalendar | None = None, fx: FxTable | None = None, extra_list_entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cal, fx = cal or BankingCalendar(), fx or FxTable()
    res = pack.resolved
    docs = parse_pack(pack)
    presented = [f.declared_type for f in pack.files]
    P = res.presentation_date
    findings = oracle.examine(res.lc_master, presented, docs, P, cal, fx) if P else []
    scr = oracle.tbml_and_route(docs, fx, oracle.screening(docs, extra_entries=extra_list_entries))
    inv = next((d for d in docs.values() if d.doc_type == "commercial_invoice"), None)
    goods = oracle.classify_goods(inv.get("hs_codes_declared"), inv.get("goods_description")) if inv else {"class": "none", "rule_id": None, "needs_human": False}
    doc_events = oracle.events_from_documents(docs)
    events = res.events
    return {
        "pre_checks_failed": sorted({f.pre_check for f in findings if f.pre_check}),
        "documentary_findings": sorted(({"category": f.category, "clauses": sorted(f.clauses), "documents": sorted(f.documents), "severity": f.severity} for f in findings),
                                       key=lambda x: (x["category"], x["clauses"], x["documents"])),
        "sharia_flags": oracle.sharia_flags(res.lc_master, docs),
        "structure_observations": oracle.structure_observations(docs, events),
        "murabaha_sequence": oracle.murabaha_sequence(events),
        "murabaha_sequence_from_documents": oracle.murabaha_sequence(doc_events) if events else "n/a",
        "goods": {"classification": goods["class"], "needs_human": goods["needs_human"]},
        "goods_rule_id": goods["rule_id"],
        "screening": {"overall_outcome": scr["overall_outcome"], "matches": scr["matches"], "tbml_flags": scr["tbml_flags"], "route_to_edd": scr["route_to_edd"]},
        "limit": oracle.limit(docs, fx),
        "charge_bearer": oracle.charge_bearer(res.lc_master.get("field_71d_text")),
        "release_flags": _release_flags(docs, res),
        "notify_conflicts": sorted(d.key for d in docs.values() if d.doc_type == "bill_of_lading" and oracle.notify_mismatch(oracle.credit_view(res.lc_master), d)),
        "_docs": docs,
    }


def _release_flags(docs: dict[str, oracle.ParsedDoc], res) -> list[str]:
    flags = []
    dr = next((d for d in docs.values() if d.doc_type == "draft"), None)
    if dr:
        payee = dr.get("payee")
        m = re.match(r"Pay to the order of (.+?)(?:, account .*)?$", payee)
        if m and m[1].strip().lower() != "ourselves" and res.beneficiary.get("bank_name"):
            if oracle.name_similarity(m[1], res.beneficiary["bank_name"]) < 0.9:
                flags.append("settlement_instruction_names_other_bank")
    return flags


def _norm_expected_findings(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(({"category": i["category"], "clauses": sorted(i["clauses"]), "documents": sorted(i.get("documents", [])), "severity": i.get("severity", "material")} for i in items),
                  key=lambda x: (x["category"], x["clauses"], x["documents"]))


def compare(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    """Problems (empty when every oracle-verifiable expectation holds)."""
    p: list[str] = []
    if _norm_expected_findings(expected.get("documentary_findings", [])) != actual["documentary_findings"]:
        p.append(f"documentary findings differ: expected {_norm_expected_findings(expected.get('documentary_findings', []))} actual {actual['documentary_findings']}")
    if sorted(expected.get("pre_checks_failed", [])) != actual["pre_checks_failed"]:
        p.append(f"pre-checks differ: expected {expected.get('pre_checks_failed')} actual {actual['pre_checks_failed']}")
    if sorted(expected.get("sharia_flags", [])) != actual["sharia_flags"]:
        p.append(f"sharia flags differ: expected {expected.get('sharia_flags')} actual {actual['sharia_flags']}")
    if sorted(expected.get("structure_observations", [])) != actual["structure_observations"]:
        p.append(f"structure observations differ: expected {expected.get('structure_observations')} actual {actual['structure_observations']}")
    if expected.get("murabaha_sequence", "n/a") != actual["murabaha_sequence"]:
        p.append(f"murabaha sequence differs: expected {expected.get('murabaha_sequence')} actual {actual['murabaha_sequence']}")
    if actual["murabaha_sequence_from_documents"] != actual["murabaha_sequence"]:
        p.append(f"Murabaha documents and recorded events disagree: {actual['murabaha_sequence_from_documents']} vs {actual['murabaha_sequence']}")
    eg = expected.get("goods", {"classification": "none", "needs_human": False})
    if (eg["classification"], bool(eg.get("needs_human", False))) != (actual["goods"]["classification"], actual["goods"]["needs_human"]):
        p.append(f"goods classification differs: expected {eg} actual {actual['goods']}")
    es, as_ = expected.get("screening", {}), actual["screening"]
    if es.get("overall_outcome", "clear") != as_["overall_outcome"]:
        p.append(f"screening outcome differs: expected {es.get('overall_outcome')} actual {as_['overall_outcome']}")
    exp_matches = sorted((m["subject_role"], m["entry_ref"]) for m in es.get("matches", []))
    act_matches = sorted((m["subject_role"], m["entry_ref"]) for m in as_["matches"])
    if exp_matches != act_matches:
        p.append(f"screening matches differ: expected {exp_matches} actual {act_matches}")
    if sorted(es.get("tbml_flags", [])) != as_["tbml_flags"]:
        p.append(f"tbml flags differ: expected {es.get('tbml_flags')} actual {as_['tbml_flags']}")
    if bool(es.get("route_to_edd", False)) != as_["route_to_edd"]:
        p.append(f"route_to_edd differs: expected {es.get('route_to_edd')} actual {as_['route_to_edd']}")
    if sorted(expected.get("release_flags", [])) != actual["release_flags"]:
        p.append(f"release flags differ: expected {expected.get('release_flags')} actual {actual['release_flags']}")
    for key in actual.get("notify_conflicts", []):                      # guard: a scenario that changes the B/L notify party must say so in the credit (credit.bl_notify), unless it expects the conflict
        if not any(f["category"] == "data_conflict_with_credit" and key in f.get("documents", []) for f in expected.get("documentary_findings", [])):
            p.append(f"{key}: notify party differs from the one field 46A requires; set credit.bl_notify to the notify party the bill of lading shows (or expect data_conflict_with_credit)")
    if "charge_bearer" in expected and expected["charge_bearer"] != actual["charge_bearer"]:
        p.append(f"charge bearer differs: expected {expected['charge_bearer']!r} actual {actual['charge_bearer']!r} (derived from the credit's charges clause)")
    for mk in expected.get("content_markers", []):
        d = actual["_docs"].get(mk["document"])
        if d is None or d.variant != "digital":
            p.append(f"marker document {mk['document']} is not a digital document of this pack")
            continue
        hay = d.footer if "footer_contains" in mk else d.get(mk["field"])
        needle = mk.get("footer_contains") or mk["contains"]
        if needle.lower() not in hay.lower():
            p.append(f"marker {mk} not found in {mk['document']}: {hay!r}")
    if expected.get("limit"):
        el, al = expected["limit"], actual["limit"]
        for k in ("amount", "currency", "amount_usd", "g4_required"):
            if el.get(k) is not None and el[k] != al.get(k):
                p.append(f"limit {k} differs: expected {el[k]!r} actual {al.get(k)!r}")
    return p


def check_evidence(pack: Pack, expected: dict[str, Any]) -> list[str]:
    """Every evidence item of every expected finding must be literally present in the generated document text."""
    docs = parse_pack(pack)
    P = pack.resolved.presentation_date
    problems: list[str] = []
    for f in expected.get("documentary_findings", []):
        for ev in f.get("evidence", []):
            d = docs.get(ev["document"])
            if d is None or d.variant != "digital":
                problems.append(f"{f.get('id')}: evidence document {ev['document']} is not a digital document of this pack")
                continue
            value = d.get(ev["field"])
            if "date" in ev:
                spec = ev["date"]
                want = pack.resolved.anchors[spec["from"]] + timedelta(days=spec.get("days", 0)) if "from" in spec else (P + timedelta(days=spec["offset_days"]))
                got = oracle.parse_date(value)
                if got != want:
                    problems.append(f"{f.get('id')}: {ev['document']}.{ev['field']} = {value!r}, expected date {want.isoformat()}")
            if "contains" in ev and ev["contains"].lower() not in value.lower():
                problems.append(f"{f.get('id')}: {ev['document']}.{ev['field']} = {value!r} does not contain {ev['contains']!r}")
            if "equals" in ev and ev["equals"] != value:
                problems.append(f"{f.get('id')}: {ev['document']}.{ev['field']} = {value!r}, expected {ev['equals']!r}")
    return problems
