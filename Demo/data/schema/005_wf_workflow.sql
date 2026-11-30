-- 005_wf_workflow.sql : workflow tables (schema wf; writer: workflow). Interfaces sections 6, 15 and 16.
-- Not created here (owned by P07, Demo/data/schema/ext/p07): wf.used_nonce, wf.finding_decision, view wf.v_case_state.
--
-- wf.journal is an APPEND-ONLY LEDGER TABLE and a hash chain (tfdemo_common.journal): each entry's prev_hash is the
-- entry_hash of the previous entry of the same presentation, so tampering is detectable even without the ledger.

IF OBJECT_ID(N'wf.presentation', N'U') IS NULL
BEGIN
    CREATE TABLE wf.presentation (
        presentation_ref  varchar(32)   NOT NULL CONSTRAINT pk_wf_presentation PRIMARY KEY,
        credit_ref        varchar(64)   NOT NULL,          -- tfs.lc_master.credit_ref (no cross-schema FK by design)
        presentation_date date          NOT NULL,          -- day 0 in the place of presentation
        place             varchar(64)   NOT NULL CONSTRAINT df_wf_presentation_place DEFAULT 'Dubai',
        amount            decimal(19,4) NOT NULL,
        currency          char(3)       NOT NULL,
        scenario_id       varchar(32)   NULL,              -- set by the seed only
        received_at       datetime2(3)  NOT NULL CONSTRAINT df_wf_presentation_received DEFAULT SYSUTCDATETIME(),
        issue_by          datetime2(3)  NULL,              -- day-5 17:00 local, from tfdemo_common.calendar
        handoff_target_by datetime2(3)  NULL,              -- issue_by minus the handoff lead
        registered_by_oid uniqueidentifier NULL,
        INDEX ix_wf_presentation_credit (credit_ref),
        INDEX ix_wf_presentation_date (presentation_date)
    );
END
GO

IF OBJECT_ID(N'wf.workflow_state', N'U') IS NULL
BEGIN
    CREATE TABLE wf.workflow_state (
        presentation_ref   varchar(32) NOT NULL CONSTRAINT pk_wf_workflow_state PRIMARY KEY,
        state              varchar(32) NOT NULL CONSTRAINT ck_wf_workflow_state_state CHECK (state IN
                           ('RECEIVED','EXTRACTED','UNDER_EXAMINATION','AWAITING_DECISIONS','CLEARED','RELEASED','REFUSED',
                            'SEALED','AWAITING_HSA_RULING','CLOSED_NO_RELEASE')),
        hold_overlay         bit NOT NULL CONSTRAINT df_wf_workflow_state_hold DEFAULT 0,
        stopped_overlay      bit NOT NULL CONSTRAINT df_wf_workflow_state_stopped DEFAULT 0,
        manual_queue_overlay bit NOT NULL CONSTRAINT df_wf_workflow_state_manual DEFAULT 0,
        supervisor_risk    varchar(8)  NOT NULL CONSTRAINT df_wf_workflow_state_risk DEFAULT 'normal'
                           CONSTRAINT ck_wf_workflow_state_risk CHECK (supervisor_risk IN ('normal','high')),
        instance_id        varchar(64) NULL,               -- Durable instance id = presentation_ref
        state_since        datetime2(3) NOT NULL CONSTRAINT df_wf_workflow_state_since DEFAULT SYSUTCDATETIME(),
        updated_at         datetime2(3) NOT NULL CONSTRAINT df_wf_workflow_state_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT fk_wf_workflow_state_pres FOREIGN KEY (presentation_ref) REFERENCES wf.presentation (presentation_ref),
        INDEX ix_wf_workflow_state_state (state)
    );
END
GO

IF OBJECT_ID(N'wf.workflow_event', N'U') IS NULL
BEGIN
    -- Event log behind case replay (FR-WFL-10). event_type values: interfaces section 16.
    CREATE TABLE wf.workflow_event (
        event_id         bigint IDENTITY(1,1) NOT NULL CONSTRAINT pk_wf_workflow_event PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL,
        event_type       varchar(48)  NOT NULL,
        occurred_at      datetime2(3) NOT NULL CONSTRAINT df_wf_workflow_event_at DEFAULT SYSUTCDATETIME(),
        actor            varchar(64)  NOT NULL,            -- oid or app id; never a name
        caught_up        bit          NULL,                -- escalation_fired / breach_fired fired from the past on start
        foundry_run_id   varchar(96)  NULL,
        detail_json      nvarchar(max) NULL CONSTRAINT ck_wf_workflow_event_json CHECK (detail_json IS NULL OR ISJSON(detail_json) = 1),
        INDEX ix_wf_workflow_event_pres (presentation_ref, event_id)
    );
END
GO

IF OBJECT_ID(N'wf.clock', N'U') IS NULL
BEGIN
    CREATE TABLE wf.clock (
        presentation_ref varchar(32)  NOT NULL,
        clock_type       varchar(24)  NOT NULL CONSTRAINT ck_wf_clock_type CHECK (clock_type IN
                         ('escalation_2','escalation_3','escalation_4','handoff_target','issue_by')),
        due_at           datetime2(3) NOT NULL,
        fired_at         datetime2(3) NULL,
        caught_up        bit          NULL,
        CONSTRAINT pk_wf_clock PRIMARY KEY (presentation_ref, clock_type),
        CONSTRAINT fk_wf_clock_pres FOREIGN KEY (presentation_ref) REFERENCES wf.presentation (presentation_ref),
        INDEX ix_wf_clock_due (due_at)
    );
END
GO

IF OBJECT_ID(N'wf.notice', N'U') IS NULL
BEGIN
    -- In-app feed and email send status. Body = case reference, gate, deadline and deep link only, after the tipping-off filter.
    CREATE TABLE wf.notice (
        notice_id        uniqueidentifier NOT NULL CONSTRAINT pk_wf_notice PRIMARY KEY,
        presentation_ref varchar(32)   NOT NULL,
        kind             varchar(24)   NOT NULL,            -- gate_opened | escalation | breach | refusal | ...
        gate             varchar(8)    NULL,
        recipient_oid    uniqueidentifier NOT NULL,
        recipient_role   varchar(64)   NOT NULL,            -- notices go only to holders of the gate's role
        subject          nvarchar(200) NOT NULL,
        body             nvarchar(1000) NOT NULL,
        deadline_at      datetime2(3)  NULL,
        deep_link        nvarchar(400) NULL,
        created_at       datetime2(3)  NOT NULL CONSTRAINT df_wf_notice_created DEFAULT SYSUTCDATETIME(),
        read_at          datetime2(3)  NULL,
        send_status      varchar(12)   NOT NULL CONSTRAINT df_wf_notice_status DEFAULT 'pending'
                         CONSTRAINT ck_wf_notice_status CHECK (send_status IN ('pending','sent','failed','skipped')),
        send_attempted_at datetime2(3) NULL,
        send_detail      varchar(200)  NULL,
        INDEX ix_wf_notice_recipient (recipient_oid, created_at),
        INDEX ix_wf_notice_pres (presentation_ref)
    );
END
GO

IF OBJECT_ID(N'wf.journal', N'U') IS NULL
BEGIN
    CREATE TABLE wf.journal (
        presentation_ref varchar(32)  NOT NULL,
        seq              int          NOT NULL,             -- 1-based per presentation
        event_type       varchar(48)  NOT NULL,
        actor            varchar(64)  NOT NULL,             -- oid or app id
        payload_hash     char(64)     NOT NULL,             -- sha256 of the canonical payload JSON (payload itself is not stored)
        prev_hash        char(64)     NOT NULL,             -- 64 zeros for the first entry
        entry_hash       char(64)     NOT NULL,
        at               datetime2(6) NOT NULL,
        foundry_run_id   varchar(96)  NULL,
        CONSTRAINT pk_wf_journal PRIMARY KEY (presentation_ref, seq),
        CONSTRAINT uq_wf_journal_entry_hash UNIQUE (entry_hash)
    ) WITH (LEDGER = ON (APPEND_ONLY = ON));
END
GO

IF OBJECT_ID(N'wf.decision_record', N'U') IS NULL
BEGIN
    -- Pointer to the sealed decision record in the evidence container, with its SHA-256 (EP-08).
    CREATE TABLE wf.decision_record (
        record_id        uniqueidentifier NOT NULL CONSTRAINT pk_wf_decision_record PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL,
        record_type      varchar(32)  NOT NULL,
        blob_container   varchar(63)  NOT NULL CONSTRAINT df_wf_decision_record_ctr DEFAULT 'evidence',
        blob_name        varchar(256) NOT NULL,
        sha256           char(64)     NOT NULL,
        created_at       datetime2(3) NOT NULL CONSTRAINT df_wf_decision_record_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT uq_wf_decision_record_blob UNIQUE (blob_container, blob_name),
        INDEX ix_wf_decision_record_pres (presentation_ref)
    );
END
GO
