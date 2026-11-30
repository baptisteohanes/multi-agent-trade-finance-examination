---
name: tf-trade-document-fields
description: Map each trade document to the field catalogue for its type, covering invoices, transport documents, insurance, certificates and drafts, with the value type and normalisation of every field. Use when extracting fields from a presented document.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline, which also appends the field list from references/field-catalogue.json.
metadata:
  owner: Head of Trade Operations
  version: "1.0.0"
  catalogue-version: fields-v1
  compile-references: references/field-catalogue.json
  applies-to: tf-extraction
  requirements: MRM-06, DAT-06, FR-EXT-01, FR-EXT-02, FR-EXT-08
  last-reviewed: 2026-11-13
---

# Trade document field catalogue

## How to use the catalogue

1. Choose the catalogue entry for the document type: commercial_invoice, bill_of_lading, sea_waybill, multimodal_transport_document, air_waybill, packing_list, weight_list, certificate_of_origin, insurance_document, inspection_certificate, beneficiary_certificate, draft, other.
2. Return every field of that entry: `present` true with a value, or `present` false with an empty value. Never add fields that are not in the catalogue; put anything else that matters in `notes`.
3. Use the value types: text, amount, date, quantity, code, boolean, party, place.
   - amount: decimal with a dot, no thousands separator, plus `currency` as an ISO 4217 code.
   - date: YYYY-MM-DD, plus `calendar` "gregorian" or "hijri".
   - quantity: decimal plus `unit` normalised to the code in the bank's unit table where the unit is obvious (for example KGM for kilograms, TNE for tonnes, MTR for metres), else the unit as printed.
   - code: as printed, without spaces (an HS code, a container number, an IMO number).
   - party: name exactly as printed; the address lines go in the field that follows it.
   - place: the place as printed; never add a country that is not printed.
4. When a document carries the same field twice with different values, for example two invoice totals, extract the one the document presents as final, cap its confidence at 0.5 (reason code MULTIPLE_CANDIDATES) and describe the other in `notes`.

## Fields that matter most to examination and screening

- Commercial invoice: issuer, addressee, credit number, goods description, quantities, unit prices, total amount and currency, trade term and its place, country of origin, signature and stamp presence.
- Bill of lading: carrier name, signatory and capacity (carrier, master or named agent), shipper, consignee, notify party, vessel name and voyage, IMO number if printed, port of loading, port of discharge, on-board notation and its date, issue date, number of originals, freight terms, transhipment indication, clauses on the condition of goods or packaging.
- Insurance document: type (policy, certificate or declaration under an open cover), issuer, issue date, effective date, insured amount and currency, risks covered, places from and to, assured and endorsement.
- Draft: drawer, drawee, tenor, amount in figures and in words, currency, payee, credit reference, signature.
- Certificate of origin: issuer, issue date, exporter, consignee, country of origin, goods description, transport details.

## Rules

- A field's evidence must come from the same document. Never copy a value from the credit or another document to fill a gap.
- Keep `original_text` for every present field, even when it is identical to the value.
- For goods descriptions, keep line breaks as " / " in the value so that the examination agent can compare the description with the credit.
- The full list of field ids and value types per document type, catalogue version fields-v1, follows this skill. The save tool rejects unknown field ids and wrong value types.
