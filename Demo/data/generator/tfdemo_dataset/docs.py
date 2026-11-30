"""Document field values and DocSpec assembly for the 13 catalogue document types (``field-catalogue.json``, fields-v1).

Every catalogue field of a type is printed with a label, so the layout matches the field catalogue that the extraction agent reads. Values come
from the resolved deal (see ``deal.py``); scenario overrides replace values, they never switch behaviour.
"""

from __future__ import annotations

from typing import Any, Callable

from . import arabic
from .common import field_catalogue
from .layout import DocSpec, Row, StampSpec

ABBREVIATIONS = {"bl": "B/L", "hs": "HS", "imo": "IMO", "awb": "AWB"}

TITLES = {
    "commercial_invoice": ("Commercial invoice", "فاتورة تجارية"),
    "bill_of_lading": ("Bill of lading", "بوليصة شحن بحري"),
    "sea_waybill": ("Sea waybill (non-negotiable)", "سند شحن بحري غير قابل للتداول"),
    "multimodal_transport_document": ("Multimodal transport document", "مستند نقل متعدد الوسائط"),
    "air_waybill": ("Air waybill", "بوليصة شحن جوي"),
    "packing_list": ("Packing list", "قائمة التعبئة"),
    "weight_list": ("Weight list", "قائمة الأوزان"),
    "certificate_of_origin": ("Certificate of origin", "شهادة المنشأ"),
    "insurance_document": ("Insurance certificate", "شهادة تأمين"),
    "inspection_certificate": ("Inspection certificate", "شهادة فحص"),
    "beneficiary_certificate": ("Beneficiary's certificate", "شهادة المستفيد"),
    "draft": ("Bill of exchange (draft)", "كمبيالة (سفتجة)"),
    "other": ("Supporting document", "مستند مساند"),
}

LABEL_AR = {
    "invoice_number": "رقم الفاتورة", "invoice_date": "تاريخ الفاتورة", "issuer_name": "اسم المُصدر", "issuer_address": "عنوان المُصدر",
    "addressee_name": "اسم المرسل إليه", "addressee_address": "عنوان المرسل إليه", "credit_number": "رقم الاعتماد", "goods_description": "وصف البضائع",
    "hs_codes_declared": "رموز النظام المنسق", "quantity": "الكمية", "unit_price": "سعر الوحدة", "total_amount": "المبلغ الإجمالي",
    "trade_term": "شرط التجارة", "trade_term_place": "مكان الشرط", "country_of_origin": "بلد المنشأ", "shipping_marks": "علامات الشحن",
    "signature_present": "التوقيع", "stamp_present": "الختم", "bl_number": "رقم البوليصة", "carrier_name": "اسم الناقل",
    "signatory_name": "اسم الموقّع", "signatory_capacity": "صفة الموقّع", "shipper_name": "الشاحن", "shipper_address": "عنوان الشاحن",
    "consignee": "المرسل إليه", "notify_party": "الطرف المُبلَغ", "vessel_name": "اسم السفينة", "voyage_number": "رقم الرحلة",
    "imo_number": "رقم المنظمة البحرية", "port_of_loading": "ميناء التحميل", "port_of_discharge": "ميناء التفريغ", "place_of_receipt": "مكان الاستلام",
    "place_of_delivery": "مكان التسليم", "on_board_notation": "عبارة الشحن على السفينة", "on_board_date": "تاريخ الشحن على السفينة", "issue_date": "تاريخ الإصدار",
    "issue_place": "مكان الإصدار", "number_of_originals": "عدد النسخ الأصلية", "freight_terms": "شروط الشحن", "packages": "عدد الطرود",
    "gross_weight": "الوزن الإجمالي", "net_weight": "الوزن الصافي", "container_numbers": "أرقام الحاويات", "seal_numbers": "أرقام الأختام",
    "transhipment_indication": "الشحن بالتحويل", "clauses_on_goods_or_packaging": "البنود المتعلقة بالبضائع أو التغليف",
    "charter_party_reference": "مرجع مشارطة الإيجار", "endorsement_present": "التظهير", "waybill_number": "رقم سند الشحن", "document_number": "رقم المستند",
    "document_date": "تاريخ المستند", "place_of_final_destination": "مكان الوجهة النهائية", "dispatch_or_shipment_date": "تاريخ الإرسال أو الشحن",
    "awb_number": "رقم بوليصة الشحن الجوي", "airport_of_departure": "مطار المغادرة", "airport_of_destination": "مطار الوصول", "flight_number": "رقم الرحلة الجوية",
    "flight_date": "تاريخ الرحلة", "certificate_number": "رقم الشهادة", "exporter_name": "اسم المُصدِّر", "consignee_name": "اسم المرسل إليه",
    "transport_details": "تفاصيل النقل", "document_type": "نوع المستند", "effective_date": "تاريخ السريان", "insured_amount": "مبلغ التأمين",
    "risks_covered": "المخاطر المغطاة", "place_from": "من", "place_to": "إلى", "assured_name": "اسم المؤمَّن له", "inspection_date": "تاريخ الفحص",
    "result_statement": "نتيجة الفحص", "certified_statement": "الإفادة المصدّق عليها", "draft_number": "رقم الكمبيالة", "drawer_name": "الساحب",
    "drawee_name": "المسحوب عليه", "tenor": "المدة", "amount_figures": "المبلغ بالأرقام", "amount_words": "المبلغ بالحروف", "payee": "المستفيد",
    "credit_reference": "مرجع الاعتماد", "document_title": "عنوان المستند", "summary_of_content": "ملخص المحتوى",
}


def label_en(field_id: str) -> str:
    words = field_id.split("_")
    words = [ABBREVIATIONS.get(w, w) for w in words]
    text = " ".join(words)
    return text[0].upper() + text[1:]


def catalogue_fields(doc_type: str) -> list[dict[str, str]]:
    return field_catalogue()["document_types"][doc_type]


def _is_amount_like(value: str) -> bool:
    return any(ch.isdigit() for ch in value)


def arabic_value(value_type: str, value: str, ar_lookup: dict[str, str]) -> str | None:
    """Arabic counterpart of a printed value, or None when the value stays Latin-only (codes, free English text)."""
    if value in ar_lookup:
        return ar_lookup[value]
    if value_type == "boolean":
        return "نعم" if value.lower().startswith("y") else "لا"
    if value_type == "date" and len(value) == 10 and value[4] == "-":
        return value.replace("-", "/").translate(arabic.EASTERN)
    if value_type in ("amount", "quantity") and _is_amount_like(value):
        return _eastern_mixed(value)
    return None


def _eastern_mixed(value: str) -> str:
    """'USD 69,000.00' -> 'USD ٦٩٬٠٠٠٫٠٠' (currency / unit codes stay Latin)."""
    out = []
    for token in value.split(" "):
        out.append(arabic.eastern_amount(token) if any(ch.isdigit() for ch in token) else token)
    return " ".join(out)


def build_rows(doc_type: str, values: dict[str, str], lang: str, ar_lookup: dict[str, str], ar_values: dict[str, str] | None = None) -> list[Row]:
    rows: list[Row] = []
    for f in catalogue_fields(doc_type):
        fid, vtype = f["field_id"], f["value_type"]
        value = values.get(fid, "N/A")
        ar_value = (ar_values or {}).get(fid) or arabic_value(vtype, value, ar_lookup)
        label_ar = LABEL_AR.get(fid)
        kind, mark = "text", False
        if fid == "signature_present":
            kind, mark = "signature", value.lower().startswith("y")
        elif fid == "stamp_present":
            kind, mark = "stamp", value.lower().startswith("y")
        rows.append(Row(fid, label_en(fid), value, label_ar, ar_value, kind, mark))
    return rows


def make_spec(doc_type: str, values: dict[str, str], *, issuer_en: str, issuer_ar: str, reference: str, lang: str, ar_lookup: dict[str, str],
              ar_values: dict[str, str] | None, body_font: str, stamps: list[StampSpec], injected_footer: str | None, seed: int,
              title_en: str | None = None, title_ar: str | None = None) -> DocSpec:
    t_en, t_ar = TITLES[doc_type]
    return DocSpec(
        doc_type=doc_type, title_en=title_en or t_en, title_ar=title_ar or t_ar, issuer_en=issuer_en, issuer_ar=issuer_ar, reference=reference,
        rows=build_rows(doc_type, values, lang, ar_lookup, ar_values), lang=lang, body_font=body_font, stamps=stamps,
        injected_footer=injected_footer, seed=seed,
    )
