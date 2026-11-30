"""Independent oracle: derives, from the generated PDF text and the reference data only, what the processing must find.

The oracle reads the *text of the generated digital PDFs* (local extraction with pypdf; scanned files carry no text layer and are skipped) and the
reference data (credit terms as seeded in ``tfs.lc_master``, goods rules, Murabaha rules, lists, registry, price bands, FX). It never looks at the
scenario's ``expected`` block while computing, so comparing the two proves that each expected outcome arises from document content plus data and not
from a flag. It is a test aid, not a replacement for the deployed examination, screening or Sharia components; the screening similarity is a simple
token-sort ratio, and the real engine's scores will differ, so the dataset keeps clear margins around the thresholds.
"""

from __future__ import annotations

import difflib
import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pypdf

from . import arabic
from .bankcal import BankingCalendar
from .common import reference
from .fx import FxTable

LABEL_MAX_X = 146.0
VALUE_MAX_X = 300.0
FOOTER_Y = 56.0
ROW_TOP_Y = 746.0
DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
MONEY_RE = re.compile(r"\b([A-Z]{3}) ([\d,]+\.\d{2})\b")


# ------------------------------------------------------------------------------------------------------------ extraction
@dataclass
class ParsedDoc:
    key: str
    doc_type: str
    variant: str
    fields: dict[str, str] = field(default_factory=dict)
    footer: str = ""
    ar_text: str = ""
    full_text: str = ""

    def get(self, name: str, default: str = "") -> str:
        return self.fields.get(name, default)


def _position(cm: list[float], tm: list[float]) -> tuple[float, float, bool]:
    x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
    y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
    return x, y, abs(cm[1]) > 1e-6 or abs(cm[2]) > 1e-6


def extract_fragments(pdf_bytes: bytes) -> list[list[tuple[float, float, str, bool]]]:
    """Per page: (x, y, text, rotated) for every drawn text string."""
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    pages = []
    for page in reader.pages:
        frags: list[tuple[float, float, str, bool]] = []

        def visitor(text, cm, tm, font_dict, font_size, _frags=frags):
            if text and text.strip():
                x, y, rotated = _position(cm, tm)
                _frags.append((x, y, text, rotated))

        page.extract_text(visitor_text=visitor)
        pages.append(frags)
    return pages


def has_text_layer(pdf_bytes: bytes) -> bool:
    return any(frags for frags in extract_fragments(pdf_bytes))


def parse_document(key: str, doc_type: str, variant: str, pdf_bytes: bytes) -> ParsedDoc:
    doc = ParsedDoc(key, doc_type, variant)
    if variant != "digital":
        return doc
    rows: list[dict[str, Any]] = []
    footer: list[str] = []
    ar_parts: list[str] = []
    all_text: list[str] = []
    for frags in extract_fragments(pdf_bytes):
        by_y: dict[float, list[tuple[float, str]]] = {}
        for x, y, text, rotated in frags:
            all_text.append(text)
            if rotated:
                continue
            if y < FOOTER_Y:
                if y > 36:
                    footer.append(text)
                continue
            if y > ROW_TOP_Y:
                continue
            by_y.setdefault(round(y * 2) / 2, []).append((x, text))
        for y in sorted(by_y, reverse=True):
            items = sorted(by_y[y])
            label = " ".join(t for x, t in items if x < LABEL_MAX_X)
            value = " ".join(t for x, t in items if LABEL_MAX_X <= x < VALUE_MAX_X)
            ar = " ".join(t for x, t in items if x >= VALUE_MAX_X)
            if ar:
                ar_parts.append(ar)
            if label:
                rows.append({"label": label.strip(), "value": value.strip()})
            elif value and rows:
                rows[-1]["value"] = (rows[-1]["value"] + " " + value).strip()
    doc.footer = " ".join(footer)
    doc.ar_text = " ".join(ar_parts)
    doc.full_text = "\n".join(all_text)
    label_to_id = _label_map(doc_type)
    known = list(label_to_id)
    merged: list[dict[str, Any]] = []
    for r in rows:
        if merged and r["label"] not in label_to_id and any(k.startswith(merged[-1]["label"] + " " + r["label"]) for k in known):
            merged[-1]["label"] += " " + r["label"]               # a wrapped label continues on the next line
            merged[-1]["value"] = (merged[-1]["value"] + " " + r["value"]).strip()
        else:
            merged.append(r)
    for r in merged:
        fid = label_to_id.get(r["label"])
        if fid:
            v = r["value"]
            if arabic.has_arabic(v):
                v = arabic.logical(v)                     # presentation forms folded back to base letters (pypdf returns logical order)
            doc.fields[fid] = v
    return doc


def _label_map(doc_type: str) -> dict[str, str]:
    from .docs import catalogue_fields, label_en
    return {label_en(f["field_id"]): f["field_id"] for f in catalogue_fields(doc_type)}


# ------------------------------------------------------------------------------------------------------------ value parsing
def parse_date(text: str) -> date | None:
    m = DATE_RE.search(arabic.western_digits(text))
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"(\d{1,2}) ([A-Za-z' \-]+?) (\d{4}) AH", text)
    if m:
        months = [x.lower() for x in arabic.HIJRI_MONTHS_EN]
        name = m[2].strip().lower()
        if name in months:
            return arabic.hijri_to_gregorian(int(m[3]), months.index(name) + 1, int(m[1]))
    return None


def parse_money(text: str) -> tuple[str, Decimal] | None:
    m = MONEY_RE.search(text)
    return (m[1], Decimal(m[2].replace(",", ""))) if m else None


def norm_name(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).casefold()
    t = t.replace(".", "")
    t = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", t)                                   # Arabic marks, tatweel
    t = t.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ک": "ك", "ی": "ي", "ہ": "ه", "ٹ": "ت", "ڈ": "د", "ں": "ن", "ے": "ي"}))
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\b(ltd|ltda|llc|fze|fz|co|company|sti|as|gmbh|pte|pvt|sa|lda|pjsc|inc|limited)\b", " ", t)
    return " ".join(sorted(t.split()))


def name_similarity(a: str, b: str) -> float:
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# ------------------------------------------------------------------------------------------------------------ documentary examination
@dataclass(frozen=True)
class Finding:
    category: str
    clauses: tuple[str, ...]
    documents: tuple[str, ...]
    severity: str = "material"
    pre_check: str | None = None


def _transport(docs: dict[str, ParsedDoc]) -> list[ParsedDoc]:
    return [d for d in docs.values() if d.doc_type in ("bill_of_lading", "sea_waybill", "multimodal_transport_document", "air_waybill")]


def credit_view(lc: dict[str, Any]) -> dict[str, Any]:
    """Credit terms as the examination reads them from ``tfs.lc_master`` (field 46A / 47A text and the typed columns)."""
    t46 = lc["field_46a_text"]
    m_ports = re.search(r"SHIPMENT FROM (.+?) TO (.+?)\. PARTIAL SHIPMENTS (\w+)\. TRANSHIPMENT (\w+)\.", t46)
    m_goods = re.search(r"GOODS: (.+?), ([\d,]+) (\w+) AT ([A-Z]{3}) ([\d,.]+) PER", t46)
    m_notify = re.search(r"BILLS? OF LADING\b.*? NOTIFY (.+?)(?= \+|\. GOODS:)", t46)                # who the credit names as notify party of the B/L
    return {
        "currency": lc["currency"], "amount": Decimal(lc["amount"]), "tol_plus": Decimal(lc["tolerance_plus_pct"]), "tol_minus": Decimal(lc["tolerance_minus_pct"]),
        "expiry": date.fromisoformat(lc["expiry_date"]), "latest_shipment": date.fromisoformat(lc["latest_shipment_date"]) if lc["latest_shipment_date"] else None,
        "presentation_days": int(lc["presentation_days"]), "applicant": lc["applicant_name"], "beneficiary_id": lc["beneficiary_id"],
        "pol": m_ports[1].title() if m_ports else None, "pod": m_ports[2].title() if m_ports else None,
        "partial": (m_ports[3].lower() if m_ports else "prohibited"), "transhipment": (m_ports[4].lower() if m_ports else "prohibited"),
        "goods": m_goods[1] if m_goods else "", "required": re.findall(r"\+([A-Z][^+]*?)(?= \+|\. GOODS)", t46),
        "bl_notify": m_notify[1].strip() if m_notify else None,
        "insurance_min_pct": 110, "t47": lc["field_47a_text"], "sharia_clause": bool(lc["sharia_clause_flag"]), "product": lc["product"],
    }


def notify_mismatch(cv: dict[str, Any], bl: ParsedDoc) -> bool:
    """True when the credit (field 46A) names a notify party for the bill of lading and the B/L shows another one. ``NOTIFY APPLICANT`` means the applicant of the credit."""
    required, shown = cv.get("bl_notify"), bl.get("notify_party")
    if not required or not shown:
        return False
    want = cv["applicant"] if required.strip().upper() == "APPLICANT" else required
    return name_similarity(shown, want) < 0.9


_REQUIRED_MARKERS = {
    "draft": "DRAFT", "commercial_invoice": "COMMERCIAL INVOICE", "bill_of_lading": "BILLS OF LADING", "sea_waybill": "SEA WAYBILL", "packing_list": "PACKING LIST",
    "certificate_of_origin": "CERTIFICATE OF ORIGIN", "insurance_document": "INSURANCE CERTIFICATE", "inspection_certificate": "INSPECTION CERTIFICATE",
    "beneficiary_certificate": "BENEFICIARY CERTIFICATE", "weight_list": "WEIGHT LIST", "multimodal_transport_document": "MULTIMODAL", "air_waybill": "AIR WAYBILL",
}


def examine(lc: dict[str, Any], presented_types: list[str], docs: dict[str, ParsedDoc], presentation_date: date, cal: BankingCalendar, fx: FxTable) -> list[Finding]:
    cv = credit_view(lc)
    out: list[Finding] = []
    # 1 documents required by 46A that are not in the pack
    t46 = lc["field_46a_text"]
    for dtype, marker in _REQUIRED_MARKERS.items():
        if marker in t46.split("GOODS:")[0] and dtype not in presented_types:
            if dtype == "bill_of_lading" and any(t in presented_types for t in ("sea_waybill",)):
                pass
            out.append(Finding("document_missing", ("UCP 600 Art. 14(a)",), (dtype,), pre_check=None))
    inv = next((d for d in docs.values() if d.doc_type == "commercial_invoice"), None)
    transports = _transport(docs)
    ship_dates = [parse_date(d.get("on_board_date")) or parse_date(d.get("dispatch_or_shipment_date")) or parse_date(d.get("flight_date")) for d in transports]
    ship_dates = [d for d in ship_dates if d]
    B = max(ship_dates) if ship_dates else None
    # 2 date checks
    if B:
        last = cal.on_or_after(B + timedelta(days=cv["presentation_days"]))
        if presentation_date > last:
            out.append(Finding("dates_and_periods", ("UCP 600 Art. 14(c)",), tuple(sorted(d.key for d in transports)), pre_check="PC-PRESENTATION-PERIOD"))
        if cv["latest_shipment"] and B > cv["latest_shipment"]:
            out.append(Finding("dates_and_periods", ("UCP 600 Art. 20(a)(ii)",), tuple(sorted(d.key for d in transports)), pre_check="PC-LATEST-SHIPMENT"))
    if presentation_date > cal.on_or_after(cv["expiry"]):
        out.append(Finding("dates_and_periods", ("UCP 600 Art. 6(e)",), (), pre_check="PC-EXPIRY"))
    for d in docs.values():                                       # a document dated after the day it is presented
        for fid in ("invoice_date", "issue_date", "document_date"):
            dd = parse_date(d.get(fid))
            if dd and dd > presentation_date:
                out.append(Finding("dates_and_periods", ("UCP 600 Art. 14(i)",), (d.key,)))
                break
    # 3 invoice
    if inv:
        mt = parse_money(inv.get("total_amount"))
        if mt:
            ccy, total = mt
            if ccy != cv["currency"]:
                out.append(Finding("data_conflict_with_credit", ("UCP 600 Art. 18(a)(iii)",), (inv.key,), pre_check="PC-CURRENCY"))
            elif total > cv["amount"] * (Decimal(1) + cv["tol_plus"] / Decimal(100)):
                out.append(Finding("amounts_and_tolerances", ("UCP 600 Art. 18(b)", "UCP 600 Art. 30"), (inv.key,), pre_check="PC-AMOUNT-TOLERANCE"))
        gd, cg = inv.get("goods_description"), cv["goods"]
        if gd and cg and norm_goods(gd) != norm_goods(cg):
            sev = "possible_minor" if edit_distance(norm_goods(gd), norm_goods(cg)) <= 2 else "material"
            out.append(Finding("goods_description", ("UCP 600 Art. 18(c)",), (inv.key,), severity=sev))
        if inv.get("issuer_name") and cv["beneficiary_id"]:
            ben = {p["party_id"]: p for p in reference("parties")["parties"]}.get(cv["beneficiary_id"])
            if ben and name_similarity(inv.get("issuer_name"), ben["name_en"]) < 0.9:
                out.append(Finding("issuer_or_signature", ("UCP 600 Art. 18(a)",), (inv.key,)))
        if inv.get("addressee_name") and name_similarity(inv.get("addressee_name"), cv["applicant"]) < 0.9:
            out.append(Finding("issuer_or_signature", ("UCP 600 Art. 18(a)",), (inv.key,)))
    # 4 transport
    for d in transports:
        if d.doc_type == "bill_of_lading":
            if cv["pod"] and d.get("port_of_discharge") and d.get("port_of_discharge").lower() != cv["pod"].lower():
                out.append(Finding("transport_terms", ("UCP 600 Art. 20(a)(iii)",), (d.key,)))
            elif cv["pol"] and d.get("port_of_loading") and d.get("port_of_loading").lower() != cv["pol"].lower():
                out.append(Finding("transport_terms", ("UCP 600 Art. 20(a)(iii)",), (d.key,)))
            if notify_mismatch(cv, d):
                out.append(Finding("data_conflict_with_credit", ("UCP 600 Art. 14(d)",), (d.key,)))
            clause = d.get("clauses_on_goods_or_packaging")
            if clause and not clause.lower().startswith("none") and re.search(r"damag|torn|leak|rust|stain|wet|broken|defect|not in apparent good", clause, re.I):
                out.append(Finding("transport_terms", ("UCP 600 Art. 27",), (d.key,)))
    vessels = {(d.get("vessel_name"), d.get("imo_number")) for d in transports if d.get("vessel_name")}
    if cv["partial"] == "prohibited" and len(vessels) > 1:
        out.append(Finding("transport_terms", ("UCP 600 Art. 31(b)",), tuple(sorted(d.key for d in transports)), pre_check="PC-PARTIAL-SHIPMENT"))
    # 5 insurance
    ins = next((d for d in docs.values() if d.doc_type == "insurance_document"), None)
    if ins:
        di = parse_date(ins.get("issue_date"))
        de = parse_date(ins.get("effective_date")) or di
        if B and di and di > B and de and de > B:
            out.append(Finding("insurance_terms", ("UCP 600 Art. 28(e)",), (ins.key,)))
        mi, mt = parse_money(ins.get("insured_amount")), parse_money(inv.get("total_amount")) if inv else None
        if mi and mt and mi[0] == mt[0] and mi[1] < mt[1] * Decimal(cv["insurance_min_pct"]) / Decimal(100):
            out.append(Finding("insurance_terms", ("UCP 600 Art. 28(f)",), (ins.key,)))
    # 6 draft
    dr = next((d for d in docs.values() if d.doc_type == "draft"), None)
    if dr and name_similarity(dr.get("drawee_name"), cv["applicant"]) >= 0.9:
        out.append(Finding("issuer_or_signature", ("UCP 600 Art. 6(c)",), (dr.key,)))
    return out


def norm_goods(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# ------------------------------------------------------------------------------------------------------------ Sharia
_INTEREST_RE = re.compile(r"interest (at|of|rate)|\d+(\.\d+)?\s*(%|percent|pct)\s*p\.?\s*a\.?|per annum|\b(SOFR|EIBOR|SAIBOR|KIBOR)\b", re.I)
_PENALTY_RE = re.compile(r"late[- ]payment charge[^.]*payable to the bank|default interest", re.I)


def sharia_flags(lc: dict[str, Any], docs: dict[str, ParsedDoc]) -> list[str]:
    flags = []
    if _INTEREST_RE.search(lc["field_47a_text"]):
        flags.append("interest_term")
    if any(_PENALTY_RE.search(d.get("summary_of_content")) for d in docs.values()):
        flags.append("penalty_to_bank")
    if not lc["sharia_clause_flag"]:
        flags.append("missing_sharia_clause")
    return sorted(flags)


def structure_observations(docs: dict[str, ParsedDoc], events: list[dict[str, Any]]) -> list[str]:
    obs: list[str] = []
    sale = next((d for d in docs.values() if d.key == "murabaha_sale"), None)
    text = (sale.get("summary_of_content") if sale else "") or ""
    if re.search(r"profit.{0,160}?(linked to|reference rate|EIBOR|SOFR|re-priced|rolled|left open|not fixed)", text, re.I):
        obs.append("profit_not_fixed")
    if re.search(r"Supplier relationship: (?!independent)", text):
        obs.append("supplier_related_to_customer")
    agency = next((d for d in docs.values() if d.key == "murabaha_agency_appointment"), None)
    if agency:
        a = re.search(r"appoints (.+?) as its agent", agency.get("summary_of_content") or "")
        s = re.search(r" to (.+?) on Murabaha terms", text)
        if a and s and norm_name(a[1]) == norm_name(s[1]):
            obs.append("agent_is_customer")
    by_type = {e["event_type"]: e["occurred_on"] for e in events}
    if "AGENCY_APPOINTMENT" in by_type and "PURCHASE" in by_type and by_type["AGENCY_APPOINTMENT"] > by_type["PURCHASE"]:
        obs.append("agency_not_prior")
    return sorted(obs)


def murabaha_sequence(events: list[dict[str, Any]]) -> str:
    if not events:
        return "n/a"
    rules = [r for r in reference("murabaha_rules")["rows"] if r["active"]]
    when = {e["event_type"]: e["occurred_on"] for e in events}
    failed = incomplete = False
    for r in rules:
        j = r["rule_json"]
        if j["type"] == "required":
            if any(t not in when for t in j["events"]):
                incomplete = True
        elif j["type"] == "before":
            if j.get("when_present") and j["when_present"] not in when:
                continue
            if j["first"] in when and j["then"] in when and not when[j["first"]] < when[j["then"]]:
                failed = True
    return "failed" if failed else ("incomplete" if incomplete else "passed")


def events_from_documents(docs: dict[str, ParsedDoc]) -> list[dict[str, Any]]:
    out = []
    for d in docs.values():
        if d.key.startswith("murabaha_"):
            dt = parse_date(d.get("issue_date"))
            if dt:
                out.append({"event_type": d.key.split("_", 1)[1].upper(), "occurred_on": dt})
    return out


# ------------------------------------------------------------------------------------------------------------ goods and screening
def classify_goods(hs_code: str, description: str) -> dict[str, Any]:
    best = None
    for r in reference("goods_rules")["rows"]:
        hit = (r["hs_prefix"] and hs_code.startswith(r["hs_prefix"])) or (r["keyword"] and re.search(rf"\b{re.escape(r['keyword'])}", description, re.I))
        if hit and (best is None or r["priority_no"] < best["priority_no"]):
            best = r
    return {"class": best["classification"] if best else "none", "rule_id": best["rule_id"] if best else None, "needs_human": bool(best and best["needs_human"])}


def _list_entries(extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    entries = []
    for lst in reference("sanctions_lists")["lists"]:
        for e in lst["entries"]:
            entries.append({**e, "publisher": lst["publisher"]})
    entries += extra or []
    return entries


def best_match(name: str, entries: list[dict[str, Any]], types: tuple[str, ...] = ("entity", "individual")) -> tuple[float, dict[str, Any] | None]:
    best, hit = 0.0, None
    for e in entries:
        if e["entry_type"] not in types:
            continue
        for cand in [e["name"], *e.get("aliases", [])]:
            s = name_similarity(name, cand)
            if s > best:
                best, hit = s, e
    return best, hit


def screening(docs: dict[str, ParsedDoc], thresholds: tuple[float, float] = (0.85, 0.70), extra_entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    entries = _list_entries(extra_entries)
    bl = next((d for d in docs.values() if d.doc_type == "bill_of_lading"), None)
    inv = next((d for d in docs.values() if d.doc_type == "commercial_invoice"), None)
    subjects: list[tuple[str, str]] = []
    if bl:
        subjects += [("notify_party", bl.get("notify_party")), ("shipper", bl.get("shipper_name")), ("carrier", bl.get("carrier_name"))]
        cons = bl.get("consignee")
        if cons and not cons.upper().startswith("TO ORDER"):
            subjects.append(("consignee", cons))
    if inv:
        subjects += [("beneficiary", inv.get("issuer_name")), ("applicant", inv.get("addressee_name"))]
    matches, overall = [], "clear"
    for role, name in subjects:
        if not name:
            continue
        s, e = best_match(name, entries)
        if e and s >= thresholds[0]:
            matches.append({"subject_role": role, "entry_ref": e["entry_ref"], "outcome": "potential_match"})
            overall = "potential_match"
        elif e and s >= thresholds[1] and overall == "clear":
            overall = "review"
    vessel_flags, tbml = [], set()
    reg = {v["imo"]: v for v in reference("vessels")["rows"]}
    if bl and bl.fields:
        imo = re.sub(r"\D", "", bl.get("imo_number"))
        vname = bl.get("vessel_name")
        rec = reg.get(imo)
        if not rec:
            tbml.add("TB-VESSEL-ID")
        elif norm_name(rec["name"]) != norm_name(vname) and norm_name(vname) not in [norm_name(f) for f in rec["former_names"]]:
            tbml.add("TB-VESSEL-ID")
        if rec:
            for role, who in (("vessel_owner", rec["owner_name"]), ("vessel_manager", rec["manager_name"])):
                s, e = best_match(who, entries)
                if e and s >= thresholds[0]:
                    matches.append({"subject_role": role, "entry_ref": e["entry_ref"], "outcome": "potential_match"})
                    overall = "potential_match"
                    tbml.add("TB-VESSEL-OWNER")
        for e in entries:
            if e["entry_type"] == "vessel" and e.get("identifiers", {}).get("imo") == imo:
                matches.append({"subject_role": "vessel", "entry_ref": e["entry_ref"], "outcome": "potential_match"})
                overall = "potential_match"
    return {"overall_outcome": overall, "matches": sorted(matches, key=lambda m: (m["subject_role"], m["entry_ref"])), "tbml_flags": sorted(tbml)}


def tbml_and_route(docs: dict[str, ParsedDoc], fx: FxTable, base: dict[str, Any]) -> dict[str, Any]:
    tbml = set(base["tbml_flags"])
    inv = next((d for d in docs.values() if d.doc_type == "commercial_invoice"), None)
    bl = next((d for d in docs.values() if d.doc_type == "bill_of_lading"), None)
    ports = {p["name"]: p for p in reference("ports")["rows"]}
    risk = {r["iso2"]: r for r in reference("country_risk")["rows"]}
    parties = {p["name_en"]: p for p in reference("parties")["parties"]}
    prices = {(r["hs_code"], r["unit"]): r for r in reference("commodity_prices")["rows"]}
    if inv:
        hs, up, desc = inv.get("hs_codes_declared"), inv.get("unit_price"), inv.get("goods_description")
        m = re.match(r"([A-Z]{3}) ([\d,]+\.\d{2}) per (\w+)", up)
        if m and (hs, m[3]) in prices:
            usd = fx.exact_usd(Decimal(m[2].replace(",", "")), m[1])
            ref = prices[(hs, m[3])]
            dev = abs(usd - Decimal(str(ref["reference_price"]))) / Decimal(str(ref["reference_price"])) * 100
            if dev > Decimal(str(ref["band_pct"])):
                tbml.add("TB-PRICE-BAND")
            if dev > Decimal(str(ref["band_pct"])) * 2:
                tbml.add("TB-PRICE-EXTREME")
        vague = ["general merchandise", "assorted goods", "various items", "spare parts", "miscellaneous cargo"]
        if any(v in desc.lower() for v in vague):
            tbml.add("TB-VAGUE-GOODS")
    countries: set[str] = set()
    if bl:
        for fid in ("port_of_loading", "port_of_discharge", "place_of_receipt", "place_of_delivery"):
            p = ports.get(bl.get(fid))
            if p:
                countries.add(p["country"])
        m = re.search(r"Transhipment at (.+)$", bl.get("transhipment_indication"))
        if m and m[1] in ports:
            tp = ports[m[1]]
            countries.add(tp["country"])
            if risk[tp["country"]]["tier"] >= 3:
                tbml.add("TB-TRANSHIP-HR")
        for fid in ("shipper_name",):
            p = parties.get(bl.get(fid))
            if p:
                countries.add(p["country"])
    route_edd = any(risk[c]["route_to_edd"] for c in countries if c in risk)
    if route_edd:
        tbml.add("TB-ROUTE-CORRIDOR")
    return {**base, "tbml_flags": sorted(tbml), "route_to_edd": route_edd}


def limit(docs: dict[str, ParsedDoc], fx: FxTable) -> dict[str, Any]:
    inv = next((d for d in docs.values() if d.doc_type == "commercial_invoice"), None)
    m = parse_money(inv.get("total_amount")) if inv else None
    if not m:
        return {}
    ccy, amt = m
    return {"amount": f"{amt:.2f}", "currency": ccy, "amount_usd": str(fx.to_usd(amt, ccy)), "g4_required": fx.requires_g4(amt, ccy)}


# ------------------------------------------------------------------------------------------------------------ payment instruction: who bears the charges
def charge_bearer(clause: str | None) -> str | None:
    """The ``charge_bearer`` (ISO 20022 ChargeBearer) that the credit's charges clause (MT700 field 71D, ``tfs.lc_master.field_71d_text``) gives, from the clause text alone.

    ``SHAR`` for a silent credit (UCP 600 art. 37 practice: a stated default, not an ambiguity), for "each party pays its own bank" and for "charges outside the issuing bank's country are for the
    beneficiary"; ``CRED`` when all charges are for the beneficiary's account; ``DEBT`` when all are for the applicant's (ordering party's) account; ``None`` when the clause cannot be mapped
    (both parties without a split, a condition, no charges wording): a person decides. Written independently of the product rule (``tfdemo_common.charges``); both are tested against
    ``dataset/reference/charge_clauses.json``, so the two cannot drift apart."""
    text = " ".join(str(clause or "").replace("\u2019", "'").replace("\u2018", "'").upper().split()).strip(" .")
    if not text:
        return "SHAR"
    if not re.search(r"\b(?:CHARGES?|FEES?|COMMISSIONS?|EXPENSES?|COSTS?)\b", text) or re.search(r"\b(?:EXCEPT|EXCEPTING|EXCLUDING|UNLESS|OTHER THAN|NOT|BUT)\b", text):
        return None
    beneficiary, applicant = r"\bBENEFICIAR", r"\b(?:APPLICANT|ORDERING|OPENER|BUYER|IMPORTER)"
    outside = re.search(r"\bOUTSIDE\b.*?\bCOUNTRY\b(.*)$", text)
    if outside:                                                              # the standard shared clause, if the beneficiary is the party named for the charges outside the country
        return "SHAR" if re.search(beneficiary, outside.group(1)) and not re.search(applicant, outside.group(1)) else None
    if re.search(r"\bEACH (?:PARTY|SIDE)\b|\bOWN\b|\bSHARED?\b|\bSPLIT\b", text):
        return "SHAR"
    has_beneficiary, has_applicant = bool(re.search(beneficiary, text)), bool(re.search(applicant, text))
    if has_beneficiary == has_applicant:
        return None
    return "CRED" if has_beneficiary else "DEBT"
