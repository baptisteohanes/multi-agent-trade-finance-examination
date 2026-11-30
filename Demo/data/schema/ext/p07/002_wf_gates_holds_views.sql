-- ext/p07/002_wf_gates_holds_views.sql : P07 objects added by the full presentation state machine (interfaces sections 6, 10.3, 11, 15, 16).
--   * apr.approval_gate.allowed_decisions   the decisions a gate accepts (the signer cannot pick another: a closed gate with a wrong decision would strand the case)
--   * wf.gate_context        the workflow's OWN record of every gate it opened: the evidence hash it computed, the audience and decisions it expects. Event verification
--                            (independent second check, council S3) compares the signed token with THIS row, never with apr.approval_gate
--   * wf.hold_clock          freeze (24 h) and EOCN (5 working days) clocks of every hold, live from the match, never paused; fired by the orchestrator
--   * wf.refusal_submission  the refusal package as built from the approved findings, its intake status and the issuance record (handoff_target_by / issue_by)
--   * narrow read VIEWS      the workflow reads a few bank-system tables that no service API offers to the workflow (credit terms, extracted fields, the screening run behind a
--                            hold, AML alerts, goods classes, Murabaha events and rules, the rulebook index, the approved case, fee quotes). Each is a dbo-owned view in schema wf
--                            over tables owned by dbo, so ownership chaining lets id-workflow (SELECT on schema wf) read it without any grant on the base schema. Every view is a
--                            labelled DEMO SHORTCUT (a bank would serve these through APIs); interfaces section 10.3 lists them. No view exposes a token, an approver identity or a
--                            nonce.
-- Idempotent and GO-split compatible like every schema file (a view is CREATE OR ALTER, alone in its batch). Never edit after the ops-runner applied it: add 003_... instead.
-- Runs after ext/p05 (the views read columns that file adds to scr.*).

IF COL_LENGTH(N'apr.approval_gate', N'allowed_decisions') IS NULL
    ALTER TABLE apr.approval_gate ADD allowed_decisions varchar(120) NULL;           -- comma-separated; NULL = the gate's default decisions
GO

IF OBJECT_ID(N'wf.gate_context', N'U') IS NULL
BEGIN
    CREATE TABLE wf.gate_context (
        gate_id          uniqueidentifier NOT NULL CONSTRAINT pk_wf_gate_context PRIMARY KEY,   -- the id approval-service returned when the gate was opened
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL CONSTRAINT ck_wf_gate_context_gate CHECK (gate IN ('G1','G2','G3','G4','HSA')),
        evidence_hash    char(64)     NOT NULL,
        expected_aud     varchar(16)  NOT NULL CONSTRAINT ck_wf_gate_context_aud CHECK (expected_aud IN ('workflow','notice','hold-release','payment')),
        allowed_decisions varchar(120) NOT NULL,
        outcome          varchar(24)  NULL,                    -- G1: compliant | refusal
        subject_ref      varchar(96)  NULL,                    -- G3: hold_id; G4: fee_quote_id
        opened_at        datetime2(3) NOT NULL CONSTRAINT df_wf_gate_context_opened DEFAULT SYSUTCDATETIME(),
        deadline_at      datetime2(3) NULL,
        status           varchar(10)  NOT NULL CONSTRAINT df_wf_gate_context_status DEFAULT 'open'
                         CONSTRAINT ck_wf_gate_context_status CHECK (status IN ('open','decided','cancelled')),
        decided_token_id uniqueidentifier NULL,
        decided_at       datetime2(3) NULL,
        INDEX ix_wf_gate_context_pres (presentation_ref, gate, status)
    );
END
GO

IF OBJECT_ID(N'wf.hold_clock', N'U') IS NULL
BEGIN
    CREATE TABLE wf.hold_clock (
        presentation_ref varchar(32)  NOT NULL,
        hold_id          varchar(64)  NOT NULL,                -- cbs.hold.hold_id
        clock_type       varchar(8)   NOT NULL CONSTRAINT ck_wf_hold_clock_type CHECK (clock_type IN ('freeze','eocn')),
        started_at       datetime2(3) NOT NULL,
        due_at           datetime2(3) NOT NULL,
        fired_at         datetime2(3) NULL,
        caught_up        bit          NULL,
        CONSTRAINT pk_wf_hold_clock PRIMARY KEY (hold_id, clock_type),
        INDEX ix_wf_hold_clock_pres (presentation_ref)
    );
END
GO

IF OBJECT_ID(N'wf.refusal_submission', N'U') IS NULL
BEGIN
    CREATE TABLE wf.refusal_submission (
        presentation_ref varchar(32)  NOT NULL CONSTRAINT pk_wf_refusal_submission PRIMARY KEY,
        refusal_id       varchar(64)  NOT NULL,
        package_sha256   char(64)     NOT NULL,                -- the G1 token's evidence hash
        package_json     nvarchar(max) NOT NULL CONSTRAINT ck_wf_refusal_package_json CHECK (ISJSON(package_json) = 1),
        g1_token_id      uniqueidentifier NOT NULL,
        status           varchar(12)  NOT NULL CONSTRAINT df_wf_refusal_status DEFAULT 'built'
                         CONSTRAINT ck_wf_refusal_status CHECK (status IN ('built','accepted','rejected','manual')),
        attempts         int          NOT NULL CONSTRAINT df_wf_refusal_attempts DEFAULT 0,
        last_http_status int          NULL,
        last_reason      varchar(64)  NULL,
        accepted_at      datetime2(3) NULL,
        issued_at        datetime2(3) NULL,
        bank_ref         varchar(64)  NULL,
        cannot_issue     bit          NULL,
        export_blob      varchar(256) NULL,                    -- signed export in the exports container (manual queue)
        updated_at       datetime2(3) NOT NULL CONSTRAINT df_wf_refusal_updated DEFAULT SYSUTCDATETIME()
    );
END
GO

CREATE OR ALTER VIEW wf.v_credit_terms
AS
SELECT credit_ref, currency, amount, tolerance_plus_pct, tolerance_minus_pct, expiry_date, latest_shipment_date, presentation_days, product, sharia_clause_flag,
       field_46a_text, field_47a_text, status
FROM tfs.lc_master;
GO

CREATE OR ALTER VIEW wf.v_extracted_field
AS
SELECT f.presentation_ref, f.document_id, d.declared_type, f.field_id, f.page_number, f.value_text, f.original_text, f.translation_text, f.confidence, f.review_status,
       r.submitted_at, r.status AS extraction_status
FROM doc.extracted_field f
JOIN doc.extraction_result r ON r.extraction_id = f.extraction_id
JOIN doc.document d ON d.document_id = f.document_id;
GO

CREATE OR ALTER VIEW wf.v_layout_page
AS
SELECT d.presentation_ref, l.document_id, l.page_number, l.layout_json
FROM doc.layout_page l
JOIN doc.document d ON d.document_id = l.document_id;
GO

CREATE OR ALTER VIEW wf.v_screening_result
AS
SELECT r.run_id, r.presentation_ref, r.moment, r.status, r.overall_outcome, r.started_at,
       x.entity_ref, x.entity_type, x.subject_role, x.outcome, x.matched_entry_ref, x.score, x.tbml_flags_json, x.explain_json
FROM scr.screening_run r
LEFT JOIN scr.screening_result x ON x.run_id = r.run_id;
GO

CREATE OR ALTER VIEW wf.v_aml_alert
AS
SELECT presentation_ref, screening_run_id, alert_type, status
FROM aml.aml_alert;
GO

CREATE OR ALTER VIEW wf.v_goods_class
AS
SELECT presentation_ref, goods_ref, hs_code, classification, needs_human
FROM scr.goods_classification_result;
GO

CREATE OR ALTER VIEW wf.v_murabaha_event
AS
SELECT c.credit_ref, e.contract_id, e.event_type, e.occurred_at
FROM tfs.murabaha_event e
JOIN tfs.contract c ON c.contract_id = e.contract_id;
GO

CREATE OR ALTER VIEW wf.v_murabaha_rule
AS
SELECT rule_id, version_no, rule_json, active
FROM tfs.murabaha_rule;
GO

CREATE OR ALTER VIEW wf.v_rulebook_passage
AS
SELECT snapshot_id, passage_id, corpus, source, clause
FROM tfs.rulebook_passage;
GO

CREATE OR ALTER VIEW wf.v_approved_case
AS
SELECT a.presentation_ref, a.credit_ref, a.beneficiary_id, a.amount, a.currency, a.amount_usd, a.g4_required, a.settlement_ref, b.bank_bic
FROM tfs.approved_case a
LEFT JOIN tfs.beneficiary_record b ON b.beneficiary_id = a.beneficiary_id;
GO

CREATE OR ALTER VIEW wf.v_fee_quote
AS
SELECT fee_quote_id, presentation_ref, amount, currency, quoted_at, expires_at
FROM tfs.fee_quote;
GO
