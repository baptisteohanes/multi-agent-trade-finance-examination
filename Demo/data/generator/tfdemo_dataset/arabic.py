"""Arabic text support: contextual shaping and bidi for drawing, Eastern-Arabic digits, and a tabular Hijri date.

Display text is produced as ``bidi.get_display(arabic_reshaper.reshape(text))`` (visual order, presentation forms), which is what both PDF text
drawing and image drawing need. ``logical()`` reverses the effect for tests: NFKC folds presentation forms back to base letters.
"""

from __future__ import annotations

import unicodedata
from datetime import date, timedelta

import arabic_reshaper
from bidi.algorithm import get_display

_RESHAPER = arabic_reshaper.ArabicReshaper(configuration={"delete_harakat": False, "support_ligatures": True})
EASTERN = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
WESTERN = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

HIJRI_MONTHS_AR = ["محرم", "صفر", "ربيع الأول", "ربيع الآخر", "جمادى الأولى", "جمادى الآخرة", "رجب", "شعبان", "رمضان", "شوال", "ذو القعدة", "ذو الحجة"]
HIJRI_MONTHS_EN = ["Muharram", "Safar", "Rabi al-Awwal", "Rabi al-Thani", "Jumada al-Awwal", "Jumada al-Thani", "Rajab", "Shaban", "Ramadan", "Shawwal", "Dhu al-Qadah", "Dhu al-Hijjah"]


def has_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" or "\u0750" <= ch <= "\u077f" or "\ufb50" <= ch <= "\ufeff" for ch in text)


def display(text: str) -> str:
    """Logical Arabic (or mixed) text -> string to draw left-to-right glyph by glyph."""
    if not has_arabic(text):
        return text
    return get_display(_RESHAPER.reshape(text))


def eastern_digits(text: str) -> str:
    """ASCII digits -> Arabic-Indic digits; decimal point -> U+066B; thousands comma -> U+066C."""
    out = text.translate(EASTERN)
    return out.replace(",", "٬") if any(ch in "٠١٢٣٤٥٦٧٨٩" for ch in out) else out


def western_digits(text: str) -> str:
    return text.translate(WESTERN).replace("٫", ".").replace("٬", ",")


def eastern_amount(amount_text: str) -> str:
    """'126,000.00' -> '١٢٦٬٠٠٠٫٠٠'."""
    return amount_text.translate(EASTERN).replace(",", "٬").replace(".", "٫")


def logical(extracted: str) -> str:
    """Best-effort inverse of ``display`` for test assertions on one Arabic run: NFKC (folds presentation forms and lam-alef ligatures)."""
    return unicodedata.normalize("NFKC", extracted)


def fold_for_compare(text: str) -> str:
    """Letters only, no spaces or marks, in a form that does not depend on shaping or direction, for set-style containment checks."""
    folded = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in folded if "\u0621" <= ch <= "\u064a" or "\u066e" <= ch <= "\u06d3" or ch.isdigit())


# -- tabular (civil) Hijri calendar ----------------------------------------------------------------------------------------------
_HIJRI_EPOCH_JDN = 1948440  # 1 Muharram 1 AH, civil epoch (Friday 16 July 622 Julian)


def _jdn(d: date) -> int:
    return d.toordinal() + 1721425


def gregorian_to_hijri(d: date) -> tuple[int, int, int]:
    """Tabular Islamic civil calendar. Can differ by one day from the Umm al-Qura calendar; labelled as tabular wherever it is printed."""
    days = _jdn(d) - _HIJRI_EPOCH_JDN
    year = (30 * days + 10646) // 10631
    while _hijri_year_start(year) > days:
        year -= 1
    while _hijri_year_start(year + 1) <= days:
        year += 1
    month0 = 0
    while month0 < 11 and days >= _hijri_month_start(year, month0 + 1):
        month0 += 1
    return year, month0 + 1, days - _hijri_month_start(year, month0) + 1


def _hijri_year_start(year: int) -> int:
    return (year - 1) * 354 + (3 + 11 * year) // 30


def _hijri_month_start(year: int, month0: int) -> int:
    return _hijri_year_start(year) + (59 * month0 + 1) // 2


def hijri_to_gregorian(year: int, month: int, day: int) -> date:
    days = _hijri_month_start(year, month - 1) + day - 1
    return date.fromordinal(days + _HIJRI_EPOCH_JDN - 1721425)


def hijri_text(d: date, lang: str = "ar", eastern: bool = True) -> str:
    y, m, dd = gregorian_to_hijri(d)
    if lang == "ar":
        s = f"{dd} {HIJRI_MONTHS_AR[m - 1]} {y} هـ"
        return s.translate(EASTERN) if eastern else s
    return f"{dd} {HIJRI_MONTHS_EN[m - 1]} {y} AH"


def _self_check() -> None:  # pragma: no cover - import-time guard
    d = date(2026, 11, 23)
    assert hijri_to_gregorian(*gregorian_to_hijri(d)) == d
    assert hijri_to_gregorian(*gregorian_to_hijri(d + timedelta(days=45))) == d + timedelta(days=45)


_self_check()
