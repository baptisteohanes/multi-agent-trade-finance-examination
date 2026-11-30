-- ext/p09/001_workbench_settings.sql : workbench-owned configuration defaults in schema dir (interfaces section 10.1: the workbench owns dir). INSERT-IF-ABSENT only, so a re-run never
-- overwrites a value an operator changed. No scenario data (users, holidays, LC masters, lists, rulebook: P11) and no health, poll or timer query (council K1).
-- Idempotent and GO-split compatible like every schema file. Never edit after the ops-runner applied it: add 002_... instead.
-- Grants: the workbench holds SELECT, INSERT, UPDATE, DELETE on SCHEMA::dir and the other apps hold SELECT on dir.app_setting (grants.template.sql); nothing here needs a new grant.

INSERT INTO dir.app_setting (setting_key, setting_value, description, updated_by)
SELECT x.k, x.val, x.descr, 'schema'
FROM (VALUES
    (N'WORKBENCH_LIST_LIMIT',     N'200',  N'Most presentations the workbench lists or queues in one answer.'),
    (N'NOTICE_FEED_LIMIT',        N'50',   N'Most notices the in-app feed returns to one user.')
) AS x(k, val, descr)
WHERE NOT EXISTS (SELECT 1 FROM dir.app_setting s WHERE s.setting_key = x.k);
GO
