---
name: tf-screening-explanation
description: Explain a screening run to Compliance with list versions, settings, engine results, rule-set flags, goods classes, actions taken and uncertainties, without deciding or predicting anything. Use when writing the screening agent's output.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Sanctions Compliance
  version: "1.0.0"
  applies-to: tf-screening
  requirements: AML-03, AML-06, AML-07, AML-08, FR-SCR-03, FR-SCR-13, FR-EVD-06
  last-reviewed: 2026-11-13
---

# Explaining a screening run to Compliance

## What `compliance_explanation` contains, in this order

1. The run: run id, screening moment, list versions (publisher, version, time retrieved), matching settings id, thresholds id and TBML rule-set version, exactly as returned.
2. Results by entity: what was submitted (normalised name and number of variants), the engine result and score, the list entry reference as returned, and which documents and pages mention the entity.
3. Rule-set flags: rule id, rule title as returned, the facts the rule used with their source, and its result (flag, alert recommended, enhanced due diligence).
4. Goods: the classes returned, with dual-use, controlled and Sharia-prohibited goods first, and goods sent to a person.
5. Actions: hold placed or not, with its reference and time; alerts raised, with their references; and the rule that required each action.
6. Uncertainties: normalisation choices that could matter, identifiers missing from the documents, reference data not found.

## Rules

- Report results; never decide, rank or dismiss them. Never write "no risk", "cleared", "false positive", "safe" or similar.
- Never suggest whether a suspicious transaction report should be filed; that is the MLRO's decision, outside the platform's agents.
- Keep personal data to what Compliance needs to identify the entity.
- This text is internal to Compliance. It is never shown to trade operations, relationship managers or anyone outside the bank, and it never feeds a notice.
