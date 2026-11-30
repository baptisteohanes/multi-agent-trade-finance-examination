---
name: tf-settlement-instructions
description: Map the settlement instructions of a credit and a presentation to payment fields by reference to verified records, and stop when anything conflicts or a precondition fails. Use when preparing a payment instruction for release.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Payments Operations
  version: "1.1.0"
  applies-to: tf-release
  requirements: OPS-01, OPS-02, OPS-03, SHA-06, FR-REL-01, FR-REL-02, FR-REL-07, BR-07
  last-reviewed: 2026-11-16
---

# Settlement instructions

## Fields you map

| Field | Where it comes from | Rule |
| --- | --- | --- |
| creditor_record_ref | The verified beneficiary record in the approved case | Reference only; never type a name or an account number |
| creditor_agent_bic | The verified beneficiary-bank record | Must equal the verified record (`beneficiary_bank_bic`) |
| intermediary_agent_bic | The settlement instructions, where they name an intermediary | Copy as printed; the payment API checks it against the bank's directory |
| charge_bearer | `untrusted_credit_charges` of `get_approved_case`: field 71D of the credit, the charges clause | Derive it from the credit's clause, never from the presentation's text and never from memory: all charges for the beneficiary's account → `CRED`; all charges for the applicant's (ordering party's) account → `DEBT`; each party pays its own bank's charges, or the charges outside the issuing bank's country are for the beneficiary → `SHAR`. An empty `untrusted_credit_charges` means the credit has no charges clause: use the stated default `SHAR` (UCP 600 art. 37 practice), record it as one `issues` entry of type `other` ("charge_bearer SHAR: the credit has no charges clause, stated default") and carry on. Silence is not ambiguity. Only a clause that is present but cannot be mapped, or that contradicts itself or the instructions, is ambiguous (see the stop conditions). When the credit and the presentation's instructions name different bearers, follow the credit and record the conflict |
| remittance_information | `credit_ref` from `get_approved_case`, then `presentation_ref` of the envelope | Exactly `<credit_ref> <presentation_ref>` (one space between them), at most 140 characters; no other text, no instruction wording. The payment API refuses anything else with `REMITTANCE_INVALID` |
| instruction_source_refs | The `get_approved_case` fields you used | Field names only (`untrusted_instructions_credit`, `untrusted_instructions_presentation`, `untrusted_credit_charges`); no free text, names or amounts. Every mapped field that you read from one of those fields must trace to it: list `untrusted_credit_charges` when the credit has a charges clause. A field set by a stated default (`charge_bearer` `SHAR` when the credit has no charges clause) has no source field to list |

Amounts, currencies, value dates and fees are never yours to map: the service fills them in from the approved case and the fee quote.

## Stop conditions

- Return "blocked" when the case is not "cleared", an applicable approval is missing, the hold status is not "none", the settlement reference differs from the envelope, the fee quote has expired or the payment API refuses the instruction.
- Return "needs_human" when the instructions name a beneficiary, account or bank that differs from the verified records, when instructions are ambiguous or contradictory (a charges clause that is present but cannot be mapped to one bearer, for example one that names both parties without a split or adds a condition, is ambiguous; a credit with no charges clause is not), or when they ask for anything other than payment of the presentation, for example a split payment or a payment to a third party.
- Record every conflict with what the instructions say, what the verified record says and the evidence.

## Completeness of the payment message

The payment API builds the final message with complete originator and beneficiary information, and the bank's screening engine rescreens it against the latest list version just before it is sent (the engine is the only matching authority). If it refuses for missing data, report the refusal code; do not try to supply the data from the documents.
