-- 002_dir_reference.sql : shared reference tables (schema dir; writer: workbench / seed; read by every service).
-- Interfaces section 10.3 row "every user of tfdemo_common": dir.holiday_calendar, dir.fx_rate, dir.app_setting.

IF OBJECT_ID(N'dir.app_setting', N'U') IS NULL
BEGIN
    CREATE TABLE dir.app_setting (
        setting_key   varchar(64)   NOT NULL CONSTRAINT pk_dir_app_setting PRIMARY KEY,
        setting_value nvarchar(256) NOT NULL,
        description   nvarchar(400) NULL,
        updated_at    datetime2(3)  NOT NULL CONSTRAINT df_dir_app_setting_at DEFAULT SYSUTCDATETIME(),
        updated_by    varchar(128)  NOT NULL CONSTRAINT df_dir_app_setting_by DEFAULT 'schema'
    );
END
GO

IF OBJECT_ID(N'dir.user_directory', N'U') IS NULL
BEGIN
    -- Maps the seeded demo users for SoD checks and notice recipients; identity itself always comes from Entra (oid).
    CREATE TABLE dir.user_directory (
        upn            varchar(256)  NOT NULL CONSTRAINT pk_dir_user_directory PRIMARY KEY,   -- stored lower-case
        oid            uniqueidentifier NOT NULL CONSTRAINT uq_dir_user_directory_oid UNIQUE,
        display_name   nvarchar(128) NOT NULL,
        roles          nvarchar(512) NOT NULL CONSTRAINT ck_dir_user_directory_roles CHECK (ISJSON(roles) = 1),  -- JSON array of persona role values
        notify_address nvarchar(256) NULL,                                                    -- from the user's otherMails (first entry)
        enabled        bit           NOT NULL CONSTRAINT df_dir_user_directory_enabled DEFAULT 1,
        synced_at      datetime2(3)  NOT NULL CONSTRAINT df_dir_user_directory_synced DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'dir.calendar_place', N'U') IS NULL
BEGIN
    -- One row per place of presentation: time zone, weekend rule and the dates the holiday table covers.
    -- coverage_* stay NULL until the seed fills the holiday table; tfdemo_common.calendar then fails fast.
    CREATE TABLE dir.calendar_place (
        place         varchar(64)   NOT NULL CONSTRAINT pk_dir_calendar_place PRIMARY KEY,
        time_zone     varchar(64)   NOT NULL,                                -- IANA name, e.g. Asia/Dubai
        weekend_days  varchar(32)   NOT NULL CONSTRAINT df_dir_calendar_place_weekend DEFAULT 'SAT,SUN',
        coverage_from date          NULL,
        coverage_to   date          NULL,
        label         nvarchar(128) NULL
    );
END
GO

IF OBJECT_ID(N'dir.holiday_calendar', N'U') IS NULL
BEGIN
    -- Non-working dates besides the weekend rule. is_banking_day = 1 marks a special working day on a weekend.
    CREATE TABLE dir.holiday_calendar (
        place          varchar(64)  NOT NULL,
        calendar_date  date         NOT NULL,
        name           nvarchar(128) NOT NULL,
        is_banking_day bit          NOT NULL CONSTRAINT df_dir_holiday_banking DEFAULT 0,
        CONSTRAINT pk_dir_holiday_calendar PRIMARY KEY (place, calendar_date),
        CONSTRAINT fk_dir_holiday_place FOREIGN KEY (place) REFERENCES dir.calendar_place (place)
    );
END
GO

IF OBJECT_ID(N'dir.fx_rate', N'U') IS NULL
BEGIN
    -- Fixed synthetic table, units of currency per 1 USD. Labelled "synthetic, not a market rate".
    CREATE TABLE dir.fx_rate (
        currency       char(3)       NOT NULL CONSTRAINT pk_dir_fx_rate PRIMARY KEY,
        units_per_usd  decimal(18,8) NOT NULL CONSTRAINT ck_dir_fx_rate_pos CHECK (units_per_usd > 0),
        source_label   nvarchar(128) NOT NULL CONSTRAINT df_dir_fx_rate_label DEFAULT N'synthetic, not a market rate',
        updated_at     datetime2(3)  NOT NULL CONSTRAINT df_dir_fx_rate_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'dir.daily_counter', N'U') IS NULL
BEGIN
    -- Presentations started per UTC date; enforced at registration against MAX_PRESENTATIONS_PER_DAY (council K3).
    CREATE TABLE dir.daily_counter (
        counter_date          date         NOT NULL CONSTRAINT pk_dir_daily_counter PRIMARY KEY,
        presentations_started int          NOT NULL CONSTRAINT df_dir_daily_counter_n DEFAULT 0,
        updated_at            datetime2(3) NOT NULL CONSTRAINT df_dir_daily_counter_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT ck_dir_daily_counter_n CHECK (presentations_started >= 0)
    );
END
GO
