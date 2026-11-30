-- 012_defaults.sql : configuration defaults that are not scenario data. INSERT-IF-ABSENT only, so a re-run never overwrites a value
-- an operator changed and never re-arms a stopped kill switch (a release never re-arms; interfaces section 8).
-- Scenario data (users, holidays and calendar coverage, LC masters, lists, rulebook) is seeded by P11, not here.
-- Nothing here implies a SQL health or poll query (council K1).

INSERT INTO dir.app_setting (setting_key, setting_value, description, updated_by)
SELECT x.k, x.val, x.descr, 'schema'
FROM (VALUES
    (N'MAX_PRESENTATIONS_PER_DAY',    N'48',      N'Daily ceiling on presentations started per UTC date; enforced at registration (council K3).'),
    (N'G4_LIMIT_USD',                 N'100000',  N'G4 applies when the payment amount in USD is strictly greater than this value.'),
    (N'DEFAULT_PLACE',                N'Dubai',   N'Default place of presentation (dir.calendar_place.place).'),
    (N'ESCALATION_BANKING_DAYS',      N'2,3,4',   N'Banking days (day 0 = presentation day) on which an escalation fires.'),
    (N'ESCALATION_LOCAL_TIME',        N'09:00',   N'Local time of the escalation instants.'),
    (N'ISSUE_BY_BANKING_DAY',         N'5',       N'Banking day of the issue-by (breach) instant.'),
    (N'ISSUE_BY_LOCAL_TIME',          N'17:00',   N'Local time of the issue-by instant.'),
    (N'HANDOFF_LEAD_HOURS',           N'4',       N'handoff_target_by = issue_by minus this many hours.'),
    (N'ISSUANCE_MARGIN_HOURS',        N'2',       N'Issuance margin before issue_by.'),
    (N'FREEZE_CLOCK_HOURS',           N'24',      N'Freeze clock from a potential match; never paused.'),
    (N'EOCN_CLOCK_WORKING_DAYS',      N'5',       N'EOCN clock in working days from a potential match; never paused.'),
    (N'CALENDAR_COVERAGE_BACK_DAYS',  N'30',      N'The holiday table must cover run date minus this many days.'),
    (N'CALENDAR_COVERAGE_FORWARD_DAYS', N'90',    N'The holiday table must cover run date plus this many days.'),
    (N'TIMER_CHAIN_MAX_DAYS',         N'5',       N'Longest single durable timer (Python limit is 6 days).'),
    (N'STEP_UP_MAX_AGE_SECONDS',      N'300',     N'Maximum auth_time age for gate signing, stop and re-arm.')
) AS x(k, val, descr)
WHERE NOT EXISTS (SELECT 1 FROM dir.app_setting s WHERE s.setting_key = x.k);
GO

INSERT INTO dir.calendar_place (place, time_zone, weekend_days, label)
SELECT N'Dubai', N'Asia/Dubai', N'SAT,SUN', N'Dubai (Saturday and Sunday weekend); holidays and coverage are seeded by P11'
WHERE NOT EXISTS (SELECT 1 FROM dir.calendar_place WHERE place = N'Dubai');
GO

INSERT INTO dir.fx_rate (currency, units_per_usd)
SELECT x.ccy, x.rate
FROM (VALUES ('USD', CAST(1.00000000 AS decimal(18,8))), ('AED', CAST(3.67250000 AS decimal(18,8))), ('EUR', CAST(0.92000000 AS decimal(18,8)))) AS x(ccy, rate)
WHERE NOT EXISTS (SELECT 1 FROM dir.fx_rate f WHERE f.currency = x.ccy);
GO

INSERT INTO tf.agent_switch (agent_name, enabled, changed_by, changed_at, reason)
SELECT x.agent, 1, 'schema', SYSUTCDATETIME(), 'initial'
FROM (VALUES ('extraction'), ('examination'), ('sharia'), ('screening'), ('release'), ('supervisor')) AS x(agent)
WHERE NOT EXISTS (SELECT 1 FROM tf.agent_switch s WHERE s.agent_name = x.agent);
GO
