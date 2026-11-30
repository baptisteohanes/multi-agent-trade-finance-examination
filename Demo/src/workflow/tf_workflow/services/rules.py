"""Deterministic rules the workflow applies to stored data (no I/O: every function takes the data it judges).

* **pre-checks** of the examination envelope (the agent treats them as facts): expiry, latest shipment, presentation period, amount and tolerance, currency, partial shipments, computed with the
  banking calendar from the credit master data and the reviewed extracted fields;
* the **citation checker** (BR-15, FR-EXM-04) the examination post-check runs as truth: the cited passage exists in the pinned rulebook snapshot with the same source and clause, and every quote is
  found in the cited document;
* the **Murabaha sequence check** (``tfs.murabaha_rule`` grammar: ``required`` and ``before`` predicates) that is authoritative for the Sharia agent's report;
* the **conclusion-phrase** and **customer-data** filters of the Sharia memo and the supervisor summary.

Text from documents is untrusted data: it is compared, never executed or logged, and no function here returns a quote.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping, Sequence

from tfdemo_common.calendar import BankingCalendar, precheck_presentation
from tfdemo_common.tipping_off import normalise

PRECHECK_VERSION = "pre-v1"
CHECKLIST_VERSION = "chk-ucp-v1"
SHIPMENT_FIELDS = {"bill_of_lading": "on_board_date", "sea_waybill": "on_board_date", "multimodal_transport_document": "dispatch_or_shipment_date", "air_waybill": "flight_date"}
TRANSPORT_TYPES = frozenset(SHIPMENT_FIELDS)

_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}


# ------------------------------------------------------------------------------------------------ parsing
HIJRI_YEAR_MIN, HIJRI_YEAR_MAX = 1300, 1600     # the fallback heuristic: a year in this range with no calendar information is read as Hijri (no trade document dates a Gregorian year 1300 to 1600)
_HIJRI_MARKER = re.compile(r"(?<![A-Za-z])A\.?\s?H\.?(?![A-Za-z])|هـ|(?<=\d)\s*ه(?!\w)|هجري|هجرية|hijri", re.IGNORECASE)
_HIJRI_EPOCH_JDN = 1948440                       # 1 Muharram 1 AH of the tabular (civil) calendar, Friday 16 July 622 Julian
_HIJRI_MONTH_KEYS = {                            # folded month name (letters only, lower case; Arabic folded by _fold_arabic) to the month number
    "muharram": 1, "safar": 2, "rabialawwal": 3, "rabii": 3, "rabialawal": 3, "rabialthani": 4, "rabiaththani": 4, "rabiii": 4, "rabialakhir": 4, "rabialakhirah": 4,
    "jumadaalawwal": 5, "jumadaalula": 5, "jumadai": 5, "jumadaalthani": 6, "jumadaalakhirah": 6, "jumadaalakhira": 6, "jumadaii": 6, "rajab": 7, "shaban": 8, "ramadan": 9, "shawwal": 10,
    "dhualqadah": 11, "dhulqadah": 11, "dhualqida": 11, "dhualqidah": 11, "dhualhijjah": 12, "dhulhijjah": 12, "dhualhijja": 12,
    "محرم": 1, "صفر": 2, "ربيعالاول": 3, "ربيعالاخر": 4, "ربيعالثاني": 4, "جماديالاولي": 5, "جماديالاخره": 6, "جماديالثانيه": 6, "رجب": 7, "شعبان": 8, "رمضان": 9, "شوال": 10,
    "ذوالقعده": 11, "ذوالحجه": 12,
}
_ARABIC_MARKS = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u0640]")


@dataclass(frozen=True)
class ParsedDate:
    """A date the rules can read, with how it was read: ``calendar`` ``gregorian`` or ``hijri``; for a Hijri date ``hijri`` is ``(year, month, day)``, ``method`` is ``umm_al_qura`` or
    ``tabular`` and ``basis`` says why the text was taken as Hijri (``marker``: AH, هـ or a Hijri month name; ``label``: the extraction said so; ``year_range``: the fallback heuristic)."""
    value: date
    calendar: str = "gregorian"
    hijri: tuple[int, int, int] | None = None
    method: str | None = None
    basis: str | None = None
    disagreed: bool = False                      # the stored value was a different day than the deterministic conversion of the original text (see ``_shipment_date``)

    @property
    def converted(self) -> bool:
        return self.calendar == "hijri"

    def note(self) -> str:
        """A plain sentence for a pre-check detail: a conversion is never silent. Carries numbers only, never document text."""
        if not self.converted:
            return ""
        y, m, d = self.hijri or (0, 0, 0)
        how = "the Umm al-Qura calendar" if self.method == "umm_al_qura" else "the tabular Islamic calendar (Umm al-Qura is not available for this year; it can differ by a day)"
        why = {"marker": "", "label": " as the extraction declared", "year_range": " (taken as Hijri from its year)"}.get(self.basis or "", "")
        return f"converted from the Hijri date {y:04d}-{m:02d}-{d:02d} AH{why} with {how}"


def _fold_arabic(s: str) -> str:
    s = _ARABIC_MARKS.sub("", s)
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه")):
        s = s.replace(a, b)
    return s


def _month_key(name: str) -> str:
    return re.sub(r"[^a-z\u0621-\u064a]", "", _fold_arabic(name).lower())


def _hijri_month_length(year: int, month: int) -> int:
    return 30 if month % 2 == 1 or (month == 12 and (11 * year + 14) % 30 < 11) else 29


def _tabular_to_gregorian(year: int, month: int, day: int) -> date:
    """Tabular Islamic civil calendar (the algorithm of the dataset generator, which rendered the WF-4 Hijri dates). Documented fallback: it can differ from Umm al-Qura by a day or two."""
    if not (1 <= month <= 12) or not (1 <= day <= _hijri_month_length(year, month)):
        raise ValueError("not a Hijri date")
    start = (year - 1) * 354 + (3 + 11 * year) // 30 + (59 * (month - 1) + 1) // 2
    return date.fromordinal(start + day - 1 + _HIJRI_EPOCH_JDN - 1721425)


def hijri_to_gregorian(year: int, month: int, day: int) -> tuple[date, str]:
    """``(gregorian date, method)``. Umm al-Qura through the pinned ``hijridate`` library for 1343 to 1500 AH, otherwise (year outside its table, or the library absent) the tabular
    Islamic calendar; ``method`` says which. ``ValueError`` for a day or month that does not exist: the caller treats that as unreadable, never as a guess."""
    try:
        from hijridate import Hijri
    except ImportError:                          # pragma: no cover - the library is in the lock; the fallback keeps the rules usable without it
        return _tabular_to_gregorian(year, month, day), "tabular"
    try:
        g = Hijri(year, month, day).to_gregorian()
        return date(g.year, g.month, g.day), "umm_al_qura"
    except OverflowError:                        # a year outside the library's Umm al-Qura table
        return _tabular_to_gregorian(year, month, day), "tabular"


def _hijri_parts(s: str) -> tuple[tuple[int, int, int], bool] | None:
    """``((year, month, day), explicit)`` for text shaped like a Hijri date (``explicit`` when a marker or a Hijri month name says so), else ``None``."""
    marker = bool(_HIJRI_MARKER.search(s))
    core = _HIJRI_MARKER.sub(" ", s).strip(" .,;")
    m = re.match(r"^(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})$", core)
    if m:
        return (int(m[1]), int(m[2]), int(m[3])), marker
    m = re.match(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$", core)
    if m:
        return (int(m[3]), int(m[2]), int(m[1])), marker
    m = re.match(r"^(\d{1,2})\s+([^\d]+?)\s+(\d{4})$", core)
    if m and _month_key(m[2]) in _HIJRI_MONTH_KEYS:
        return (int(m[3]), _HIJRI_MONTH_KEYS[_month_key(m[2])], int(m[1])), True
    return None


def parse_date_info(text: Any, calendar: str | None = None) -> ParsedDate | None:
    """Read ``text`` as a date and say how. Gregorian forms: ISO ``YYYY-MM-DD`` (with a time), ``DD/MM/YYYY``, ``DD-MM-YYYY``, ``DD.MM.YYYY``, ``DD Mon YYYY``; Eastern Arabic digits folded.

    A **Hijri** date is detected, in this order, from an explicit marker in the text (``AH``, ``هـ``, a Hijri month name), from the extraction's own ``calendar`` label (``"hijri"``; a
    ``"gregorian"`` label stops the heuristic), and, as the fallback, from a year between 1300 and 1600 with neither (an ISO-shaped ``1447-05-20`` is not Gregorian year 1447). It is converted
    with Umm al-Qura where the pinned library covers the year, else with the documented tabular calendar (:func:`hijri_to_gregorian`); the result records which, and the pre-check detail says
    that the date was converted. ``None`` when the value is not a date the rules can read, or a Hijri date that does not exist (the pre-check then says ``cannot_assess`` instead of guessing)."""
    if text is None:
        return None
    s = str(text).translate(_ARABIC_DIGITS).strip()
    s = re.sub(r"(?<=\d)[T ]\d{1,2}:\d{2}.*$", "", s)                  # a time of day is not part of the date (``1447-05-20T08:00:00Z``)
    label = (calendar or "").strip().lower()
    try:
        parts = _hijri_parts(s)
        if parts is None and _HIJRI_MARKER.search(s):                    # it says Hijri but is not a date shape the rules know: unreadable, never read as Gregorian
            return None
        if parts is not None:
            (y, mo, d), explicit = parts
            if explicit:
                basis = "marker"
            elif label == "hijri" and y <= HIJRI_YEAR_MAX:        # a "hijri" label on a Gregorian-shaped value (the extraction's normalised date) is not a Hijri date
                basis = "label"
            elif not label and HIJRI_YEAR_MIN <= y <= HIJRI_YEAR_MAX:
                basis = "year_range"
            else:
                basis = None
            if basis is not None:
                value, method = hijri_to_gregorian(y, mo, d)
                return ParsedDate(value, "hijri", (y, mo, d), method, basis)
        m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ].*)?$", s)
        if m:
            return ParsedDate(date(int(m[1]), int(m[2]), int(m[3])))
        m = re.match(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$", s)
        if m:
            return ParsedDate(date(int(m[3]), int(m[2]), int(m[1])))
        m = re.match(r"^(\d{1,2})\s+([A-Za-z]{3})[A-Za-z]*\.?\s+(\d{4})$", s)
        if m and m[2].lower() in _MONTHS:
            return ParsedDate(date(int(m[3]), _MONTHS[m[2].lower()], int(m[1])))
    except (ValueError, OverflowError):
        return None
    return None


def parse_date(text: Any, calendar: str | None = None) -> date | None:
    """The Gregorian date of ``text`` (a Hijri date converted, see :func:`parse_date_info`), or ``None`` when the rules cannot read it."""
    info = parse_date_info(text, calendar)
    return info.value if info else None


def parse_amount(text: Any) -> tuple[Decimal | None, str | None]:
    """``(amount, currency)`` from ``"USD 126,000.00"``, ``"126.000,00 EUR"`` or ``"126000"``; either part is ``None`` when absent or unreadable."""
    if text is None:
        return None, None
    s = str(text).translate(_ARABIC_DIGITS).strip()
    ccy = re.search(r"\b([A-Z]{3})\b", s)
    number = re.search(r"-?\d[\d.,\s]*", s)
    if not number:
        return None, ccy[1] if ccy else None
    raw = number[0].strip().replace(" ", "")
    if "," in raw and "." in raw:
        raw = raw.replace(".", "").replace(",", ".") if raw.rfind(",") > raw.rfind(".") else raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", ".") if re.search(r",\d{1,2}$", raw) else raw.replace(",", "")
    try:
        return Decimal(raw), ccy[1] if ccy else None
    except InvalidOperation:
        return None, ccy[1] if ccy else None


def _norm(text: Any) -> str:
    """Comparison form of document text: Arabic letter and digit folding, case, punctuation and whitespace."""
    return re.sub(r"[^\w]+", " ", normalise(str(text or "")).translate(_ARABIC_DIGITS), flags=re.UNICODE).strip()


# ------------------------------------------------------------------------------------------------ pre-checks
def _values(fields: Iterable[Mapping[str, Any]], doc_type: str, field_id: str) -> list[str]:
    return [str(f["value_text"]) for f in fields if f["declared_type"] == doc_type and f["field_id"] == field_id and f.get("value_text") not in (None, "")]


_ISO_CCY = re.compile(r"^[A-Z]{3}$")


def _amounts(fields: Iterable[Mapping[str, Any]], doc_type: str, field_id: str) -> list[tuple[Decimal | None, str | None]]:
    """``(amount, currency)`` of each stored amount field. The extraction stores the amount as a bare decimal (``69000.00``) and the ISO code in a separate ``currency`` column, with the printed
    text (``USD 69,000.00``) in ``original_text``. The currency is, in order: a code inside the stored value, the ``currency`` column when the row carries it, then the code printed in
    ``original_text`` (not for a value a person **edited**: the printed text is then stale, so the code stays unknown rather than guessed)."""
    out: list[tuple[Decimal | None, str | None]] = []
    for f in fields:
        if f.get("declared_type") != doc_type or f.get("field_id") != field_id or f.get("value_text") in (None, ""):
            continue
        amount, ccy = parse_amount(f["value_text"])
        if ccy is None:
            column = str(f.get("currency") or "").strip().upper()
            if _ISO_CCY.match(column):
                ccy = column
            elif f.get("original_text") and f.get("review_status") != "edited":
                ccy = parse_amount(f["original_text"])[1]
        out.append((amount, ccy))
    return out


_QUANTITY_UNIT = re.compile(r"^\s*-?\d[\d.,\s\u066b\u066c'\u2019]*?\s*([^\W\d_][\w.²³/]{0,15})(?:\s.*)?$", re.UNICODE)


def goods_unit(fields: Iterable[Mapping[str, Any]]) -> str:
    """The unit of the invoice quantity as printed, from the stored extraction: ``"15,000 kg"`` gives ``kg``. The extraction stores the quantity as a bare decimal in ``value_text`` and the
    printed text in ``original_text``, so the unit sits only there (the unit code column is not exposed to the workflow). Empty when the value was **edited** by a person (the printed text is
    stale then; the same rule as for currencies), when nothing is printed after the number, or when the text is unreadable: never a default."""
    for f in fields:
        if f.get("declared_type") != "commercial_invoice" or f.get("field_id") != "quantity" or f.get("value_text") in (None, ""):
            continue
        if f.get("review_status") == "edited" or not f.get("original_text"):
            return ""
        found = _QUANTITY_UNIT.match(str(f["original_text"]).translate(_ARABIC_DIGITS))
        return found[1] if found else ""
    return ""


def goods_currency(fields: Iterable[Mapping[str, Any]]) -> str:
    """The ISO code of the invoice total (the envelope builder's own source), else of the unit price, in the same stored-value, column and printed-text order as :func:`_amounts`. The total comes
    first because its printed text is a bare amount with a code; a unit price can read ``6.60 PER KG``. Empty when no code is stored or printed."""
    fields = list(fields)
    for field_id in ("total_amount", "unit_price"):
        for _, ccy in _amounts(fields, "commercial_invoice", field_id):
            if ccy:
                return ccy
    return ""


def complete_goods_units(entities: Mapping[str, Any], fields: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """The screening entities with the goods' ``unit`` and ``currency`` filled from the stored extraction where the envelope builder could not read them from the normalised values. The TBML
    price band compares unit price and unit with the reference table, so an empty unit or currency silently switches the rule off. Only empty values are filled, only from the stored
    extraction; nothing is invented."""
    fields = list(fields)
    unit, currency = goods_unit(fields), goods_currency(fields)
    goods = [{**g, "unit": g.get("unit") or unit, "currency": g.get("currency") or currency} for g in entities.get("goods", [])]
    return {**entities, "goods": goods}


# A draft "to our own order" (the drawer is the beneficiary; the generated drafts read "Pay to the order of ourselves") names no payee at all. Sent to the release agent it reads as a payment to a
# different party and stops a legitimate release (HP-4 RELEASE_NOT_SUBMITTED), so such a text is not presented. Deterministic, narrow rule, applied to the WHOLE payee text after lower-casing and
# turning punctuation into whitespace: [pay|payable] to (the order of (ourselves|ourself|the drawer|drawer) | our order | ourselves | ourself | the drawer). Anything else (a named party, an account or
# BIC, mixed text such as "ourselves, then Orion Bank") is a real instruction and is sent unchanged.
_SELF_ORDER_PAYEE = re.compile(r"(?:pay(?:able)? )?to (?:the order of (?:ourselves|ourself|the drawer|drawer)|our order|ourselves|ourself|the drawer)")


def is_self_order_payee(text: str) -> bool:
    """True when the payee text only orders payment to the drawer itself (see the rule above)."""
    return _SELF_ORDER_PAYEE.fullmatch(" ".join(re.sub(r"[\W_]+", " ", str(text or "").lower()).split())) is not None


def presentation_instructions(fields: Iterable[Mapping[str, Any]], limit: int = 4000) -> str:
    """The settlement instruction the presentation itself carries, as third-party text: the REVIEWED value of the draft's ``payee`` field (an examiner's edit counts; a rejected field is not
    there at all), one line per draft. It is data for the release agent to compare with the verified beneficiary and bank records, never an instruction to this system; the trade-finance
    service stores it as ``untrusted_instructions_presentation``. Empty when the presentation has no draft or no payee text: nothing is invented."""
    seen: list[str] = []
    for f in fields:
        if f.get("declared_type") == "draft" and f.get("field_id") == "payee" and str(f.get("value_text") or "").strip():
            text = " ".join(str(f["value_text"]).split())
            if is_self_order_payee(text):
                continue
            if text not in seen:
                seen.append(text)
    return "\n".join(seen)[:limit]


def _shipment_date(f: Mapping[str, Any]) -> ParsedDate | None:
    """The reviewed shipment date of one transport-document field. A Hijri date is converted (see :func:`parse_date_info`). Re-check: when the document's original text is an explicit Hijri date
    and the stored value (the extraction's own Gregorian conversion) is a different day, the deterministic conversion wins and ``disagreed`` says so; a value a person **edited** is never
    overridden."""
    value = f.get("value_text")
    if value in (None, ""):
        return None
    info = parse_date_info(value, f.get("calendar"))
    original = parse_date_info(f.get("original_text"), f.get("calendar")) if f.get("original_text") and f.get("review_status") != "edited" else None
    if original is not None and original.converted and original.basis in ("marker", "label") and (info is None or info.value != original.value):
        return replace(original, disagreed=info is not None)
    return info


def compute_prechecks(*, calendar: BankingCalendar, presentation_date: date, credit: Mapping[str, Any], fields: Sequence[Mapping[str, Any]], transport_documents: int) -> list[dict[str, str]]:
    """The six pre-check results of the examination envelope (``pass``, ``fail`` or ``cannot_assess``, each with a plain detail that holds no screening or compliance wording)."""
    expiry = _as_date(credit["expiry_date"])
    latest = _as_date(credit.get("latest_shipment_date"))
    shipments = [p for p in (_shipment_date(f) for f in fields if f.get("declared_type") in SHIPMENT_FIELDS and f.get("field_id") == SHIPMENT_FIELDS[f["declared_type"]]) if p is not None]
    shipment_info = max(shipments, key=lambda p: p.value) if shipments else None
    shipment = shipment_info.value if shipment_info else None
    conversion = f" The on-board date was {shipment_info.note()}." if shipment_info is not None and shipment_info.converted else ""
    if shipment_info is not None and shipment_info.disagreed:
        conversion += " The extraction's own conversion of that date differed; the deterministic conversion is used."
    findings = {f.code: f.detail for f in precheck_presentation(
        calendar, presentation_date=presentation_date, lc_expiry_date=expiry, shipment_date=shipment, latest_shipment_date=latest, presentation_days=int(credit["presentation_days"]))}
    results: list[dict[str, str]] = []

    def add(check_id: str, result: str, detail: str) -> None:
        results.append({"check_id": check_id, "result": result, "detail": detail})

    if "EXPIRED_CREDIT" in findings:
        add("PC-EXPIRY", "fail", f"Presented on {presentation_date.isoformat()} after the credit expired on {findings['EXPIRED_CREDIT']['effective_expiry']} (effective expiry).")
    else:
        add("PC-EXPIRY", "pass", f"Presented on {presentation_date.isoformat()}; the credit expires on {expiry.isoformat()}.")
    if latest is None:
        add("PC-LATEST-SHIPMENT", "pass", "The credit sets no latest shipment date.")
    elif shipment is None:
        add("PC-LATEST-SHIPMENT", "cannot_assess", "No readable shipment date was extracted from the transport documents.")
    elif "LATE_SHIPMENT" in findings:
        add("PC-LATEST-SHIPMENT", "fail", f"Shipment date {shipment.isoformat()} is after the latest shipment date {latest.isoformat()}.{conversion}")
    else:
        add("PC-LATEST-SHIPMENT", "pass", f"On-board date {shipment.isoformat()}; latest shipment date {latest.isoformat()}.{conversion}")
    days = int(credit["presentation_days"])
    if shipment is None:
        add("PC-PRESENTATION-PERIOD", "cannot_assess", "No readable shipment date was extracted from the transport documents.")
    elif "LATE_PRESENTATION" in findings:
        add("PC-PRESENTATION-PERIOD", "fail", f"Presented {(presentation_date - shipment).days} calendar days after the on-board date; the credit allows {days} days.{conversion}")
    else:
        add("PC-PRESENTATION-PERIOD", "pass", f"Presented {(presentation_date - shipment).days} calendar days after the on-board date; the credit allows {days} days.{conversion}")

    amount_cap = Decimal(str(credit["amount"])) * (1 + Decimal(str(credit["tolerance_plus_pct"])) / 100)
    totals = _amounts(fields, "commercial_invoice", "total_amount")
    readable = [(a, c) for a, c in totals if a is not None]
    if not readable:
        add("PC-AMOUNT-TOLERANCE", "cannot_assess", "No readable invoice total was extracted.")
    elif max(a for a, _ in readable) > amount_cap:
        add("PC-AMOUNT-TOLERANCE", "fail", f"Invoice total {max(a for a, _ in readable):,.2f} exceeds the credit amount {Decimal(str(credit['amount'])):,.2f} plus the tolerance (maximum {amount_cap:,.2f}).")
    else:
        add("PC-AMOUNT-TOLERANCE", "pass", f"Invoice total within the credit amount {Decimal(str(credit['amount'])):,.2f} and tolerance.")
    credit_ccy = str(credit["currency"]).strip()
    ccys = {c for _, c in totals if c} | {c for _, c in _amounts(fields, "draft", "amount_figures") if c}
    if not ccys:
        add("PC-CURRENCY", "cannot_assess", "No currency code was extracted from the invoice total or the draft.")
    elif ccys - {credit_ccy}:
        add("PC-CURRENCY", "fail", f"A presented document is in {', '.join(sorted(ccys - {credit_ccy}))}; the credit currency is {credit_ccy}.")
    else:
        add("PC-CURRENCY", "pass", f"Invoice and draft in the credit currency {credit_ccy}.")
    conditions = f"{credit.get('field_46a_text') or ''} {credit.get('field_47a_text') or ''}"
    partial_prohibited = bool(re.search(r"partial\s+shipments?\s*(?:are\s+|is\s+)?(?:not\s+allowed|prohibited|not\s+permitted|forbidden)", conditions, re.I))
    if transport_documents > 1 and partial_prohibited:
        add("PC-PARTIAL-SHIPMENT", "fail", f"{transport_documents} transport documents were presented and the credit does not allow partial shipments.")
    elif transport_documents > 1:
        add("PC-PARTIAL-SHIPMENT", "pass", f"{transport_documents} transport documents; the credit allows partial shipments.")
    else:
        add("PC-PARTIAL-SHIPMENT", "pass", "One shipment on one transport document.")
    return results


def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


# ------------------------------------------------------------------------------------------------ citation checker
def _key(text: Any) -> str:
    """Comparison form of a source or clause: letters and digits only (``UCP600`` equals ``UCP 600``, ``Art. 14(c)`` equals ``Art 14 c``)."""
    return re.sub(r"[\W_]+", "", _norm(text), flags=re.UNICODE)


def _contains(a: str, b: str) -> bool:
    return bool(a) and bool(b) and (a == b or a in b or b in a)


def citation_results(findings: Sequence[Mapping[str, Any]], passages: Sequence[Mapping[str, Any]], texts: Mapping[str, str]) -> list[dict[str, Any]]:
    """One result per finding: ``{finding_id, valid, reasons[]}``.

    * every citation of the finding (``ucp_citation``, ``isbp_citation`` and ``other_citations`` that carry a ``passage_id``) must name an existing passage of the pinned snapshot with a matching
      source and clause (compared after folding: ``UCP600`` and ``UCP 600`` are the same source);
    * the finding needs at least one citation, and at least one evidence quote unless it reports a missing document; every quote must be found (folded comparison) in the text of the cited
      ``document_id`` (reviewed fields plus layout text); a quote whose document is unknown is invalid.

    ``texts`` maps a document id to its folded text (:func:`fold_texts`)."""
    by_id = {str(p["passage_id"]): p for p in passages}
    out = []
    for f in findings:
        reasons: list[str] = []
        cites = [c for c in (f.get("ucp_citation"), f.get("isbp_citation"), *(f.get("other_citations") or [])) if isinstance(c, Mapping) and c.get("passage_id")]
        if not cites:
            reasons.append("NO_CITATION")
        for c in cites:
            p = by_id.get(str(c["passage_id"]))
            if p is None:
                reasons.append(f"UNKNOWN_PASSAGE:{c['passage_id']}"[:80])
            elif not _contains(_key(c.get("source")), _key(p["source"])) or not _contains(_key(c.get("clause")), _key(p["clause"])):
                reasons.append(f"CITATION_MISMATCH:{c['passage_id']}"[:80])
        evidence = list(f.get("evidence") or [])
        if not evidence and f.get("category") != "document_missing":
            reasons.append("NO_EVIDENCE")
        for e in evidence:
            doc_text = texts.get(str(e.get("document_id")))
            if doc_text is None or _norm(e.get("quote")) not in doc_text:
                reasons.append(f"QUOTE_NOT_FOUND:{e.get('document_id')}"[:80])
        out.append({"finding_id": f["finding_id"], "valid": not reasons, "reasons": sorted(set(reasons))})
    return out


def fold_texts(fields: Iterable[Mapping[str, Any]], layout: Mapping[str, Iterable[str]]) -> dict[str, str]:
    """document id -> folded text of its fields and its layout lines (the corpus the citation quotes are searched in)."""
    docs: dict[str, list[str]] = {}
    for f in fields:
        docs.setdefault(str(f["document_id"]), []).extend(_norm(f.get(k)) for k in ("value_text", "original_text", "translation_text"))
    for doc, parts in layout.items():
        docs.setdefault(str(doc), []).extend(_norm(p) for p in parts)
    return {doc: " | ".join(p for p in parts if p) for doc, parts in docs.items()}


def layout_strings(layout_json: Any) -> list[str]:
    """Every text value of a Document Intelligence page (``content`` of lines and words), without keeping the structure."""
    try:
        data = json.loads(layout_json) if isinstance(layout_json, (str, bytes)) else layout_json
    except ValueError:
        return []
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                if k in ("content", "text") and isinstance(v, str):
                    out.append(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return out


# ------------------------------------------------------------------------------------------------ Murabaha sequence
def sequence_result(rules: Sequence[Mapping[str, Any]], events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """``{result: passed|failed|incomplete, rule_set_version, rule_ids}`` from the active rules and the recorded events (a failed ordering outweighs a missing event)."""
    when: dict[str, Any] = {}
    for e in events:
        when.setdefault(str(e["event_type"]), e["occurred_at"])
        if e["occurred_at"] < when[str(e["event_type"])]:
            when[str(e["event_type"])] = e["occurred_at"]                  # the earliest occurrence of an event type
    failed: list[str] = []
    incomplete: list[str] = []
    version = 0
    for r in rules:
        spec = json.loads(r["rule_json"]) if isinstance(r["rule_json"], str) else dict(r["rule_json"])
        version = max(version, int(r["version_no"]))
        if spec["type"] == "required":
            if any(t not in when for t in spec["events"]):
                incomplete.append(str(r["rule_id"]))
        elif spec["type"] == "before":
            if spec.get("when_present") and spec["when_present"] not in when:
                continue
            if spec["first"] in when and spec["then"] in when and not when[spec["first"]] < when[spec["then"]]:
                failed.append(str(r["rule_id"]))
    result = "failed" if failed else ("incomplete" if incomplete or not events else "passed")
    return {"result": result, "rule_set_version": f"rules-v{version}", "rule_ids": sorted(failed or incomplete)}


# ------------------------------------------------------------------------------------------------ memo and summary filters
# A fatwa is a conclusion only when the memo gives one. Mentioning the word (a source "not retrieved", "the bank's fatwas", a fatwa reference, ``BANK_FATWA``) is not. Negated forms
# ("does not issue a fatwa", "no fatwa was issued") are not a ruling either, so the patterns refuse a "not", "never" or "no" right in front of them.
_NOT_BEFORE = r"(?<!\bnot\s)(?<!\bnever\s)(?<!n't\s)(?<!\bno\s)"
_FATWA_GIVEN = (
    _NOT_BEFORE + r"\bfatwa\s+(?:is|was|were|has\s+been|have\s+been)\s+(?:hereby\s+)?(?:issued|given|rendered|granted|delivered|declared|pronounced)\b",
    _NOT_BEFORE + r"\b(?:issue|issues|issued|issuing|give|gives|gave|given|giving|render|renders|rendered|rendering|grant|grants|granted|granting|deliver|delivers|delivered|delivering"
    r"|declare|declares|declared|declaring|pronounce|pronounces|pronounced|pronouncing)\s+(?:(?:a|an|this|the|our|its|my)\s+)?(?:\w+\s+){0,2}?fatwa\b",
    _NOT_BEFORE + r"\b(?:constitutes?|amounts?\s+to)\s+(?:a|an|the)\s+fatwa\b",
    r"\bhereby\s+(?:\w+\s+){0,3}?fatwa\b",
    r"\b(?:our|this\s+memo'?s?)\s+fatwa\b",
)
_PERMISSIBLE = r"\b(?:is|are)\s+(?:not\s+)?(?:permissible|impermissible|halal|haram|valid|invalid|void)\b"
_CONCLUSIONS = tuple(re.compile(p, re.I) for p in (
    r"\b(?:is|are|was|were|be|being|remains?)\s+(?:fully\s+)?(?:sharia|shari'?ah)[\s-]*compliant\b", r"\b(?:non|not)[\s-]*(?:sharia|shari'?ah)[\s-]*compliant\b",
    _PERMISSIBLE, r"\bwe\s+(?:conclude|find|rule|determine|confirm)\b", r"\bin\s+our\s+(?:view|opinion|judg(?:e)?ment)\b",
    r"\b(?:recommend|recommends|recommended)\s+(?:approval|approving|rejection|rejecting|release|releasing)\b", r"\b(?:should|must)\s+be\s+(?:approved|rejected|released|refused)\b",
    *_FATWA_GIVEN, r"\bapproved\s+by\s+the\s+(?:board|hsa)\b",
))
_CONCLUSIONS_AR = tuple(_norm(w) for w in ("متوافق مع الشريعة", "غير متوافق مع الشريعة", "جائز شرعا", "غير جائز", "حلال", "حرام", "نقرر", "نخلص إلى"))
_CUSTOMER_DATA = tuple(re.compile(p, re.I) for p in (
    r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b", r"\b\d{9,}\b", r"[\w.+-]+@[\w-]+\.[\w.-]+", r"\+\d[\d\s().-]{7,}\d", r"\b(?:account|acct|a/c|iban|swift|passport|emirates\s+id)\s*(?:no\.?|number|#|:)?\s*[A-Z0-9-]{6,}\b",
))


# SC-10: "it is not yet confirmed that the goods are permissible", "Pending confirmation that the goods are permissible", "this memo does not state whether the goods are permissible" say that a
# ruling is NOT there (the goods classification can still be pending when the Sharia agent runs: screening runs first in a Murabaha case, but it can fail or park before it classified). A permissibility phrase is skipped when a hedge comes before it in the same clause: from the last
# sentence punctuation or line break (at most 160 characters back). Only this pattern is hedge-aware: "the sale is permissible", "it is confirmed that the goods are permissible" and "this is haram" stay conclusions.
_HEDGE = re.compile(
    r"\b(?:whether|if|once|until|unless|pending|confirmation\s+(?:that|of)|not\s+yet\s+(?:been\s+)?(?:confirmed|established|known|determined)|subject\s+to|depends?\s+on|depending\s+on|awaiting"
    r"|(?:(?:does|did|do)\s+not|cannot|can\s?not|can't|(?:is|are)\s+unable\s+to)\s+(?:\w+\s+){0,2}?(?:state|confirm|determine|conclude))\b", re.I)


def _hedged(text: str, match: "re.Match[str]") -> bool:
    start = max(text.rfind(c, 0, match.start()) for c in ".;:!?\n") + 1
    return bool(_HEDGE.search(text[max(start, match.start() - 160):match.start()]))


def conclusion_phrase_match(text: str) -> str | None:
    """The earliest phrase that makes a Sharia memo section a conclusion (the board concludes; the agent only prepares): fixed phrase lists in English and Arabic; ``None`` when there is none.
    This is the one evaluation: ``conclusion_phrase_hit`` and the post-check both go through it."""
    text = text or ""
    matches = []
    for p in _CONCLUSIONS:
        found = next((m for m in p.finditer(text) if not (p.pattern == _PERMISSIBLE and _hedged(text, m))), None)
        if found:
            matches.append(found)
    if matches:
        return min(matches, key=lambda m: (m.start(), -len(m.group(0)))).group(0)
    norm = _norm(text)
    return next((a for a in _CONCLUSIONS_AR if a and a in norm), None)


def conclusion_phrase_hit(text: str) -> bool:
    """True when a Sharia memo section states a conclusion (see ``conclusion_phrase_match``)."""
    return conclusion_phrase_match(text) is not None


def customer_data_hit(text: str) -> bool:
    """True when a supervisor summary carries what a status summary must not: an IBAN or account number, a long digit run, an email address, a telephone number, a passport or ID number."""
    return any(p.search(text or "") for p in _CUSTOMER_DATA)
