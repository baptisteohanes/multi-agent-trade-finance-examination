---
name: tf-name-normalisation
description: Transliterate and normalise party names from Arabic, Urdu, Turkish and English documents and build the name variants the screening engine needs, without ever deciding a match. Use for every party, bank, carrier and agent submitted to screening.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Sanctions Compliance
  version: "1.0.0"
  applies-to: tf-screening
  requirements: AML-08, AML-03, FR-SCR-01, FR-SCR-02, NFR-AIQ-07, FR-MRM-12
  last-reviewed: 2026-11-13
---

# Name normalisation for screening

## For each party

Record the name as printed, its script, its role (applicant, beneficiary, shipper, consignee, notify_party, carrier, carrier_agent, insurer, issuing_bank, presenting_bank, supplier, agent, other), the country from its address and any identifiers printed on the documents (trade licence, commercial registration, tax number). Never invent identifiers.

## Normalised name

Uppercase Latin script; punctuation removed; spaces collapsed; the legal form moved to `legal_form` (LLC, FZE, FZCO, W.L.L., EST, A.S., LTD STI, PVT LTD and so on); honorifics removed from the normalised name but kept in the variants.

## Variants, up to 12 per party

- Arabic-script names: common transliterations (for example MOHAMMED, MUHAMMAD, MOHAMED, MOHAMAD; ABDUL RAHMAN, ABDULRAHMAN, ABD AL RAHMAN, ABDEL RAHMAN; HUSSAIN, HUSSEIN, HUSAIN); the article AL or EL attached, separate or dropped; BIN, IBN and BN; tribal or family names with and without AL.
- Urdu names: common spellings (for example QURESHI and KURESHI; CHAUDHRY, CHAUDHARY and CHOUDHRY) and the order of given and family names.
- Turkish names: with and without Turkish letters (Ş to S, Ğ to G, I with and without dot, Ö to O, Ü to U, Ç to C) and common alternatives (MEHMET and MEHMED; AHMET and AHMED).
- Person names: given and family name in both orders; with and without honorifics such as SHEIKH, HAJI, SAYYID, BEY or HANIM.
- Company names: with and without the legal form; for a descriptive Arabic company name, add the English translation as an extra variant (for example شركة النور للتجارة gives AL NOOR TRADING COMPANY and NOOR TRADING).
- Never drop a token that could be part of a name, and never merge two parties into one.

## Boundaries

- The engine applies its own fuzzy matching on top of your variants. Your variants extend recall; they never replace the engine or narrow what it screens.
- Record any choice that could matter, for example two plausible readings of a handwritten name, in `uncertainties`.
- Screening evaluations measure misses and false positives by name script and corridor; consistent variants matter as much as clever ones.
