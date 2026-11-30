-- grants.template.sql : per-service SQL grants, as a TEMPLATE for P10-T03 (it renders `Demo/scripts/hooks/ops-runner/payload/grants/grants.sql`).
-- NOT applied by the ops-runner `schema` mode (it applies only the numbered files and ext/<phase>/ files). The `sql-users` mode creates the
-- contained users by SID first and then runs the rendered file.
--
-- Placeholder: {{ENV}} = the azd environment name, so a user is [id-<service>-{{ENV}}] (interfaces section 12.1).
-- Idempotent and GO-split compatible: GRANT and DENY are repeatable; a section runs only when its user exists; an object that a later phase creates
-- (views and tables in ext/<phase>) is granted only when it exists, so the rendered file can be re-run after each phase (`sql-users` again).
--
-- Principle (interfaces section 10.1 and 10.3): each service has SELECT, INSERT, UPDATE, DELETE on its OWN schema(s) and only the read-only
-- cross-schema grants listed in section 10.3. There is no cross-schema write. Every cross-schema read is a labelled demo shortcut.
-- The ops-runner identity is the SQL Entra administrator and has no contained user.

-- ============================== workflow (schemas tf, wf) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-workflow-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::tf TO [id-workflow-{{ENV}}];
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::wf TO [id-workflow-{{ENV}}];
    -- ext/p07: the dbo-owned narrow views in schema wf (v_credit_terms, v_extracted_field, v_layout_page, v_screening_result, v_aml_alert, v_goods_class, v_murabaha_event, v_murabaha_rule,
    -- v_rulebook_passage, v_approved_case, v_fee_quote) read bank tables of other schemas (all owned by dbo). The grant on SCHEMA::wf above already covers them, and ownership chaining lets id-workflow
    -- read them without any grant on tfs, scr, aml, cbs or doc: NO further grant is added here (adding one would widen the demo shortcut).
    GRANT SELECT ON OBJECT::apr.approval_token TO [id-workflow-{{ENV}}];           -- demo shortcut: acting systems read the token ledger
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-workflow-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.calendar_place TO [id-workflow-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.holiday_calendar TO [id-workflow-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.fx_rate TO [id-workflow-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.user_directory TO [id-workflow-{{ENV}}];          -- notice recipients
END
GO

-- ============================== approval-service (schema apr) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-approval-service-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::apr TO [id-approval-service-{{ENV}}];
    DENY UPDATE, DELETE ON OBJECT::apr.approval_token TO [id-approval-service-{{ENV}}];   -- append-only ledger; defence in depth
    GRANT SELECT ON OBJECT::wf.presentation TO [id-approval-service-{{ENV}}];             -- gate context
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-approval-service-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.fx_rate TO [id-approval-service-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.user_directory TO [id-approval-service-{{ENV}}];
    IF OBJECT_ID(N'wf.finding_decision', N'U') IS NOT NULL                                -- ext/p07: G1 maker-checker (editor is not approver)
        GRANT SELECT ON OBJECT::wf.finding_decision TO [id-approval-service-{{ENV}}];
END
GO

-- ============================== docs-service (schema doc) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-docs-service-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::doc TO [id-docs-service-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-docs-service-{{ENV}}];
    IF OBJECT_ID(N'wf.v_case_state') IS NOT NULL                                          -- ext/p07: fields_locked (a field review is refused once the examination input was frozen)
        GRANT SELECT ON OBJECT::wf.v_case_state TO [id-docs-service-{{ENV}}];
END
GO

-- ============================== sim-trade-finance (schema tfs) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-sim-trade-finance-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::tfs TO [id-sim-trade-finance-{{ENV}}];
    GRANT SELECT ON OBJECT::apr.approval_token TO [id-sim-trade-finance-{{ENV}}];         -- demo shortcut: refusal intake verifies the G1 token itself
    GRANT SELECT ON OBJECT::cbs.hold TO [id-sim-trade-finance-{{ENV}}];                   -- demo shortcut: approved-case view
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-sim-trade-finance-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.calendar_place TO [id-sim-trade-finance-{{ENV}}];         -- banking calendar (value dates, refusal clocks)
    GRANT SELECT ON OBJECT::dir.holiday_calendar TO [id-sim-trade-finance-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.fx_rate TO [id-sim-trade-finance-{{ENV}}];
    IF OBJECT_ID(N'apr.v_gate_status') IS NOT NULL                                        -- ext/p07
        GRANT SELECT ON OBJECT::apr.v_gate_status TO [id-sim-trade-finance-{{ENV}}];
END
GO

-- ============================== sim-core-banking (schemas cbs, aml) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-sim-core-banking-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::cbs TO [id-sim-core-banking-{{ENV}}];
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::aml TO [id-sim-core-banking-{{ENV}}];
    GRANT SELECT ON OBJECT::apr.approval_token TO [id-sim-core-banking-{{ENV}}];          -- demo shortcut: hold-release rebuilds the signer set itself
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-sim-core-banking-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.calendar_place TO [id-sim-core-banking-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.holiday_calendar TO [id-sim-core-banking-{{ENV}}];        -- EOCN clock in working days
    GRANT SELECT ON OBJECT::scr.screening_run TO [id-sim-core-banking-{{ENV}}];           -- demo shortcut (P05): a hold or an alert must rest on its screening run
    GRANT SELECT ON OBJECT::scr.screening_result TO [id-sim-core-banking-{{ENV}}];
    GRANT SELECT ON OBJECT::scr.goods_classification_result TO [id-sim-core-banking-{{ENV}}];
END
GO

-- ============================== sim-screening (schema scr) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-sim-screening-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::scr TO [id-sim-screening-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-sim-screening-{{ENV}}];
END
GO

-- ============================== sim-payment-hub (schema pay) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-sim-payment-hub-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT, INSERT, UPDATE, DELETE ON SCHEMA::pay TO [id-sim-payment-hub-{{ENV}}];
    GRANT SELECT ON OBJECT::apr.approval_token TO [id-sim-payment-hub-{{ENV}}];           -- demo shortcut: hub rebuilds the signer set itself
    GRANT SELECT ON OBJECT::cbs.hold TO [id-sim-payment-hub-{{ENV}}];                     -- demo shortcut: refuse payment while a hold is open
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-sim-payment-hub-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.calendar_place TO [id-sim-payment-hub-{{ENV}}];           -- banking calendar (value date, cut-off)
    GRANT SELECT ON OBJECT::dir.holiday_calendar TO [id-sim-payment-hub-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.fx_rate TO [id-sim-payment-hub-{{ENV}}];                  -- G4 limit conversion
    GRANT SELECT ON OBJECT::tfs.approved_case TO [id-sim-payment-hub-{{ENV}}];            -- demo shortcut (P05): the instruction must rest on an approved case
    GRANT SELECT ON OBJECT::tfs.lc_master TO [id-sim-payment-hub-{{ENV}}];                -- demo shortcut (P05): the credit of the case
    GRANT SELECT ON OBJECT::tfs.beneficiary_record TO [id-sim-payment-hub-{{ENV}}];       -- demo shortcut (P05): verified beneficiary
    GRANT SELECT ON OBJECT::tfs.fee_quote TO [id-sim-payment-hub-{{ENV}}];                -- demo shortcut (P05): fee-quote expiry
END
GO

-- ============================== workbench (read-only everywhere; no write on any schema) ==============================
-- P13 M2 (least privilege): the workbench code only READS (repository.py: fx_rate, calendar_place, holiday_calendar and, through tfdemo_common.appsettings, app_setting) and writes nothing in SQL: every
-- change goes through the owning service's API. Its dir defaults (ext/p09/001: WORKBENCH_LIST_LIMIT, NOTICE_FEED_LIMIT, insert-if-absent) are inserted by the ops-runner `schema` mode, which runs as the
-- SQL administrator, so the workbench needs no INSERT either. A schema-wide DENY of INSERT, UPDATE and DELETE on dir keeps it that way: a compromised workbench cannot change a `SIM_*` switch, the G4
-- limit or any other setting (interfaces 10.1: no workbench route writes a switch), and no future dir table is writable by it by accident. DENY wins over any grant.
IF DATABASE_PRINCIPAL_ID(N'id-workbench-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-workbench-{{ENV}}];                    -- the shared settings loader (limits, clock parameters)
    GRANT SELECT ON OBJECT::dir.calendar_place TO [id-workbench-{{ENV}}];                 -- calendar view
    GRANT SELECT ON OBJECT::dir.holiday_calendar TO [id-workbench-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.fx_rate TO [id-workbench-{{ENV}}];                        -- synthetic FX table of the rules view
    DENY INSERT, UPDATE, DELETE ON SCHEMA::dir TO [id-workbench-{{ENV}}];                 -- no write on dir, whatever a later phase adds there
    IF OBJECT_ID(N'dir.user_directory', N'U') IS NOT NULL DENY SELECT ON OBJECT::dir.user_directory TO [id-workbench-{{ENV}}];       -- the workbench has no use for the persona directory
    DENY INSERT, UPDATE, DELETE ON SCHEMA::wf TO [id-workbench-{{ENV}}];                  -- read-only on the schemas it reads
    DENY INSERT, UPDATE, DELETE ON SCHEMA::tf TO [id-workbench-{{ENV}}];
    DENY INSERT, UPDATE, DELETE ON SCHEMA::doc TO [id-workbench-{{ENV}}];
    DENY INSERT, UPDATE, DELETE ON SCHEMA::apr TO [id-workbench-{{ENV}}];
    GRANT SELECT ON SCHEMA::wf TO [id-workbench-{{ENV}}];                                 -- demo shortcut: replay, queue, KPI
    GRANT SELECT ON SCHEMA::tf TO [id-workbench-{{ENV}}];
    GRANT SELECT ON OBJECT::apr.approval_gate TO [id-workbench-{{ENV}}];                  -- gates only: no schema-wide grant on apr (the ledger table is also denied below)
    GRANT SELECT ON SCHEMA::doc TO [id-workbench-{{ENV}}];
    -- ext/p07 (architect finding Q18): the schema-level grant on wf above also covers the dbo-owned bank views of ext/p07 (screening, AML, extraction, approved-case data) and the nonce table.
    -- The workbench repository never reads them (it reads only wf.presentation, workflow_state, workflow_event, clock, notice, journal, decision_record, finding_decision), so each is denied
    -- explicitly. A DENY wins over the schema grant. Each DENY runs only when the object exists, so the rendered file can be re-run after each phase (`sql-users` again).
    IF OBJECT_ID(N'wf.v_credit_terms', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_credit_terms TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_extracted_field', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_extracted_field TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_layout_page', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_layout_page TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_screening_result', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_screening_result TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_aml_alert', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_aml_alert TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_goods_class', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_goods_class TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_murabaha_event', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_murabaha_event TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_murabaha_rule', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_murabaha_rule TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_rulebook_passage', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_rulebook_passage TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_approved_case', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_approved_case TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.v_fee_quote', N'V') IS NOT NULL DENY SELECT ON OBJECT::wf.v_fee_quote TO [id-workbench-{{ENV}}];
    IF OBJECT_ID(N'wf.used_nonce', N'U') IS NOT NULL DENY SELECT ON OBJECT::wf.used_nonce TO [id-workbench-{{ENV}}];         -- the consumed approval nonces never reach the workbench
    DENY SELECT ON OBJECT::apr.approval_token TO [id-workbench-{{ENV}}];                  -- the signed JWS, the nonce and the key id never reach the workbench; it reads the view (ext/p09)
    IF OBJECT_ID(N'apr.v_token_public') IS NOT NULL                                       -- ext/p09: the ledger without token_jws, nonce, kid and evidence hash
        GRANT SELECT ON OBJECT::apr.v_token_public TO [id-workbench-{{ENV}}];
END
GO

-- ============================== mcp-adapters (owns no schema; reads only) ==============================
IF DATABASE_PRINCIPAL_ID(N'id-mcp-adapters-{{ENV}}') IS NOT NULL
BEGIN
    GRANT SELECT ON OBJECT::tf.step_lease TO [id-mcp-adapters-{{ENV}}];                   -- every tool refuses a call without an active lease
    GRANT SELECT ON OBJECT::tfs.rulebook_passage TO [id-mcp-adapters-{{ENV}}];            -- search_rulebook, search_sharia_corpus
    GRANT SELECT ON OBJECT::tfs.murabaha_rule TO [id-mcp-adapters-{{ENV}}];               -- check_murabaha_sequence (the rules are rows)
    GRANT SELECT ON OBJECT::dir.app_setting TO [id-mcp-adapters-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.calendar_place TO [id-mcp-adapters-{{ENV}}];
    GRANT SELECT ON OBJECT::dir.holiday_calendar TO [id-mcp-adapters-{{ENV}}];            -- get_case_state
    IF OBJECT_ID(N'wf.v_case_state') IS NOT NULL                                          -- ext/p07
        GRANT SELECT ON OBJECT::wf.v_case_state TO [id-mcp-adapters-{{ENV}}];
    IF OBJECT_ID(N'apr.v_gate_status') IS NOT NULL                                        -- ext/p07
        GRANT SELECT ON OBJECT::apr.v_gate_status TO [id-mcp-adapters-{{ENV}}];
    IF OBJECT_ID(N'wf.v_case_findings') IS NOT NULL                                       -- ext/p07: finding counts of get_case_state, no finding text and no examiner identity
        GRANT SELECT ON OBJECT::wf.v_case_findings TO [id-mcp-adapters-{{ENV}}];
END
GO
