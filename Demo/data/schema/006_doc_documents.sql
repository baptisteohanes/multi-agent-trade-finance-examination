-- 006_doc_documents.sql : intake, layout, extraction and field review (schema doc; writer: docs-service).
-- Interfaces sections 1, 9 and 10. Document text is untrusted data (S8): it is stored, never executed or logged.

IF OBJECT_ID(N'doc.document', N'U') IS NULL
BEGIN
    CREATE TABLE doc.document (
        document_id      uniqueidentifier NOT NULL CONSTRAINT pk_doc_document PRIMARY KEY,
        presentation_ref varchar(32)   NOT NULL,
        sha256           char(64)      NOT NULL,           -- of the original; also the layout cache key (council K3)
        blob_container   varchar(63)   NOT NULL CONSTRAINT df_doc_document_ctr DEFAULT 'docs',
        blob_name        varchar(256)  NOT NULL,
        declared_type    varchar(32)   NOT NULL,           -- invoice, bill_of_lading, ...
        language_hint    varchar(8)    NULL,
        content_type     varchar(64)   NOT NULL,           -- allow-list: PDF, PNG, JPEG, TIFF
        size_bytes       bigint        NOT NULL,
        page_count       int           NULL,
        malware_status   varchar(12)   NOT NULL CONSTRAINT df_doc_document_malware DEFAULT 'pending'
                         CONSTRAINT ck_doc_document_malware CHECK (malware_status IN ('pending','clean','infected','error')),
        prompt_shield_status varchar(12) NOT NULL CONSTRAINT df_doc_document_shield DEFAULT 'pending'
                         CONSTRAINT ck_doc_document_shield CHECK (prompt_shield_status IN ('pending','clean','flagged','error')),
        layout_status    varchar(12)   NOT NULL CONSTRAINT df_doc_document_layout DEFAULT 'pending'
                         CONSTRAINT ck_doc_document_layout CHECK (layout_status IN ('pending','ready','cache_hit','failed')),
        intake_source    varchar(16)   NOT NULL CONSTRAINT df_doc_document_src DEFAULT 'upload'
                         CONSTRAINT ck_doc_document_src CHECK (intake_source IN ('upload','scenario-pack')),
        created_at       datetime2(3)  NOT NULL CONSTRAINT df_doc_document_at DEFAULT SYSUTCDATETIME(),
        created_by_oid   uniqueidentifier NULL,
        CONSTRAINT uq_doc_document_pres_sha UNIQUE (presentation_ref, sha256),
        INDEX ix_doc_document_sha (sha256)
    );
END
GO

IF OBJECT_ID(N'doc.layout_page', N'U') IS NULL
BEGIN
    -- Document Intelligence layout per page; get_layout_result returns at most 5 pages per call.
    CREATE TABLE doc.layout_page (
        document_id      uniqueidentifier NOT NULL,
        page_number      int           NOT NULL,
        width            decimal(9,3)  NULL,
        height           decimal(9,3)  NULL,
        unit             varchar(8)    NULL,
        layout_json      nvarchar(max) NOT NULL CONSTRAINT ck_doc_layout_page_json CHECK (ISJSON(layout_json) = 1),
        source_sha256    char(64)      NOT NULL,           -- layout cache key; also the blob name in container `layout`
        CONSTRAINT pk_doc_layout_page PRIMARY KEY (document_id, page_number),
        CONSTRAINT fk_doc_layout_page_doc FOREIGN KEY (document_id) REFERENCES doc.document (document_id)
    );
END
GO

IF OBJECT_ID(N'doc.field_catalogue', N'U') IS NULL
BEGIN
    -- `fields-v1` loaded as is by the seed; the extraction result is validated against it.
    CREATE TABLE doc.field_catalogue (
        catalogue_version varchar(16)   NOT NULL,
        field_id          varchar(64)   NOT NULL,
        document_type     varchar(32)   NOT NULL,
        label             nvarchar(128) NOT NULL,
        data_type         varchar(24)   NOT NULL,
        required          bit           NOT NULL CONSTRAINT df_doc_field_catalogue_req DEFAULT 0,
        definition_json   nvarchar(max) NULL CONSTRAINT ck_doc_field_catalogue_json CHECK (definition_json IS NULL OR ISJSON(definition_json) = 1),
        CONSTRAINT pk_doc_field_catalogue PRIMARY KEY (catalogue_version, field_id, document_type)
    );
END
GO

IF OBJECT_ID(N'doc.extraction_result', N'U') IS NULL
BEGIN
    -- One own slot per presentation and step (save_extraction_result writes only this).
    CREATE TABLE doc.extraction_result (
        extraction_id     uniqueidentifier NOT NULL CONSTRAINT pk_doc_extraction_result PRIMARY KEY,
        presentation_ref  varchar(32)  NOT NULL,
        step_id           varchar(32)  NOT NULL,
        agent_version     varchar(16)  NOT NULL,
        catalogue_version varchar(16)  NOT NULL,
        run_id            varchar(96)  NULL,                -- Foundry run id
        schema_valid      bit          NOT NULL,
        status            varchar(12)  NOT NULL CONSTRAINT ck_doc_extraction_result_status CHECK (status IN ('accepted','rejected')),
        result_sha256     char(64)     NOT NULL,
        submitted_at      datetime2(3) NOT NULL CONSTRAINT df_doc_extraction_result_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT uq_doc_extraction_result_slot UNIQUE (presentation_ref, step_id)
    );
END
GO

IF OBJECT_ID(N'doc.extracted_field', N'U') IS NULL
BEGIN
    CREATE TABLE doc.extracted_field (
        extracted_field_id uniqueidentifier NOT NULL CONSTRAINT pk_doc_extracted_field PRIMARY KEY,
        extraction_id      uniqueidentifier NOT NULL,
        presentation_ref   varchar(32)   NOT NULL,
        document_id        uniqueidentifier NOT NULL,
        field_id           varchar(64)   NOT NULL,
        page_number        int           NULL,
        value_text         nvarchar(max) NULL,
        original_text      nvarchar(max) NULL,              -- as read from the document (before any translation)
        translation_text   nvarchar(max) NULL,
        bbox_json          nvarchar(400) NULL CONSTRAINT ck_doc_extracted_field_bbox CHECK (bbox_json IS NULL OR ISJSON(bbox_json) = 1),
        confidence         decimal(5,4)  NULL,
        reason_codes       varchar(200)  NULL,
        review_status      varchar(12)   NOT NULL CONSTRAINT df_doc_extracted_field_status DEFAULT 'pending'
                           CONSTRAINT ck_doc_extracted_field_status CHECK (review_status IN ('pending','confirmed','edited','rejected')),
        reviewed_by_oid    uniqueidentifier NULL,
        reviewed_at        datetime2(3)  NULL,
        CONSTRAINT fk_doc_extracted_field_ext FOREIGN KEY (extraction_id) REFERENCES doc.extraction_result (extraction_id),
        CONSTRAINT fk_doc_extracted_field_doc FOREIGN KEY (document_id) REFERENCES doc.document (document_id),
        INDEX ix_doc_extracted_field_pres (presentation_ref, review_status),
        INDEX ix_doc_extracted_field_ext (extraction_id)
    );
END
GO

IF OBJECT_ID(N'doc.field_review', N'U') IS NULL
BEGIN
    -- One row per human review action (no bulk confirm: one row per field). Reviewer identity is an oid from the validated token.
    CREATE TABLE doc.field_review (
        review_id           uniqueidentifier NOT NULL CONSTRAINT pk_doc_field_review PRIMARY KEY,
        extracted_field_id  uniqueidentifier NOT NULL,
        presentation_ref    varchar(32)   NOT NULL,
        reviewer_oid        uniqueidentifier NOT NULL,
        reviewer_upn        varchar(256)  NOT NULL,
        action              varchar(8)    NOT NULL CONSTRAINT ck_doc_field_review_action CHECK (action IN ('confirm','edit','reject')),
        previous_value_sha256 char(64)    NULL,
        new_value           nvarchar(max) NULL,
        note                nvarchar(400) NULL,
        reviewed_at         datetime2(3)  NOT NULL CONSTRAINT df_doc_field_review_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT fk_doc_field_review_field FOREIGN KEY (extracted_field_id) REFERENCES doc.extracted_field (extracted_field_id),
        INDEX ix_doc_field_review_pres (presentation_ref),
        INDEX ix_doc_field_review_field (extracted_field_id, reviewed_at)
    );
END
GO
