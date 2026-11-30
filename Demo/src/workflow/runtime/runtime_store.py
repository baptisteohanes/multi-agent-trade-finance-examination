"""``RuntimeStore``: every data-access method the pack's ``invoke_agent``, ``post_checks`` and ``approval_policies`` call (research F8), against the real data layer.

The ``facts`` collaborator (``tf_workflow.services.facts.CaseFacts``) supplies every answer that belongs to another system: the citation checker, the Murabaha sequence, the memo and summary
filters, the screening run, holds, AML alerts, goods classes, the approved case, token validity, fee quotes and the payment record. Without it (a unit test of the extraction path) those
methods raise :class:`DependencyNotBuilt` and the check that asked fails closed; with it, each answer is computed from stored rows or from the bank systems' APIs. No method returns an
invented value.

=====================================  =========================================================  ======================
method                                 source                                                     status
=====================================  =========================================================  ======================
agent_enabled, registry_entry          ``tf.agent_switch`` (layer 1), build manifest              built
open_lease, close_lease                ``tf.step_lease``                                          built
conversation_*, mark_conversation_*    ``tf.agent_conversation``                                  built
log_approval, save_proposal            ``tf.tool_approval_log``, ``tf.agent_proposal``            built
extraction_saved, run_field_rules      docs-service (``/docs/presentations/{ref}/...``)           built
tipping_off_filter                     ``tfdemo_common.tipping_off`` (multilingual)               built
citation_checker, sequence_check_result, conclusion_phrase_filter, customer_data_filter,
screening_run, hold_exists, alert_exists, goods_with_class, place_hold_failsafe,
core_banking_hold_status, approved_case, token_valid, fee_quote, payment_submitted
                                       ``facts`` (views, ``dir``, sim-core-banking, sim-payment-hub)   built
=====================================  =========================================================  ======================
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Protocol, Sequence

from tfdemo_common.sql import is_integrity_error
from tfdemo_common.tipping_off import contains_restricted

from .errors import DependencyNotBuilt, StoreRefused
from .registry import AgentRegistry

THRESHOLDS = {"tf-extraction": "thr-ext-v1"}          # the confidence thresholds the extraction envelope names (confidence_thresholds_ref)
CORPUS_SNAPSHOT = "rb-demo-2026-11"                   # the rulebook snapshot the demo seeds: the step lease of the examination and Sharia steps carries it (the adapters read it from the lease)
CORPUS_AGENTS = frozenset({"tf-examination", "tf-sharia"})


class TxProvider(Protocol):
    def tx(self) -> Any: ...


class DocsApi(Protocol):
    def field_rules(self, presentation_ref: str) -> list[dict[str, Any]]: ...
    def extraction_saved(self, presentation_ref: str, document_id: str, extraction_result_id: str) -> bool: ...


class Facts(Protocol):
    """The answers that belong to other systems (``tf_workflow.services.facts.CaseFacts``): real reads of stored rows and bank-system APIs."""

    def citation_results(self, ref: str, findings: list[Mapping[str, Any]]) -> list[dict[str, Any]]: ...
    def sequence_result(self, ref: str) -> dict[str, Any]: ...
    def conclusion_phrase_hit(self, text: str) -> bool: ...
    def conclusion_phrase_match(self, text: str) -> str | None: ...
    def customer_data_hit(self, text: str) -> bool: ...
    def screening_run(self, run_id: Any) -> dict[str, Any] | None: ...
    def hold_exists(self, ref: str) -> bool: ...
    def place_hold_failsafe(self, ref: str, run_id: str) -> None: ...
    def alert_exists(self, ref: str, run_id: str, alert_type: Any) -> bool: ...
    def goods_with_class(self, ref: str, classification: str) -> bool: ...
    def core_banking_hold_status(self, ref: str) -> str: ...
    def approved_case(self, ref: str) -> dict[str, Any]: ...
    def token_valid(self, token_id: Any, ref: str) -> bool: ...
    def fee_quote(self, quote_id: Any) -> dict[str, Any] | None: ...
    def payment_submitted(self, ref: str) -> bool: ...


def _stamp(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


_STAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def _as_stamp(value: Any) -> str:
    """A stored ``opened_at`` as the fixed-width UTC string ``_stamp`` writes (a driver may hand back a ``datetime`` or a string)."""
    if isinstance(value, datetime):
        return (value.astimezone(timezone.utc) if value.tzinfo else value).strftime(_STAMP_FORMAT)
    text = str(value)
    return text if "." in text else text + ".000000"


def _parse_stamp(stamp: str) -> datetime:
    return datetime.strptime(stamp[:26].ljust(26, "0"), _STAMP_FORMAT).replace(tzinfo=timezone.utc)


def _refuse_422(exc: Exception) -> None:
    """A docs-service 422 raises :class:`StoreRefused` (typed, with the service's code and detail, no retry); for every other failure (5xx, timeout, 401/403, 404) this returns and the caller
    re-raises the original, so a transient fault still reaches Durable's retry policy."""
    if getattr(exc, "status", None) == 422:
        raise StoreRefused(str(getattr(exc, "code", "") or "BAD_REQUEST"), str(getattr(exc, "detail", "") or "")) from exc


class RuntimeStore:
    def __init__(self, db: TxProvider, docs: DocsApi, registry: AgentRegistry, *, clock: Callable[[], datetime] | None = None, facts: Facts | None = None) -> None:
        self._db = db
        self._docs = docs
        self._registry = registry
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._facts = facts

    # ------------------------------------------------------------------ kill switch layer 1 and registry
    def agent_enabled(self, agent: str) -> bool:
        """``tf.agent_switch.enabled`` of the agent. A missing row is "stopped" (fail closed)."""
        short = self._registry.get(agent).short
        with self._db.tx() as cur:
            cur.execute("SELECT enabled FROM tf.agent_switch WHERE agent_name = ?", (short,))
            row = cur.fetchone()
        return bool(row[0]) if row else False

    def registry_entry(self, agent: str, version: str) -> dict[str, Any] | None:
        """The release record of an agent: the demo runs every deployed agent as ``live`` (no model registry or evaluation gate exists in the demo), with the instruction
        hash of the build the agent was deployed from. ``None`` for an unknown agent."""
        try:
            profile = self._registry.get(agent)
        except KeyError:
            return None
        pins = {"corpus_snapshot": CORPUS_SNAPSHOT if profile.name in CORPUS_AGENTS else None, "thresholds_version": THRESHOLDS.get(profile.name)}
        return {"lifecycle_stage": "live", "pins": pins, "instructions_sha256": profile.instructions_sha256}

    # ------------------------------------------------------------------ lease
    def open_lease(self, presentation_ref: str, step_id: str, agent: str, version: str, mode: str, *, pins: Mapping[str, Any], minutes: int) -> str:
        """The runner's statement "this agent works on this presentation now"; the adapters read it. Re-opening the same step (a retried activity, or a duplicate delivery of the same Durable
        work item) replaces the row.

        Returns the lease's ``opened_at`` stamp, which is the run's token (H1, CS22 HP-2): ``close_lease`` closes only the row that still carries it, so a run that was overtaken by a
        re-open cannot close the lease of the run that replaced it. The table has no token column (the schema is owned elsewhere), so the stamp itself is made unique per open: it is
        strictly later than the stamp of the row it replaces, whatever the clock reads (a second open in the same microsecond, a skewed instance clock)."""
        now = self._clock()
        with self._db.tx() as cur:
            cur.execute("SELECT opened_at FROM tf.step_lease WHERE presentation_ref = ? AND step_id = ? AND agent_name = ?", (presentation_ref, step_id, agent))
            previous = [_as_stamp(r[0]) for r in cur.fetchall()]
            opened = _stamp(now)
            if previous and opened <= max(previous):
                now = _parse_stamp(max(previous)) + timedelta(microseconds=1)
                opened = _stamp(now)
            cur.execute("DELETE FROM tf.step_lease WHERE presentation_ref = ? AND step_id = ? AND agent_name = ?", (presentation_ref, step_id, agent))
            cur.execute(
                "INSERT INTO tf.step_lease (presentation_ref, step_id, agent_name, agent_version, corpus_snapshot, thresholds_version, mode, opened_at, expires_at, closed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (presentation_ref, step_id, agent, str(version)[:16], pins.get("corpus_snapshot"), pins.get("thresholds_version"), mode, opened, _stamp(now + timedelta(minutes=minutes))),
            )
        return opened

    def close_lease(self, presentation_ref: str, step_id: str, agent: str, opened_at: str | None = None) -> None:
        """Close the open lease of the step. With ``opened_at`` (the stamp ``open_lease`` returned) only the lease that run opened is closed: when a duplicate run has replaced it, this is a no-op.
        Without it the open lease is closed whoever opened it (the pre-H1 behaviour, for callers that never opened one)."""
        sql = "UPDATE tf.step_lease SET closed_at = ? WHERE presentation_ref = ? AND step_id = ? AND agent_name = ? AND closed_at IS NULL"
        params: tuple[Any, ...] = (_stamp(self._clock()), presentation_ref, step_id, agent)
        if opened_at is not None:
            sql, params = sql + " AND opened_at = ?", params + (opened_at,)
        with self._db.tx() as cur:
            cur.execute(sql, params)

    # ------------------------------------------------------------------ concurrency slots (per model deployment), kept in the open leases
    def lease_queue(self, agents: Sequence[str]) -> list[tuple[str, str, str]]:
        """Open, unexpired leases of the given agents in queue order (``opened_at``, then the key), as ``(presentation_ref, step_id, agent_name)``.

        The step runner uses it as a FIFO semaphore: a step holds a slot while it is among the first ``cap`` entries. Every instance of the app reads the same table, so the cap holds across
        instances; it is best-effort (two steps that open their lease at the same instant on different instances can both see themselves first), which the cap's purpose (relieve a quota)
        tolerates. A lease a crashed activity left open stops counting when it expires."""
        if not agents:
            return []
        marks = ", ".join("?" for _ in agents)
        with self._db.tx() as cur:
            cur.execute(
                f"SELECT presentation_ref, step_id, agent_name FROM tf.step_lease WHERE closed_at IS NULL AND expires_at > ? AND agent_name IN ({marks}) ORDER BY opened_at, presentation_ref, step_id, agent_name",
                (_stamp(self._clock()), *agents),
            )
            return [(r[0], r[1], r[2]) for r in cur.fetchall()]

    # ------------------------------------------------------------------ conversations (one per agent step; deleted at sealing)
    def conversation_for(self, presentation_ref: str, step_id: str, agent: str) -> str | None:
        with self._db.tx() as cur:
            cur.execute("SELECT conversation_id FROM tf.agent_conversation WHERE presentation_ref = ? AND step_id = ? AND agent_name = ? AND deleted_at IS NULL", (presentation_ref, step_id, agent))
            row = cur.fetchone()
        return row[0] if row else None

    def save_conversation(self, presentation_ref: str, step_id: str, agent: str, conversation_id: str) -> None:
        with self._db.tx() as cur:
            cur.execute("DELETE FROM tf.agent_conversation WHERE presentation_ref = ? AND step_id = ? AND agent_name = ?", (presentation_ref, step_id, agent))
            cur.execute("INSERT INTO tf.agent_conversation (presentation_ref, step_id, agent_name, conversation_id, created_at, deleted_at) VALUES (?, ?, ?, ?, ?, NULL)",
                        (presentation_ref, step_id, agent, conversation_id, _stamp(self._clock())))

    def conversation_records(self, presentation_ref: str) -> list[dict[str, str]]:
        """Open conversations of a presentation with their agent (the conversation lives in that agent's Foundry project)."""
        with self._db.tx() as cur:
            cur.execute("SELECT conversation_id, agent_name FROM tf.agent_conversation WHERE presentation_ref = ? AND deleted_at IS NULL ORDER BY created_at", (presentation_ref,))
            return [{"conversation_id": r[0], "agent_name": r[1]} for r in cur.fetchall()]

    def conversations_of(self, presentation_ref: str) -> list[str]:
        return [r["conversation_id"] for r in self.conversation_records(presentation_ref)]

    def mark_conversation_deleted(self, conversation_id: str) -> None:
        with self._db.tx() as cur:
            cur.execute("UPDATE tf.agent_conversation SET deleted_at = ? WHERE conversation_id = ? AND deleted_at IS NULL", (_stamp(self._clock()), conversation_id))

    # ------------------------------------------------------------------ tool approvals and proposals
    def log_approval(self, request_id: str, presentation_ref: str, step_id: str, agent: str, tool: str, arguments_sha256: str, decision: Any) -> None:
        with self._db.tx() as cur:
            try:
                cur.execute(
                    "INSERT INTO tf.tool_approval_log (approval_request_id, presentation_ref, step_id, agent_name, tool_name, arguments_sha256, approved, reason, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (request_id[:96], presentation_ref, step_id, agent, tool[:64], arguments_sha256, int(bool(decision.approve)), str(decision.reason)[:256], _stamp(self._clock())),
                )
            except Exception as exc:
                if not is_integrity_error(exc):
                    raise                                              # the same request id twice (a replayed activity): the first decision stands

    def save_proposal(self, presentation_ref: str, step_id: str, agent: str, version: str, instructions_sha256: str, output: Mapping[str, Any], checks: Any, usage: Any) -> None:
        def tokens(name: str) -> int | None:
            value = getattr(usage, name, None) if usage is not None else None
            return int(value) if isinstance(value, (int, float)) else None

        details = getattr(usage, "input_tokens_details", None) if usage is not None else None
        cached = getattr(details, "cached_tokens", None) if details is not None else None
        report = {"passed": bool(checks.passed), "failures": list(checks.failures), "correction_items": list(checks.correction_items)}
        with self._db.tx() as cur:
            cur.execute("DELETE FROM tf.agent_proposal WHERE presentation_ref = ? AND step_id = ? AND agent_name = ?", (presentation_ref, step_id, agent))
            cur.execute(
                "INSERT INTO tf.agent_proposal (presentation_ref, step_id, agent_name, agent_version, instructions_sha256, output_json, post_checks_json, input_tokens, cached_input_tokens, output_tokens, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (presentation_ref, step_id, agent, str(version)[:16], instructions_sha256, json.dumps(output, ensure_ascii=False), json.dumps(report, ensure_ascii=False),
                 tokens("input_tokens"), int(cached) if isinstance(cached, (int, float)) else None, tokens("output_tokens"), _stamp(self._clock())),
            )

    # ------------------------------------------------------------------ extraction checks (docs-service)
    def extraction_saved(self, presentation_ref: str, document_id: str, extraction_result_id: str) -> bool:
        try:
            return self._docs.extraction_saved(presentation_ref, document_id, extraction_result_id)
        except Exception as exc:
            _refuse_422(exc)
            raise

    def run_field_rules(self, presentation_ref: str) -> list[dict[str, Any]]:
        try:
            return self._docs.field_rules(presentation_ref)
        except Exception as exc:
            _refuse_422(exc)
            raise

    # ------------------------------------------------------------------ deterministic filters
    def tipping_off_filter(self, text: str) -> bool:
        """True when the text contains a tipping-off term in any supported language (``tfdemo_common.tipping_off``)."""
        return contains_restricted(text)

    # ------------------------------------------------------------------ answers that belong to other systems: real when ``facts`` is wired, otherwise fail closed
    def _need(self, what: str, task: str) -> Facts:
        if self._facts is None:
            raise DependencyNotBuilt(what, task)
        return self._facts

    def citation_checker(self, presentation_ref: str, findings: Any) -> list[dict[str, Any]]:
        return self._need("the citation checker", "the case facts").citation_results(presentation_ref, list(findings))

    def sequence_check_result(self, presentation_ref: str) -> dict[str, Any]:
        return self._need("the Murabaha sequence rules", "the case facts").sequence_result(presentation_ref)

    def conclusion_phrase_filter(self, text: str) -> str | None:
        """The conclusion phrase the text states (truthy), or ``None``: the correction names the phrase so the agent can remove exactly it."""
        return self._need("the conclusion-phrase list", "the case facts").conclusion_phrase_match(text)

    def customer_data_filter(self, text: str) -> bool:
        return self._need("the customer-data rules", "the case facts").customer_data_hit(text)

    def screening_run(self, run_id: Any) -> dict[str, Any] | None:
        return self._need("the screening run record", "the case facts").screening_run(run_id)

    def hold_exists(self, presentation_ref: str) -> bool:
        return self._need("the core-banking hold read", "the case facts").hold_exists(presentation_ref)

    def place_hold_failsafe(self, presentation_ref: str, run_id: str) -> None:
        self._need("the workflow-placed hold", "the case facts").place_hold_failsafe(presentation_ref, run_id)

    def alert_exists(self, presentation_ref: str, run_id: str, alert_type: Any) -> bool:
        return self._need("the AML alert read", "the case facts").alert_exists(presentation_ref, run_id, alert_type)

    def goods_with_class(self, presentation_ref: str, goods_class: str) -> bool:
        return self._need("the goods classification read", "the case facts").goods_with_class(presentation_ref, goods_class)

    def core_banking_hold_status(self, presentation_ref: str) -> str:
        return self._need("the core-banking hold status", "the case facts").core_banking_hold_status(presentation_ref)

    def approved_case(self, presentation_ref: str) -> dict[str, Any]:
        return self._need("the approved-case view", "the case facts").approved_case(presentation_ref)

    def token_valid(self, token_id: Any, presentation_ref: str) -> bool:
        return self._need("approval-token verification", "the case facts").token_valid(token_id, presentation_ref)

    def fee_quote(self, quote_id: Any) -> dict[str, Any] | None:
        return self._need("the fee quote read", "the case facts").fee_quote(quote_id)

    def payment_submitted(self, presentation_ref: str) -> bool:
        return self._need("the payment-hub read", "the case facts").payment_submitted(presentation_ref)
