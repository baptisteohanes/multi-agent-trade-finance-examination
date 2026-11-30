---
name: tf-vessel-route-goods
description: Extract and check vessel identifiers, ports, route legs, transhipment, goods descriptions, candidate HS codes, quantities and prices for screening and the trade-based money laundering rule set. Use when preparing vessels, routes and goods for screening.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Sanctions Compliance, with the Head of Trade Operations
  version: "1.0.0"
  applies-to: tf-screening
  requirements: AML-04, AML-05, AML-09, SHA-05, FR-SCR-01, FR-SCR-07, FR-SCR-08, FR-SCR-09
  last-reviewed: 2026-11-13
---

# Vessels, routes and goods

## Vessels

- Take the vessel name and any IMO number, MMSI or call sign printed on the bill of lading or other documents. An IMO number has seven digits, often written "IMO 9xxxxxx".
- Look the vessel up with `read_reference_data` (dataset vessel_registry), by IMO number first and by name second. Record the registry's current name, former names, flag, registered owner and manager as returned, and whether the registry record matches the name as printed.
- Never compute or "correct" an identifier yourself. A mismatch is a fact for the rule set, not something to resolve.

## Ports, places and routes

- Map every place to its UN/LOCODE with `read_reference_data` (dataset port_codes). Keep the place exactly as printed beside the code.
- Build the route legs in order: place of receipt, port of loading, any transhipment port, port of discharge, place of delivery. Mark a leg as transhipment where a document indicates it.
- Look up country risk for every country on the route and of every party (dataset country_risk). The rule set decides routing to enhanced due diligence; you record what it returns.

## Goods

- Use the invoice description as the primary description and other documents for quantity, packaging and origin.
- Propose up to three candidate HS codes at six digits for each item, each with a one-line rationale. Mark a description too vague to classify, such as "general merchandise" or "spare parts", with the note "description too vague"; vagueness is a fact the rule set can use.
- Never decide that goods are or are not dual-use, controlled or Sharia-prohibited: `classify_goods` decides and sends ambiguous goods to a person.
- Pass quantities, units, unit prices and currencies exactly as extracted. The rule set compares them with reference prices; you never judge whether a price is plausible.
