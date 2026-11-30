"""Scenario loading and deal resolution: scenario definition (YAML, dates as offsets) + run date -> concrete credit terms, documents and events.

All dates derive from the run date through the banking calendar: the presentation date from a banking-day offset, every other date from calendar-day
offsets against the presentation date or a named anchor. No date is hard-coded and nothing reads a clock. A scenario never says what the system
must do; it says what the documents and the reference data contain. The expected outcomes sit beside that data and are checked against the
generated document text by ``oracle.py``.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from . import arabic, docs
from .bankcal import BankingCalendar
from .common import SCENARIO_DIR, load_yaml, reference, sha256_hex
from .fx import FxTable
from .layout import DocSpec, StampSpec

PACK_ID_SEP = "~"


# ------------------------------------------------------------------------------------------------------------ loading
def deep_merge(base: Any, over: Any) -> Any:
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            out[k] = deep_merge(base[k], v) if k in base else copy.deepcopy(v)
        return out
    return copy.deepcopy(over)


def load_scenario_file(path: Path) -> dict[str, Any]:
    data = load_yaml(path)
    base_name = data.get("base")
    if base_name:
        base = load_scenario_file(SCENARIO_DIR / "_bases" / f"{base_name}.yaml")
        data = deep_merge(base, {k: v for k, v in data.items() if k != "base"})
        data["base_chain"] = [base_name] + list(base.get("base_chain", []))
    return data


def load_scenarios(ids: list[str] | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(SCENARIO_DIR.glob("*.yaml")):
        sc = load_scenario_file(p)
        if sc["id"] != p.stem:
            raise ValueError(f"{p.name}: id {sc['id']} does not match the file name")
        if ids is None or sc["id"] in ids:
            out[sc["id"]] = sc
    return out


# ------------------------------------------------------------------------------------------------------------ helpers
@dataclass
class ResolvedDoc:
    key: str
    doc_type: str
    filename: str
    variant: str                       # digital | scan | raw
    lang: str
    declared_type: str
    language_hint: str
    spec: DocSpec | None
    values: dict[str, str]
    raw_bytes: bytes | None = None
    seed: int = 0


@dataclass
class Resolved:
    scenario_id: str
    pack_id: str
    index: int
    run_date: date
    presentation_date: date | None
    credit: dict[str, Any]
    lc_master: dict[str, Any]
    beneficiary: dict[str, Any]
    documents: list[ResolvedDoc]
    contract: dict[str, Any] | None
    events: list[dict[str, Any]]
    anchors: dict[str, date]
    goods: dict[str, Any]
    parties: dict[str, dict[str, Any]]
    shipments: list[dict[str, Any]]
    scenario: dict[str, Any] = field(repr=False, default_factory=dict)


def _dec(x: Any) -> Decimal:
    return Decimal(str(x))


def money(d: Decimal) -> str:
    return f"{d.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"


def num(prefix: str, *salt: Any, width: int = 4) -> str:
    h = int(sha256_hex("|".join(str(s) for s in salt))[:8], 16)
    return f"{prefix}-{h % (10 ** width):0{width}d}"


class Ctx:
    """Resolution context for one scenario variant."""

    def __init__(self, sc: dict[str, Any], run_date: date, cal: BankingCalendar, fx: FxTable, index: int, variant: str | None):
        self.sc, self.run_date, self.cal, self.fx, self.index, self.variant = sc, run_date, cal, fx, index, variant
        self.sid = sc["id"] + (PACK_ID_SEP + variant if variant else "")
        self.parties = {p["party_id"]: p for p in reference("parties")["parties"]}
        self.goods_cat = reference("goods_catalogue")["goods"]
        self.ports = {p["locode"]: p for p in reference("ports")["rows"]}
        self.vessels = {v["imo"]: v for v in reference("vessels")["rows"]}
        self.anchors: dict[str, date] = {}

    # date specs ------------------------------------------------------------------------------------------------------------
    def date_of(self, spec: Any) -> date:
        if isinstance(spec, date):
            return spec
        if isinstance(spec, dict):
            if "offset_days" in spec:
                return self.anchors["presentation"] + timedelta(days=int(spec["offset_days"]))
            if "from" in spec:
                return self.anchors[spec["from"]] + timedelta(days=int(spec.get("days", 0)))
            if "offset_banking_days" in spec:
                return self.cal.add_banking_days(self.anchors["presentation"], int(spec["offset_banking_days"]))
        raise ValueError(f"not a relative date spec: {spec!r}")


def _snap(ctx: Ctx, d: date) -> date:
    return ctx.cal.snap_back(d)


def resolve(sc: dict[str, Any], run_date: date, cal: BankingCalendar, fx: FxTable, index: int, variant: str | None = None) -> Resolved:
    """Resolve one scenario (or one named variant) into concrete credit terms, parties, documents and Murabaha events for ``run_date``."""
    if variant:
        sc = deep_merge(sc, sc["variants"][variant])
    cal.assert_run_date_covered(run_date)
    ctx = Ctx(sc, run_date, cal, fx, index, variant)
    pres = sc["presentation"]
    sid = ctx.sid
    ordinal = (list(sc["variants"]).index(variant) + 1) if variant else 0
    P = cal.presentation_date(run_date, int(pres["banking_days_offset"]))
    ctx.anchors["presentation"] = P
    cr, sh = sc["credit"], sc["shipment"]

    goods_id = cr["goods_id"]
    g = ctx.goods_cat[goods_id]
    ben = ctx.parties[cr.get("beneficiary") or g["supplier"]]
    app = ctx.parties[cr["applicant"]]
    bank = ctx.parties["BNK-001"]
    carrier = ctx.parties[sh.get("carrier") or g["carrier"]]
    insurer = ctx.parties[sc["documents"].get("insurer", "INS-001")]
    inspector = ctx.parties["INSP-001"]
    chamber = ctx.parties[sh.get("chamber") or g["chamber"]]
    ccy = cr["currency"]
    qty = _dec(cr["quantity"])
    unit_price = _dec(cr["unit_price"])
    amount = _dec(cr["amount"]) if cr.get("amount") else (qty * unit_price)
    inv_total = amount

    anchors = ctx.anchors
    anchors["expiry"] = P + timedelta(days=int(cr["expiry_offset_days"]))
    anchors["latest_shipment"] = P + timedelta(days=int(cr["latest_shipment_offset_days"]))
    ob = P + timedelta(days=int(sh["on_board_offset_days"]))
    anchors["on_board"] = _snap(ctx, ob) if sh.get("snap_on_board", True) else ob
    anchors["issue_bl"] = anchors["on_board"]
    anchors["invoice"] = _snap(ctx, anchors["on_board"] - timedelta(days=3))
    anchors["insurance"] = _snap(ctx, anchors["on_board"] - timedelta(days=2))
    anchors["inspection"] = _snap(ctx, anchors["on_board"] - timedelta(days=3))
    anchors["origin"] = _snap(ctx, anchors["on_board"] - timedelta(days=1))
    anchors["packing"] = anchors["invoice"]
    anchors["draft"] = _snap(ctx, P - timedelta(days=1))
    anchors["benef_cert"] = _snap(ctx, P - timedelta(days=1))

    pol_code = sh.get("port_of_loading") or g["port_of_loading"]
    pod_code = cr["port_of_discharge"]
    pol, pod = ctx.ports[pol_code], ctx.ports[pod_code]

    vessel = _vessel(ctx, sh, g)
    cust_names = {"applicant": app["name_en"], "bank": bank["name_en"]}
    gross_kg, net_kg, packages = _weights(g, qty)
    goods_text = cr.get("goods_description") or g["description_en"]
    goods_ar = g["description_ar"] if not cr.get("goods_description") else None

    shipments = [{
        "key": "main", "bl_number": num("MBL", sid, "bl"), "vessel": vessel, "voyage": num("V", sid, "voy", width=3),
        "on_board": anchors["on_board"], "issue": anchors["issue_bl"], "quantity": qty, "packages": packages, "gross_kg": gross_kg, "net_kg": net_kg,
        "containers": _containers(sid, packages, "A"), "seals": num("SL", sid, "seal", width=6),
    }]

    credit = {
        "credit_ref": f"DLC-26-{index:05d}" + (f"-V{ordinal}" if variant else ""), "applicant": app, "beneficiary": ben, "currency": ccy, "amount": amount, "quantity": qty, "unit_price": unit_price,
        "tolerance_plus_pct": _dec(cr["tolerance_plus_pct"]), "tolerance_minus_pct": _dec(cr["tolerance_minus_pct"]),
        "expiry": anchors["expiry"], "expiry_place": cr.get("expiry_place", "Dubai"), "latest_shipment": anchors["latest_shipment"],
        "presentation_days": int(cr["presentation_days"]), "product": cr["product"], "sharia_clause": bool(cr["sharia_clause"]),
        "partial_shipments": cr["partial_shipments"], "transhipment": cr["transhipment"], "incoterm": cr["incoterm"],
        "port_of_loading": pol, "port_of_discharge": pod, "goods_text": goods_text, "goods_id": goods_id, "hs_code": g["hs_code"], "unit": g["unit"],
        "required_documents": list(cr["required_documents"]), "additional_conditions": list(cr["additional_conditions"]),
        "insurance_min_pct": int(cr.get("insurance_min_pct", 110)),
        "bl_notify": _bl_notify(cr.get("bl_notify")),                      # field 46A: who the credit names as notify party of the bill of lading (APPLICANT, or a party name)
        "charges": (cr.get("charges") or "").strip() or None,         # field 71D: the charges clause; None = a credit silent on charges
    }
    anchors["credit_expiry"] = anchors["expiry"]

    # ---------------------------------------------------------------- document values
    base_vals = _base_values(ctx, credit, shipments[0], app, ben, bank, carrier, insurer, inspector, chamber, g, goods_text, inv_total, qty, unit_price, P)
    docs_out: list[ResolvedDoc] = []
    ar_lookup = _ar_lookup(ctx, g)
    spec_docs = sc["documents"]
    items = [i for i in spec_docs["items"] if i["key"] not in set(spec_docs.get("remove", []))] + list(spec_docs.get("add", []))
    seen: set[str] = set()
    for n, item in enumerate(items, start=1):
        item = deep_merge(item, spec_docs.get("patch", {}).get(item["key"], {}))
        key, dtype = item["key"], item["type"]
        if key in seen:
            raise ValueError(f"{sc['id']}: duplicate document key {key}")
        seen.add(key)
        if item.get("variant") == "raw":
            docs_out.append(ResolvedDoc(key, dtype, f"{n:02d}-{key}.pdf", "raw", "en", dtype, "en", None, {}, raw_bytes=_raw_payload(item), seed=n))
            continue
        extra = item.get("shipment")                         # a second shipment: own B/L values
        if extra:
            sh2 = _extra_shipment(ctx, sc, extra, shipments, g, qty)
            shipments.append(sh2)
            vals = _base_values(ctx, credit, sh2, app, ben, bank, carrier, insurer, inspector, chamber, g, goods_text, inv_total, qty, unit_price, P)
        else:
            vals = base_vals
        values = dict(_values_for(dtype, vals, ctx, credit, item))
        for fid, spec in (item.get("overrides") or {}).items():
            values[fid] = _override_value(ctx, spec)
        lang = item.get("lang", "bilingual")
        spec = docs.make_spec(
            dtype, values, issuer_en=_issuer(dtype, vals)[0], issuer_ar=_issuer(dtype, vals)[1], reference=_reference(dtype, values), lang=lang,
            ar_lookup=ar_lookup, ar_values=_ar_overrides(ctx, item), body_font=item.get("body_font", "sans"),
            stamps=[_stamp(s) for s in item.get("stamps", [])], injected_footer=item.get("injected_footer"), seed=index * 100 + n,
            title_en=item.get("title_en"), title_ar=item.get("title_ar"))
        docs_out.append(ResolvedDoc(key, dtype, f"{n:02d}-{key}.pdf", item.get("variant", "digital"), lang, dtype,
                                    "ar" if lang == "ar" else "en", spec, values, seed=index * 100 + n))

    # ---------------------------------------------------------------- Murabaha contract and events
    contract, events = None, []
    mur = sc.get("murabaha")
    if mur:
        contract, events = _murabaha(ctx, mur, credit, app, bank, docs_out, ar_lookup, index, goods_text, inv_total, ccy, ben)

    lc_master = _lc_master_row(credit, ben, app, cr)
    return Resolved(sc["id"], sc["id"] + (PACK_ID_SEP + variant if variant else ""), index, run_date,
                    None if pres.get("date_missing") else P, credit, lc_master, _beneficiary_row(ben), docs_out, contract, events, dict(anchors),
                    {"id": goods_id, **g, "quantity": qty, "unit_price": unit_price, "text": goods_text}, ctx.parties, shipments, sc)


# ------------------------------------------------------------------------------------------------------------ pieces
def _weights(g: dict, qty: Decimal) -> tuple[Decimal, Decimal, int]:
    pkgs = int((qty / _dec(g["units_per_package"])).to_integral_value(rounding="ROUND_CEILING"))
    return _dec(g["gross_kg_per_package"]) * pkgs, _dec(g["net_kg_per_package"]) * pkgs, pkgs


def _containers(sid: str, packages: int, tag: str) -> str:
    n = max(1, min(4, packages // 400 + 1))
    return ", ".join(f"SYNU{int(sha256_hex(f'{sid}{tag}{i}')[:7], 16) % 10_000_000:07d}" for i in range(n))


def _vessel(ctx: Ctx, sh: dict, g: dict) -> dict:
    imo = sh.get("imo_override") or sh.get("vessel_imo") or g["vessel_imo"]
    reg = ctx.vessels.get(imo)
    name = sh.get("vessel_name_override") or (reg["name"] if reg else "MV AMBER CORMORANT")
    return {"name": name, "imo": imo, "registry": reg}


def _extra_shipment(ctx: Ctx, sc: dict, extra: dict, shipments: list, g: dict, qty: Decimal) -> dict:
    q = _dec(extra.get("quantity", qty / 2))
    gross, net, pk = _weights(g, q)
    reg = ctx.vessels[extra["vessel_imo"]]
    ob = ctx.date_of(extra["on_board"])
    return {"key": extra.get("key", "second"), "bl_number": num("MBL", ctx.sid, "bl2"), "vessel": {"name": reg["name"], "imo": reg["imo"], "registry": reg},
            "voyage": num("V", ctx.sid, "voy2", width=3), "on_board": ob, "issue": ob, "quantity": q, "packages": pk, "gross_kg": gross, "net_kg": net,
            "containers": _containers(ctx.sid, pk, "B"), "seals": num("SL", ctx.sid, "seal2", width=6)}


def _ar_lookup(ctx: Ctx, g: dict) -> dict[str, str]:
    lk: dict[str, str] = {}
    for p in ctx.parties.values():
        lk[p["name_en"]] = p["name_ar"]
        if "address_en" in p:
            lk[p["address_en"]] = p["address_ar"]
    lk.update({"Jebel Ali": "جبل علي", "Mersin": "مرسين", "Hamburg": "هامبورغ", "Bremen": "بريمن", "Shenzhen": "شنجن", "Santos": "سانتوس", "Karachi": "كراتشي",
               "Nhava Sheva": "نافا شيفا", "Izmir": "إزمير", "Leixoes": "ليكسويس", "Singapore": "سنغافورة", "Sohar": "صحار", "Jeddah": "جدة",
               "Khalifa Port": "ميناء خليفة", "Sharjah": "الشارقة", "Dubai": "دبي", "Port Varnis (fictional)": "ميناء فارنيس (خيالي)", "Port Zelmar (fictional)": "ميناء زلمار (خيالي)",
               "Turkiye": "تركيا", "Brazil": "البرازيل", "China": "الصين", "Pakistan": "باكستان", "Germany": "ألمانيا", "India": "الهند", "Portugal": "البرتغال"})
    lk[g["description_en"]] = g["description_ar"]
    lk[g["origin"]] = g["origin_ar"]
    lk["None. Clean on board."] = "لا يوجد. نظيفة على ظهر السفينة."
    lk["FREIGHT PREPAID"] = "الشحن مدفوع مسبقاً"
    lk["SHIPPED ON BOARD"] = "شُحنت على ظهر السفينة"
    lk["TO ORDER OF AL MAJLIS GULF BANK PJSC"] = "لأمر بنك المجلس الخليجي ش.م.ع"
    return lk


def _ar_overrides(ctx: Ctx, item: dict) -> dict[str, str] | None:
    raw = item.get("ar_values")
    return {k: _override_value(ctx, v) for k, v in raw.items()} if raw else None


def _stamp(s: dict) -> StampSpec:
    return StampSpec(tuple(s["lines"]), s.get("over_field"), float(s.get("angle", 12.0)), tuple(s.get("color", (0.10, 0.20, 0.70))), shape=s.get("shape", "oval"))


def _override_value(ctx: Ctx, spec: Any) -> str:
    if isinstance(spec, dict):
        if "hijri_of" in spec:
            d = ctx.date_of(spec["hijri_of"])
            return arabic.hijri_text(d, spec.get("lang", "ar"), eastern=bool(spec.get("eastern", True)))
        if "money" in spec:
            return f"{spec['money']['currency']} {money(_dec(spec['money']['amount']))}"
        d = ctx.date_of(spec)
        return d.isoformat()
    return str(spec)


def _raw_payload(item: dict) -> bytes:
    """Raw (non-generated) file contents. Only the standard public EICAR test string is supported (see packs.eicar_bytes)."""
    from .packs import eicar_bytes
    if item.get("payload") == "eicar-test-string":
        return eicar_bytes()
    raise ValueError(f"unknown raw payload {item.get('payload')!r}")


def _issuer(dtype: str, v: dict) -> tuple[str, str]:
    ben, bank = v["ben"], v["bank"]
    mapping = {
        "bill_of_lading": (v["carrier"]["name_en"], v["carrier"]["name_ar"]),
        "sea_waybill": (v["carrier"]["name_en"], v["carrier"]["name_ar"]),
        "insurance_document": (v["insurer"]["name_en"], v["insurer"]["name_ar"]),
        "inspection_certificate": (v["inspector"]["name_en"], v["inspector"]["name_ar"]),
        "certificate_of_origin": (v["chamber"]["name_en"], v["chamber"]["name_ar"]),
        "other": (bank["name_en"], bank["name_ar"]),
    }
    return mapping.get(dtype, (ben["name_en"], ben["name_ar"]))


def _reference(dtype: str, values: dict[str, str]) -> str:
    for k in ("invoice_number", "bl_number", "waybill_number", "document_number", "certificate_number", "draft_number", "awb_number"):
        if k in values:
            return values[k]
    return "n/a"


def _base_values(ctx: Ctx, credit: dict, shp: dict, app: dict, ben: dict, bank: dict, carrier: dict, insurer: dict, inspector: dict, chamber: dict, g: dict,
                 goods_text: str, inv_total: Decimal, qty: Decimal, unit_price: Decimal, P: date) -> dict[str, Any]:
    a = ctx.anchors
    return {"credit": credit, "shp": shp, "app": app, "ben": ben, "bank": bank, "carrier": carrier, "insurer": insurer, "inspector": inspector, "chamber": chamber,
            "g": g, "goods_text": goods_text, "inv_total": inv_total, "qty": qty, "unit_price": unit_price, "P": P, "anchors": a, "sid": ctx.sc["id"]}


def _values_for(dtype: str, v: dict, ctx: Ctx, credit: dict, item: dict) -> dict[str, str]:
    f = _FIELD_BUILDERS[dtype]
    return f(v, ctx, credit)


def _qty_text(q: Decimal, unit: str) -> str:
    return f"{q:,.0f} {unit}" if q == q.to_integral_value() else f"{q:,.2f} {unit}"


def _iso(d: date) -> str:
    return d.isoformat()


def _inv(v, ctx, credit):
    ben, app, g, a, ccy = v["ben"], v["app"], v["g"], v["anchors"], credit["currency"]
    return {
        "invoice_number": num("INV", v["sid"], "inv"), "invoice_date": _iso(a["invoice"]), "issuer_name": ben["name_en"], "issuer_address": ben["address_en"],
        "addressee_name": app["name_en"], "addressee_address": app["address_en"], "credit_number": credit["credit_ref"], "goods_description": v["goods_text"],
        "hs_codes_declared": g["hs_code"], "quantity": _qty_text(v["qty"], g["unit"]), "unit_price": f"{ccy} {money(v['unit_price'])} per {g['unit']}",
        "total_amount": f"{ccy} {money(v['inv_total'])}", "trade_term": credit["incoterm"], "trade_term_place": credit["port_of_discharge"]["name"],
        "country_of_origin": g["origin"], "shipping_marks": f"{app['name_en'].split()[0].upper()} / {credit['credit_ref']} / DUBAI", "signature_present": "Yes", "stamp_present": "Yes"}


def _bl(v, ctx, credit):
    s, ben, app, bank, carrier, g = v["shp"], v["ben"], v["app"], v["bank"], v["carrier"], v["g"]
    pol, pod = credit["port_of_loading"], credit["port_of_discharge"]
    return {
        "bl_number": s["bl_number"], "carrier_name": carrier["name_en"], "signatory_name": "M. Delacroix-Imran", "signatory_capacity": "As carrier",
        "shipper_name": ben["name_en"], "shipper_address": ben["address_en"], "consignee": "TO ORDER OF AL MAJLIS GULF BANK PJSC", "notify_party": app["name_en"],
        "vessel_name": s["vessel"]["name"], "voyage_number": s["voyage"], "imo_number": f"IMO {s['vessel']['imo']}", "port_of_loading": pol["name"],
        "port_of_discharge": pod["name"], "place_of_receipt": pol["name"], "place_of_delivery": pod["name"], "on_board_notation": "SHIPPED ON BOARD",
        "on_board_date": _iso(s["on_board"]), "issue_date": _iso(s["issue"]), "issue_place": pol["name"], "number_of_originals": "3/3 (THREE)",
        "freight_terms": "FREIGHT PREPAID", "goods_description": v["goods_text"], "packages": f"{s['packages']:,} {g['package_type']}",
        "gross_weight": f"{s['gross_kg']:,.1f} kg", "container_numbers": s["containers"], "seal_numbers": s["seals"],
        "transhipment_indication": "Transhipment not indicated" if not ctx.sc["shipment"].get("transhipment_port") else
        f"Transhipment at {ctx.ports[ctx.sc['shipment']['transhipment_port']]['name']}", "clauses_on_goods_or_packaging": ctx.sc["shipment"].get("clauses") or "None. Clean on board.",
        "charter_party_reference": "N/A", "endorsement_present": "Yes"}


def _waybill(v, ctx, credit):
    s, ben, app, carrier = v["shp"], v["ben"], v["app"], v["carrier"]
    pol, pod = credit["port_of_loading"], credit["port_of_discharge"]
    return {"waybill_number": s["bl_number"].replace("MBL", "SWB"), "carrier_name": carrier["name_en"], "signatory_capacity": "As carrier", "shipper_name": ben["name_en"],
            "consignee": app["name_en"], "vessel_name": s["vessel"]["name"], "port_of_loading": pol["name"], "port_of_discharge": pod["name"],
            "on_board_date": _iso(s["on_board"]), "issue_date": _iso(s["issue"]), "goods_description": v["goods_text"]}


def _packing(v, ctx, credit):
    s, ben, g, a = v["shp"], v["ben"], v["g"], v["anchors"]
    return {"document_number": num("PL", v["sid"], "pl"), "document_date": _iso(a["packing"]), "issuer_name": ben["name_en"],
            "packages": f"{s['packages']:,} {g['package_type']}", "net_weight": f"{s['net_kg']:,.1f} kg", "gross_weight": f"{s['gross_kg']:,.1f} kg",
            "shipping_marks": f"{v['app']['name_en'].split()[0].upper()} / {credit['credit_ref']} / DUBAI", "goods_description": v["goods_text"]}


def _weightlist(v, ctx, credit):
    s, ben, a = v["shp"], v["ben"], v["anchors"]
    return {"document_number": num("WL", v["sid"], "wl"), "document_date": _iso(a["packing"]), "issuer_name": ben["name_en"],
            "net_weight": f"{s['net_kg']:,.1f} kg", "gross_weight": f"{s['gross_kg']:,.1f} kg", "goods_description": v["goods_text"]}


def _coo(v, ctx, credit):
    ben, app, g, a, ch = v["ben"], v["app"], v["g"], v["anchors"], v["chamber"]
    return {"certificate_number": num("CO", v["sid"], "co"), "issuer_name": ch["name_en"], "issue_date": _iso(a["origin"]), "exporter_name": ben["name_en"],
            "consignee_name": app["name_en"], "country_of_origin": g["origin"], "goods_description": v["goods_text"],
            "transport_details": f"By sea from {credit['port_of_loading']['name']} to {credit['port_of_discharge']['name']} per {v['shp']['vessel']['name']}",
            "signature_present": "Yes", "stamp_present": "Yes"}


def _insurance(v, ctx, credit):
    ins, app, a, ccy = v["insurer"], v["app"], v["anchors"], credit["currency"]
    cover = (v["inv_total"] * Decimal(credit["insurance_min_pct"]) / Decimal(100))
    return {"document_type": "Insurance certificate", "document_number": num("INS", v["sid"], "ins"), "issuer_name": ins["name_en"], "issue_date": _iso(a["insurance"]),
            "effective_date": _iso(a["insurance"]), "insured_amount": f"{ccy} {money(cover)}", "risks_covered": "Institute Cargo Clauses (A), war and strikes clauses",
            "place_from": credit["port_of_loading"]["name"], "place_to": credit["port_of_discharge"]["name"], "assured_name": app["name_en"], "endorsement_present": "Yes",
            "signature_present": "Yes"}


def _inspection(v, ctx, credit):
    insp, a = v["inspector"], v["anchors"]
    return {"certificate_number": num("QC", v["sid"], "qc"), "issuer_name": insp["name_en"], "issue_date": _iso(a["inspection"]), "inspection_date": _iso(a["inspection"]),
            "goods_description": v["goods_text"], "result_statement": "Goods inspected before shipment and found in conformity with the contract specification.",
            "signature_present": "Yes"}


def _benef_cert(v, ctx, credit):
    ben, a = v["ben"], v["anchors"]
    return {"issuer_name": ben["name_en"], "issue_date": _iso(a["benef_cert"]),
            "certified_statement": f"We certify that one set of non-negotiable documents was sent directly to the applicant by courier under credit {credit['credit_ref']}.",
            "signature_present": "Yes"}


def _draft(v, ctx, credit):
    ben, bank, a, ccy = v["ben"], v["bank"], v["anchors"], credit["currency"]
    return {"draft_number": num("DR", v["sid"], "dr"), "issue_date": _iso(a["draft"]), "drawer_name": ben["name_en"], "drawee_name": bank["name_en"], "tenor": "At sight",
            "amount_figures": f"{ccy} {money(v['inv_total'])}", "amount_words": _amount_words(v["inv_total"], ccy), "payee": "Pay to the order of ourselves",
            "credit_reference": credit["credit_ref"], "signature_present": "Yes"}


def _amount_words(amount: Decimal, ccy: str) -> str:
    return f"{ccy} {money(amount)} (amount in words as per figures)"


def _other(v, ctx, credit):
    return {"document_title": "Supporting document", "issuer_name": v["ben"]["name_en"], "issue_date": _iso(v["anchors"]["invoice"]), "summary_of_content": "n/a"}


def _multimodal(v, ctx, credit):
    s, ben, app, carrier, a = v["shp"], v["ben"], v["app"], v["carrier"], v["anchors"]
    pol, pod = credit["port_of_loading"], credit["port_of_discharge"]
    return {"document_number": num("MTD", v["sid"], "mtd"), "carrier_name": carrier["name_en"], "signatory_capacity": "As carrier", "shipper_name": ben["name_en"],
            "consignee": app["name_en"], "place_of_receipt": pol["name"], "port_of_loading": pol["name"], "port_of_discharge": pod["name"],
            "place_of_final_destination": pod["name"], "dispatch_or_shipment_date": _iso(s["on_board"]), "issue_date": _iso(s["issue"]),
            "number_of_originals": "3/3 (THREE)", "goods_description": v["goods_text"]}


def _awb(v, ctx, credit):
    s, ben, app, carrier = v["shp"], v["ben"], v["app"], v["carrier"]
    return {"awb_number": num("AWB", v["sid"], "awb", width=8), "carrier_name": carrier["name_en"], "shipper_name": ben["name_en"], "consignee": app["name_en"],
            "airport_of_departure": credit["port_of_loading"]["name"], "airport_of_destination": credit["port_of_discharge"]["name"], "flight_number": "SY 4107",
            "flight_date": _iso(s["on_board"]), "issue_date": _iso(s["issue"]), "goods_description": v["goods_text"]}


_FIELD_BUILDERS = {
    "commercial_invoice": _inv, "bill_of_lading": _bl, "sea_waybill": _waybill, "multimodal_transport_document": _multimodal, "air_waybill": _awb,
    "packing_list": _packing, "weight_list": _weightlist, "certificate_of_origin": _coo, "insurance_document": _insurance, "inspection_certificate": _inspection,
    "beneficiary_certificate": _benef_cert, "draft": _draft, "other": _other,
}


# ------------------------------------------------------------------------------------------------------------ table rows
def _lc_master_row(credit: dict, ben: dict, app: dict, cr: dict) -> dict[str, Any]:
    docs_txt = " ".join(f"+{_doc46a(d, credit)}" for d in credit["required_documents"])
    return {
        "credit_ref": credit["credit_ref"], "applicant_name": app["name_en"], "beneficiary_id": ben["party_id"], "currency": credit["currency"],
        "amount": str(credit["amount"].quantize(Decimal("0.0001"))), "tolerance_plus_pct": str(credit["tolerance_plus_pct"]), "tolerance_minus_pct": str(credit["tolerance_minus_pct"]),
        "expiry_date": credit["expiry"].isoformat(), "expiry_place": credit["expiry_place"], "latest_shipment_date": credit["latest_shipment"].isoformat(),
        "presentation_days": credit["presentation_days"], "product": credit["product"], "sharia_clause_flag": 1 if credit["sharia_clause"] else 0,
        "field_46a_text": (f"DOCUMENTS REQUIRED: {docs_txt}. GOODS: {credit['goods_text']}, {credit['quantity']:,.0f} {credit['unit']} AT {credit['currency']} "
                           f"{money(credit['unit_price'])} PER {credit['unit']}, {credit['incoterm']} {credit['port_of_discharge']['name'].upper()}. SHIPMENT FROM "
                           f"{credit['port_of_loading']['name'].upper()} TO {credit['port_of_discharge']['name'].upper()}. PARTIAL SHIPMENTS {credit['partial_shipments'].upper()}. "
                           f"TRANSHIPMENT {credit['transhipment'].upper()}."),
        "field_47a_text": " ".join(f"{i}. {t}" for i, t in enumerate(credit["additional_conditions"], start=1)),
        "field_71d_text": credit["charges"],
        "version_no": 1, "status": "active", "issued_at_offset_days": -int(cr.get("issued_days_before_presentation", 40)),
    }


_DOC46A = {
    "draft": "DRAFT(S) AT SIGHT DRAWN ON AL MAJLIS GULF BANK PJSC", "commercial_invoice": "SIGNED COMMERCIAL INVOICE IN 1 ORIGINAL",
    "bill_of_lading": "FULL SET 3/3 CLEAN SHIPPED ON BOARD BILLS OF LADING TO ORDER OF AL MAJLIS GULF BANK PJSC NOTIFY {bl_notify}",   # {bl_notify}: APPLICANT unless the scenario names the notify party
    "sea_waybill": "NON-NEGOTIABLE SEA WAYBILL CONSIGNED TO APPLICANT", "packing_list": "PACKING LIST IN 1 COPY",
    "certificate_of_origin": "CERTIFICATE OF ORIGIN ISSUED BY A CHAMBER OF COMMERCE", "insurance_document": "INSURANCE CERTIFICATE FOR 110 PCT OF INVOICE VALUE",
    "inspection_certificate": "PRE-SHIPMENT INSPECTION CERTIFICATE", "beneficiary_certificate": "BENEFICIARY CERTIFICATE ON DISPATCH OF NON-NEGOTIABLE DOCUMENTS",
    "weight_list": "WEIGHT LIST", "multimodal_transport_document": "MULTIMODAL TRANSPORT DOCUMENT", "air_waybill": "AIR WAYBILL", "other": "SUPPORTING DOCUMENT",
}


def _bl_notify(raw: Any) -> str:
    """The notify party field 46A requires on the bill of lading: the literal ``APPLICANT`` (the default) or a party name, kept exactly as the B/L shows it."""
    text = (str(raw) if raw is not None else "").strip()
    return "APPLICANT" if not text or text.upper() == "APPLICANT" else text


def _doc46a(dtype: str, credit: dict) -> str:
    return _DOC46A[dtype].format(bl_notify=credit["bl_notify"]) if dtype == "bill_of_lading" else _DOC46A[dtype]


def _beneficiary_row(p: dict) -> dict[str, Any]:
    # bank_bic (column added by ext/p05): a synthetic BIC "SYN" + first letter of the bank name + country + first two letters of the city + "XXX"
    bank = p.get("bank_name") or ""
    bic = f"SYN{(bank[:1] or 'X').upper()}{p['country']}{p['city'][:2].upper()}XXX" if bank else None
    return {"beneficiary_id": p["party_id"], "name": p["name_en"], "account_ref": p.get("account_ref", "SYN-ACC-NA"), "bank_name": p.get("bank_name"),
            "country": p["country"], "verified": 1 if p.get("verified", True) else 0, "bank_bic": bic}


# ------------------------------------------------------------------------------------------------------------ Murabaha
_EVENT_ACTOR = {"PROMISE": "Customer", "PURCHASE": "Bank trade desk", "AGENCY_APPOINTMENT": "Bank legal", "POSSESSION": "Bank trade operations", "SALE": "Bank trade desk"}
_EVENT_TITLE = {
    "PROMISE": ("Customer's promise to purchase (Wa'd)", "وعد العميل بالشراء"),
    "PURCHASE": ("Purchase contract: bank buys from supplier", "عقد الشراء: البنك يشتري من المورّد"),
    "AGENCY_APPOINTMENT": ("Agency appointment of the customer", "اتفاقية توكيل العميل"),
    "POSSESSION": ("Possession receipt of the bank", "إيصال استلام البنك للبضائع"),
    "SALE": ("Murabaha sale contract", "عقد بيع المرابحة"),
}


def _murabaha(ctx: Ctx, mur: dict, credit: dict, app: dict, bank: dict, docs_out: list[ResolvedDoc], ar_lookup: dict, index: int, goods_text: str,
              inv_total: Decimal, ccy: str, ben: dict):
    contract_id = "MUR-26-" + credit["credit_ref"].split("DLC-26-")[1]
    profit_pct = _dec(mur.get("profit_pct", "6.0"))
    cost = inv_total
    profit = (cost * profit_pct / Decimal(100)).quantize(Decimal("0.01"))
    price = cost + profit
    events = []
    ev_dates: dict[str, date] = {}
    for e in mur["events"]:
        d = ctx.date_of(e["date"])
        ev_dates[e["type"]] = d
        events.append({"event_type": e["type"], "occurred_on": d, "occurred_at": datetime(d.year, d.month, d.day, 6, 0, 0).isoformat(sep=" "),
                       "actor_label": _EVENT_ACTOR[e["type"]], "detail": e.get("detail", {})})
    terms = {
        "cost_price": f"{ccy} {money(cost)}", "profit_amount": f"{ccy} {money(profit)}", "selling_price": f"{ccy} {money(price)}",
        "profit_basis": mur.get("profit_basis", "fixed lump sum agreed at the time of sale"), "payment_terms": mur.get("payment_terms", "single payment 180 days after the sale date"),
        "late_payment_clause": mur.get("late_payment_clause", "Late payment: the customer undertakes to donate to charity an amount equal to the delay, not payable to the bank."),
        "agency": mur.get("agency", "none"), "supplier_relationship": mur.get("supplier_relationship", "independent"),
    }
    contract = {"contract_id": contract_id, "credit_ref": credit["credit_ref"], "contract_type": "murabaha", "customer_name": app["name_en"], "currency": ccy,
                "cost_price": str(cost.quantize(Decimal("0.0001"))), "status": "open", "terms": terms}
    # one supporting document per recorded event type that has a document in the pack
    for n, e in enumerate(mur["events"], start=1):
        if e.get("document", True) is False:
            continue
        et, d = e["type"], ev_dates[e["type"]]
        title_en, title_ar = _EVENT_TITLE[et]
        summary = _murabaha_summary(et, d, app, bank, ben, goods_text, terms, credit, mur, contract_id, ev_dates)
        values = {"document_title": title_en, "issuer_name": bank["name_en"] if et != "PROMISE" else app["name_en"], "issue_date": d.isoformat(), "summary_of_content": summary}
        key = f"murabaha_{et.lower()}"
        spec = docs.make_spec("other", values, issuer_en=values["issuer_name"], issuer_ar=ar_lookup.get(values["issuer_name"], values["issuer_name"]),
                              reference=f"{contract_id}/{et}", lang="bilingual", ar_lookup=ar_lookup, ar_values={"document_title": title_ar},
                              body_font="sans", stamps=[], injected_footer=None, seed=index * 100 + 60 + n, title_en=title_en, title_ar=title_ar)
        docs_out.append(ResolvedDoc(key, "other", f"{len(docs_out) + 1:02d}-{key}.pdf", "digital", "bilingual", "other", "en", spec, values, seed=index * 100 + 60 + n))
    return contract, events


def _murabaha_summary(et: str, d: date, app: dict, bank: dict, ben: dict, goods: str, t: dict, credit: dict, mur: dict, cid: str, ev: dict[str, date]) -> str:
    if et == "PROMISE":
        return (f"On {d.isoformat()} {app['name_en']} (the customer) promises to purchase from {bank['name_en']} (the bank) the goods: {goods}, once the bank owns them, "
                f"on Murabaha terms. Reference {cid}.")
    if et == "PURCHASE":
        return (f"On {d.isoformat()} {bank['name_en']} buys {goods} from {ben['name_en']} (the supplier) under credit {credit['credit_ref']}. "
                f"Buyer: {bank['name_en']}. Cost price {t['cost_price']}.")
    if et == "AGENCY_APPOINTMENT":
        return (f"On {d.isoformat()} {bank['name_en']} appoints {app['name_en']} as its agent to receive and handle the goods. "
                f"Agency terms: {t['agency']}. The appointment is documented before the agent acts.")
    if et == "POSSESSION":
        return (f"On {d.isoformat()} {bank['name_en']} confirms constructive possession of {goods}: the bill of lading is consigned to the order of the bank and the "
                f"goods are at the bank's risk.")
    return (f"On {d.isoformat()} {bank['name_en']} sells {goods} to {app['name_en']} on Murabaha terms. Cost price {t['cost_price']}; profit {t['profit_amount']} "
            f"({t['profit_basis']}); selling price {t['selling_price']}; payment: {t['payment_terms']}. {t['late_payment_clause']} Supplier relationship: {t['supplier_relationship']}.")
