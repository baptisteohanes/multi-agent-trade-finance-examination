"""Read-only SQL of the adapters (interfaces 10.3: every shortcut below is a labelled demo shortcut, all of them SELECT only).

``mcp-adapters`` owns no schema and writes nothing. Besides ``tf.step_lease`` (``lease.py``) it reads:

| Store | Objects | Used by |
|---|---|---|
| ``PresentationDirectory`` | ``wf.v_case_state`` (credit reference of a presentation) | the tools keyed by credit |
| ``RulebookStore`` | ``tfs.rulebook_passage`` (full-text) | ``search_rulebook``, ``search_sharia_corpus``, ``check_citations`` |
| ``RuleStore`` | ``tfs.murabaha_rule`` | ``check_murabaha_sequence`` |
| ``CaseStateStore`` | ``wf.v_case_state``, ``apr.v_gate_status``, ``wf.v_case_findings``, ``dir.calendar_place``, ``dir.holiday_calendar``, ``dir.app_setting``, ``tf.step_lease`` | ``get_case_state`` |

The SQL is portable (``?`` parameters, no T-SQL specifics) except the one full-text statement in ``RulebookStore``; the unit tests run the rest against SQLite with the same
table and column names.
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any, Callable, Mapping, Sequence

from tfdemo_common.redact import log_event
from tfdemo_common.sql import rows_as_dicts

from .backends import BackendRefused, BackendUnavailable

_LOG = logging.getLogger("tfdemo.adapters")


class SqlReader:
    """One connection per query (the serverless database may resume: ``connect`` waits up to ``max_wait_seconds``, below the tool deadline)."""

    def __init__(self, connect: Callable[..., Any], *, max_wait_seconds: float = 75.0) -> None:
        self._connect = connect
        self._max_wait = max_wait_seconds

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        try:
            try:
                connection = self._connect(max_wait_seconds=self._max_wait)
            except TypeError:                         # test doubles without the keyword
                connection = self._connect()
            try:
                cursor = connection.cursor()
                try:
                    cursor.execute(sql, tuple(params))
                    return rows_as_dicts(cursor)
                finally:
                    cursor.close()
            finally:
                connection.close()
        except Exception as exc:
            log_event(_LOG, logging.ERROR, "sql_read_failed", error=type(exc).__name__)
            raise BackendUnavailable(type(exc).__name__) from None


# ---------------------------------------------------------------------------------------------------------------- presentation to credit
class PresentationDirectory:
    def __init__(self, reader: SqlReader) -> None:
        self._r = reader

    def credit_ref(self, presentation_ref: str) -> str:
        rows = self._r.query("SELECT credit_ref FROM wf.v_case_state WHERE presentation_ref = ?", (presentation_ref,))
        if not rows:
            raise BackendRefused(404, "PRESENTATION_NOT_FOUND")
        return str(rows[0]["credit_ref"]).strip()


# ---------------------------------------------------------------------------------------------------------------- rulebook
class Passage(dict):
    """A row of ``tfs.rulebook_passage`` with the tool-level ``source`` code added (``code``)."""


class RulebookStore:
    """Passages of ``tfs.rulebook_passage``. ``search`` uses SQL full-text (``FREETEXTTABLE``, ranked) when ``fulltext`` is on and falls back to a ranked keyword search
    (BM25 over title, clause and text) when the full-text query fails; the mode used is logged on every call (``rulebook_search``) and a fallback is logged as a warning."""

    def __init__(self, reader: SqlReader, *, fulltext: bool = True) -> None:
        self._r = reader
        self._fulltext = fulltext
        self.last_mode = "unused"

    # -- snapshots
    def snapshots(self) -> list[str]:
        return [str(r["snapshot_id"]) for r in self._r.query("SELECT DISTINCT snapshot_id FROM tfs.rulebook_passage ORDER BY snapshot_id")]

    def passages(self, snapshot_id: str, corpus: str | None = None) -> list[Passage]:
        sql = "SELECT passage_key, snapshot_id, passage_id, corpus, source, clause, title, passage_text, version_no, licence_ref FROM tfs.rulebook_passage WHERE snapshot_id = ?"
        params: list[Any] = [snapshot_id]
        if corpus is not None:
            sql += " AND corpus = ?"
            params.append(corpus)
        out = []
        for r in self._r.query(sql + " ORDER BY passage_key", params):
            p = Passage({k: (str(v).strip() if isinstance(v, str) else v) for k, v in r.items()})
            p["code"] = source_code(str(p["source"]))
            out.append(p)
        return out

    # -- search
    def search(self, snapshot_id: str, corpus: str, codes: frozenset[str], query: str, top: int) -> list[Passage]:
        """The ``top`` best passages of one corpus of the snapshot whose source code is in ``codes``."""
        candidates = [p for p in self.passages(snapshot_id, corpus) if p["code"] in codes]
        ranked: list[Passage] | None = None
        if self._fulltext and candidates:
            try:
                ranked = self._fulltext_rank(snapshot_id, corpus, candidates, query)
                self.last_mode = "fulltext"
            except BackendUnavailable as exc:
                log_event(_LOG, logging.WARNING, "rulebook_fulltext_unavailable", error=str(exc)[:60], fallback="ranked keyword search")
        if ranked is None:
            ranked = keyword_rank(candidates, query)
            self.last_mode = "keyword_fallback" if self._fulltext else "keyword"
        log_event(_LOG, logging.INFO, "rulebook_search", mode=self.last_mode, corpus=corpus, candidates=len(candidates), returned=min(top, len(ranked)))
        return ranked[:top]

    def _fulltext_rank(self, snapshot_id: str, corpus: str, candidates: list[Passage], query: str) -> list[Passage]:
        rows = self._r.query(FULLTEXT_SQL, (query, FULLTEXT_TOP_N, snapshot_id, corpus))
        order = {int(r["passage_key"]): int(r["rank"]) for r in rows}
        keep = [p for p in candidates if int(p["passage_key"]) in order]
        keep.sort(key=lambda p: (-order[int(p["passage_key"])], int(p["passage_key"])))
        return keep


FULLTEXT_TOP_N = 50
# SQL Server full-text (011_fulltext.sql: index on title and passage_text). FREETEXT is tolerant of natural-language queries, so no query syntax can break the statement.
FULLTEXT_SQL = (
    "SELECT p.passage_key AS passage_key, ft.[RANK] AS rank FROM tfs.rulebook_passage p "
    "INNER JOIN FREETEXTTABLE(tfs.rulebook_passage, (title, passage_text), ?, ?) ft ON ft.[KEY] = p.passage_key "
    "WHERE p.snapshot_id = ? AND p.corpus = ?"
)

# ---------------------------------------------------------------------------------------------------------------- source codes
SOURCE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(p, re.I), code) for p, code in (
    (r"^ucp\s*600", "UCP600"), (r"^isbp\s*821", "ISBP821"), (r"^e-?ucp", "EUCP21"),
    (r"^aaoifi.*standard\s*8\b", "AAOIFI_SS8"), (r"^aaoifi.*standard\s*14\b", "AAOIFI_SS14"), (r"^aaoifi", "AAOIFI_OTHER"),
    (r"^hsa\b", "HSA"), (r"fatwa", "BANK_FATWA"), (r"\bpolic(y|ies)\b", "BANK_POLICY"),
))
SOURCE_CODES = frozenset({"UCP600", "ISBP821", "EUCP21", "BANK_POLICY", "AAOIFI_SS8", "AAOIFI_SS14", "AAOIFI_OTHER", "HSA", "BANK_FATWA"})
RULEBOOK_CODES = frozenset({"UCP600", "ISBP821", "EUCP21", "BANK_POLICY"})
SHARIA_CODES = frozenset({"AAOIFI_SS8", "AAOIFI_SS14", "AAOIFI_OTHER", "HSA", "BANK_FATWA", "BANK_POLICY"})


def source_code(label: str) -> str:
    """The citation code of a passage source (``UCP 600 (demo paraphrase)`` is ``UCP600``). An unrecognised source gets ``""`` and is never returned or accepted."""
    text = label.strip()
    if text in SOURCE_CODES:
        return text
    for pattern, code in SOURCE_PATTERNS:
        if pattern.search(text):
            return code
    return ""


# ---------------------------------------------------------------------------------------------------------------- ranked keyword search
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an and are as at be by for from has have in is it its of on or that the their this to under was were with which when where who not no any".split())


def _stem(word: str) -> str:
    for suffix in ("ations", "ation", "ings", "ing", "ies", "ied", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix in ("ies", "ied") else "")
    return word


def terms(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1]


def keyword_rank(passages: Sequence[Passage], query: str, *, k1: float = 1.2, b: float = 0.75) -> list[Passage]:
    """BM25 over the passages (title counted three times, clause twice). Only passages that match at least one query term are returned, best first; ties keep table order."""
    q = terms(query)
    if not q or not passages:
        return []
    docs = [terms(f"{p['title']} {p['title']} {p['title']} {p['clause']} {p['clause']} {p['passage_text']}") for p in passages]
    avg = sum(len(d) for d in docs) / len(docs) or 1.0
    n = len(docs)
    df = {t: sum(1 for d in docs if t in d) for t in set(q)}
    scored = []
    for index, (p, d) in enumerate(zip(passages, docs)):
        score = 0.0
        for t in set(q):
            f = d.count(t)
            if f:
                idf = max(0.0, math.log((n - df[t] + 0.5) / (df[t] + 0.5) + 1.0))
                score += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * len(d) / avg))
        if score > 0:
            scored.append((-score, index, p))
    scored.sort(key=lambda s: (s[0], s[1]))
    return [p for _, _, p in scored]


# ---------------------------------------------------------------------------------------------------------------- Murabaha rules
class RuleStore:
    def __init__(self, reader: SqlReader) -> None:
        self._r = reader

    def murabaha_rules(self) -> list[dict[str, Any]]:
        """The active rules, the highest version of each rule id, in id order. ``rule_json`` is parsed; a row whose JSON does not parse is returned with ``rule=None`` (it is reported, never skipped)."""
        rows = self._r.query("SELECT rule_id, version_no, description, rule_json FROM tfs.murabaha_rule WHERE active = 1 ORDER BY rule_id, version_no")
        latest: dict[str, dict[str, Any]] = {}
        for r in rows:
            try:
                rule = json.loads(r["rule_json"])
            except (TypeError, ValueError):
                rule = None
            latest[str(r["rule_id"]).strip()] = {"rule_id": str(r["rule_id"]).strip(), "version_no": int(r["version_no"]), "description": str(r["description"]), "rule": rule}
        return [latest[k] for k in sorted(latest)]


# ---------------------------------------------------------------------------------------------------------------- case state
class CaseStateStore:
    def __init__(self, reader: SqlReader) -> None:
        self._r = reader

    def case(self, presentation_ref: str) -> dict[str, Any] | None:
        rows = self._r.query(
            "SELECT presentation_ref, credit_ref, presentation_date, place, state, hold_overlay, stopped_overlay, manual_queue_overlay, supervisor_risk, state_since, issue_by, handoff_target_by "
            "FROM wf.v_case_state WHERE presentation_ref = ?", (presentation_ref,))
        return rows[0] if rows else None

    def gates(self, presentation_ref: str) -> list[dict[str, Any]]:
        return self._r.query("SELECT gate, status, required_role, opened_at, deadline, closed_at, decision FROM apr.v_gate_status WHERE presentation_ref = ? ORDER BY opened_at, gate", (presentation_ref,))

    def calendar_rows(self, place: str) -> tuple[Mapping[str, Any] | None, list[dict[str, Any]]]:
        place_rows = self._r.query("SELECT place, time_zone, weekend_days, coverage_from, coverage_to FROM dir.calendar_place WHERE place = ?", (place,))
        holidays = self._r.query("SELECT calendar_date, is_banking_day FROM dir.holiday_calendar WHERE place = ?", (place,))
        return (place_rows[0] if place_rows else None), holidays

    def settings(self) -> dict[str, str]:
        return {str(r["setting_key"]): str(r["setting_value"]) for r in self._r.query("SELECT setting_key, setting_value FROM dir.app_setting")}

    def steps(self, presentation_ref: str) -> list[dict[str, Any]]:
        return self._r.query("SELECT step_id, agent_name, opened_at, expires_at, closed_at FROM tf.step_lease WHERE presentation_ref = ? ORDER BY opened_at, agent_name", (presentation_ref,))

    def finding_counts(self, presentation_ref: str) -> dict[str, int]:
        """Finding counts of the NEWEST examination proposal, from the narrow ``wf.v_case_findings`` view (ext/p07: one row per finding with the examiner's LATEST decision, no finding text, no evidence,
        no identity). ``proposed`` is the number of findings; the others count each finding by its latest decision (accept, edit, reject). An undecided finding is only in ``proposed``."""
        rows = self._r.query("SELECT finding_id, decision FROM wf.v_case_findings WHERE presentation_ref = ?", (presentation_ref,))
        findings: dict[str, str | None] = {}
        for r in rows:
            findings[str(r["finding_id"])] = (str(r["decision"]) if r["decision"] is not None else None)
        counts = {"proposed": len(findings), "accepted": 0, "edited": 0, "rejected": 0}
        for action in findings.values():
            key = {"accept": "accepted", "edit": "edited", "reject": "rejected"}.get(action or "")
            if key:
                counts[key] += 1
        return counts
