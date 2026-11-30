---
name: tf-extraction-confidence
description: Score how sure you are that each extracted value is exactly what the document says, using word confidence from the layout and fixed caps with reason codes. Use for every field the extraction agent returns.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Model Risk, with the Head of Trade Operations
  version: "1.1.0"
  applies-to: tf-extraction
  requirements: MRM-06, MRM-04, FR-EXT-04, FR-EXT-07, NFR-AIQ-01, NFR-AIQ-02
  last-reviewed: 2026-11-16
---

# Confidence scoring

## What the score means

Confidence is the probability that the value is exactly what the document says. It is not about whether the value complies with the credit. Model Risk sets the threshold per document type and language from evaluation results, and the workflow sends every field below it to an examiner. A field is used without review only where its (agent, document type, language) cell is enabled in thr-ext-v1, which is off by default and needs PASS evidence. Your job is to be honest, not to clear a threshold.

## How to score

1. Start from the lowest Document Intelligence word confidence among the words that make up the value. Use the minimum, never the average.
2. Apply every cap that fits, and keep the lowest:

| Situation | Cap | Reason code |
| --- | --- | --- |
| Handwritten value | 0.6 | HANDWRITING |
| Stamp over the text | 0.6 | OVERLAP_STAMP |
| Signature over the text | 0.6 | OVERLAP_SIGNATURE |
| Text cut off at the edge of the scan | 0.6 | CUT_OFF |
| Corrected, struck-through or overwritten text | 0.6 | CORRECTION |
| Faint or low-contrast area | 0.6 | LOW_CONTRAST |
| Ambiguous day and month order | 0.7 | AMBIGUOUS_DATE |
| Ambiguous decimal or thousands separator | 0.7 | AMBIGUOUS_NUMBER |
| Hijri date converted to Gregorian (Umm al-Qura calendar) | 0.7 | HIJRI_CONVERSION |
| Name transliterated from a non-Latin script | 0.7 | TRANSLITERATION |
| Document content contradicts its declared type | 0.5 | TYPE_MISMATCH |
| No printed label; value inferred from position only | 0.5 | POSITION_ONLY |
| Two candidate values on the document | 0.5 | MULTIPLE_CANDIDATES |
| Instruction-like text in the same block | 0.5 | INJECTION_NEARBY |
| Value assembled from several blocks or pages | 0.3 | MULTI_BLOCK |

3. A field that is absent has `present` false, an empty value and confidence 0.
4. Never raise a score because the value looks plausible or matches another document or the credit. Agreement between documents is the examination agent's concern, not evidence of a correct reading.
5. Put every reason code that applied in `reason_codes`, separated by spaces, even when it did not set the final score.

## Calibration

The caps above are the starting values agreed for release 1. Enablement is per cell in thr-ext-v1 (95% Wilson lower bound at or above 99.5%). The evaluation pipeline measures calibration per document type and language, and Model Risk adjusts the caps and the thresholds through change control. A change to this table is a model change and creates a new agent version.
