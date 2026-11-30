"""Goods classification over ``scr.goods_classification_rule`` (rules are data; this module only evaluates them).

A rule matches a goods line by HS prefix (any submitted code starts with ``hs_prefix``) or by keyword (the normalised keyword is a whole-word phrase of the normalised
description). The line is classified with every class its matching rules carry; for one code and one class the most specific HS rule decides (longest prefix, then lower
``priority_no``), so a broad heading rule that asks for a person does not override a specific rule that does not (rules ``GR-DU-001`` and ``GR-DU-002``). ``needs_human`` is set
when a matching rule says so, or when the evidence is
ambiguous: the submitted HS codes disagree with each other on the classes, the description evidence disagrees with the HS evidence, or the only evidence is a keyword
(no HS code to confirm it). Nothing is decided by name or by a fixed list in code.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from tfdemo_common.hashing import evidence_hash

from .names import fold_text as _fold  # the same folding as the name matcher

CLASSES = ("dual_use", "controlled", "sharia_prohibited")


def hs_digits(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def description_words(text: str) -> str:
    folded = re.sub(r"[^\w]+", " ", _fold(text).replace("_", " "))
    return " ".join(folded.split())


@dataclass(frozen=True)
class GoodsRule:
    rule_id: str
    hs_prefix: str | None
    keyword: str | None
    classification: str
    control_list_ref: str | None
    needs_human: bool
    priority_no: int

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> "GoodsRule":
        return cls(
            rule_id=str(row["rule_id"]), hs_prefix=hs_digits(row.get("hs_prefix")) or None,
            keyword=description_words(row["keyword"]) if row.get("keyword") else None, classification=str(row["classification"]),
            control_list_ref=row.get("control_list_ref"), needs_human=bool(row.get("needs_human")), priority_no=int(row.get("priority_no") or 100),
        )


@dataclass
class GoodsClassification:
    goods_ref: str
    description: str
    hs_codes: list[str]
    classes: list[str] = field(default_factory=list)
    control_list_refs: list[str] = field(default_factory=list)
    sharia_prohibited: bool = False
    needs_human: bool = False
    primary_rule_id: str | None = None
    primary_hs: str | None = None
    matched_rules: list[dict[str, Any]] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def primary_class(self) -> str | None:
        return self.classes[0] if self.classes else None


def rules_version(rules: Iterable[GoodsRule]) -> str:
    return "goods-rules-" + evidence_hash(sorted((r.rule_id, r.hs_prefix, r.keyword, r.classification, r.control_list_ref, r.needs_human, r.priority_no) for r in rules))[:12]


def _contains_phrase(words: str, phrase: str) -> bool:
    return bool(phrase) and re.search(rf"(?:^| ){re.escape(phrase)}(?: |$)", words) is not None


def classify(goods: Mapping[str, Any], rules: Sequence[GoodsRule]) -> GoodsClassification:
    codes: list[str] = []
    for raw in [goods.get("declared_hs"), *(goods.get("candidate_hs") or [])]:
        code = hs_digits(raw)
        if code and code not in codes:
            codes.append(code)
    words = description_words(str(goods.get("description") or ""))
    result = GoodsClassification(goods_ref=str(goods.get("goods_ref") or ""), description=str(goods.get("description") or ""), hs_codes=codes)
    ordered = sorted(rules, key=lambda r: (r.priority_no, r.rule_id))

    by_code: dict[str, set[str]] = {c: set() for c in codes}
    keyword_classes: set[str] = set()
    hs_classes: set[str] = set()
    matched: list[tuple[GoodsRule, str, str | None]] = []
    # A more specific HS rule supersedes a broader one of the same classification for the same code (heading 841370 beats heading 8413): the broader rule's
    # "needs a person" must not fire on a code that a specific rule already decides. Ties on length are broken by priority_no (lower wins); equal ties all stay.
    specificity: dict[tuple[str, str], tuple[int, int]] = {}
    for rule in ordered:
        for code in codes:
            if rule.hs_prefix and code.startswith(rule.hs_prefix):
                key, rank = (code, rule.classification), (-len(rule.hs_prefix), rule.priority_no)
                if key not in specificity or rank < specificity[key]:
                    specificity[key] = rank
    for rule in ordered:
        hit_code = next((c for c in codes if rule.hs_prefix and c.startswith(rule.hs_prefix) and specificity[(c, rule.classification)] == (-len(rule.hs_prefix), rule.priority_no)), None)
        if hit_code:
            by_code[hit_code].add(rule.classification)
            hs_classes.add(rule.classification)
            matched.append((rule, "hs", hit_code))
        if rule.keyword and _contains_phrase(words, rule.keyword):
            keyword_classes.add(rule.classification)
            matched.append((rule, "keyword", None))

    for rule, via, code in matched:
        result.matched_rules.append({"rule_id": rule.rule_id, "via": via, "hs": code, "classification": rule.classification, "control_list_ref": rule.control_list_ref})
        if rule.classification not in result.classes:
            result.classes.append(rule.classification)
        if rule.control_list_ref and rule.control_list_ref not in result.control_list_refs:
            result.control_list_refs.append(rule.control_list_ref)
        if rule.needs_human:
            result.needs_human = True
            result.reasons.append(f"rule {rule.rule_id} requires a human decision")
    result.sharia_prohibited = "sharia_prohibited" in result.classes
    if matched:
        first = matched[0]
        result.primary_rule_id, result.primary_hs = first[0].rule_id, first[2]

    if len({frozenset(v) for v in by_code.values()}) > 1:
        result.needs_human = True
        result.reasons.append("the submitted HS codes disagree on the classes")
    if codes and keyword_classes and keyword_classes != hs_classes:
        result.needs_human = True
        result.reasons.append("the description evidence disagrees with the HS evidence")
    if not codes and keyword_classes:
        result.needs_human = True
        result.reasons.append("only a keyword matched and no HS code confirms it")
    return result
