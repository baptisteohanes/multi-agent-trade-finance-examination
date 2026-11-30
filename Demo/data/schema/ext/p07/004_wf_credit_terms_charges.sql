-- ext/p07/004_wf_credit_terms_charges.sql : wf.v_credit_terms re-created with one added column, field_71d_text (the credit's charges clause, MT700 field 71D; added to tfs.lc_master by ext/p05/002).
--   The workflow's release post-check reads it to prove that the charge_bearer the release agent submitted is the one the credit's own clause gives (tfdemo_common.charges). The column is
--   appended at the end, so every existing reader of the view keeps working. A new file, never an edit of 002 (the job records the SHA-256 of every applied file).
-- Views are owned by dbo like the table they read; the existing SELECT grant on the view is kept by CREATE OR ALTER. Idempotent (CREATE OR ALTER, alone in its batch).

CREATE OR ALTER VIEW wf.v_credit_terms
AS
SELECT credit_ref, currency, amount, tolerance_plus_pct, tolerance_minus_pct, expiry_date, latest_shipment_date, presentation_days, product, sharia_clause_flag,
       field_46a_text, field_47a_text, status, field_71d_text
FROM tfs.lc_master;
GO
