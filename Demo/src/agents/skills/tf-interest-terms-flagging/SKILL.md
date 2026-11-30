---
name: tf-interest-terms-flagging
description: Find terms in credits and contracts that provide for interest, discounting, negotiation below face value, penalties paid to the bank or a missing Sharia qualifying clause, and flag them for the Sharia team. Use when reading credit terms or Murabaha contract terms.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Sharia Control
  version: "1.0.0"
  applies-to: tf-examination, tf-sharia
  requirements: SHA-06, SHA-07, OUT-08, FR-EXM-08, FR-SHA-08, FR-SHA-10, BR-11, BR-12
  last-reviewed: 2026-11-13
---

# Flagging interest-based and non-compliant terms

## What to flag

| flag_type | What it looks like |
| --- | --- |
| interest_term | Interest on a deferred payment or acceptance; a rate per annum tied to tenor; a reference rate such as SOFR, EIBOR, SAIBOR or KIBOR; "interest for account of". |
| discounting | Discounting of accepted drafts or deferred payment undertakings; "prepayment at a discount"; forfaiting at a discount. |
| negotiation_below_face | Negotiation, purchase or payment of documents for less than their face value. |
| penalty_to_bank | A late-payment charge, default interest or penalty that is payable to the bank. |
| guarantee_pricing | A fee calculated on the amount or the tenor of the bank's undertaking, as distinct from a fee for services. |
| missing_sharia_clause | A credit issued by the bank without the Sharia qualifying clause of the bank's template. |

Search terms in the four languages include: interest, late payment interest, default interest, penalty, discount, at a discount; فائدة، فوائد، غرامة تأخير، خصم; faiz, gecikme faizi, iskonto; سود.

## How to flag

- Quote the term exactly, with its source: the credit field (for example "47A item 6") or the contract and clause.
- Flag; do not judge. A late-payment undertaking whose proceeds go to charity is a matter for the Sharia board: flag it as penalty_to_bank with the note "proceeds stated to go to charity" and let the board decide.
- A flag is not a documentary discrepancy. The examination agent adds it to `sharia_flags` only; the Sharia team receives it through the workflow.
- Never compute or comment on fee amounts; fees come from the Sharia fee service.
