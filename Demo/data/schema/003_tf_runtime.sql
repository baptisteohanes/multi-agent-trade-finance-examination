-- 003_tf_runtime.sql : workflow runtime tables (schema tf).
-- Copied from the LLD pack `workflow/agent_runtime.sql` (read-only original) and adapted:
--   * `CREATE SCHEMA tf` is in 001; every CREATE TABLE is guarded so the file is re-runnable;
--   * tf.agent_switch gains the computed column `state` ('running' | 'stopped') so layer 1 of the kill switch can be
--     read in the vocabulary of interfaces section 8 while the pack column `enabled` stays unchanged;
--   * a lookup index on tf.step_lease supports the adapters' "active lease for this presentation and agent" read.
-- The tables hold references, versions and decisions, never document content.

IF OBJECT_ID(N'tf.step_lease', N'U') IS NULL
BEGIN
    CREATE TABLE tf.step_lease (               -- written by the workflow before each agent step, read by every adapter
        presentation_ref   varchar(32)  NOT NULL,
        step_id            varchar(32)  NOT NULL,
        agent_name         varchar(32)  NOT NULL,  -- must equal the x-tf-agent header API Management sets from the verified token
        agent_version      varchar(16)  NOT NULL,
        corpus_snapshot    varchar(64)  NULL,      -- search tools use this pin, never a value sent by the model
        thresholds_version varchar(32)  NULL,
        mode               varchar(8)   NOT NULL,  -- shadow | live
        opened_at          datetime2    NOT NULL,
        expires_at         datetime2    NOT NULL,  -- adapters refuse calls after expiry (403)
        closed_at          datetime2    NULL,
        CONSTRAINT pk_step_lease PRIMARY KEY (presentation_ref, step_id, agent_name),
        INDEX ix_step_lease_active (presentation_ref, agent_name, expires_at)
    );
END
GO

IF OBJECT_ID(N'tf.agent_conversation', N'U') IS NULL
BEGIN
    CREATE TABLE tf.agent_conversation (       -- one Foundry conversation per agent step; deleted at sealing
        presentation_ref   varchar(32)  NOT NULL,
        step_id            varchar(32)  NOT NULL,
        agent_name         varchar(32)  NOT NULL,
        conversation_id    varchar(96)  NOT NULL,
        created_at         datetime2    NOT NULL,
        deleted_at         datetime2    NULL,
        CONSTRAINT pk_agent_conversation PRIMARY KEY (presentation_ref, step_id, agent_name)
    );
END
GO

IF OBJECT_ID(N'tf.tool_approval_log', N'U') IS NULL
BEGIN
    CREATE TABLE tf.tool_approval_log (        -- every approval request from an action server and the workflow's decision
        approval_request_id varchar(96) NOT NULL PRIMARY KEY,
        presentation_ref    varchar(32) NOT NULL,
        step_id             varchar(32) NOT NULL,
        agent_name          varchar(32) NOT NULL,
        tool_name           varchar(64) NOT NULL,
        arguments_sha256    char(64)    NOT NULL,  -- arguments themselves go to the decision record, not to this table
        approved            bit         NOT NULL,
        reason              varchar(256) NOT NULL,
        decided_at          datetime2   NOT NULL
    );
END
GO

IF OBJECT_ID(N'tf.agent_proposal', N'U') IS NULL
BEGIN
    CREATE TABLE tf.agent_proposal (           -- validated agent outputs; copied into the sealed decision record
        presentation_ref   varchar(32)  NOT NULL,
        step_id            varchar(32)  NOT NULL,
        agent_name         varchar(32)  NOT NULL,
        agent_version      varchar(16)  NOT NULL,
        instructions_sha256 char(64)    NOT NULL,
        output_json        nvarchar(max) NOT NULL,
        post_checks_json   nvarchar(max) NOT NULL,
        input_tokens       int NULL, cached_input_tokens int NULL, output_tokens int NULL,
        created_at         datetime2    NOT NULL,
        CONSTRAINT pk_agent_proposal PRIMARY KEY (presentation_ref, step_id, agent_name)
    );
END
GO

IF OBJECT_ID(N'tf.agent_switch', N'U') IS NULL
BEGIN
    CREATE TABLE tf.agent_switch (             -- kill switch, layer 1; written only by the workflow (interfaces section 8)
        agent_name  varchar(32)  NOT NULL PRIMARY KEY,
        enabled     bit          NOT NULL,
        changed_by  varchar(128) NOT NULL,
        changed_at  datetime2    NOT NULL,
        reason      varchar(256) NOT NULL,
        state       AS (CASE WHEN enabled = 1 THEN 'running' ELSE 'stopped' END)
    );
END
GO
