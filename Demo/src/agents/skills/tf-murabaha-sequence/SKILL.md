---
name: tf-murabaha-sequence
description: Read the dated events and evidence of a Murabaha financed by a letter of credit, explain the deterministic sequence check, and spot the structural concerns the board needs to see. Use when reviewing a Murabaha structure.
license: Proprietary. Internal use on the bank's trade-finance platform only. Contains no AAOIFI text; rule wording comes only from the licensed Sharia corpus index.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Sharia Control, with the secretary of the Sharia board
  version: "1.0.0"
  applies-to: tf-sharia
  requirements: SHA-01, SHA-02, SHA-04, SHA-05, OUT-08, FR-SHA-01, FR-SHA-02, FR-SHA-04, BR-10, BR-13
  last-reviewed: 2026-11-13
---

# Murabaha sequence and structure

## The events

| Event type | Meaning | Typical evidence |
| --- | --- | --- |
| PROMISE | The customer's promise to purchase the goods from the bank | Signed promise, dated |
| PURCHASE | The bank buys the goods from the supplier | Purchase contract or order in the bank's name; supplier invoice to the bank |
| AGENCY_APPOINTMENT | Where used, the customer or a third party is appointed as the bank's agent to buy or receive the goods | Separate agency agreement, dated before the agent acts |
| POSSESSION | The bank takes title or constructive possession and bears the risk | Bill of lading consigned or endorsed to the bank's order; warehouse receipt in the bank's name; the agent's confirmation of receipt on the bank's behalf |
| SALE | The Murabaha sale to the customer at a cost and a profit known at the time of sale | Signed Murabaha contract, dated |

The required order is PROMISE, then PURCHASE, then POSSESSION, then SALE. Possession comes strictly before the sale.

## The deterministic check

`check_murabaha_sequence` returns "passed", "failed" or "incomplete" with a list of rule ids. Copy its result and rule-set version into your output exactly. Explain each failed or incomplete rule in plain words with the events and evidence involved. Never argue with the check: if you believe it is wrong, say so in `issues` with type "precheck_disagreement" and still report its result.

## Concerns to look for beyond the check

The check tests order and the presence of evidence. Look also for the following, and record each as a structure observation with evidence and a citation from `search_sharia_corpus`:

- Supplier related to the customer: same name, address, registration number or signatory on both sides suggests a sale back to the customer's own circle. Flag it; never conclude.
- Agency: if the customer bought or received the goods as the bank's agent, the agency must be separate and documented before the agent acted, and the agent's purchase must be in the bank's name.
- Risk: who bears the risk of loss between possession and sale, for example insurance in the bank's name.
- Cost and profit: both must be known and fixed at the time of sale. Flag a profit left open, linked to a reference rate or rolled over.
- Dates that do not fit: an event dated before the document that evidences it was issued, or documents that appear back-dated.
- Late payment: any charge payable to the bank rather than to charity (skill tf-interest-terms-flagging).
- Goods: any good the classification service marks as Sharia-prohibited.

## Rules to cite

The compliance requirements name AAOIFI Shari'ah Standard No. 8 (Murabaha) and Standard No. 14 (documentary credits), and the HSA resolution that makes AAOIFI standards binding on UAE Islamic banks. Search the corpus for the clauses on ownership before sale, on documentary credits in Murabaha, on fees for documentary credit services and on the qualifying clause, and cite what the search returns. Never cite from memory.
