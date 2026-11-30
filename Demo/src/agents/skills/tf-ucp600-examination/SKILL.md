---
name: tf-ucp600-examination
description: Examine a presentation item by item against the credit, UCP 600 and ISBP 821, with the articles to search for each document type and the bank's checklist method. Use when examining documents presented under a letter of credit.
license: Proprietary. Internal use on the bank's trade-finance platform only. Contains no ICC text; rule wording comes only from the licensed rulebook index.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Trade Operations (documentary credits examination)
  version: "1.1.0"
  applies-to: tf-examination
  requirements: ICC-01, ICC-03, ICC-04, ICC-06, FR-EXM-01, FR-EXM-03, FR-EXM-05, BR-02, BR-03
  last-reviewed: 2026-11-16
---

# Examining a presentation under UCP 600

## Method

1. Work from the bank's checklist, not from memory. Every checklist item gets a result: "compliant", "discrepant", "not_applicable" or "cannot_assess". The completeness checker in code rejects an output that leaves an item without a result.
2. Examine each document required by field 46A, then the additional conditions in 47A, then consistency across documents.
3. For every point, search the rulebook with the document type and the issue, read the passages returned and cite them. The list below tells you which UCP 600 articles to search; the ISBP 821 paragraphs come from the search results.
4. Keep the documentary decision separate from everything else: you examine whether the documents, on their face, comply with the credit and the rules.

## Articles to search by topic

| Topic | UCP 600 article to search |
| --- | --- |
| Definitions, complying presentation, banking day | 2 |
| Interpretation of terms such as "on or about", "from", "to", "first half" | 3 |
| Expiry date and place for presentation; drafts not drawn on the applicant | 6 |
| Standard for examination: on their face, data not conflicting, goods description in general terms, issuer not stated, documents not required, non-documentary conditions, dates, addresses, shipper other than the beneficiary | 14 |
| Original documents and copies | 17 |
| Commercial invoice | 18 |
| Transport document covering at least two modes | 19 |
| Bill of lading | 20 |
| Non-negotiable sea waybill | 21 |
| Charter party bill of lading | 22 |
| Air transport document | 23 |
| Road, rail or inland waterway transport documents | 24 |
| On deck, shipper's load and count, charges additional to freight | 26 |
| Clean transport document | 27 |
| Insurance document and coverage | 28 |
| Tolerance in credit amount, quantity and unit prices | 30 |
| Partial drawings or shipments | 31 |
| Transferable credits | 38 |

Electronic records are out of scope for release 1; if a presentation contains them, return "needs_human" and search eUCP Version 2.1 only when the bank switches electronic presentation on.

## Points to check, in the bank's order

- All documents: each document required by 46A is presented, in the number of originals and copies the credit asks for; each appears to fulfil its function; the issuer is the one the credit names, or any issuer where the credit names none; no document's data conflicts with the credit, with itself or with another document; dates do not fall after the date of presentation.
- Commercial invoice: issuer and addressee as the credit requires; same currency as the credit; the description of goods corresponds with the credit's description; quantities, unit prices and the total are consistent with the credit within the tolerances the pre-checks computed; any signature or certification the credit asks for is present.
- Bill of lading or other transport document: the carrier is named and the document is signed by the carrier, the master or a named agent in that capacity; shipment on board a named vessel is shown, with its date; ports or places match the credit; the set of originals is complete as issued; nothing indicates a charter party where the credit does not allow one; transhipment and partial shipment terms are respected; no clause declares a defective condition of the goods or their packaging; consignee and notify party are as the credit requires.
- Insurance document: issued and signed by an insurer, an underwriter or their agent; a cover note is not presented in its place; it is dated no later than shipment unless cover starts earlier; its currency, minimum amount, risks and places covered match the credit.
- Draft: drawn on the bank the credit's availability requires, never on the applicant; amount, currency and tenor as the credit and the invoice require.
- Certificates: issuer, content and dates as the credit requires; data not conflicting with other documents.
- Additional conditions: classify each condition in 47A as documentary (a document or a data element shows compliance) or non-documentary. Disregard non-documentary conditions and list them.

## Using the deterministic pre-checks

The workflow computes expiry, latest shipment date, presentation period, amount and tolerance, currency and partial shipment checks with the banking calendar before you start. A failed pre-check becomes a finding that you cite. Never recompute dates, banking days or tolerances yourself. The presentation day is day 0 (UCP 600 art. 14(b)); the 21-day presentation period (art. 14(c)) is a configuration default.

## Things that are not discrepancies

Search the rulebook for each before you rely on it: data that differs without conflicting; a misspelling or typing error that does not affect meaning; a document the credit does not require; a non-documentary condition; a shipper or consignor other than the beneficiary; addresses that differ in detail but are in the same country. If you are unsure, raise the finding with severity "possible_minor" and let the examiner decide.
