-- ext/p05/002_lc_charges_clause.sql : the credit's charges clause (MT700 field 71D) for the release agent's charge_bearer (CS22 demo, turn 260). A new file, never an edit of 001 (the job records the SHA-256 of every applied file).
--   * tfs.lc_master.field_71d_text   free text, optional: who pays the bank charges. NULL = the credit is silent on charges (the release agent then uses SHAR, the UCP 600 art. 37 practice).
--                                    Written by the seed (data/generator, tfdemo_dataset), read by sim-trade-finance (get_approved_case, untrusted_credit_charges) and by the workflow's
--                                    release post-check (through wf.v_credit_terms, ext/p07/004). Free text is untrusted data to agents.
-- Idempotent (guarded ALTER). Existing rows keep NULL until the next seed (the seed replaces the scenario-owned lc_master rows of the credits it generates).

IF COL_LENGTH(N'tfs.lc_master', N'field_71d_text') IS NULL
    ALTER TABLE tfs.lc_master ADD field_71d_text nvarchar(500) NULL;
GO
