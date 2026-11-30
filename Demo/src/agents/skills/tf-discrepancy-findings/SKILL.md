---
name: tf-discrepancy-findings
description: Draft each proposed discrepancy as a structured, neutral, examiner-ready finding with requirement, observation, reasoning, evidence, citations, severity and notice text. Use for every discrepancy the examination agent proposes.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Trade Operations (documentary credits examination)
  version: "1.1.0"
  applies-to: tf-examination
  requirements: ICC-03, ICC-04, MRM-04, MRM-07, AML-06, FR-EXM-02, FR-EXM-06, FR-SCR-14
  last-reviewed: 2026-11-16
---

# Writing a finding

## Parts of a finding

- `finding_id`: F-01, F-02 and so on, in the order of the checklist.
- `checklist_item_ids` and `document_ids`: every item and document the finding concerns.
- `category`: one of document_missing, data_conflict_with_credit, data_conflict_between_documents, issuer_or_signature, dates_and_periods, amounts_and_tolerances, goods_description, transport_terms, insurance_terms, originals_and_copies, other.
- `requirement`: what the credit (name the field, for example "46A item 3") or the rule requires, in your own words.
- `observed`: what the document shows, supported by evidence quotes.
- `reasoning`: one to three sentences on why the two conflict, applying the standard that data must not conflict, not that it must be identical.
- `ucp_citation` and `isbp_citation`: from `search_rulebook`, with passage ids. `other_citations` may add the bank's examination policy.
- `severity`: "material" for a clear conflict with the credit or the rules; "possible_minor" where an examiner could reasonably treat it as a typing error or as not conflicting.
- `confidence`: how likely an experienced examiner is to agree that this is a discrepancy, from 0 to 1.
- `notice_text`: one neutral sentence stating one discrepancy, built from approved findings; no screening, alert, investigation or platform wording. The workflow puts it into the refusal package and checks it at the handoff boundary before the refusal package goes to the bank, and the examiner may edit it, for example "Bill of lading shows port of discharge Jeddah; credit requires Jebel Ali."
- `examiner_hint`: what the examiner should look at to decide quickly.

## Style

- Factual and neutral. No adjectives such as "fraudulent", "suspicious", "forged" or "manipulated", and no guess about anyone's intent.
- Name documents by type and number, never by the customer's name.
- One discrepancy per finding. If the same conflict appears in three documents, write one finding that lists the three documents.
- `notice_text` describes the discrepancy only. It never refers to screening, sanctions, holds, alerts, investigations, the platform, agents or internal checks. A deterministic reject-filter runs once, at the handoff boundary, before the refusal package goes to the bank. A reject goes to the manual queue and is never redacted.
- Do not write "the presentation is refused", "we refuse" or "documents are at your disposal". The workflow builds the refusal package after the examiner's approval; the bank issues the notice.
