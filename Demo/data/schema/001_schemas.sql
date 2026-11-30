-- 001_schemas.sql : the ten schemas of database sqldb-tfdemo (one per owning system; Details section 4, interfaces section 10.1).
--
-- Applied by the ops-runner job (mode `schema`) in file-name order; every file in this folder is idempotent and
-- `GO`-split compatible (a line holding only GO ends a batch). Re-running a file changes nothing.
-- All instants are UTC (datetime2). Nothing here, and nothing in the seed settings, implies a health, liveness or poll
-- query against SQL on a short interval (council K1): the database auto-pauses after 60 idle minutes and any such query
-- would keep it awake. Warm-up is one explicit `sql-ping` before scenario runs.
--
-- Owner per schema (SQL contained user in brackets; grants live in templates/grants.template.sql):
--   tf  workflow runtime [id-workflow]      wf  workflow [id-workflow]          doc  docs-service [id-docs-service]
--   tfs sim-trade-finance                   cbs/aml sim-core-banking            scr  sim-screening
--   pay sim-payment-hub                     apr approval-service                dir  workbench (shared reference tables)

IF SCHEMA_ID(N'tf') IS NULL EXEC (N'CREATE SCHEMA tf AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'wf') IS NULL EXEC (N'CREATE SCHEMA wf AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'doc') IS NULL EXEC (N'CREATE SCHEMA doc AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'tfs') IS NULL EXEC (N'CREATE SCHEMA tfs AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'cbs') IS NULL EXEC (N'CREATE SCHEMA cbs AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'aml') IS NULL EXEC (N'CREATE SCHEMA aml AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'scr') IS NULL EXEC (N'CREATE SCHEMA scr AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'pay') IS NULL EXEC (N'CREATE SCHEMA pay AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'apr') IS NULL EXEC (N'CREATE SCHEMA apr AUTHORIZATION dbo');
GO
IF SCHEMA_ID(N'dir') IS NULL EXEC (N'CREATE SCHEMA dir AUTHORIZATION dbo');
GO
