-- 010_pay_hub.sql : payment hub (schema pay; writer: sim-payment-hub).
-- pay.used_nonce is the acting-system nonce store for the `payment` (G4) token (interfaces section 7.4, scenario RL-4).

IF OBJECT_ID(N'pay.payment_instruction', N'U') IS NULL
BEGIN
    CREATE TABLE pay.payment_instruction (
        instruction_id      uniqueidentifier NOT NULL CONSTRAINT pk_pay_payment_instruction PRIMARY KEY,
        presentation_ref    varchar(32)   NOT NULL,
        idempotency_key     varchar(96)   NOT NULL CONSTRAINT uq_pay_instruction_idem UNIQUE,
        amount              decimal(19,4) NOT NULL,
        currency            char(3)       NOT NULL,
        amount_usd          decimal(19,4) NOT NULL,             -- via tfdemo_common.fx (fixed synthetic table)
        g4_required         bit           NOT NULL,
        beneficiary_id      varchar(64)   NOT NULL,
        fee_quote_id        varchar(64)   NULL,
        instruction_sha256  char(64)      NOT NULL,             -- what the G4 evidence_hash covers (with the fee quote id)
        g4_token_id         uniqueidentifier NULL,
        final_rescreen_run_id varchar(64) NULL,
        requested_by_agent  varchar(32)   NOT NULL,
        status              varchar(12)   NOT NULL CONSTRAINT df_pay_instruction_status DEFAULT 'received'
                            CONSTRAINT ck_pay_instruction_status CHECK (status IN ('received','released','held','rejected')),
        reason_code         varchar(32)   NULL,
        created_at          datetime2(3)  NOT NULL CONSTRAINT df_pay_instruction_at DEFAULT SYSUTCDATETIME(),
        INDEX ix_pay_instruction_pres (presentation_ref)
    );
END
GO

IF OBJECT_ID(N'pay.used_nonce', N'U') IS NULL
BEGIN
    CREATE TABLE pay.used_nonce (
        nonce            uniqueidentifier NOT NULL CONSTRAINT pk_pay_used_nonce PRIMARY KEY,   -- primary key = single use
        token_id         uniqueidentifier NOT NULL,
        presentation_ref varchar(32)  NOT NULL,
        gate             varchar(8)   NOT NULL,
        used_at          datetime2(3) NOT NULL CONSTRAINT df_pay_used_nonce_at DEFAULT SYSUTCDATETIME()
    );
END
GO

IF OBJECT_ID(N'pay.exception_item', N'U') IS NULL
BEGIN
    CREATE TABLE pay.exception_item (
        exception_id     uniqueidentifier NOT NULL CONSTRAINT pk_pay_exception_item PRIMARY KEY,
        instruction_id   uniqueidentifier NOT NULL,
        presentation_ref varchar(32)  NOT NULL,
        reason_code      varchar(32)  NOT NULL,
        status           varchar(12)  NOT NULL CONSTRAINT df_pay_exception_status DEFAULT 'open'
                         CONSTRAINT ck_pay_exception_status CHECK (status IN ('open','released','closed')),
        raised_at        datetime2(3) NOT NULL CONSTRAINT df_pay_exception_at DEFAULT SYSUTCDATETIME(),
        resolved_at      datetime2(3) NULL,
        resolved_by_oid  uniqueidentifier NULL,                  -- manual release is subject to the same hub checks
        CONSTRAINT fk_pay_exception_instruction FOREIGN KEY (instruction_id) REFERENCES pay.payment_instruction (instruction_id),
        INDEX ix_pay_exception_status (status, raised_at)
    );
END
GO
