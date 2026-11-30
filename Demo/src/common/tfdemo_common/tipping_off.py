"""Multilingual tipping-off filter and the neutral relationship-manager status (interfaces section 6.4).

The relationship manager (RM) must never learn, from any response, error, count, state name, notice or email, that a presentation is
under screening, hold, AML review or compliance review. Three layers use this module:

* the **projection**: :func:`neutral_status` and :func:`rm_projection` produce the only RM-visible vocabulary (``In review``, ``Settled``,
  ``Discrepancies notified``, ``Closed``); an unknown state falls back to ``In review`` (fail closed);
* the **filter**: :func:`find_terms`, :func:`assert_clean`, :func:`scrub_text` and :func:`scrub_value` detect restricted terms in English,
  Arabic and French after Unicode normalisation (compatibility forms, case, accents, Arabic diacritics and letter variants, zero-width
  characters, common Latin look-alikes and letter-spacing tricks) and never echo the matched text, only a category name;
* the **notice composer**: :func:`build_notice` builds a body of case reference, gate, deadline and deep link only and runs the filter over it.

The term lists are an original, deliberately broad, synthetic list for the demo. Over-blocking is the safe direction.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable, Mapping

NEUTRAL_TEXT = "[withheld]"
RM_ROLE = "RelationshipManager"
RESTRICTED_AUDIENCE_ROLES = frozenset({RM_ROLE})
GATES = ("G1", "G2", "G3", "G4", "HSA")

# ------------------------------------------------------------------ neutral status (interfaces section 6.4)
_IN_REVIEW = "In review"
NEUTRAL_STATUS: Mapping[str, str] = {
    "RECEIVED": _IN_REVIEW,
    "EXTRACTED": _IN_REVIEW,
    "UNDER_EXAMINATION": _IN_REVIEW,
    "AWAITING_DECISIONS": _IN_REVIEW,
    "AWAITING_HSA_RULING": _IN_REVIEW,
    "CLEARED": _IN_REVIEW,
    "RELEASED": "Settled",
    "REFUSED": "Discrepancies notified",
    "CLOSED_NO_RELEASE": "Closed",
    "SEALED": "Closed",
}


def neutral_status(state: str, *, hold: bool = False, stopped: bool = False, manual_queue: bool = False) -> str:
    """The only status an RM sees. Any overlay (hold, stopped, manual queue) maps to ``In review``; unknown states too."""
    if hold or stopped or manual_queue:
        return _IN_REVIEW
    return NEUTRAL_STATUS.get(state, _IN_REVIEW)


def rm_projection(presentation_ref: str, state: str, *, hold: bool = False, stopped: bool = False, manual_queue: bool = False) -> dict[str, str]:
    """The complete RM view of a presentation: reference and neutral status, nothing else (no gate, hold, screening, AML, finding or count)."""
    return {"presentation_ref": presentation_ref, "status": neutral_status(state, hold=hold, stopped=stopped, manual_queue=manual_queue)}


# ------------------------------------------------------------------ normalisation
_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff\u00ad"))
_ARABIC_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي", "ـ": None})
_CONFUSABLES = str.maketrans({"а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "і": "i", "ѕ": "s", "ј": "j", "ԁ": "d", "ɡ": "g", "ⅼ": "l", "ο": "o", "ρ": "p", "α": "a", "ν": "v"})
_TASHKEEL = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def normalise(text: str) -> str:
    """Lower-case, accent-stripped, Arabic-normalised text with look-alikes and zero-width characters folded away."""
    text = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    text = _TASHKEEL.sub("", text).translate(_ARABIC_MAP).translate(_ARABIC_DIGITS)
    text = text.casefold().translate(_CONFUSABLES)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip()


# ------------------------------------------------------------------ restricted terms (category -> patterns on normalised text)
# Latin stems use a left word boundary; Arabic patterns are substring matches (prefixes such as the article attach to the word).
_LATIN: dict[str, tuple[str, ...]] = {
    "sanctions": (r"\bsanction", r"\bofac\b", r"\brestricted party", r"\bdenied party", r"\bembargo"),
    "screening": (r"\bscreen(?:ing|ed)\b", r"\bwatch[- ]?list", r"\bblack[- ]?list", r"\bcriblage", r"\bliste (?:noire|de surveillance)", r"\bpeps?\b", r"\badverse media"),
    "hold": (r"\bholds?\b", r"\bon hold\b", r"\bheld\b", r"\bfroze", r"\bfrozen\b", r"\bfreez(?:e|ing)\b", r"\bgel des avoirs", r"\bgele[es]?\b", r"\bblocked\b", r"\bseiz(?:e|ed|ure)\b"),
    "aml": (r"\baml\b", r"\banti[- ]?money", r"\bmoney[- ]?laundering", r"\blaundering", r"\bblanchiment", r"\btbml\b", r"\btrade[- ]based", r"\bterroris", r"\bterror financ", r"\bstr\b", r"\bsuspicio", r"\bsoupcon", r"\bedd\b", r"\benhanced due diligence", r"\bdual[- ]use\b", r"\bcountry[- ]risk"),
    "match": (r"\b(?:potential|possible|name|true|false)[- ]?(?:match|positive|hit)", r"\bmatch(?:es|ed)? (?:against|with) (?:a |the )?(?:list|entry|name)"),
    "compliance": (r"\bcompliance", r"\bconformite"),
    "investigation": (r"\binvestigat", r"\benquete", r"\bfinancial crime", r"\beocn\b", r"\btipping[- ]?off"),
}
# Gate names are legitimate in a notice to the holders of that gate's role, but no gate indicator may reach the RM (interfaces section 6.4).
_GATE_PATTERNS = tuple(re.compile(p) for p in (r"\bg[1-4]\b", r"\bhsa\b", r"\bgate\b", r"\bpayment authori[sz]ation", r"\brelease authori[sz]ation"))
_ARABIC: dict[str, tuple[str, ...]] = {
    "sanctions": ("عقوبات", "عقوبه", "حظر"),
    "screening": ("قائمه المراقبه", "القائمه السوداء", "قائمه سوداء", "فحص العقوبات"),
    "hold": ("تجميد", "مجمد", "حجز", "احتجاز", "التحفظ", "تحفظ على"),
    "aml": ("غسل الاموال", "غسيل الاموال", "اشتباه", "مشتبه", "ارهاب"),
    "match": ("تطابق محتمل", "مطابقه محتمله"),
    "compliance": ("الامتثال", "امتثال"),
    "investigation": ("تحقيق", "تحقيقات"),
}
# Long stems that are also searched with all non-letters removed ("s.a.n.c.t.i.o.n.s", "s a n c t i o n").
_COMPACT_STEMS: dict[str, tuple[str, ...]] = {
    "sanctions": ("sanction",),
    "screening": ("screening", "watchlist", "blacklist"),
    "aml": ("laundering", "suspicious", "terrorist"),
    "compliance": ("compliance",),
    "investigation": ("investigation", "tippingoff"),
}

_LATIN_RE = {cat: [re.compile(p) for p in pats] for cat, pats in _LATIN.items()}
# the Arabic needles go through the same normalisation as the text they are matched against (hamza and ta marbuta variants fold)
_ARABIC_NORM = {cat: tuple(normalise(n) for n in needles) for cat, needles in _ARABIC.items()}


class TippingOffError(ValueError):
    """A text contains restricted terms. ``categories`` names them; the text itself is never kept in the exception."""

    def __init__(self, categories: Iterable[str]) -> None:
        self.categories = tuple(sorted(set(categories)))
        super().__init__("restricted terms present: " + ", ".join(self.categories))


def find_terms(text: str, *, strict_gates: bool = False) -> frozenset[str]:
    """Categories of restricted terms found in ``text`` (empty when clean). Never returns the matched text.

    ``strict_gates`` (use it for the RM audience) also reports gate indicators such as ``G3`` or ``HSA`` under the category ``gate``."""
    if not text:
        return frozenset()
    norm = normalise(text)
    found: set[str] = set()
    if strict_gates and any(p.search(norm) for p in _GATE_PATTERNS):
        found.add("gate")
    for cat, patterns in _LATIN_RE.items():
        if any(p.search(norm) for p in patterns):
            found.add(cat)
    for cat, needles in _ARABIC_NORM.items():
        if any(n in norm for n in needles):
            found.add(cat)
    compact = re.sub(r"[^a-z]", "", norm)
    for cat, stems in _COMPACT_STEMS.items():
        if any(s in compact for s in stems):
            found.add(cat)
    return frozenset(found)


def contains_restricted(text: str, *, strict_gates: bool = False) -> bool:
    return bool(find_terms(text, strict_gates=strict_gates))


def assert_clean(text: str, *, strict_gates: bool = False) -> str:
    """Return ``text`` when clean, else raise :class:`TippingOffError` (categories only)."""
    cats = find_terms(text, strict_gates=strict_gates)
    if cats:
        raise TippingOffError(cats)
    return text


def scrub_text(text: str, replacement: str = NEUTRAL_TEXT, *, strict_gates: bool = True) -> str:
    """The text itself when clean, else the neutral replacement for the whole string (no partial leak, no position hints).

    ``strict_gates`` defaults to true because scrubbing exists for the RM audience."""
    return replacement if contains_restricted(text, strict_gates=strict_gates) else text


def scrub_value(value: Any, replacement: str = NEUTRAL_TEXT) -> Any:
    """Deep copy of a JSON-like structure for the RM audience: restricted strings (gate indicators included) are replaced, mapping entries
    whose key is restricted are dropped, other leaves are kept. Use it as the last line of defence behind :func:`rm_projection`, not instead of it."""
    if isinstance(value, str):
        return scrub_text(value, replacement)
    if isinstance(value, Mapping):
        return {k: scrub_value(v, replacement) for k, v in value.items() if not (isinstance(k, str) and contains_restricted(k.replace("_", " "), strict_gates=True))}
    if isinstance(value, (list, tuple)):
        return [scrub_value(v, replacement) for v in value]
    return value


def is_restricted_audience(roles: Iterable[str]) -> bool:
    """True when the caller's roles put them in the restricted (RM) audience."""
    return bool(RESTRICTED_AUDIENCE_ROLES & set(roles))


# ------------------------------------------------------------------ notices
_REF = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_LINK = re.compile(r"^(?:https://|/)[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]{0,400}$")


def build_notice(case_ref: str, gate: str, deadline_iso: str, deep_link: str) -> dict[str, str]:
    """Subject and body of a notice: case reference, gate, deadline and deep link only; approval is never possible from the message.

    Raises ``ValueError`` for a malformed field and :class:`TippingOffError` when any field (including the link) carries a restricted term."""
    if not _REF.match(case_ref):
        raise ValueError("case reference has an unexpected format")
    if gate not in GATES:
        raise ValueError("unknown gate")
    if not _LINK.match(deep_link):
        raise ValueError("deep link must be an https URL or an absolute path")
    if not re.match(r"^\d{4}-\d{2}-\d{2}(?:[T ][0-9:.+Zz-]{4,40})?$", deadline_iso):
        raise ValueError("deadline must be an ISO 8601 instant")
    subject = f"Action needed: case {case_ref}"
    body = f"Case {case_ref}: decision {gate} is due by {deadline_iso}. Open it in the workbench: {deep_link}"
    assert_clean(subject)
    assert_clean(body)
    return {"subject": subject, "body": body}
