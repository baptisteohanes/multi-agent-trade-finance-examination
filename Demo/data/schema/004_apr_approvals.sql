-- 004_apr_approvals.sql : approval gates, the append-only token ledger and the signer history (schema apr; writer: approval-service).
-- Interfaces sections 7, 10.3, 11 and 18.
--
-- apr.approval_token is an APPEND-ONLY LEDGER TABLE (PR-08 proved ledger tables work on the serverless database):
-- UPDATE and DELETE are refused by the engine, so no grant can make the token record mutable. Consequences for writers:
--   * always INSERT with an explicit column list (ledger tables add hidden system columns);
--   * a ledger table has no foreign keys here (gate_id is a plain column) to keep the table creation portable;
--   * a reset of demo data cannot DELETE from it (see the change record, open question on the reset mode).
-- Tokens carry no secret: they are signed claims. The compact JWS is stored so that acting systems can verify it themselves.

IF OBJECT_ID(N'apr.approval_gate', N'U') IS NULL
BEGIN
    CREATE TABLE apr.approval_gate (
        gate_id          uniqueidentifier NOT NULL CONSTRAINT pk_apr_approval_gate PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL CONSTRAINT ck_apr_approval_gate_gate CHECK (gate IN ('G1','G2','G3','G4','HSA')),
        opened_at        datetime2(3) NOT NULL CONSTRAINT df_apr_approval_gate_opened DEFAULT SYSUTCDATETIME(),
        evidence_hash    char(64)     NOT NULL,
        required_role    varchar(64)  NOT NULL,
        deadline         datetime2(3) NULL,
        status           varchar(12)  NOT NULL CONSTRAINT df_apr_approval_gate_status DEFAULT 'open'
                         CONSTRAINT ck_apr_approval_gate_status CHECK (status IN ('open','signed','cancelled','expired')),
        closed_at        datetime2(3) NULL,
        INDEX ix_apr_approval_gate_pres (presentation_ref, gate)
    );
END
GO

-- At most one open gate of a kind per presentation (a gate is re-opened only after the previous one is closed).
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'uq_apr_approval_gate_open' AND object_id = OBJECT_ID(N'apr.approval_gate'))
    CREATE UNIQUE INDEX uq_apr_approval_gate_open ON apr.approval_gate (presentation_ref, gate) WHERE status = 'open';
GO

IF OBJECT_ID(N'apr.approval_token', N'U') IS NULL
BEGIN
    CREATE TABLE apr.approval_token (
        token_id         uniqueidentifier NOT NULL CONSTRAINT pk_apr_approval_token PRIMARY KEY,   -- = claim jti
        gate_id          uniqueidentifier NOT NULL,
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL CONSTRAINT ck_apr_approval_token_gate CHECK (gate IN ('G1','G2','G3','G4','HSA')),
        aud              varchar(16)  NOT NULL CONSTRAINT ck_apr_approval_token_aud CHECK (aud IN ('workflow','notice','hold-release','payment')),
        decision         varchar(48)  NOT NULL,
        evidence_hash    char(64)     NOT NULL,
        approver_oid     uniqueidentifier NOT NULL,
        approver_upn     varchar(256) NOT NULL,
        role             varchar(64)  NOT NULL,
        nonce            uniqueidentifier NOT NULL CONSTRAINT uq_apr_approval_token_nonce UNIQUE,
        kid              varchar(256) NOT NULL,
        iat_utc          datetime2(0) NOT NULL,
        exp_utc          datetime2(0) NOT NULL,
        auth_time_utc    datetime2(0) NOT NULL,
        token_jws        varchar(max) NOT NULL,                                                      -- compact ES256 JWS as signed
        signed_at        datetime2(3) NOT NULL CONSTRAINT df_apr_approval_token_signed DEFAULT SYSUTCDATETIME(),
        INDEX ix_apr_approval_token_pres (presentation_ref, gate)
    ) WITH (LEDGER = ON (APPEND_ONLY = ON));
END
GO

IF OBJECT_ID(N'apr.signer_history', N'U') IS NULL
BEGIN
    -- Convenience index of who signed what. NEVER the sole SoD source for an acting system (interfaces section 11).
    CREATE TABLE apr.signer_history (
        token_id         uniqueidentifier NOT NULL CONSTRAINT pk_apr_signer_history PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL,
        approver_oid     uniqueidentifier NOT NULL,
        role             varchar(64)  NOT NULL,
        signed_at        datetime2(3) NOT NULL CONSTRAINT df_apr_signer_history_at DEFAULT SYSUTCDATETIME(),
        INDEX ix_apr_signer_history_pres (presentation_ref, approver_oid)
    );
END
GO
