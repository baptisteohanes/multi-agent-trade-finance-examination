"""Deterministic approval of agent tool calls on the action MCP servers (``require_approval: always``).

ORIGIN: LLD agent deployment pack ``workflow/approval_policies.py`` (see DESIGN-NOTES.md). Logic unchanged; adapted for the demo: it runs in ``live`` mode only (shadow mode is
kept as in the pack so a test can assert that an action is never executed in it), and every ``store`` method it calls is a RuntimeStore method that either reads a real
source or raises ``DependencyNotBuilt``, so a policy never decides on an invented fact.

The workflow, not the model, decides whether ``place_hold``, ``raise_aml_alert`` or ``submit_payment_instruction`` runs. Every input below comes from systems of record
written by adapters or people, never from the agent's own output.

A23 (HP-1 ``RELEASE_NOT_SUBMITTED``): ``submit_payment_instruction`` is also refused when its ``charge_bearer`` is not the one the credit's charges clause (MT700 field 71D) gives
(``tfdemo_common.charges``; a credit with no clause gives the stated default SHAR): ``CHARGE_BEARER_MISMATCH``, or ``CHARGE_BEARER_UNMAPPABLE`` when the clause is present but cannot be mapped.
The bearer is data-driven, never a model's choice.

A31 (unit gpt6sol-enh-agents-dev): a ``DUAL_USE`` alert is also accepted for the goods class ``controlled``, as sim-core-banking accepts it (the screening agent raises the alert for either class).
"""

from __future__ import annotations

from dataclasses import dataclass

from tfdemo_common import charges

# Goods classes (``classify_goods``) that support a DUAL_USE AML alert; the same two classes sim-core-banking accepts.
DUAL_USE_GOODS_CLASSES = ("dual_use", "controlled")


@dataclass
class Decision:
    approve: bool
    reason: str


def deny(reason: str) -> Decision:
    return Decision(False, reason)


def allow(reason: str) -> Decision:
    return Decision(True, reason)


def decide_approval(store, mode, agent, presentation_ref, tool, args) -> Decision:
    if args.get("presentation_ref") != presentation_ref:
        return deny("presentation_ref differs from the step")
    if mode == "shadow":
        return deny("shadow mode: action recorded as 'would have run', not executed")
    if agent == "tf-screening" and tool == "place_hold":
        return _place_hold(store, presentation_ref, args)
    if agent == "tf-screening" and tool == "raise_aml_alert":
        return _raise_alert(store, presentation_ref, args)
    if agent == "tf-release" and tool == "submit_payment_instruction":
        return _submit_payment(store, presentation_ref, args)
    return deny(f"no approval policy for {agent}/{tool}")


def _hits(run):
    return {r["entity_ref"]: r["result"] for r in run["results"] if r["result"] in ("potential_match", "confirmed_match")}


def _place_hold(store, pres, args):
    run = store.screening_run(args.get("run_id"))            # stored by the screening adapter from the engine's answer
    if not run or run["presentation_ref"] != pres:
        return deny("unknown run for this presentation")
    hits = _hits(run)
    if not hits:
        return deny("the engine reported no potential or confirmed match in this run")
    if not args.get("entity_refs") or not set(args["entity_refs"]) <= set(hits):
        return deny("entity_refs must be matched entities of this run")
    if store.hold_exists(pres):
        return deny("a hold is already open for this presentation")
    # A hold is the safe action: approve whenever the engine reported a hit, and record any reason-code mismatch.
    return allow("engine reported " + ", ".join(sorted(set(hits.values()))))


def _raise_alert(store, pres, args):
    run = store.screening_run(args.get("run_id"))
    if not run or run["presentation_ref"] != pres:
        return deny("unknown run for this presentation")
    kind = args.get("alert_type")
    if store.alert_exists(pres, run["run_id"], kind):
        return deny("alert of this type already raised for this run")
    if kind == "SANCTIONS" and _hits(run):
        return allow("engine hit")
    if kind == "TBML" and any(f["result"] == "alert_recommended" for f in run["tbml"]["flags"]):
        return allow("rule set recommends an alert")
    if kind == "DUAL_USE" and any(store.goods_with_class(pres, goods_class) for goods_class in DUAL_USE_GOODS_CLASSES):
        return allow("classification service reported dual-use or controlled goods")
    return deny("no rule result supports this alert type")


def _submit_payment(store, pres, args):
    case = store.approved_case(pres)                         # case database and approval ledger
    if case["state"] != "cleared":
        return deny("presentation is not cleared")
    if args.get("settlement_ref") != case["settlement_ref"]:
        return deny("settlement_ref differs from the approved case")
    missing = [g["gate"] for g in case["gates"] if g["applicable"] and not store.token_valid(g.get("token_id"), pres)]
    if missing:
        return deny("missing or invalid signed approvals: " + ", ".join(missing))
    if store.core_banking_hold_status(pres) == "open":      # fresh read through the core-banking adapter; a hold released with a G3 token no longer blocks
        return deny("a hold is open in core banking")
    quote = store.fee_quote(args.get("fee_quote_id"))
    if not quote or quote["settlement_ref"] != case["settlement_ref"] or quote["expired"]:
        return deny("fee quote missing, expired or for another settlement")
    if args.get("creditor_record_ref") != case["beneficiary_record_ref"] or args.get("creditor_agent_bic") != case["beneficiary_bank_bic"]:
        return deny("beneficiary or bank differs from the verified records")
    mapped = charges.charge_bearer_for_clause(case.get("charges_clause"))      # field 71D of the credit; a credit with no clause gets the stated default (SHAR)
    if not mapped.mappable:
        return deny(f"CHARGE_BEARER_UNMAPPABLE: the credit's charges clause cannot be mapped to one bearer ({mapped.basis}); a person decides")
    if args.get("charge_bearer") != mapped.bearer:
        return deny(f"CHARGE_BEARER_MISMATCH: the credit's charges clause gives {mapped.bearer} ({mapped.basis}), the instruction says {args.get('charge_bearer')}")
    if store.payment_submitted(pres):
        return deny("a payment instruction was already submitted")
    return allow("all applicable approvals valid, no open hold, references match, charge_bearer " + mapped.bearer)
