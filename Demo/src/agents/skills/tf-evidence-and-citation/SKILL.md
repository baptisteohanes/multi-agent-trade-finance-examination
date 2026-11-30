---
name: tf-evidence-and-citation
description: Point every statement to its evidence in the documents and cite rules only from the pinned rulebook snapshot with passage ids. Use whenever you state a fact about a document or rely on a rule.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Trade Operations, with the Head of Sharia Control and the Head of Model Risk
  version: "1.0.0"
  applies-to: tf-extraction, tf-examination, tf-sharia, tf-screening, tf-release
  requirements: ICC-03, ICC-06, MRM-07, DAT-06, FR-EXM-02, FR-EXM-04, BR-15
  last-reviewed: 2026-11-13
---

# Evidence and citations

## Evidence from documents

An evidence item has these parts: `document_id`, `page`, `field_id` when the evidence is an extracted field, `quote`, `quote_language` and `translation`.

- Quote exactly as extracted: same script, same digits, same punctuation, typing errors included. Never tidy a quotation.
- Quote the shortest span that shows the point, at most 300 characters.
- Give an English translation when the quote is not in English. Mark it as yours by keeping it in `translation`, never in `quote`.
- When the evidence is an absence, for example a required document that was not presented or a data element that is missing, leave `quote` empty and describe the absence in the item's note or reasoning field.
- Use only documents of this presentation. The citation checker rejects any quote it cannot find in the extracted text of the document you name.

## Citing rules

- Search before you cite, with `search_rulebook` or `search_sharia_corpus`. Make queries specific: document type plus issue, for example "bill of lading on board notation pre-printed wording" or "Murabaha sale before possession of goods".
- A citation has three parts: `source`, `clause` and `passage_id`, all exactly as the search returned them. Sources are UCP600, ISBP821, EUCP21, BANK_POLICY, AAOIFI_SS8, AAOIFI_SS14, AAOIFI_OTHER, HSA and BANK_FATWA.
- Never write a clause number the search did not return in this step. Never cite a superseded text: ISBP 821 replaced ISBP 745, and the snapshot holds only the versions the bank has pinned.
- Do not reproduce rule text. The workbench shows the licensed passage to the reviewer from its passage id. A phrase of up to 15 words is acceptable where it identifies the requirement.
- If no passage supports a point, do not cite anything. Record the point in `issues` with type "no_supporting_passage".
- For the examination agent, every finding needs a UCP 600 citation and an ISBP 821 citation. ISBP 821 has general paragraphs on the examination of documents, data in documents and similar matters; search them when no paragraph on the specific document applies.
