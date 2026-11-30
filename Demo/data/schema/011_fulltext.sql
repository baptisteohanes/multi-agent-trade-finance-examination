-- 011_fulltext.sql : full-text search over the rulebook paraphrase (search_rulebook, search_sharia_corpus; no AI Search needed).
-- Azure SQL Database supports full-text catalogs; population is automatic (CHANGE_TRACKING AUTO).
-- DDL runs through EXEC so the IF guards stay valid in one batch; neither statement may run inside a user transaction.

IF NOT EXISTS (SELECT 1 FROM sys.fulltext_catalogs WHERE name = N'ft_tfdemo')
    EXEC (N'CREATE FULLTEXT CATALOG ft_tfdemo');
GO

IF NOT EXISTS (SELECT 1 FROM sys.fulltext_indexes WHERE object_id = OBJECT_ID(N'tfs.rulebook_passage'))
    EXEC (N'CREATE FULLTEXT INDEX ON tfs.rulebook_passage (title LANGUAGE 1033, passage_text LANGUAGE 1033)
            KEY INDEX uq_tfs_rulebook_passage_key ON ft_tfdemo WITH CHANGE_TRACKING AUTO');
GO
