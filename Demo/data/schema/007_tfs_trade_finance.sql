-- 007_tfs_trade_finance.sql : trade-finance system of record (schema tfs; writer: sim-trade-finance).
-- Not created here (owned by P05, Demo/data/schema/ext/p05): tfs.used_nonce.
-- tfs.rulebook_passage (original paraphrase, never licensed text) carries the full-text index created in 011.

IF OBJECT_ID(N'tfs.lc_master', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.lc_master (
        credit_ref           varchar(64)   NOT NULL CONSTRAINT pk_tfs_lc_master PRIMARY KEY,
        applicant_name       nvarchar(200) NOT NULL,
        beneficiary_id       varchar(64)   NULL,                 -- tfs.beneficiary_record
        currency             char(3)       NOT NULL,
        amount               decimal(19,4) NOT NULL,
        tolerance_plus_pct   decimal(5,2)  NOT NULL CONSTRAINT df_tfs_lc_master_tp DEFAULT 0,
        tolerance_minus_pct  decimal(5,2)  NOT NULL CONSTRAINT df_tfs_lc_master_tm DEFAULT 0,
        expiry_date          date          NOT NULL,
        expiry_place         nvarchar(100) NULL,
        latest_shipment_date date          NULL,
        presentation_days    int           NOT NULL CONSTRAINT df_tfs_lc_master_days DEFAULT 21,   -- field 48
        product              varchar(24)   NOT NULL CONSTRAINT df_tfs_lc_master_product DEFAULT 'conventional'
                             CONSTRAINT ck_tfs_lc_master_product CHECK (product IN ('conventional','murabaha')),
        sharia_clause_flag   bit           NOT NULL CONSTRAINT df_tfs_lc_master_sharia DEFAULT 0,  -- Sharia qualifying clause present
        field_46a_text       nvarchar(max) NULL,                 -- documents required (untrusted data to agents)
        field_47a_text       nvarchar(max) NULL,                 -- additional conditions (untrusted data to agents)
        version_no           int           NOT NULL CONSTRAINT df_tfs_lc_master_ver DEFAULT 1,
        status               varchar(12)   NOT NULL CONSTRAINT df_tfs_lc_master_status DEFAULT 'active'
                             CONSTRAINT ck_tfs_lc_master_status CHECK (status IN ('active','expired','cancelled','utilised')),
        issued_at            datetime2(3)  NOT NULL CONSTRAINT df_tfs_lc_master_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'tfs.lc_amendment', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.lc_amendment (
        credit_ref     varchar(64)  NOT NULL,
        amendment_no   int          NOT NULL,
        effective_date date         NOT NULL,
        status         varchar(12)  NOT NULL CONSTRAINT df_tfs_lc_amendment_status DEFAULT 'accepted'
                       CONSTRAINT ck_tfs_lc_amendment_status CHECK (status IN ('pending','accepted','rejected')),
        changes_json   nvarchar(max) NOT NULL CONSTRAINT ck_tfs_lc_amendment_json CHECK (ISJSON(changes_json) = 1),
        CONSTRAINT pk_tfs_lc_amendment PRIMARY KEY (credit_ref, amendment_no),
        CONSTRAINT fk_tfs_lc_amendment_lc FOREIGN KEY (credit_ref) REFERENCES tfs.lc_master (credit_ref)
    );
END
GO

IF OBJECT_ID(N'tfs.beneficiary_record', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.beneficiary_record (
        beneficiary_id varchar(64)   NOT NULL CONSTRAINT pk_tfs_beneficiary_record PRIMARY KEY,
        name           nvarchar(200) NOT NULL,
        account_ref    varchar(64)   NOT NULL,                  -- synthetic account reference
        bank_name      nvarchar(200) NULL,
        country        char(2)       NOT NULL,
        verified       bit           NOT NULL CONSTRAINT df_tfs_beneficiary_verified DEFAULT 1
    );
END
GO

IF OBJECT_ID(N'tfs.contract', N'U') IS NULL
BEGIN
    -- Murabaha (and other Sharia-structured) contract linked to a credit.
    CREATE TABLE tfs.contract (
        contract_id    varchar(64)   NOT NULL CONSTRAINT pk_tfs_contract PRIMARY KEY,
        credit_ref     varchar(64)   NOT NULL,
        contract_type  varchar(24)   NOT NULL CONSTRAINT df_tfs_contract_type DEFAULT 'murabaha',
        customer_name  nvarchar(200) NOT NULL,
        currency       char(3)       NOT NULL,
        cost_price     decimal(19,4) NOT NULL,
        status         varchar(16)   NOT NULL CONSTRAINT df_tfs_contract_status DEFAULT 'open',
        CONSTRAINT fk_tfs_contract_lc FOREIGN KEY (credit_ref) REFERENCES tfs.lc_master (credit_ref),
        INDEX ix_tfs_contract_credit (credit_ref)
    );
END
GO

IF OBJECT_ID(N'tfs.contract_term', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.contract_term (
        contract_id varchar(64)   NOT NULL,
        term_key    varchar(64)   NOT NULL,
        term_value  nvarchar(max) NOT NULL,
        CONSTRAINT pk_tfs_contract_term PRIMARY KEY (contract_id, term_key),
        CONSTRAINT fk_tfs_contract_term_contract FOREIGN KEY (contract_id) REFERENCES tfs.contract (contract_id)
    );
END
GO

IF OBJECT_ID(N'tfs.murabaha_event', N'U') IS NULL
BEGIN
    -- Transaction events in the order they were recorded; the sequence rules are data (tfs.murabaha_rule), evaluated in code.
    CREATE TABLE tfs.murabaha_event (
        event_id     bigint IDENTITY(1,1) NOT NULL CONSTRAINT pk_tfs_murabaha_event PRIMARY KEY,
        contract_id  varchar(64)   NOT NULL,
        event_type   varchar(48)   NOT NULL,
        occurred_at  datetime2(3)  NOT NULL,
        actor_label  nvarchar(100) NULL,                        -- role label, not a person
        detail_json  nvarchar(max) NULL CONSTRAINT ck_tfs_murabaha_event_json CHECK (detail_json IS NULL OR ISJSON(detail_json) = 1),
        CONSTRAINT fk_tfs_murabaha_event_contract FOREIGN KEY (contract_id) REFERENCES tfs.contract (contract_id),
        INDEX ix_tfs_murabaha_event_contract (contract_id, occurred_at)
    );
END
GO

IF OBJECT_ID(N'tfs.murabaha_rule', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.murabaha_rule (
        rule_id      varchar(32)   NOT NULL,
        version_no   int           NOT NULL,
        description  nvarchar(400) NOT NULL,
        rule_json    nvarchar(max) NOT NULL CONSTRAINT ck_tfs_murabaha_rule_json CHECK (ISJSON(rule_json) = 1),  -- ordering predicate
        active       bit           NOT NULL CONSTRAINT df_tfs_murabaha_rule_active DEFAULT 1,
        CONSTRAINT pk_tfs_murabaha_rule PRIMARY KEY (rule_id, version_no)
    );
END
GO

IF OBJECT_ID(N'tfs.fee_rule', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.fee_rule (
        fee_rule_id   varchar(32)   NOT NULL CONSTRAINT pk_tfs_fee_rule PRIMARY KEY,
        fee_type      varchar(32)   NOT NULL,
        currency      char(3)       NULL,                      -- NULL = any currency
        rate_pct      decimal(7,4)  NULL,
        flat_amount   decimal(19,4) NULL,
        min_amount    decimal(19,4) NULL,
        max_amount    decimal(19,4) NULL,
        sharia_basis  nvarchar(200) NULL,                      -- why the fee is permissible (actual-cost basis, not time-based)
        active        bit           NOT NULL CONSTRAINT df_tfs_fee_rule_active DEFAULT 1
    );
END
GO

IF OBJECT_ID(N'tfs.fee_quote', N'U') IS NULL
BEGIN
    -- A quote is bound to a presentation and expires; the G4 token exp must not exceed expires_at.
    CREATE TABLE tfs.fee_quote (
        fee_quote_id     varchar(64)   NOT NULL CONSTRAINT pk_tfs_fee_quote PRIMARY KEY,
        presentation_ref varchar(32)   NOT NULL,
        fee_rule_id      varchar(32)   NULL,
        amount           decimal(19,4) NOT NULL,
        currency         char(3)       NOT NULL,
        quoted_at        datetime2(3)  NOT NULL CONSTRAINT df_tfs_fee_quote_at DEFAULT SYSUTCDATETIME(),
        expires_at       datetime2(3)  NOT NULL,
        quote_sha256     char(64)      NOT NULL,
        CONSTRAINT fk_tfs_fee_quote_rule FOREIGN KEY (fee_rule_id) REFERENCES tfs.fee_rule (fee_rule_id),
        INDEX ix_tfs_fee_quote_pres (presentation_ref)
    );
END
GO

IF OBJECT_ID(N'tfs.refusal_package', N'U') IS NULL
BEGIN
    -- Refusal intake: idempotent per presentation, 409 on a different body (body_sha256 differs).
    CREATE TABLE tfs.refusal_package (
        package_id       varchar(64)   NOT NULL CONSTRAINT pk_tfs_refusal_package PRIMARY KEY,
        presentation_ref varchar(32)   NOT NULL CONSTRAINT uq_tfs_refusal_package_pres UNIQUE,
        body_sha256      char(64)      NOT NULL,
        g1_token_id      uniqueidentifier NOT NULL,             -- the verified G1 `notice` token
        status           varchar(16)   NOT NULL CONSTRAINT df_tfs_refusal_package_status DEFAULT 'received'
                         CONSTRAINT ck_tfs_refusal_package_status CHECK (status IN ('received','issued','cannot_issue')),
        received_at      datetime2(3)  NOT NULL CONSTRAINT df_tfs_refusal_package_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'tfs.refusal_ack', N'U') IS NULL
BEGIN
    CREATE TABLE tfs.refusal_ack (
        ack_id        uniqueidentifier NOT NULL CONSTRAINT pk_tfs_refusal_ack PRIMARY KEY,
        package_id    varchar(64)   NOT NULL,
        ack_sha256    char(64)      NOT NULL,
        issued_at     datetime2(3)  NULL,
        bank_ref      varchar(64)   NULL,
        cannot_issue  bit           NOT NULL CONSTRAINT df_tfs_refusal_ack_cannot DEFAULT 0,
        recorded_at   datetime2(3)  NOT NULL CONSTRAINT df_tfs_refusal_ack_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT fk_tfs_refusal_ack_pkg FOREIGN KEY (package_id) REFERENCES tfs.refusal_package (package_id),
        INDEX ix_tfs_refusal_ack_pkg (package_id)
    );
END
GO

IF OBJECT_ID(N'tfs.approved_case', N'U') IS NULL
BEGIN
    -- Read model behind get_approved_case: what the release agent may see once the gates are signed.
    CREATE TABLE tfs.approved_case (
        presentation_ref varchar(32)   NOT NULL CONSTRAINT pk_tfs_approved_case PRIMARY KEY,
        credit_ref       varchar(64)   NOT NULL,
        beneficiary_id   varchar(64)   NOT NULL,
        amount           decimal(19,4) NOT NULL,
        currency         char(3)       NOT NULL,
        amount_usd       decimal(19,4) NOT NULL,
        g4_required      bit           NOT NULL,
        approved_at      datetime2(3)  NOT NULL CONSTRAINT df_tfs_approved_case_at DEFAULT SYSUTCDATETIME(),
        INDEX ix_tfs_approved_case_credit (credit_ref)
    );
END
GO

IF OBJECT_ID(N'tfs.rulebook_passage', N'U') IS NULL
BEGIN
    -- Original paraphrase of rules and Sharia standards (F7): never licensed text. passage_key is the unique single-column
    -- key the full-text index needs. snapshot_id pins a corpus version for a step lease.
    CREATE TABLE tfs.rulebook_passage (
        passage_key   int IDENTITY(1,1) NOT NULL,
        snapshot_id   varchar(64)   NOT NULL,
        passage_id    varchar(64)   NOT NULL,
        corpus        varchar(16)   NOT NULL CONSTRAINT df_tfs_rulebook_corpus DEFAULT 'rulebook'
                      CONSTRAINT ck_tfs_rulebook_corpus CHECK (corpus IN ('rulebook','sharia')),
        source        nvarchar(200) NOT NULL,
        clause        nvarchar(100) NOT NULL,
        title         nvarchar(300) NOT NULL,
        passage_text  nvarchar(max) NOT NULL,
        version_no    varchar(32)   NOT NULL,
        licence_ref   nvarchar(200) NOT NULL,                  -- origin note, e.g. "original paraphrase"
        CONSTRAINT pk_tfs_rulebook_passage PRIMARY KEY (snapshot_id, passage_id),
        CONSTRAINT uq_tfs_rulebook_passage_key UNIQUE (passage_key)
    );
END
GO
