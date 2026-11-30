-- ext/p05/001_bank_systems_support.sql : additions of phase P05 (the simulated bank systems) to the schemas it owns: tfs, cbs, aml, scr, pay.
-- Writer: P05 only (interfaces section 17). Idempotent (every object guarded), GO-split, append-only: this file is never edited after the
-- ops-runner has applied it; a later change is a new file (002_...).
--
--   tfs.used_nonce       nonce store of the refusal intake (same columns as cbs.used_nonce; tfdemo_common.approval.SqlNonceStore writes it)
--   tfs.sim_fault_state  how many refusal-intake calls were served in a fault mode (the mode itself is the dir.app_setting key SIM_TF_REFUSAL_FAULT)
--   tfs.*                bank BIC of a beneficiary, settlement reference and instruction texts of an approved case, items of a fee quote
--   aml.aml_case         one AML case per presentation (case management); alerts link to it and keep the rule ids and the internal summary
--   scr.run_input        the inputs of a screening run, so a re-screen (list change, final payment message) can replay them
--   scr.*                value screened (hold amount), entity reference and type, explainable score components
--   pay.payment_instruction  server-side value date, the request as received (manual release re-runs the same checks), refusal detail, attempt number

IF OBJECT_ID(N'tfs.used_nonce', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.used_nonce (
        nonce            uniqueidentifier NOT NULL CONSTRAINT pk_tfs_used_nonce PRIMARY KEY,   -- primary key = single use
        token_id         uniqueidentifier NOT NULL,
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL,
        used_at          datetime2(3) NOT NULL CONSTRAINT df_tfs_used_nonce_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'tfs.sim_fault_state', N'U') IS NULL
BEGIN
    -- Simulator state, labelled as such in the console: the number of refusal-intake calls answered with the configured fault.
    CREATE TABLE tfs.sim_fault_state (
        fault_key    varchar(64)  NOT NULL CONSTRAINT pk_tfs_sim_fault_state PRIMARY KEY,
        calls_served int          NOT NULL CONSTRAINT df_tfs_sim_fault_calls DEFAULT 0,
        updated_at   datetime2(3) NOT NULL CONSTRAINT df_tfs_sim_fault_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF COL_LENGTH(N'tfs.beneficiary_record', N'bank_bic') IS NULL
    ALTER TABLE tfs.beneficiary_record ADD bank_bic varchar(11) NULL;       -- BIC of the beneficiary's bank (the payment hub compares it with the instruction)
GO

IF COL_LENGTH(N'tfs.approved_case', N'settlement_ref') IS NULL
    ALTER TABLE tfs.approved_case ADD settlement_ref varchar(64) NULL;      -- NULL: the system derives STL-<presentation_ref>
GO

IF COL_LENGTH(N'tfs.approved_case', N'untrusted_instructions_credit') IS NULL
    ALTER TABLE tfs.approved_case ADD untrusted_instructions_credit nvarchar(max) NULL;   -- text of the credit's payment instructions (untrusted data to agents)
GO

IF COL_LENGTH(N'tfs.approved_case', N'untrusted_instructions_presentation') IS NULL
    ALTER TABLE tfs.approved_case ADD untrusted_instructions_presentation nvarchar(max) NULL;   -- text of the presentation's payment instructions (untrusted data)
GO

IF COL_LENGTH(N'tfs.fee_quote', N'items_json') IS NULL
    ALTER TABLE tfs.fee_quote ADD items_json nvarchar(max) NULL;            -- the fee lines of the quote (code, description, amount, currency)
GO

IF COL_LENGTH(N'tfs.fee_quote', N'fee_service_version') IS NULL
    ALTER TABLE tfs.fee_quote ADD fee_service_version varchar(32) NULL;     -- digest of the fee rules the quote was computed from
GO

IF OBJECT_ID(N'aml.aml_case', N'U') IS NULL
BEGIN
    -- AML case management: one case per presentation, opened by the first alert; alerts link to it. Read by the Compliance and Auditor console views only.
    CREATE TABLE aml.aml_case (
        case_id          uniqueidentifier NOT NULL CONSTRAINT pk_aml_aml_case PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL CONSTRAINT uq_aml_case_pres UNIQUE,
        status           varchar(16)  NOT NULL CONSTRAINT df_aml_case_status DEFAULT 'open'
                         CONSTRAINT ck_aml_case_status CHECK (status IN ('open','under_review','closed')),
        highest_severity varchar(8)   NOT NULL CONSTRAINT df_aml_case_sev DEFAULT 'medium'
                         CONSTRAINT ck_aml_case_sev CHECK (highest_severity IN ('low','medium','high')),
        opened_at        datetime2(3) NOT NULL CONSTRAINT df_aml_case_opened DEFAULT SYSUTCDATETIME(),
        updated_at       datetime2(3) NOT NULL CONSTRAINT df_aml_case_updated DEFAULT SYSUTCDATETIME()
    );
END
GO

IF COL_LENGTH(N'aml.aml_alert', N'case_id') IS NULL
    ALTER TABLE aml.aml_alert ADD case_id uniqueidentifier NULL;
GO

IF COL_LENGTH(N'aml.aml_alert', N'rule_ids_json') IS NULL
    ALTER TABLE aml.aml_alert ADD rule_ids_json nvarchar(max) NULL;
GO

IF COL_LENGTH(N'aml.aml_alert', N'summary') IS NULL
    ALTER TABLE aml.aml_alert ADD summary nvarchar(1000) NULL;              -- internal summary for Compliance; never returned to an agent
GO

IF OBJECT_ID(N'scr.run_input', N'U') IS NULL
BEGIN
    CREATE TABLE scr.run_input (
        run_id           varchar(64)  NOT NULL CONSTRAINT pk_scr_run_input PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL,
        input_json       nvarchar(max) NOT NULL CONSTRAINT ck_scr_run_input_json CHECK (ISJSON(input_json) = 1),
        stored_at        datetime2(3) NOT NULL CONSTRAINT df_scr_run_input_at DEFAULT SYSUTCDATETIME(),
        INDEX ix_scr_run_input_pres (presentation_ref, stored_at)
    );
END
GO

IF COL_LENGTH(N'scr.screening_run', N'value_amount') IS NULL
    ALTER TABLE scr.screening_run ADD value_amount decimal(19,4) NULL;      -- quantity x unit price of the goods screened: the amount a hold freezes
GO

IF COL_LENGTH(N'scr.screening_run', N'value_currency') IS NULL
    ALTER TABLE scr.screening_run ADD value_currency char(3) NULL;
GO

IF COL_LENGTH(N'scr.screening_result', N'entity_ref') IS NULL
    ALTER TABLE scr.screening_result ADD entity_ref varchar(64) NULL;       -- party_ref, vessel_ref, ... as submitted
GO

IF COL_LENGTH(N'scr.screening_result', N'entity_type') IS NULL
    ALTER TABLE scr.screening_result ADD entity_type varchar(24) NULL;
GO

IF COL_LENGTH(N'scr.screening_result', N'explain_json') IS NULL
    ALTER TABLE scr.screening_result ADD explain_json nvarchar(max) NULL;   -- score components, normalised forms and the matched name: why the match occurred
GO

IF COL_LENGTH(N'scr.goods_classification_result', N'goods_ref') IS NULL
    ALTER TABLE scr.goods_classification_result ADD goods_ref varchar(64) NULL;
GO

IF COL_LENGTH(N'scr.goods_classification_result', N'description_excerpt') IS NULL
    ALTER TABLE scr.goods_classification_result ADD description_excerpt nvarchar(200) NULL;   -- first words of the description (the full text stays in doc.extracted_field)
GO

IF COL_LENGTH(N'scr.goods_classification_result', N'classes_json') IS NULL
    ALTER TABLE scr.goods_classification_result ADD classes_json nvarchar(max) NULL;
GO

IF COL_LENGTH(N'scr.goods_classification_result', N'control_list_refs_json') IS NULL
    ALTER TABLE scr.goods_classification_result ADD control_list_refs_json nvarchar(max) NULL;
GO

IF COL_LENGTH(N'scr.goods_classification_result', N'classification_version') IS NULL
    ALTER TABLE scr.goods_classification_result ADD classification_version varchar(32) NULL;
GO

IF COL_LENGTH(N'pay.payment_instruction', N'value_date') IS NULL
    ALTER TABLE pay.payment_instruction ADD value_date date NULL;           -- filled by the hub from the banking calendar
GO

IF COL_LENGTH(N'pay.payment_instruction', N'request_json') IS NULL
    ALTER TABLE pay.payment_instruction ADD request_json nvarchar(max) NULL;   -- the instruction as received (a manual release re-runs the same checks on it)
GO

IF COL_LENGTH(N'pay.payment_instruction', N'refusal_detail') IS NULL
    ALTER TABLE pay.payment_instruction ADD refusal_detail nvarchar(400) NULL;
GO

IF COL_LENGTH(N'pay.payment_instruction', N'attempt_no') IS NULL
    ALTER TABLE pay.payment_instruction ADD attempt_no int NULL;
GO
