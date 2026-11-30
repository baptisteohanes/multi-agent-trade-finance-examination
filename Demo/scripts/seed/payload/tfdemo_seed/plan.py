"""What the seed and the reset may touch. Every table of the schema files is classified here exactly once (a test parses ``Demo/data/schema`` and fails on an unclassified or doubly
classified table), so a new table cannot be forgotten by the reset or deleted by mistake.

Classes
  REFERENCE      loaded by ``seed`` (upsert by natural key) from the dataset; never deleted by ``reset``
  SCENARIO       loaded by ``seed``; on a re-seed the rows of the credit references of the packs generated in the run are replaced; never deleted by ``reset``
  DIRECTORY      ``dir.user_directory``, written only by ``sync-user-directory``
  RUNTIME        rows created by running the demo; ``reset`` deletes them (children before parents)
  LEDGER         append-only ledger tables; NEVER deleted or updated by anything here (the database refuses it, and ``Store`` refuses it first). A reset leaves the history and new
                 presentations get new references
  RETAINED       replay protection (nonce stores), the kill switches (written only by the workflow) and tables another owner fills
"""

from __future__ import annotations

from dataclasses import dataclass

REFERENCE_SEEDED = (
    "dir.calendar_place", "dir.holiday_calendar", "dir.fx_rate", "dir.app_setting", "tfs.murabaha_rule", "tfs.fee_rule", "tfs.rulebook_passage", "scr.list_version",
    "scr.sanctions_list_entry", "scr.screening_config", "scr.tbml_rule", "scr.vessel_registry", "scr.port_code", "scr.country_risk", "scr.commodity_price", "scr.goods_classification_rule",
)
REFERENCE_INSERT_IF_ABSENT = ("doc.field_catalogue",)            # docs-service loads the same rows (insert-if-absent), so the seed never fights it
SCENARIO = ("tfs.beneficiary_record", "tfs.lc_master", "tfs.contract", "tfs.contract_term", "tfs.murabaha_event")
DIRECTORY = ("dir.user_directory",)
LEDGER = ("apr.approval_token", "wf.journal")
RETAINED = ("cbs.used_nonce", "pay.used_nonce", "tfs.used_nonce", "wf.used_nonce", "tf.agent_switch")

# Children before parents (foreign keys inside the schema files; a test checks the order against the parsed keys).
RUNTIME = (
    "tf.tool_approval_log", "tf.agent_proposal", "tf.agent_conversation", "tf.step_lease",
    "wf.finding_decision", "wf.clock", "wf.workflow_state", "wf.workflow_event", "wf.notice", "wf.decision_record", "wf.gate_context", "wf.hold_clock", "wf.refusal_submission",
    "wf.presentation",
    "doc.field_review", "doc.extracted_field", "doc.extraction_document", "doc.extraction_result", "doc.layout_page", "doc.document",
    "apr.signer_history", "apr.approval_gate",
    "tfs.refusal_ack", "tfs.refusal_package", "tfs.fee_quote", "tfs.approved_case", "tfs.lc_amendment", "tfs.sim_fault_state",
    "cbs.hold_clock", "cbs.hold", "aml.aml_alert", "aml.aml_case",
    "scr.screening_result", "scr.screening_run", "scr.run_input", "scr.goods_classification_result",
    "pay.exception_item", "pay.payment_instruction",
)

ALL_CLASSIFIED = REFERENCE_SEEDED + REFERENCE_INSERT_IF_ABSENT + SCENARIO + DIRECTORY + LEDGER + RETAINED + RUNTIME


@dataclass(frozen=True)
class Switch:
    default: str
    allowed: tuple[str, ...] | None          # exact values, or None for an integer in [low, high]
    low: int = 0
    high: int = 0
    description: str = ""

    def validate(self, value: str) -> str:
        value = str(value).strip().lower() if self.allowed is not None else str(value).strip()
        if self.allowed is not None:
            if value not in self.allowed:
                raise ValueError(f"must be one of: {', '.join(self.allowed)}")
            return value
        if not value.isdigit() or not (self.low <= int(value) <= self.high):
            raise ValueError(f"must be an integer from {self.low} to {self.high}")
        return str(int(value))


# Simulator switches: dir.app_setting keys that only the seed writes. A simulator reads its switch from the table on every call; none has a public route.
SWITCHES: dict[str, Switch] = {
    "SIM_SCR_ENGINE_AVAILABLE": Switch("true", ("true", "false"), description="Screening engine available; false makes every run pending (SC-7)."),
    "SIM_TF_REFUSAL_FAULT": Switch("none", ("none", "http_5xx", "rejected"), description="Refusal intake fault mode (RJ-11)."),
    "SIM_TF_REFUSAL_FAULT_FIRST_N": Switch("0", None, 0, 20, "Serve the fault only for the first n calls (0 = every call)."),
    "SIM_TF_FEE_QUOTE_TTL_MINUTES": Switch("60", None, 0, 1440, "Lifetime of a fee quote in minutes; 0 issues an expired quote (RL-3)."),
    "SIM_VALUE_DATE_WINDOW_BANKING_DAYS": Switch("2", None, 0, 10, "Banking days in the value-date window of the approved case."),
}
FAULT_STATE_KEY = "SIM_TF_REFUSAL_FAULT"          # tfs.sim_fault_state counts the calls served in a fault mode; a new fault setting starts the count again

DEMO_SETTINGS = ("DEMO_RUN_DATE", "DEMO_SEEDED_AT", "DEMO_RESET_AT")      # informational values the seed writes into dir.app_setting
