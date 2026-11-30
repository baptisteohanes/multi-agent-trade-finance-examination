# `Demo/data/schema`: database schema of `sqldb-tfdemo`

One Azure SQL serverless database, ten schemas, one owning service per schema ([interfaces.md section 10](../../docs/architecture/interfaces.md)).
The database is private: the operator machine never connects. The `ops-runner` job (mode `schema`) applies these files.

| File | Content |
|---|---|
| `001_schemas.sql` | the ten schemas |
| `002_dir_reference.sql` | `dir`: settings, user directory, calendar place and holidays, FX rates, daily counter (dropped again by `ext/p07/005`) |
| `003_tf_runtime.sql` | `tf`: the LLD pack runtime tables (step lease, conversations, tool approvals, proposals, kill-switch layer 1) |
| `004_apr_approvals.sql` | `apr`: gates, the **append-only ledger** of signed tokens, signer history |
| `005_wf_workflow.sql` | `wf`: presentation, state, event log, clocks, notices, the **append-only, hash-chained journal**, decision records |
| `006_doc_documents.sql` | `doc`: documents, layout pages, field catalogue, extraction, field review |
| `007_tfs_trade_finance.sql` | `tfs`: LC master and amendments, contracts, Murabaha events and rules, fees, refusal intake, approved case, rulebook passages |
| `008_cbs_aml.sql` | `cbs`, `aml`: holds, hold clocks, nonce store, AML alerts |
| `009_scr_screening.sql` | `scr`: list versions and entries, config, TBML rules, reference data, goods classification, runs and results |
| `010_pay_hub.sql` | `pay`: payment instructions, nonce store, exceptions |
| `011_fulltext.sql` | full-text catalog and index on `tfs.rulebook_passage` |
| `012_defaults.sql` | configuration defaults (insert-if-absent): daily ceiling 48 (deleted again by `ext/p07/005`), G4 limit, clock settings, FX table, six kill-switch rows |
| `templates/grants.template.sql` | per-service grants for P10-T03 (not applied by the `schema` mode) |
| `ext/<phase>/NNN_<name>.sql` | later phases' additions (P05 to P11); each folder has exactly one writer |

**(changed, 2026-11-27)** The daily presentation ceiling (council K3) is removed at the product owner's request. `002` and `012` are applied files and stay as they are; `ext/p07/005_drop_daily_ceiling.sql` drops `dir.daily_counter` and deletes the `MAX_PRESENTATIONS_PER_DAY` setting, idempotently, on new and existing databases.

## Rules for every file

* **Idempotent.** Each `CREATE TABLE`, index and full-text object is guarded; seed rows are insert-if-absent. A re-run changes nothing and never re-arms a stopped kill switch.
* **`GO`-split compatible.** A line holding only `GO` ends a batch; each batch is self-contained (`tfdemo_common.sqlscript.split_batches` is the reference splitter).
* **Never edited after it has been applied** by the job (it records each file's SHA-256 and refuses a changed file). A change is a new file: a number above the last in this folder for P04, or an `ext/<phase>/` file for a later phase.
* **No seed or scenario data** here (users, holidays, LC masters, lists, rulebook): P11 owns it.
* **No health, poll or timer query** against SQL (council K1): the database auto-pauses after 60 idle minutes.
* **Append-only ledgers** (`apr.approval_token`, `wf.journal`) refuse UPDATE and DELETE in the engine. Insert with an explicit column list. A demo reset cannot DELETE from them.
* **Ext files that other code depends on.** `wf.used_nonce` (P07) and `tfs.used_nonce` (P05) must have the same columns as `cbs.used_nonce`: `nonce uniqueidentifier PRIMARY KEY, token_id uniqueidentifier, presentation_ref varchar(32), gate varchar(8), used_at datetime2(3) DEFAULT SYSUTCDATETIME()`, because `tfdemo_common.approval.SqlNonceStore` writes `(nonce, token_id, presentation_ref, gate)`.

Offline checks: `python -m pytest tests/test_schema_files.py` from `Demo/src/common`.
