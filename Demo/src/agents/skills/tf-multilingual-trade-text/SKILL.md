---
name: tf-multilingual-trade-text
description: Read and normalise Arabic, Urdu, Turkish and English trade text, including scripts, digits, separators, Gregorian and Hijri dates and names, while keeping the original. Use whenever a document, an instruction or a name is not plain English.
license: Proprietary. Internal use on the bank's trade-finance platform only.
compatibility: Foundry prompt agents of proj-tf-prod and proj-tf-eval. Compiled into the agent instructions by the release pipeline.
metadata:
  owner: Head of Trade Operations
  version: "1.0.0"
  applies-to: tf-extraction, tf-examination, tf-sharia, tf-screening, tf-release
  requirements: DAT-06, MRM-04, FR-EXT-02, FR-SCR-01
  last-reviewed: 2026-11-13
---

# Multilingual trade text

## Languages and scripts

- The four corridors bring Arabic (UAE, Saudi Arabia), Urdu (Pakistan, in Arabic script, often Nastaliq), Turkish (Latin script with ç, ğ, ı, İ, ö, ş, ü) and English. Bilingual invoices, Arabic stamps on English bills of lading and English forms filled in by hand are common.
- Keep the original text in its original script in `original_text` or `quote`. Give an English translation in `translation` when the original is not English. Give a Latin transliteration for names in Arabic script, following the bank's transliteration standard; where the standard is silent, use simplified ALA-LC without diacritics.
- Never translate a company or person name; transliterate it. Keep legal forms as printed, for example LLC, L.L.C., FZE, FZCO, FZ-LLC, W.L.L., Est., A.Ş., Ltd. Şti., (Pvt.) Ltd.

## Digits and separators

- Convert Eastern Arabic digits (٠١٢٣٤٥٦٧٨٩) and Urdu or Persian digits (۰۱۲۳۴۵۶۷۸۹) to 0-9 in normalised values only. Keep the original digits in the quotation.
- Separators differ: the Arabic decimal separator is ٫ and the Arabic thousands separator is ٬; Turkish documents usually write 1.234,56; English documents usually write 1,234.56. Decide from the document itself, for example from totals and the currency's usual decimals, and state the basis in a note. If it stays ambiguous, lower the confidence (reason code AMBIGUOUS_NUMBER).
- In right-to-left text, numbers keep their left-to-right order. Check that the digit order of your normalised value matches the original.

## Dates

- Day-first formats (DD/MM/YYYY) dominate in the UAE, Saudi Arabia, Pakistan and Türkiye; some documents issued elsewhere are month-first. When the day is 12 or less and the document gives no other clue, the date is ambiguous: lower the confidence (reason code AMBIGUOUS_DATE).
- Hijri dates, often followed by هـ, keep their original text with calendar "hijri". Give the Gregorian conversion on the Umm al-Qura calendar with reason code HIJRI_CONVERSION. The deterministic rules re-check every conversion, so never present a conversion as certain.
- Turkish month names run Ocak, Şubat, Mart, Nisan, Mayıs, Haziran, Temmuz, Ağustos, Eylül, Ekim, Kasım, Aralık. Arabic documents may use Gregorian month names in Levantine or Gulf forms, or Hijri month names.

## Names in other agents' work

- The screening agent builds name variants (skill tf-name-normalisation). Other agents quote names exactly as printed and do not build variants.
