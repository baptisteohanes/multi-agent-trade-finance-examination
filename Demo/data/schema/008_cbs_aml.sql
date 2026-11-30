-- 008_cbs_aml.sql : core banking holds and AML case management (schemas cbs and aml; writer: sim-core-banking).
-- cbs.used_nonce is the acting-system nonce store for the `hold-release` token (interfaces section 7.4).
-- The hold-release verification (tfdemo_common.approval) records the nonce in the same transaction as the release.

IF OBJECT_ID(N'cbs.hold', N'U') IS NULL
BEGIN
    CREATE TABLE cbs.hold (
        hold_id          uniqueidentifier NOT NULL CONSTRAINT pk_cbs_hold PRIMARY KEY,
        presentation_ref varchar(32)   NOT NULL,
        screening_run_id varchar(64)   NOT NULL,                -- scr.screening_run.run_id (no cross-schema FK)
        amount           decimal(19,4) NOT NULL,
        currency         char(3)       NOT NULL,
        reason_code      varchar(32)   NOT NULL,                -- internal code; never shown to the relationship manager
        placed_by_agent  varchar(32)   NOT NULL,
        placed_at        datetime2(3)  NOT NULL CONSTRAINT df_cbs_hold_placed DEFAULT SYSUTCDATETIME(),
        status           varchar(8)    NOT NULL CONSTRAINT df_cbs_hold_status DEFAULT 'open'
                         CONSTRAINT ck_cbs_hold_status CHECK (status IN ('open','released')),
        released_at      datetime2(3)  NULL,
        release_token_id uniqueidentifier NULL,                 -- the G3 `hold-release` token that released it
        CONSTRAINT uq_cbs_hold_run UNIQUE (presentation_ref, screening_run_id),   -- place_hold is idempotent per run
        INDEX ix_cbs_hold_pres_status (presentation_ref, status)
    );
END
GO

IF OBJECT_ID(N'cbs.hold_clock', N'U') IS NULL
BEGIN
    -- Freeze clock (24 h) and EOCN clock (5 working days) run from the potential match and are never paused.
    CREATE TABLE cbs.hold_clock (
        hold_id     uniqueidentifier NOT NULL,
        clock_type  varchar(8)   NOT NULL CONSTRAINT ck_cbs_hold_clock_type CHECK (clock_type IN ('freeze','eocn')),
        started_at  datetime2(3) NOT NULL,
        due_at      datetime2(3) NOT NULL,
        fired_at    datetime2(3) NULL,
        CONSTRAINT pk_cbs_hold_clock PRIMARY KEY (hold_id, clock_type),
        CONSTRAINT fk_cbs_hold_clock_hold FOREIGN KEY (hold_id) REFERENCES cbs.hold (hold_id)
    );
END
GO

IF OBJECT_ID(N'cbs.used_nonce', N'U') IS NULL
BEGIN
    CREATE TABLE cbs.used_nonce (
        nonce            uniqueidentifier NOT NULL CONSTRAINT pk_cbs_used_nonce PRIMARY KEY,   -- primary key = single use
        token_id         uniqueidentifier NOT NULL,
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL,
        used_at          datetime2(3) NOT NULL CONSTRAINT df_cbs_used_nonce_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'aml.aml_alert', N'U') IS NULL
BEGIN
    -- Write-only for agents: raise_aml_alert inserts, nothing returns the content. Unique per presentation, run and type.
    CREATE TABLE aml.aml_alert (
        alert_id         uniqueidentifier NOT NULL CONSTRAINT pk_aml_aml_alert PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL,
        screening_run_id varchar(64)  NOT NULL,
        alert_type       varchar(32)  NOT NULL,
        severity         varchar(8)   NOT NULL CONSTRAINT df_aml_alert_sev DEFAULT 'medium'
                         CONSTRAINT ck_aml_alert_sev CHECK (severity IN ('low','medium','high')),
        raised_by_agent  varchar(32)  NOT NULL,
        status           varchar(12)  NOT NULL CONSTRAINT df_aml_alert_status DEFAULT 'open'
                         CONSTRAINT ck_aml_alert_status CHECK (status IN ('open','investigating','closed')),
        raised_at        datetime2(3) NOT NULL CONSTRAINT df_aml_alert_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT uq_aml_alert UNIQUE (presentation_ref, screening_run_id, alert_type)
    );
END
GO
