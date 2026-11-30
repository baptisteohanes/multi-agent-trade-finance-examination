"""Name matching of the screening engine: documented normalisation, transliteration, a consonant skeleton and Jaro-Winkler, with every score component kept.

Nothing here is a verdict: the engine compares a submitted name with the names (and aliases) of a list entry and returns the components of the comparison;
the caller applies the thresholds stored in ``scr.screening_config``. The matcher is deliberately simple and explainable, so the compliance console and the replay can
show **why** a match occurred. No real sanctions data is used anywhere (synthetic lists only).

Normalisation (``normalise_name``), in this order
  1. Unicode NFKC, case folding, Turkish dotless i, Arabic diacritics and tatweel removed, Arabic letter variants folded (alef forms, alef maqsura, teh marbuta);
  2. accents stripped (NFKD without combining marks); dotted legal-form abbreviations (``F.Z.E.``, ``L.L.C.``) are joined into one word; every character that is not a letter or a
     digit becomes a space; whitespace collapsed;
  3. Arabic and Persian/Urdu script transliterated to Latin with a fixed table (``ARABIC_TO_LATIN``), so a name in Arabic script compares with its Latin spelling;
  4. legal-form words (``LEGAL_FORMS``) and name particles (``PARTICLES``: ``al``, ``el``, ``bin``, ...) are dropped for the comparison, because they must not drive a score;
     the Arabic definite article glued to a word is detached first.

Components (``score_pair``)
  ``exact``        1.0 when the sorted token lists are equal;
  ``token_jw``     token-aligned Jaro-Winkler (``aligned_similarity``): words are paired one to one, only pairs of at least ``TOKEN_FLOOR`` count, and the sum is divided by the length of the
                   longer name (word order does not matter; unrelated names of similar length score near zero, not near 0.7);
  ``skeleton_jw``  the same alignment over the consonant skeletons (vowels dropped, voiced consonants folded to their unvoiced pair: ``Mohammed``, ``Muhammad`` and ``Mehmet`` share one skeleton),
                   discounted by ``SKELETON_DISCOUNT`` because it is looser; used only when both skeletons hold at least ``MIN_SKELETON_LETTERS`` consonants;
  ``subset``       ``SUBSET_SCORE`` when all tokens of the shorter name (at least two) are among the tokens of the longer one;
  ``identifier``   1.0 when a submitted identifier equals an identifier of the entry (decided outside this module).
The score of a pair is the maximum of its components.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Sequence

SKELETON_DISCOUNT = 0.97
SUBSET_SCORE = 0.88
MIN_SKELETON_LETTERS = 4
TOKEN_FLOOR = 0.85          # a word pair below this Jaro-Winkler similarity does not count as the same word (see ``aligned_similarity``)

LEGAL_FORMS = frozenset({
    "ltd", "limited", "llc", "l l c", "fze", "fzco", "fzc", "fz", "co", "company", "corp", "corporation", "inc", "incorporated", "gmbh", "ag", "sa", "sarl", "plc", "pjsc", "bv", "nv", "pte",
    "pvt", "sdn", "bhd", "jsc", "oao", "ooo", "as", "ab", "oy", "srl", "spa", "ltda", "pty", "establishment", "est", "sti", "lda",
})

PARTICLES = frozenset({"al", "el", "ul", "bin", "ibn", "bint", "bn"})   # name particles (the Arabic article and "son of"): they carry no identity, so they are dropped for the comparison

ARABIC_TO_LATIN = {
    "ا": "a", "ب": "b", "ت": "t", "ث": "th", "ج": "j", "ح": "h", "خ": "kh", "د": "d", "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "sh", "ص": "s", "ض": "d", "ط": "t", "ظ": "z",
    "ع": "a", "غ": "gh", "ف": "f", "ق": "q", "ك": "k", "ل": "l", "م": "m", "ن": "n", "ه": "h", "و": "w", "ي": "y", "ء": "", "ئ": "y", "ؤ": "w",
    "پ": "p", "چ": "ch", "ژ": "zh", "گ": "g", "ک": "k", "ی": "y", "ں": "n", "ہ": "h", "ھ": "h", "ے": "y", "ٹ": "t", "ڈ": "d", "ڑ": "r",
}
_ARABIC_FOLD = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ـ": None})
_TASHKEEL = re.compile("[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed]")
_TURKISH = str.maketrans({"ı": "i", "İ": "i", "ß": "ss"})
_NON_ALNUM = re.compile(r"[^\w]+", re.UNICODE)
_VOWELS = set("aeiouyw")
_DEVOICE = str.maketrans({"d": "t", "b": "p", "g": "k", "z": "s", "v": "f", "j": "s", "c": "k", "q": "k", "x": "k"})
_DIGRAPHS = (("kh", "k"), ("gh", "k"), ("sh", "s"), ("ch", "s"), ("th", "t"), ("dh", "t"), ("zh", "s"), ("ph", "f"))


def fold_text(text: str) -> str:
    """NFKC, case folding, Turkish dotless i, Arabic diacritics and letter variants, accents removed."""
    text = unicodedata.normalize("NFKC", text).casefold().translate(_TURKISH)
    text = _TASHKEEL.sub("", text).translate(_ARABIC_FOLD)
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


_fold = fold_text


_MARK = "\x01"        # separates the letters of an Arabic-script word in the skeleton path, so two adjacent letters never read as a Latin digraph (zah + ra, not "zh")


def transliterate(text: str, marker: str = "") -> str:
    return "".join((ARABIC_TO_LATIN[c] + marker) if c in ARABIC_TO_LATIN else c for c in text)


_DOTTED_ABBREVIATION = re.compile(r"(?<!\w)(?:[^\W\d_]\.){2,}[^\W\d_]?(?!\w)")     # F.Z.E., L.L.C., P.J.S.C: the letters of one legal-form abbreviation, not separate words


def _tokens(text: str, marker: str) -> list[str]:
    if not text:
        return []
    folded = _fold(text).replace("_", " ")
    folded = _NON_ALNUM.sub(" ", _DOTTED_ABBREVIATION.sub(lambda m: m.group().replace(".", ""), folded))
    # the Arabic definite article written as part of the word is detached before transliteration
    glued = [t[2:] if t.startswith("ال") and len(t) > 3 else t for t in folded.split()]
    tokens = [t for t in transliterate(" ".join(glued), marker).split() if t.replace(_MARK, "")]
    kept = [t for t in tokens if t.replace(_MARK, "") not in LEGAL_FORMS and t.replace(_MARK, "") not in PARTICLES]
    return kept or tokens


def normalise_name(text: str) -> str:
    """Normalised, transliterated, lower-case name with legal-form words and name particles removed (see the module docstring)."""
    return " ".join(_tokens(text, ""))


def skeleton_token(token: str) -> str:
    for digraph, repl in _DIGRAPHS:
        token = token.replace(digraph, repl)
    token = token.translate(_DEVOICE)
    out: list[str] = []
    for ch in token:
        if ch in _VOWELS or not ch.isalpha():
            continue
        if not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


def skeleton(name: str) -> str:
    """Consonant skeleton of a normalised name, one token per word, empty tokens removed."""
    return " ".join(s for s in (skeleton_token(t) for t in name.split()) if s)


def skeleton_name(text: str) -> str:
    """Consonant skeleton of a raw name (the path ``score_pair`` uses: letters of an Arabic-script word are kept apart before the digraph rules run)."""
    return " ".join(s for s in (skeleton_token(t) for t in _tokens(text, _MARK)) if s)


def jaro(a: str, b: str) -> float:
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0
    window = max(max(la, lb) // 2 - 1, 0)
    a_flags, b_flags = [False] * la, [False] * lb
    matches = 0
    for i, ca in enumerate(a):
        for j in range(max(0, i - window), min(lb, i + window + 1)):
            if not b_flags[j] and b[j] == ca:
                a_flags[i] = b_flags[j] = True
                matches += 1
                break
    if not matches:
        return 0.0
    transpositions, k = 0, 0
    for i in range(la):
        if a_flags[i]:
            while not b_flags[k]:
                k += 1
            if a[i] != b[k]:
                transpositions += 1
            k += 1
    m = float(matches)
    return (m / la + m / lb + (m - transpositions / 2) / m) / 3


def jaro_winkler(a: str, b: str, prefix_scale: float = 0.1) -> float:
    j = jaro(a, b)
    if j <= 0.7:
        return j
    prefix = 0
    for ca, cb in zip(a[:4], b[:4]):
        if ca != cb:
            break
        prefix += 1
    return j + prefix * prefix_scale * (1 - j)


@dataclass(frozen=True)
class PairScore:
    score: float
    components: dict[str, float | None]
    query_normalised: str
    entry_normalised: str


def aligned_similarity(a: Sequence[str], b: Sequence[str]) -> float:
    """Token-aligned similarity of two token lists, between 0 and 1.

    Tokens are paired one to one, best Jaro-Winkler first; a pair counts only when its similarity reaches ``TOKEN_FLOOR`` (two different words of similar length score about 0.6 to 0.7
    in Jaro-Winkler alone, which must not read as a near match). Each counted pair contributes its similarity times its average length, and the sum is divided by the length of the
    longer name, so a name with a word that has no counterpart cannot score as high as a name whose words all match. The calibration is data-checked against the synthetic parties
    of the dataset: no clean party scores near the review threshold, every near variant stays above the match threshold."""
    if not a or not b:
        return 0.0
    pairs = sorted(((jaro_winkler(x, y), i, j) for i, x in enumerate(a) for j, y in enumerate(b)), reverse=True)
    used_a: set[int] = set()
    used_b: set[int] = set()
    total = 0.0
    for sim, i, j in pairs:
        if sim < TOKEN_FLOOR:
            break
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        total += sim * (len(a[i]) + len(b[j])) / 2
    longest = max(sum(len(t) for t in a), sum(len(t) for t in b))
    return total / longest if longest else 0.0


def score_pair(query: str, entry: str) -> PairScore:
    """Compare a submitted name with one entry name. ``query`` and ``entry`` are raw names; the normalisation is applied here."""
    q, e = normalise_name(query), normalise_name(entry)
    qt, et = sorted(q.split()), sorted(e.split())
    components: dict[str, float | None] = {"exact": 0.0, "token_jw": 0.0, "skeleton_jw": None, "subset": 0.0}
    if not qt or not et:
        return PairScore(0.0, components, q, e)
    if qt == et:
        components["exact"] = 1.0
    components["token_jw"] = round(aligned_similarity(qt, et), 4)
    qs, es = skeleton_name(query), skeleton_name(entry)
    if len(qs.replace(" ", "")) >= MIN_SKELETON_LETTERS and len(es.replace(" ", "")) >= MIN_SKELETON_LETTERS:
        qk, ek = sorted(qs.split()), sorted(es.split())
        components["skeleton_jw"] = round(SKELETON_DISCOUNT * aligned_similarity(qk, ek), 4)
    short, long_ = (set(qt), set(et)) if len(qt) <= len(et) else (set(et), set(qt))
    if len(short) >= 2 and short < long_:
        components["subset"] = SUBSET_SCORE
    best = max(v for v in components.values() if v is not None)
    return PairScore(round(min(best, 1.0), 4), components, q, e)


def normalise_identifier(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", value or "").upper()


def identifier_keys(values: Iterable[str]) -> set[str]:
    """Comparable forms of identifiers: the whole value and the part after a ``label:`` prefix, normalised."""
    keys: set[str] = set()
    for v in values:
        if not isinstance(v, str) or not v.strip():
            continue
        keys.add(normalise_identifier(v))
        if ":" in v:
            keys.add(normalise_identifier(v.split(":", 1)[1]))
    keys.discard("")
    return keys


@dataclass
class EntryMatch:
    """Best comparison of one submitted subject against one list entry."""

    entry_ref: str
    publisher: str
    version_no: str
    entry_name: str
    score: float
    via: str                                  # name | alias | variant | identifier
    components: dict[str, float | None] = field(default_factory=dict)
    matched_text: str = ""
    submitted_text: str = ""
    identifier_match: bool = False
    country_match: bool | None = None


def best_name_match(query_names: Sequence[tuple[str, str]], entry_names: Sequence[tuple[str, str]]) -> tuple[float, str, PairScore, str, str] | None:
    """Best (score, via, pair, submitted_text, matched_text) over every submitted name (label, text) and every entry name (label, text).

    ``via`` is ``name`` when both sides are primary names, ``alias`` when the entry alias matched, ``variant`` when a submitted variant matched."""
    best: tuple[float, str, PairScore, str, str] | None = None
    for q_label, q_text in query_names:
        for e_label, e_text in entry_names:
            pair = score_pair(q_text, e_text)
            via = "alias" if e_label == "alias" else ("variant" if q_label == "variant" else "name")
            if best is None or pair.score > best[0]:
                best = (pair.score, via, pair, q_text, e_text)
    return best
