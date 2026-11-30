-- 009_scr_screening.sql : screening engine, reference data, goods classification (schema scr; writer: sim-screening).
-- Synthetic data only (sanctions entries, vessels, prices). The deterministic matcher is the only matching authority.

IF OBJECT_ID(N'scr.list_version', N'U') IS NULL
BEGIN
    CREATE TABLE scr.list_version (
        publisher     varchar(64)  NOT NULL,                    -- synthetic list publisher label
        version_no    varchar(32)  NOT NULL,
        retrieved_at  datetime2(3) NOT NULL,
        sha256        char(64)     NOT NULL,
        is_active     bit          NOT NULL CONSTRAINT df_scr_list_version_active DEFAULT 1,
        label         nvarchar(128) NULL,
        CONSTRAINT pk_scr_list_version PRIMARY KEY (publisher, version_no)
    );
END
GO

IF OBJECT_ID(N'scr.sanctions_list_entry', N'U') IS NULL
BEGIN
    CREATE TABLE scr.sanctions_list_entry (
        publisher      varchar(64)   NOT NULL,
        version_no     varchar(32)   NOT NULL,
        entry_ref      varchar(64)   NOT NULL,
        entry_type     varchar(12)   NOT NULL CONSTRAINT ck_scr_entry_type CHECK (entry_type IN ('individual','entity','vessel')),
        name           nvarchar(256) NOT NULL,
        aliases_json   nvarchar(max) NULL CONSTRAINT ck_scr_entry_aliases CHECK (aliases_json IS NULL OR ISJSON(aliases_json) = 1),
        script         varchar(16)   NULL,                      -- latin | arabic | other
        country        char(2)       NULL,
        identifiers_json nvarchar(max) NULL CONSTRAINT ck_scr_entry_ids CHECK (identifiers_json IS NULL OR ISJSON(identifiers_json) = 1),
        CONSTRAINT pk_scr_sanctions_list_entry PRIMARY KEY (publisher, version_no, entry_ref),
        CONSTRAINT fk_scr_entry_version FOREIGN KEY (publisher, version_no) REFERENCES scr.list_version (publisher, version_no),
        INDEX ix_scr_entry_name (name)
    );
END
GO

IF OBJECT_ID(N'scr.screening_config', N'U') IS NULL
BEGIN
    CREATE TABLE scr.screening_config (
        settings_id       varchar(32)  NOT NULL CONSTRAINT pk_scr_screening_config PRIMARY KEY,
        thresholds_id     varchar(32)  NOT NULL,
        match_threshold   decimal(5,4) NOT NULL,                -- at or above: potential match
        review_threshold  decimal(5,4) NOT NULL,                -- at or above: needs human review
        engine_available  bit          NOT NULL CONSTRAINT df_scr_config_engine DEFAULT 1,
        config_json       nvarchar(max) NULL CONSTRAINT ck_scr_config_json CHECK (config_json IS NULL OR ISJSON(config_json) = 1)
    );
END
GO

IF OBJECT_ID(N'scr.tbml_rule', N'U') IS NULL
BEGIN
    CREATE TABLE scr.tbml_rule (
        rule_id        varchar(32)   NOT NULL,
        version_no     int           NOT NULL,
        name           nvarchar(128) NOT NULL,
        predicate_json nvarchar(max) NOT NULL CONSTRAINT ck_scr_tbml_json CHECK (ISJSON(predicate_json) = 1),
        severity       varchar(8)    NOT NULL CONSTRAINT ck_scr_tbml_sev CHECK (severity IN ('low','medium','high')),
        active         bit           NOT NULL CONSTRAINT df_scr_tbml_active DEFAULT 1,
        CONSTRAINT pk_scr_tbml_rule PRIMARY KEY (rule_id, version_no)
    );
END
GO

IF OBJECT_ID(N'scr.vessel_registry', N'U') IS NULL
BEGIN
    CREATE TABLE scr.vessel_registry (
        imo             char(7)       NOT NULL CONSTRAINT pk_scr_vessel_registry PRIMARY KEY,
        name            nvarchar(128) NOT NULL,
        former_names_json nvarchar(max) NULL CONSTRAINT ck_scr_vessel_former CHECK (former_names_json IS NULL OR ISJSON(former_names_json) = 1),
        flag            char(2)       NULL,
        owner_name      nvarchar(200) NULL,
        manager_name    nvarchar(200) NULL
    );
END
GO

IF OBJECT_ID(N'scr.port_code', N'U') IS NULL
BEGIN
    CREATE TABLE scr.port_code (
        locode   char(5)       NOT NULL CONSTRAINT pk_scr_port_code PRIMARY KEY,      -- UN/LOCODE
        name     nvarchar(128) NOT NULL,
        country  char(2)       NOT NULL
    );
END
GO

IF OBJECT_ID(N'scr.country_risk', N'U') IS NULL
BEGIN
    CREATE TABLE scr.country_risk (
        iso2          char(2)      NOT NULL CONSTRAINT pk_scr_country_risk PRIMARY KEY,
        tier          tinyint      NOT NULL CONSTRAINT ck_scr_country_tier CHECK (tier BETWEEN 1 AND 4),
        route_to_edd  bit          NOT NULL CONSTRAINT df_scr_country_edd DEFAULT 0,
        label         nvarchar(128) NULL
    );
END
GO

IF OBJECT_ID(N'scr.commodity_price', N'U') IS NULL
BEGIN
    CREATE TABLE scr.commodity_price (
        hs_code          varchar(12)   NOT NULL,
        unit             varchar(16)   NOT NULL,
        currency         char(3)       NOT NULL CONSTRAINT df_scr_commodity_ccy DEFAULT 'USD',
        reference_price  decimal(19,4) NOT NULL,
        band_pct         decimal(6,2)  NOT NULL,                -- accepted deviation for TBML over/under-invoicing
        CONSTRAINT pk_scr_commodity_price PRIMARY KEY (hs_code, unit)
    );
END
GO

IF OBJECT_ID(N'scr.goods_classification_rule', N'U') IS NULL
BEGIN
    CREATE TABLE scr.goods_classification_rule (
        rule_id          varchar(32)   NOT NULL CONSTRAINT pk_scr_goods_rule PRIMARY KEY,
        hs_prefix        varchar(12)   NULL,
        keyword          nvarchar(128) NULL,
        classification   varchar(20)   NOT NULL CONSTRAINT ck_scr_goods_class CHECK (classification IN ('dual_use','controlled','sharia_prohibited')),
        control_list_ref nvarchar(128) NULL,
        needs_human      bit           NOT NULL CONSTRAINT df_scr_goods_human DEFAULT 0,
        priority_no      int           NOT NULL CONSTRAINT df_scr_goods_prio DEFAULT 100,
        CONSTRAINT ck_scr_goods_match CHECK (hs_prefix IS NOT NULL OR keyword IS NOT NULL)
    );
END
GO

IF OBJECT_ID(N'scr.goods_classification_result', N'U') IS NULL
BEGIN
    CREATE TABLE scr.goods_classification_result (
        result_id        uniqueidentifier NOT NULL CONSTRAINT pk_scr_goods_result PRIMARY KEY,
        presentation_ref varchar(32)  NOT NULL,
        goods_sha256     char(64)     NOT NULL,                 -- hash of the goods description; the text stays in doc.extracted_field
        hs_code          varchar(12)  NULL,
        classification   varchar(20)  NULL,                     -- NULL = no rule matched
        rule_id          varchar(32)  NULL,
        needs_human      bit          NOT NULL CONSTRAINT df_scr_goods_result_human DEFAULT 0,
        run_id           varchar(96)  NULL,
        classified_at    datetime2(3) NOT NULL CONSTRAINT df_scr_goods_result_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT uq_scr_goods_result UNIQUE (presentation_ref, goods_sha256),
        INDEX ix_scr_goods_result_pres (presentation_ref)
    );
END
GO

IF OBJECT_ID(N'scr.screening_run', N'U') IS NULL
BEGIN
    -- submit_screening is idempotent on run_id.
    CREATE TABLE scr.screening_run (
        run_id            varchar(64)  NOT NULL CONSTRAINT pk_scr_screening_run PRIMARY KEY,
        presentation_ref  varchar(32)  NOT NULL,
        moment            varchar(16)  NOT NULL CONSTRAINT ck_scr_run_moment CHECK (moment IN ('initial','final','list_change')),
        requested_by      varchar(64)  NOT NULL,                -- agent name or service id
        settings_id       varchar(32)  NOT NULL,
        list_versions_json nvarchar(max) NULL CONSTRAINT ck_scr_run_lists CHECK (list_versions_json IS NULL OR ISJSON(list_versions_json) = 1),
        status            varchar(12)  NOT NULL CONSTRAINT df_scr_run_status DEFAULT 'completed'
                          CONSTRAINT ck_scr_run_status CHECK (status IN ('running','completed','failed')),
        overall_outcome   varchar(16)  NULL CONSTRAINT ck_scr_run_outcome CHECK (overall_outcome IS NULL OR overall_outcome IN ('clear','review','potential_match')),
        started_at        datetime2(3) NOT NULL CONSTRAINT df_scr_run_started DEFAULT SYSUTCDATETIME(),
        completed_at      datetime2(3) NULL,
        INDEX ix_scr_run_pres (presentation_ref, started_at)
    );
END
GO

IF OBJECT_ID(N'scr.screening_result', N'U') IS NULL
BEGIN
    CREATE TABLE scr.screening_result (
        result_id         uniqueidentifier NOT NULL CONSTRAINT pk_scr_screening_result PRIMARY KEY,
        run_id            varchar(64)   NOT NULL,
        subject_role      varchar(24)   NOT NULL,               -- applicant | beneficiary | vessel | goods | route
        subject_name      nvarchar(256) NULL,
        publisher         varchar(64)   NULL,
        list_version      varchar(32)   NULL,
        matched_entry_ref varchar(64)   NULL,
        score             decimal(5,4)  NULL,
        outcome           varchar(16)   NOT NULL CONSTRAINT ck_scr_result_outcome CHECK (outcome IN ('clear','review','potential_match')),
        tbml_flags_json   nvarchar(max) NULL CONSTRAINT ck_scr_result_tbml CHECK (tbml_flags_json IS NULL OR ISJSON(tbml_flags_json) = 1),
        CONSTRAINT fk_scr_result_run FOREIGN KEY (run_id) REFERENCES scr.screening_run (run_id),
        INDEX ix_scr_result_run (run_id)
    );
END
GO
