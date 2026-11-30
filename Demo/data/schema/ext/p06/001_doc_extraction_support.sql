-- ext/p06/001_doc_extraction_support.sql : columns and one table that the docs-service intake and extraction store need beyond P04 (schema doc; writer: docs-service).
-- P06-T01. Append-only and idempotent like every schema file: every ALTER and CREATE is guarded, a re-run changes nothing. A `GO` line ends a batch
-- (tfdemo_common.sqlscript.split_batches is the reference splitter). Never edit this file after the ops-runner applied it: add 002_... instead.
-- Grants: docs-service already holds SELECT, INSERT, UPDATE, DELETE on SCHEMA::doc and the workbench holds SELECT on SCHEMA::doc (grants.template.sql), so
-- nothing here needs a new grant.

-- Intake and analysis detail per document (the examiner queue shows the quarantine reason; nothing here is document text).
IF COL_LENGTH(N'doc.document', N'scanned_at') IS NULL
    ALTER TABLE doc.document ADD
        scanned_at        datetime2(3) NULL,        -- when the malware scan answered
        malware_signature varchar(128) NULL,        -- signature name when infected (never file content)
        shield_detail     varchar(200) NULL,        -- short reason of a flagged or error Prompt Shields check
        layout_error      varchar(200) NULL,        -- short reason when layout_status = 'failed'
        analysed_at       datetime2(3) NULL;
GO

-- Per-field attributes of save_extraction_result that P04 did not model. present = 0 means the field is absent from the document: value_text and
-- original_text are NULL, and the examiner still reviews the row (every field of every document gets a review row, details section 13 S4).
IF COL_LENGTH(N'doc.extracted_field', N'present') IS NULL
    ALTER TABLE doc.extracted_field ADD
        present         bit NOT NULL CONSTRAINT df_doc_extracted_field_present DEFAULT 1,
        value_type      varchar(16) NULL,
        currency        char(3) NULL,
        unit            varchar(32) NULL,
        calendar        varchar(12) NULL,
        transliteration nvarchar(max) NULL;
GO

IF OBJECT_ID(N'doc.extraction_document', N'U') IS NULL
BEGIN
    -- One row per save_extraction_result call outcome. doc.extraction_result is one slot per presentation and step (P04); a step saves one document per
    -- call, so the per-document record lives here. A rejected save stores no fields (validation_errors are returned to the agent and kept in errors_json).
    CREATE TABLE doc.extraction_document (
        extraction_id   uniqueidentifier NOT NULL,
        document_id     uniqueidentifier NOT NULL,
        document_type   varchar(32)   NOT NULL,
        detected_type   varchar(32)   NOT NULL,
        status          varchar(12)   NOT NULL CONSTRAINT ck_doc_extraction_document_status CHECK (status IN ('accepted','rejected')),
        schema_valid    bit           NOT NULL,
        payload_sha256  char(64)      NOT NULL,           -- canonical JSON of the submitted fields
        field_count     int           NOT NULL,
        error_count     int           NOT NULL,
        errors_json     nvarchar(max) NULL CONSTRAINT ck_doc_extraction_document_json CHECK (errors_json IS NULL OR ISJSON(errors_json) = 1),
        notes           nvarchar(max) NULL,
        saved_at        datetime2(3)  NOT NULL CONSTRAINT df_doc_extraction_document_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT pk_doc_extraction_document PRIMARY KEY (extraction_id, document_id),
        CONSTRAINT fk_doc_extraction_document_ext FOREIGN KEY (extraction_id) REFERENCES doc.extraction_result (extraction_id),
        CONSTRAINT fk_doc_extraction_document_doc FOREIGN KEY (document_id) REFERENCES doc.document (document_id)
    );
END
GO
