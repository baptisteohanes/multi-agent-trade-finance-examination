-- ext/p07/005_drop_daily_ceiling.sql : removes the daily presentation ceiling (council K3), dropped at the product owner's request on 2026-11-27.
--   * dir.daily_counter                 the per-day count of registered presentations; the workflow no longer reads or writes it.
--   * MAX_PRESENTATIONS_PER_DAY         its setting row in dir.app_setting.
--   002_dir_reference.sql and 012_defaults.sql still create both on a fresh database: they are applied files and are never edited (the job records the SHA-256 of every
--   applied file). This file runs after them (ext after the numbered files) and before the sql-users mode renders the grants template, which no longer names the table.
-- Idempotent: the DROP is guarded and the DELETE finds nothing on a re-run.

IF OBJECT_ID(N'dir.daily_counter', N'U') IS NOT NULL DROP TABLE dir.daily_counter;
GO

DELETE FROM dir.app_setting WHERE setting_key = N'MAX_PRESENTATIONS_PER_DAY';
GO
