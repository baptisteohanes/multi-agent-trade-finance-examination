"""``check_murabaha_sequence``: the order of the recorded Murabaha events against rules that are stored as data (``tfs.murabaha_rule.rule_json``).

The grammar is the one of the dataset (``Demo/data/dataset/reference/murabaha_rules.json``), adopted as is:

* ``{"type": "required", "events": [T, ...], "on_violation": "incomplete"}``: every listed event type has been recorded; otherwise the rule's result is ``on_violation``.
* ``{"type": "before", "first": A, "then": B, "when_present": C?, "on_violation": "failed"}``: A is dated strictly before B (by calendar date). When ``when_present`` is
  given the rule applies only if an event of that type was recorded (otherwise it passes: not applicable). When A or B has not been recorded the order cannot be
  judged and the rule is reported "not evaluated" (it does not fail and does not stand in for the ``required`` rule, which names the missing event; if no rule of the set reports
  the missing event, the overall result is ``incomplete``, never ``passed``). This is the reading of the dataset's scenario expectations (``rule_ids`` of SH-1 and SH-2).

An event type recorded more than once counts with the date of the last one recorded (the table keeps one row per contract and type). The overall result is ``failed`` when
any rule failed, else ``incomplete`` when any rule is incomplete, else ``passed``: the same decision the dataset's independent oracle takes, which the tests compare with.
A rule this module cannot read (unknown type, missing key, bad JSON) is ``incomplete`` with the reason in ``detail``: an unreadable rule never passes.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Mapping, Sequence

from tfdemo_common.hashing import evidence_hash

RESULTS = ("passed", "failed", "incomplete")


def _day(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def rule_set_version(rules: Sequence[Mapping[str, Any]]) -> str:
    """``murabaha-rules-v<highest version>-<first 8 hex of the digest of the rules>``: changes whenever a rule or its version changes."""
    if not rules:
        return "murabaha-rules-none"
    digest = evidence_hash(sorted((r["rule_id"], r["version_no"], r["rule"]) for r in rules))[:8]
    return f"murabaha-rules-v{max(r['version_no'] for r in rules)}-{digest}"


def _violation(rule: Mapping[str, Any], default: str) -> str:
    value = rule.get("on_violation", default)
    return value if value in RESULTS and value != "passed" else default


def _evaluate(rule_row: Mapping[str, Any], when: Mapping[str, tuple[date | None, str]]) -> tuple[str, list[str], str, bool]:
    """``(result, event ids, detail, judged)``. ``judged`` is False when a rule could not be applied only because an event it orders was never recorded."""
    rule = rule_row["rule"]
    if not isinstance(rule, dict):
        return "incomplete", [], "the rule could not be read (invalid JSON)", True
    kind = rule.get("type")
    if kind == "required":
        wanted = rule.get("events")
        if not isinstance(wanted, list) or not wanted:
            return "incomplete", [], "the rule lists no event types", True
        missing = [t for t in wanted if t not in when]
        used = [when[t][1] for t in wanted if t in when]
        if missing:
            return _violation(rule, "incomplete"), used, "not recorded: " + ", ".join(missing), True
        return "passed", used, "all required events are recorded", True
    if kind == "before":
        first, then, guard = rule.get("first"), rule.get("then"), rule.get("when_present")
        if not isinstance(first, str) or not isinstance(then, str):
            return "incomplete", [], "the rule names no first or no later event type", True
        if guard and guard not in when:
            return "passed", [], f"not applicable: no {guard} event is recorded", True
        absent = [t for t in (first, then) if t not in when]
        if absent:
            # the order of an event that does not exist cannot be judged: the missing event itself is the finding of the rule that requires it
            return "passed", [when[t][1] for t in (first, then) if t in when], "not evaluated, not recorded: " + ", ".join(absent), False
        (d1, id1), (d2, id2) = when[first], when[then]
        if d1 is None or d2 is None:
            return "incomplete", [id1, id2], "an event date could not be read", True
        if d1 < d2:
            return "passed", [id1, id2], f"{first} {d1.isoformat()} is before {then} {d2.isoformat()}", True
        return _violation(rule, "failed"), [id1, id2], f"{first} {d1.isoformat()} is not before {then} {d2.isoformat()}", True
    return "incomplete", [], "the rule type is not supported", True


def evaluate(rules: Sequence[Mapping[str, Any]], events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The tool answer. ``rules`` are rows of :meth:`RuleStore.murabaha_rules`; ``events`` are the tool-shaped events of ``get_transaction_events``."""
    when: dict[str, tuple[date | None, str]] = {}
    for e in events:                                      # recorded order: a later event of the same type replaces an earlier one
        when[str(e["type"])] = (_day(e["date"]), str(e["event_id"]))
    if not rules:
        return {"result": "incomplete", "rule_set_version": rule_set_version(rules),
                "checks": [{"rule_id": "NO-RULES", "description": "no active Murabaha rule is configured", "result": "incomplete", "events": [], "detail": "the check cannot pass without rules"}]}
    checks, unjudged = [], False
    for row in rules:
        result, used, detail, judged = _evaluate(row, when)
        unjudged = unjudged or not judged
        checks.append({"rule_id": row["rule_id"], "description": row["description"], "result": result, "events": used, "detail": detail})
    overall = "failed" if any(c["result"] == "failed" for c in checks) else ("incomplete" if any(c["result"] == "incomplete" for c in checks) else "passed")
    if overall == "passed" and unjudged:
        overall = "incomplete"                            # an event is missing and no rule of the set reports it: the sequence is not proven
    return {"result": overall, "rule_set_version": rule_set_version(rules), "checks": checks}
