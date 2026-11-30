"""The release path as one contract (CS22 HP-1 an earlier run, ``REMITTANCE_INVALID``): the value the payment hub checks, where the release agent can read it (``get_approved_case`` and ``get_sharia_fees``,
as sim-trade-finance answers them) and what the generated tool schema (``agents/build/out/tool-catalogue.json``) tells the agent.

The hub's own rule is executed here (``sim_payment_hub.service.PaymentHubService._decide``), not copied: a change of the hub's remittance rule, of the approved-case answer or of the tool schema that
breaks the chain fails this test. The hub's remaining rules need nothing from the agent (gate evidence, holds, re-screen) or are covered by the table in the change record
an internal project record."""

from __future__ import annotations

import json
import sqlite3
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import support

SRC = Path(__file__).resolve().parents[2]
CATALOGUE = SRC / "agents" / "build" / "out" / "tool-catalogue.json"
HUB = SRC / "sim-payment-hub"
REF, CREDIT = "PRS-20261125-B292A1", "DLC-26-00012-V1"            # a presentation reference as the workbench issues it; a credit number as the dataset generator issues it


def tool(name: str) -> dict[str, Any]:
    return next(t for s in json.loads(CATALOGUE.read_text(encoding="utf-8"))["servers"] for t in s["tools"] if t["name"] == name)


@pytest.fixture(scope="module")
def hub():
    """The payment hub's real service module (its code only: no database, no network)."""
    sys.path.insert(0, str(HUB))
    try:
        import sim_payment_hub.models as models
        import sim_payment_hub.service as service
    finally:
        sys.path.remove(str(HUB))
    return service, models


def approved_case_answer(env, client, adapters) -> dict[str, Any]:
    env.db.seed_case(ref=REF, credit=CREDIT)
    answer = client.get(f"/tf/approved-cases/{REF}", headers=adapters).json()
    schema = tool("get_approved_case")["output_schema"]
    return {k: v for k, v in answer.items() if k in schema["properties"]}                  # what mcp-adapters hands the agent (conform())


def validate(schema: dict[str, Any], value: Any, path: str = "$") -> None:
    """The keywords the generated input schemas use (type, enum, min/maxLength, maxItems, required, additionalProperties)."""
    kind = schema.get("type")
    if kind == "object":
        assert isinstance(value, dict), path
        assert not (set(value) - set(schema["properties"])), f"{path}: unknown {sorted(set(value) - set(schema['properties']))}"
        assert not (set(schema.get("required", [])) - set(value)), f"{path}: missing {sorted(set(schema.get('required', [])) - set(value))}"
        for k, v in value.items():
            validate(schema["properties"][k], v, f"{path}.{k}")
    elif kind == "array":
        assert isinstance(value, list) and len(value) <= schema.get("maxItems", 10**9), path
        for i, v in enumerate(value):
            validate(schema["items"], v, f"{path}[{i}]")
    elif kind == "string":
        assert isinstance(value, str) and schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 10**9), f"{path}: {value!r}"
        assert "enum" not in schema or value in schema["enum"], path


def instruction_from(answer: dict[str, Any], fee_quote: dict[str, Any], *, remittance: str | None = None) -> dict[str, Any]:
    """The tool call of the release agent as the instructions and the tool schema describe it: every value from a tool answer or from the envelope (``presentation_ref``)."""
    return {"presentation_ref": REF, "settlement_ref": answer["settlement_ref"], "fee_quote_id": fee_quote["fee_quote_id"], "creditor_record_ref": answer["beneficiary_record_ref"],
            "creditor_agent_bic": answer["beneficiary_bank_bic"], "intermediary_agent_bic": "", "charge_bearer": "SHAR",
            "remittance_information": f"{answer['credit_ref']} {REF}" if remittance is None else remittance,
            "instruction_source_refs": ["untrusted_instructions_credit", "untrusted_instructions_presentation"]}


def hub_decision(hub, env, body: dict[str, Any]) -> str:
    """The hub's verdict on ``body`` for the seeded case, up to and including the remittance, restricted-content and hold checks: ``FEE_QUOTE_UNKNOWN`` means that every check before it passed (no
    quote is seeded here, so the first rule behind the agent-supplied text is the quote's)."""
    service, _models = hub
    raw: sqlite3.Connection = env.db.raw
    cur = raw.cursor()
    row = dict(zip(("presentation_ref", "credit_ref", "beneficiary_id", "amount", "currency", "settlement_ref"),
                   raw.execute("SELECT presentation_ref, credit_ref, beneficiary_id, amount, currency, settlement_ref FROM tfs.approved_case WHERE presentation_ref = ?", (REF,)).fetchone()))
    bene = dict(zip(("name", "bank_bic", "verified"), raw.execute("SELECT name, bank_bic, verified FROM tfs.beneficiary_record WHERE beneficiary_id = ?", (row["beneficiary_id"],)).fetchone()))
    case = service.Case(row, None, bene, [], [], [], None, Decimal(row["amount"]), row["currency"], Decimal(row["amount"]), False, "2027-01-15", Decimal("100000"))
    hub_service = service.PaymentHubService(None, None, None)           # type: ignore[arg-type]  # _decide uses the cursor, not the service state, up to the fee quote
    try:
        hub_service._decide(cur, case, body, now_ts=support.NOW)
    except service.Refusal as refusal:
        return refusal.code
    return "NO_REFUSAL"


def test_the_approved_case_answer_is_exactly_the_tool_output_contract(env, client, adapters):
    schema = tool("get_approved_case")["output_schema"]
    env.db.seed_case(ref=REF, credit=CREDIT)
    answer = client.get(f"/tf/approved-cases/{REF}", headers=adapters).json()
    assert set(answer) == set(schema["properties"]) == set(schema["required"]), (set(answer) ^ set(schema["properties"]))      # nothing dropped by conform(), nothing missing
    assert answer["credit_ref"] == CREDIT


def test_every_value_the_hub_checks_has_a_source_the_release_agent_can_read(env, client, adapters, hub):
    """The audit of the release path (change record): a hub field that the agent supplies, and the tool field it comes from."""
    _service, models = hub
    submit = tool("submit_payment_instruction")["input_schema"]["properties"]
    assert set(models.SubmitPaymentInstruction.model_fields) == set(submit)                    # the hub's body is the tool's input
    sources = {"settlement_ref": ("get_approved_case", "settlement_ref"), "creditor_record_ref": ("get_approved_case", "beneficiary_record_ref"),
               "creditor_agent_bic": ("get_approved_case", "beneficiary_bank_bic"), "fee_quote_id": ("get_sharia_fees", "fee_quote_id"),
               "remittance_information": ("get_approved_case", "credit_ref")}                    # (+ the presentation_ref of the envelope)
    for field, (source_tool, source_field) in sources.items():
        assert field in submit and source_field in tool(source_tool)["output_schema"]["properties"], (field, source_tool, source_field)
    description = submit["remittance_information"]["description"]
    assert "credit_ref" in description and "presentation_ref" in description and "one space" in description
    for text in ((SRC / "agents" / "agents" / "tf-release" / "instructions.md"), (SRC / "agents" / "skills" / "tf-settlement-instructions" / "SKILL.md")):
        assert "<credit_ref> <presentation_ref>" in text.read_text(encoding="utf-8"), text.name        # the instructions state the rule the hub enforces


def test_the_remittance_the_agent_builds_from_the_tool_answer_is_accepted_by_the_hub_rule(env, client, adapters, hub):
    answer = approved_case_answer(env, client, adapters)
    quote = {"fee_quote_id": "FQ-1"}
    body = instruction_from(answer, quote)
    validate(tool("submit_payment_instruction")["input_schema"], body)                        # the tool schema accepts it
    _service, models = hub
    models.SubmitPaymentInstruction(**body)                                                  # and so does the hub's request model
    assert body["remittance_information"] == f"{CREDIT} {REF}"
    assert hub_decision(hub, env, body) == "FEE_QUOTE_UNKNOWN"                               # past the beneficiary, remittance and restricted-content checks (the quote is the next rule)


@pytest.mark.parametrize("remittance", [REF, CREDIT, f"{REF} {CREDIT} urgent", f"Payment for {CREDIT} {REF}"])
def test_any_other_remittance_is_what_the_hub_refuses(env, client, adapters, hub, remittance):
    """What HP-1 an earlier run sent (the presentation reference alone) and the neighbours of the rule: the hub refuses each, so the tool description has to state the rule exactly."""
    body = instruction_from(approved_case_answer(env, client, adapters), {"fee_quote_id": "FQ-1"}, remittance=remittance)
    assert hub_decision(hub, env, body) == "REMITTANCE_INVALID"


def test_the_beneficiary_fields_of_the_tool_answer_are_the_ones_the_hub_compares(env, client, adapters, hub):
    answer = approved_case_answer(env, client, adapters)
    body = instruction_from(answer, {"fee_quote_id": "FQ-1"})
    assert hub_decision(hub, env, {**body, "creditor_agent_bic": "ABCDAEAA"}) == "BENEFICIARY_MISMATCH"
    assert hub_decision(hub, env, {**body, "creditor_record_ref": "BEN-2"}) == "BENEFICIARY_MISMATCH"
    assert hub_decision(hub, env, {**body, "settlement_ref": "STL-OTHER"}) == "SETTLEMENT_REF_MISMATCH"
    assert hub_decision(hub, env, {**body, "instruction_source_refs": ["sanctions screening result"]}) == "RESTRICTED_CONTENT"


# ---------------------------------------------------------------- charge_bearer: the credit's charges clause (CS22 HP-1 RELEASE_NOT_SUBMITTED)
CLAUSES = [("ALL BANKING CHARGES OUTSIDE THE ISSUING BANK'S COUNTRY ARE FOR THE BENEFICIARY'S ACCOUNT", "SHAR"), ("ALL CHARGES ARE FOR THE APPLICANT'S ACCOUNT", "DEBT"),
           ("ALL CHARGES ARE FOR THE BENEFICIARY'S ACCOUNT", "CRED"), (None, "SHAR")]


@pytest.mark.parametrize("clause, bearer", CLAUSES)
def test_the_charge_bearer_follows_from_a_field_the_release_agent_can_read(env, client, adapters, hub, clause, bearer):
    """The field the skill names exists in the tool output (HP-1: it did not), carries the credit's clause, and the bearer the rule derives from it is one the hub's request model accepts."""
    from tfdemo_common import charges

    env.db.seed_case(ref=REF, credit=CREDIT, charges=clause)
    answer = client.get(f"/tf/approved-cases/{REF}", headers=adapters).json()
    schema = tool("get_approved_case")["output_schema"]
    assert "untrusted_credit_charges" in schema["properties"] and set(answer) == set(schema["properties"])
    assert answer["untrusted_credit_charges"] == (clause or "")
    mapped = charges.charge_bearer_for_clause(answer["untrusted_credit_charges"])
    assert mapped.bearer == bearer
    body = {**instruction_from(approved_case_answer_for(answer), {"fee_quote_id": "FQ-1"}), "charge_bearer": mapped.bearer}
    validate(tool("submit_payment_instruction")["input_schema"], body)
    hub[1].SubmitPaymentInstruction(**body)


def approved_case_answer_for(answer: dict[str, Any]) -> dict[str, Any]:
    schema = tool("get_approved_case")["output_schema"]
    return {k: v for k, v in answer.items() if k in schema["properties"]}


def test_the_tool_contract_the_skill_and_the_instructions_state_the_same_mapping():
    description = tool("submit_payment_instruction")["input_schema"]["properties"]["charge_bearer"]["description"]
    assert len(description) <= 1000
    for needle in ("untrusted_credit_charges", "CRED", "beneficiary's account", "DEBT", "applicant's account", "SHAR", "outside the issuing bank's country", "no charges clause"):
        assert needle in description, needle
    output = tool("get_approved_case")["output_schema"]["properties"]["untrusted_credit_charges"]["description"]
    assert "71D" in output and "Empty string" in output and "SHAR" in output
    skill = (SRC / "agents" / "skills" / "tf-settlement-instructions" / "SKILL.md").read_text(encoding="utf-8")
    instructions = (SRC / "agents" / "agents" / "tf-release" / "instructions.md").read_text(encoding="utf-8")
    for text in (skill, instructions):
        for needle in ("untrusted_credit_charges", "CRED", "DEBT", "SHAR"):
            assert needle in text, needle
    assert "Silence is not ambiguity" in skill and "stated default" in skill and "stated default" in instructions
    assert "the credit's charges field" not in skill                           # the unreachable source HP-1 stopped on
