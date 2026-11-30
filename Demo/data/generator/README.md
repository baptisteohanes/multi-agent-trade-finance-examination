# Dataset generator (`Demo/data/generator`)

Deterministic generator for the synthetic dataset in [`../dataset`](../dataset/README.md): PDF and scanned documents, scenario packs, seed rows and the checks that prove each expected outcome arises from the documents. Nothing here calls Azure.

```text
tfdemo_dataset/   package: calendar, FX, Arabic shaping, layout, PDF and scan backends, deal resolution, packs, seed tables, oracle
fonts/            DejaVu Sans, Sans Bold and Sans Mono (Bitstream Vera licence, permissive; LICENSE-DejaVu.txt) embedded in every PDF
tests/            110 tests
tools/lock.py     regenerate / check / verify the hash locks through the shared Demo/src/common/tools/locks.py
requirements.in / .lock, requirements-dev.in / .lock    hash-locked (sha256 only), universal, Python 3.12
```

## Use

```powershell
# one-time: a Python 3.12 environment from the lock (any location outside the image context; Demo/.build is gitignored)
uv venv Demo/.build/dataset-venv --python 3.12
uv pip install --python Demo/.build/dataset-venv/Scripts/python.exe --require-hashes -r Demo/data/generator/requirements-dev.lock

cd Demo/data/generator
..\..\.build\dataset-venv\Scripts\python.exe -m pytest                                   # 110 tests, about two minutes
..\..\.build\dataset-venv\Scripts\python.exe -m tfdemo_dataset generate --run-date 2026-11-23   # output: Demo/.build/dataset-out/2026-11-23/
..\..\.build\dataset-venv\Scripts\python.exe -m tfdemo_dataset generate --run-date 2026-11-23 --scenarios HP-1,RJ-1
..\..\.build\dataset-venv\Scripts\python.exe -m tfdemo_dataset seed-tables --run-date 2026-11-23 --out tables.json
..\..\.build\dataset-venv\Scripts\python.exe -m tfdemo_dataset list
```

Python API for the seed payload: `tfdemo_dataset.seedtables.build_seed_tables(run_date)`, `tfdemo_dataset.packs.write_packs(run_date, out_dir, only=None)` and `tfdemo_dataset.packs.scenario_packs` / `build_pack` (bytes in memory, for a direct upload).

## Properties

* **Deterministic.** Reportlab runs in invariant mode and every random choice of the scan simulation comes from a seeded generator, so the same run date gives byte-identical files and SHA-256 values (tested in-process and across processes). Identity holds for one interpreter and one locked dependency set: Python 3.14 on Windows (zlib-ng) compresses differently from Python 3.12, so hashes from a workstation run differ from the hashes of the 3.12 job image. The layout cache needs identity between seeds in the job, which holds.
* **Relative dates.** Every date derives from the run date through the banking calendar; the presentation date is a banking day on or before the run date. The run date must lie in the calendar coverage (2026-08-31 to 2027-05-02); otherwise `CalendarCoverageError`.
* **Readable by Document Intelligence.** Every catalogue field of a document type is printed as a label and a value in separate columns (so prebuilt-layout returns key and value in reading order); digital PDFs have a real text layer; scans are image-only. The Arabic text is shaped (`arabic-reshaper`) and reordered (`python-bidi`) and uses fonts with presentation forms.
* **Scan evidence.** A scan has no text layer, so no expected discrepancy depends on one; the tests assert that every evidence document is digital.
* **Charges clause (MT700 field 71D).** Every credit row carries `field_71d_text`, the credit's charges clause (free text; `credit.charges` in a scenario, shared-charges wording in `_bases/std.yaml`, `null` = a credit silent on charges). The oracle derives the payment instruction's `charge_bearer` from it (`oracle.charge_bearer`; `expected.verified_by_oracle.charge_bearer` is compared with it) and `PackInfo.charge_bearer` of the e2e runner carries the same value. HP-1 and HP-4 give `SHAR` (HP-4's credit has no clause), HP-2 `DEBT`, HP-3 `CRED`. `dataset/reference/charge_clauses.json` holds the shared test vectors that the oracle and the product rule (`Demo/src/common/tfdemo_common/charges.py`) are both tested against.
* **Notify party of the bill of lading (field 46A).** The 46A clause for the bill of lading ends in `NOTIFY {bl_notify}`. `credit.bl_notify` is `APPLICANT` by default (wording unchanged for every credit that does not set it) or a party name exactly as the B/L shows it. A scenario that overrides the B/L `notify_party` (SC-1, SC-10, SC-2 with its variants, for the screening hit) must set `credit.bl_notify` to the same name, otherwise the documents conflict with the credit (UCP 600 Art. 14(d)) and the examination rightly reports it. The oracle reads the required notify party from the 46A text (`oracle.credit_view`) and the shown one from the B/L, and reports `data_conflict_with_credit` (material, Art. 14(d)) when they differ (`oracle.notify_mismatch`; `APPLICANT` means the credit's applicant). `verify.evaluate` also lists such B/Ls as `notify_conflicts`, and `verify.compare` fails with a hint to set `credit.bl_notify` unless the scenario expects the conflict.

## Image context for the `ops-runner` job

The job image copies `Demo/data/generator/**` (interfaces section 20.1). The runtime needs only `tfdemo_dataset/`, `fonts/` and `requirements.lock`; exclude `tests/`, `tools/`, `__pycache__/`, and install `requirements.lock` (not the dev lock). `image-context.json` lists the include and exclude patterns for the hooks owner. `Demo/.build/` is outside the context. The seed payload (`Demo/scripts/seed`) runs the generator in the job; INT-1's EICAR file is uploaded only when the operator passes `-IncludeEicar` to `Seed-Demo.ps1`.

## Hash locks

`python Demo/data/generator/tools/lock.py regenerate --mirror <index>` (the `--mirror` is for machines that cannot reach `files.pythonhosted.org`; `verify-public` then proves every pin and sha256 against pypi.org). `python Demo/src/common/tools/locks.py check` also covers both files because it discovers every file that carries `--hash=` pins. Adding the two generator locks to `SPECS` in `locks.py` (owner outside this unit) makes `tools/lock.py` unnecessary.
