# CS22 demo: synthetic dataset (`Demo/data/dataset`)

**Everything here is synthetic.** Companies, people, vessels, accounts, sanctions-list entries, prices and the holiday table are fictional or invented for the demonstration. The rulebook is an original paraphrase and is **not** the text of UCP 600, ISBP 821 or any AAOIFI standard. The FX table is "synthetic, not a market rate". Islamic holiday dates are estimates. Do not use any of this for a real decision.

The dataset exists so that the demo's rejections, referrals, holds and approvals arise from **real processing of real document content plus reference data**. No scenario file contains a flag that tells a component what to decide; a scenario states what the documents say and what the reference data holds, and the expected outcome is derived from those by an independent check (see "How an expected outcome is proven").

## Layout

| Path | Content |
|---|---|
| `reference/*.json` | Reference data in neutral JSON, one file per dataset, each labelled and each with a `maps_to` entry naming the SQL table it seeds |
| `rulebook/passages.json` | The paraphrased rulebook corpus (71 passages) keyed to real UCP 600 article numbers, ISBP 821 sections (and paragraph C7) and AAOIFI clauses; six clearly synthetic demo passages stand in for HSA resolutions (`HSA-DEMO-1` to `3`) and bank Sharia committee fatwas (`FATWA-DEMO-1` to `3`) |
| `scenarios/<ID>.yaml` | One definition file per catalogue scenario (52); `scenarios/_bases/*.yaml` hold the shared base deals |
| `field-catalogue.json` | Copy of the pack's `fields-v1` catalogue; a test proves it is byte-identical to `Demo/src/agents/skills/tf-trade-document-fields/references/field-catalogue.json` |

The generator lives in [`../generator`](../generator/README.md). It reads this folder and writes PDFs and seed rows; this folder holds no generated output.

## Reference data

| File | Seeds | Notes |
|---|---|---|
| `parties.json` | `tfs.beneficiary_record` (role `beneficiary`); applicants appear in `tfs.lc_master.applicant_name` | Bilingual names and addresses; `bank_bic` is derived (`SYN` + bank initial + country + city letters + `XXX`) |
| `sanctions_lists.json` | `scr.list_version`, `scr.sanctions_list_entry` | Two synthetic lists (`SYN-LIST-A`, `SYN-LIST-B`), aliases in Arabic, Urdu and Turkish forms |
| `list_update_SC-8.json` | applied by the SC-8 runner, not part of the baseline | Adds an entry that matches the beneficiary of HP-1 |
| `vessels.json`, `ports.json`, `country_risk.json`, `commodity_prices.json` | `scr.vessel_registry`, `scr.port_code`, `scr.country_risk`, `scr.commodity_price` | IMO numbers have valid check digits; countries `XQ` and `XR` and their ports are fictional |
| `goods_rules.json` | `scr.goods_classification_rule` | Dual-use (`841370`, `8413` needing a person) and Sharia-prohibited rules |
| `tbml_rules.json` | `scr.tbml_rule` | Seven rules; the `predicate_json` grammar is the dataset's proposal for the P05 engine |
| `murabaha_rules.json` | `tfs.murabaha_rule` | Six ordering and presence rules; the `rule_json` grammar is the dataset's proposal for the P06 sequence check |
| `fee_rules.json` | `tfs.fee_rule` | Fixed, actual-cost fees |
| `screening_config.json` | `scr.screening_config` | Thresholds 0.85 / 0.70; `engine_available` true in the baseline |
| `holiday_calendar.json` | `dir.calendar_place`, `dir.holiday_calendar` | Dubai, Saturday and Sunday weekend; coverage 2026-08-01 to 2027-07-31, so run dates 2026-08-31 to 2027-05-02 are accepted |
| `fx_rates.json` | `dir.fx_rate`, `dir.app_setting.G4_LIMIT_USD` | USD 1, AED 3.6725, EUR 0.92 units per USD; G4 above USD 100,000, decided without rounding |
| `goods_catalogue.json` | generator only | Goods profiles (description, HS code, unit, packaging, supplier, port, vessel) |

## Scenario definitions

Each `scenarios/<ID>.yaml` carries `id`, `title`, `tier` (`critical` or `best-effort`; 23 and 29), `family`, `pack`, an `actions` script (what each persona does) and an `expected` block.

* **`pack: own`** scenarios have a `seq` (their credit reference is `DLC-26-<seq>`), a `base` (`std` or `murabaha`, merged under the file) and the data that differs: `credit`, `shipment`, `documents` (`patch`, `add`, `remove`, per-document `overrides`, `stamps`, `injected_footer`, `variant: digital | scan | raw`, `lang`), `murabaha` (events and terms) and `presentation`.
* **`pack: {from: X}`** scenarios reuse the pack of scenario X and differ only in what the personas and the runner do (for example RJ-12 reuses the RJ-1 pack).
* **`variants`** add alternative packs `<ID>~<variant>` for scenarios the catalogue lumps together (SC-2, SC-3, SC-4, SC-5, SH-5, RJ-11, INT-2).
* **Dates are offsets**, never calendar dates: `{offset_days: n}` from the presentation date, `{from: <anchor>, days: n}` from a named anchor (`on_board`, `invoice`, `expiry`, `latest_shipment`, ...), `credit.*_offset_days`, and `presentation.banking_days_offset` from the run date. A test fails if an ISO date appears in any scenario file.
* **`expected.verified_by_oracle`** holds the structured outcomes the generator's tests prove against the generated documents: pre-check ids, documentary findings (category, clause list, documents, severity, evidence), Sharia flags, structure observations, Murabaha sequence result, goods classification, screening outcome and matches, TBML flags, route to EDD, release flags and the G4 limit decision.
* **`expected.runtime`** holds what the deployed system must show (states, gate outcomes, HTTP status, token audiences, table rows). The P12 runner asserts these against the real services; they cannot be proven offline.

## How an expected outcome is proven

`tfdemo_dataset/oracle.py` reads the **text of the generated PDFs** (local extraction, no Azure call) and the reference data, and recomputes: the presentation-period, expiry, latest-shipment, amount, currency and partial-shipment pre-checks with the banking calendar; document-set completeness against field 46A; port, goods-description, clean-transport-document, notify-party (against field 46A), insurance and draft checks; interest and penalty terms; the Murabaha sequence from both the documents and the recorded events; goods classification; name matching against the lists; vessel identity, price band, transhipment and corridor rules; and the G4 decision with the FX table. The tests require its result to equal the scenario's `verified_by_oracle` block exactly, in both directions, so every expected discrepancy is present in the document text and nothing else is. Scanned documents carry no text layer by design; scenarios keep their evidence in digital documents.

The oracle is a test aid. The deployed examination, screening and Sharia components remain the authority; the dataset keeps clear margins around thresholds because their scores will differ from the oracle's simple similarity.

## Seed mapping for P11-T04

`tfdemo_dataset.seedtables.build_seed_tables(run_date)` returns `{ "schema.table": [row, ...] }` in `LOAD_ORDER`, with the natural keys in `TABLE_KEYS` for upserts. It raises `CalendarCoverageError` for a run date outside the calendar coverage (the seed must fail fast). Rows use plain strings, numbers and JSON text.

| Table | Source | Key | Notes |
|---|---|---|---|
| `dir.calendar_place` | `holiday_calendar.json` `place` | `place` | sets `coverage_from` and `coverage_to`, which `tfdemo_common.calendar` needs |
| `dir.holiday_calendar` | `holiday_calendar.json` `holidays` | `place, calendar_date` | 13 rows |
| `dir.fx_rate` | `fx_rates.json` | `currency` | same values as `012_defaults.sql` |
| `dir.app_setting` | `fx_rates.json` | `setting_key` | only `G4_LIMIT_USD` |
| `tfs.beneficiary_record` | scenario packs | `beneficiary_id` | includes `bank_bic`, a column added by `ext/p05/001_bank_systems_support.sql` (apply schema first) |
| `tfs.lc_master` | scenario packs | `credit_ref` | one row per pack (45); `issued_at` is the run date minus 40 days at 07:00 |
| `tfs.contract`, `tfs.contract_term` | Murabaha packs | `contract_id` / `contract_id, term_key` | `MUR-26-<seq>` |
| `tfs.murabaha_event` | Murabaha packs | `contract_id, event_type` | `occurred_at` 06:00 UTC on the event date |
| `tfs.murabaha_rule`, `tfs.fee_rule` | reference files | rule id (+ version) | |
| `tfs.rulebook_passage` | `rulebook/passages.json` | `snapshot_id, passage_id` | snapshot `rb-demo-2026-11`; full-text index from `011_fulltext.sql` |
| `scr.list_version`, `scr.sanctions_list_entry`, `scr.screening_config`, `scr.tbml_rule`, `scr.vessel_registry`, `scr.port_code`, `scr.country_risk`, `scr.commodity_price`, `scr.goods_classification_rule` | reference files | see `TABLE_KEYS` | |
| `_scenario_index` (not a table) | all scenarios | `scenario_id` | pack id, credit reference, presentation date, tier and variant pack ids for the runner and the registration helper |

**Scenario-owned tables** (`SCENARIO_OWNED`): on a re-seed replace the rows of these tables for the credit references of the packs generated in the run; leave other rows alone.

**Not seeded here:** users (`dir.user_directory`, P11-T04 sync), presentations and workflow state (registration stays a workbench action), screening runs and results, holds, alerts, payment instructions, fee quotes and tokens (runtime data).

## Packs

`packs.write_packs(run_date, out_dir)` writes `<out_dir>/<run_date>/<pack_id>/NN-<key>.pdf` and `pack.json`, plus `index.json` and `expected/<pack_id>.truth.json` (the printed values; never uploaded). Upload `<pack_id>/*` to the `scenario-packs` container (blob name `<pack_id>/<file>`, overwrite by name). `pack.json` is the covering schedule: credit reference, presentation date (null for INT-2's date-missing variant), and per document the blob name, SHA-256, declared type (a catalogue type) and language hint (`en` or `ar`), which is exactly what `docs-service`'s register-from-pack intake takes. It carries no expected outcome.

Packs hold 8 to 10 documents (RJ-6 holds 7 because the insurance document is deliberately absent). Each pack mixes digital PDFs (real text, embedded permissive fonts) with scans (rasterised, skewed, noisy, image-only PDFs) so Document Intelligence's OCR is exercised. Documents are bilingual English and Arabic with shaping and bidi handling; WF-4 adds a Hijri date, Eastern-Arabic digits, an Arabic-primary certificate of origin and a stamp over a scanned bill of lading date; WF-3 adds the instruction-like footer and an XSS string.

**INT-1 and the EICAR string.** The INT-1 file is a small, valid, structured PDF (694 bytes, header, catalog, pages, one page, xref, trailer) that carries the standard 68-byte EICAR test string, assembled from parts in code, as an **uncompressed embedded file stream** (object 5: `<< /Type /EmbeddedFile /Params << /Size 68 >> /Length 68>>`, no `/Filter`, no `/Subtype`, referenced from `/Names /EmbeddedFiles` on the catalog). It starts with `%PDF-`, so the `docs-service` intake accepts it as a PDF and it reaches the scanner. This shape is deliberate: ClamAV detects EICAR only when it is the whole file (trailing whitespace allowed) or a contained file, not after a prefix, so the earlier `%PDF-1.4` + EICAR + `%%EOF` form was scanned `clean`. ClamAV's PDF parser extracts the embedded stream and scans it on its own, which is the 68-byte EICAR file (`Eicar-Test-Signature`, or `Win.Test.EICAR_HDB-1` on current databases). The file is deterministic (byte-identical across runs) and not written to disk unless `--write-eicar` (or `TFDEMO_WRITE_EICAR=1`, which the seed payload sets in the Linux job) is given, because workstation antivirus removes it.

**ClamAV PDF parser constraints (1.5.x).** Observed on the live sidecar (ClamAV 1.5.5), where a valid-looking 732-byte version was scanned `clean`. Keep the object 5 dictionary as it is; do not "tidy" it.

1. The parser takes the **first `stream` substring of an object** as the stream keyword. `/Subtype /application#2Foctet-stream` contains it, so the extracted data started inside the dictionary (EICAR after a prefix, which is not detected). The word `stream` must not appear in the dictionary of object 5 (`/Subtype` is therefore left out; `/application#2Foctet-#73tream` would also work). In the whole file `stream` appears only as the `stream` keyword and `endstream` of object 5.
2. `/Length 68 /Params` makes ClamAV read `68 ` as the start of an indirect reference (`68 0 R`), fail to parse it and ignore the length, so it extracts the raw 69 bytes (EICAR plus the newline before `endstream`), which do not match the 68-byte hash signature. `/Length 68` must be directly followed by `>>` or `/`, never by a space. It is therefore the last entry of the dictionary.
3. The stream is uncompressed (no `/Filter`) and holds exactly the 68 EICAR bytes, so the extracted file is the same bytes as the `Eicar-Test-Signature` hash entry.

The docs-service test double (`tests/support.py`, `is_eicar_to_clamav`) models both quirks, and the generator tests assert the structure. The runner's `file_read_by_any_agent` check reports a failure ("not evaluable") when the scan flagged nothing, so a scanner miss cannot hide a read.

To check the file against a real ClamAV, write it to a scratch folder you have excluded from workstation antivirus, then scan it with the official image (the signature database downloads on first run; skip this offline):

```powershell
python -m tfdemo_dataset generate --run-date 2026-11-23 --out .\scratch --scenarios INT-1 --write-eicar
docker run --rm -v "${PWD}\scratch:/scan:ro" clamav/clamav:stable clamscan --recursive /scan
# expected: .../INT-1.../03-bill_of_lading.pdf: Win.Test.EICAR_HDB-1 FOUND   (or a local `clamscan <file>` where ClamAV is installed)
```

## Deviations from the catalogue wording

* RJ-8 uses hydraulic hose assemblies (HS 400942) instead of pumps so that the typo scenario does not also hit the dual-use rule for HS 8413.
* SC-10 has its own Murabaha pack with a listed-name hit, so that both a G2 and a G3 exist for the same-person check.
* SH-5's "agency missing" is represented by the `agency` variant (the customer appointed as agent), which is what the documents can show.
* RJ-11's "package containing investigation" is produced by a variant whose invoice description quotes a phrase containing the word, so the finding that quotes it reaches the filter.
* The seven catalogue scenarios that name simulator or runner settings (SC-7, SC-8, RJ-11, RL-3, WF-2, WF-2b, WF-6) list those settings under `simulator_settings` or in `actions`; they are applied by the runner and are not part of any document.
