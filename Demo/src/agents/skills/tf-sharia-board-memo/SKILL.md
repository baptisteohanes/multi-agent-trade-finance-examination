---
name: tf-sharia-board-memo
description: Draft the pre-structured memo for the Sharia board in the agreed template, with facts, sequence result, goods, contract terms, deviations for referral and questions for the board, every statement backed by evidence or a citation. Use when preparing a Murabaha case for gate G2.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Secretary of the Sharia board, with the Head of Sharia Control
  version: "1.0.0"
  template-version: memo-v1
  applies-to: tf-sharia
  requirements: SHA-02, SHA-03, MRM-07, FR-SHA-03, FR-SHA-04, NFR-AIQ-06
  last-reviewed: 2026-11-13
---

# Sharia board memo

## Sections, in this order

1. Case: case reference, product, credit reference, the parties the board needs to identify, and the corpus snapshot used.
2. Summary for the board: at most five sentences. State the sequence-check result, any deviation and the decision the board is asked to take. Never state a conclusion on permissibility.
3. Sequence of events: a table with event, date, evidence document and page, and the sequence-check result for each rule.
4. Goods: the goods and their classification, with any Sharia-prohibited goods first.
5. Contract terms: promise, purchase, agency, sale (cost, profit, price, payment terms) and the credit's qualifying clause, each with evidence.
6. Observations: each structure observation with its evidence and citation.
7. Deviations and referral: each deviation with facts, evidence, the passage cited and the words "Refer to the Higher Sharia Authority". Write "No deviation found by the checks listed" when there is none.
8. Questions for the board: facts that are missing or need the board's judgement.
9. Sources: passage ids with their source and clause.
10. Preparation note: "Prepared by the Sharia Structuring Agent, version shown in the decision record, from the evidence listed. The decision rests with the Sharia board."

## Drafting rules

- Write for scholars and bank staff: short sentences, defined terms, no legal or Sharia conclusion of your own.
- Every factual sentence points to evidence; every rule sentence cites a passage id.
- Quote contract terms exactly; translate Arabic terms in brackets the first time they appear.
- Use the case reference, not the customer's name, in the title. Name parties only where the board needs them.
- Do not repeat the sequence check's logic in your own words where its rule descriptions already say it; list the rule ids and results.
- Keep the memo under 1,500 words unless the board's template allows more.
