-- ext/p07/001_wf_nonce_decision_views.sql : P07-owned objects of interfaces sections 6.2, 7.4, 10.1 and 10.3.
--   * wf.used_nonce          nonce store of the workflow as acting system (same columns as cbs.used_nonce: tfdemo_common.approval.SqlNonceStore writes
--                            nonce, token_id, presentation_ref, gate; used_at defaults)
--   * wf.finding_decision    examiner decisions on findings; the editor oid is the maker of G1 maker-checker (editor is not approver, interfaces section 18);
--                            read by approval-service (grants.template.sql)
--   * wf.v_case_state        narrow read of the case state for the adapters' get_case_state (demo shortcut, interfaces 10.3)
--   * apr.v_gate_status      narrow read of gate status (no token, no approver identity) for get_case_state and the approved-case view
-- Idempotent and GO-split compatible like every schema file (a view is CREATE OR ALTER, alone in its batch). Never edit after the ops-runner applied it: add 002_... instead.
-- Views are owned by dbo like the tables they read, so ownership chaining lets the adapters' user read the view without any grant on the base tables.

IF OBJECT_ID(N'wf.used_nonce', N'U') IS NULL
BEGIN
    CREATE TABLE wf.used_nonce (
        nonce            uniqueidentifier NOT NULL CONSTRAINT pk_wf_used_nonce PRIMARY KEY,   -- primary key = single use
        token_id         uniqueidentifier NOT NULL,
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL,
        used_at          datetime2(3) NOT NULL CONSTRAINT df_wf_used_nonce_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'wf.finding_decision', N'U') IS NULL
BEGIN
    -- One row per examiner action on a finding. The identity is an oid from the forwarded user token (never from the request body).
    -- action 'edit' makes the row's editor the MAKER of that finding: the same person cannot approve it at G1 (SELF_APPROVAL).
    CREATE TABLE wf.finding_decision (
        decision_id      uniqueidentifier NOT NULL CONSTRAINT pk_wf_finding_decision PRIMARY KEY,
        presentation_ref varchar(32)   NOT NULL,
        finding_id       varchar(64)   NOT NULL,
        action           varchar(8)    NOT NULL CONSTRAINT ck_wf_finding_decision_action CHECK (action IN ('accept','edit','reject')),
        editor_oid       uniqueidentifier NOT NULL,
        editor_upn       varchar(256)  NOT NULL,
        reason_code      varchar(32)   NULL,
        edited_text      nvarchar(max) NULL,
        decided_at       datetime2(3)  NOT NULL CONSTRAINT df_wf_finding_decision_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT fk_wf_finding_decision_pres FOREIGN KEY (presentation_ref) REFERENCES wf.presentation (presentation_ref),
        INDEX ix_wf_finding_decision_finding (presentation_ref, finding_id, decided_at)
    );
END
GO

CREATE OR ALTER VIEW wf.v_case_state
AS
SELECT
    p.presentation_ref,
    p.credit_ref,
    p.presentation_date,
    p.place,
    s.state,
    s.hold_overlay,
    s.stopped_overlay,
    s.manual_queue_overlay,
    s.supervisor_risk,
    s.state_since,
    p.issue_by,
    p.handoff_target_by,
    (SELECT MIN(c.due_at) FROM wf.clock c WHERE c.presentation_ref = p.presentation_ref AND c.fired_at IS NULL AND c.clock_type <> 'handoff_target') AS next_clock_due_at
FROM wf.presentation p
JOIN wf.workflow_state s ON s.presentation_ref = p.presentation_ref;
GO

CREATE OR ALTER VIEW apr.v_gate_status
AS
SELECT
    g.gate_id,
    g.presentation_ref,
    g.gate,
    g.status,
    g.required_role,
    g.opened_at,
    g.deadline,
    g.closed_at,
    t.decision,
    t.aud            AS token_audience,
    t.signed_at
FROM apr.approval_gate g
LEFT JOIN apr.approval_token t ON t.gate_id = g.gate_id;
GO
