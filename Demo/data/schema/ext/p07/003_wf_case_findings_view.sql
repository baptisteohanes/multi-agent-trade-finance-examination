-- ext/p07/003_wf_case_findings_view.sql : a narrow, P07-owned read of case findings for the adapters' get_case_state, and the field-review lock flag.
--   * wf.v_case_findings   one row per finding of the newest examination proposal with the examiner's LATEST decision (accept, edit or reject) and when. It exposes NO finding text, NO
--                          evidence, NO notice or edited wording and NO examiner identity, so mcp-adapters needs no SELECT on wf.finding_decision and tf.agent_proposal (interfaces 10.3:
--                          demo shortcut "Case-state tool reads workflow tables through a view").
--   * wf.v_case_state      re-created with one added column, fields_locked (1 once fields_review_complete was accepted: the state has left RECEIVED and EXTRACTED), so docs-service can
--                          refuse a field review after the examination input was frozen.
-- Grants (P04 grants.template.sql / P10-T03; not applied by this file):
--   GRANT SELECT ON OBJECT::wf.v_case_findings TO [id-mcp-adapters-{{ENV}}];       (replaces the two table grants P06 asked for: wf.finding_decision, tf.agent_proposal)
--   GRANT SELECT ON OBJECT::wf.v_case_state    TO [id-docs-service-{{ENV}}];       (only if docs-service enforces the review lock; it holds no grant on wf today)
-- Views are owned by dbo like the tables they read, so ownership chaining lets the grantee read them without any grant on the base tables. Idempotent (CREATE OR ALTER, alone in its batch).

CREATE OR ALTER VIEW wf.v_case_findings
AS
SELECT
    p.presentation_ref,
    f.finding_id,
    f.category,
    f.severity,
    d.action     AS decision,
    d.decided_at AS decided_at
FROM tf.agent_proposal p
CROSS APPLY OPENJSON(p.output_json, '$.findings')
    WITH (finding_id varchar(64) '$.finding_id', category varchar(48) '$.category', severity varchar(16) '$.severity') AS f
OUTER APPLY (
    SELECT TOP 1 x.action, x.decided_at
    FROM wf.finding_decision x
    WHERE x.presentation_ref = p.presentation_ref AND x.finding_id = f.finding_id
    ORDER BY x.decided_at DESC
) AS d
WHERE p.agent_name = 'tf-examination'
  AND p.created_at = (SELECT MAX(q.created_at) FROM tf.agent_proposal q WHERE q.presentation_ref = p.presentation_ref AND q.agent_name = 'tf-examination');
GO

CREATE OR ALTER VIEW wf.v_case_state
AS
SELECT
    p.presentation_ref,
    p.credit_ref,
    p.presentation_date,
    p.place,
    s.state,
    s.hold_overlay,
    s.stopped_overlay,
    s.manual_queue_overlay,
    s.supervisor_risk,
    s.state_since,
    p.issue_by,
    p.handoff_target_by,
    (SELECT MIN(c.due_at) FROM wf.clock c WHERE c.presentation_ref = p.presentation_ref AND c.fired_at IS NULL AND c.clock_type <> 'handoff_target') AS next_clock_due_at,
    CASE WHEN s.state IN ('RECEIVED', 'EXTRACTED') THEN CAST(0 AS bit) ELSE CAST(1 AS bit) END AS fields_locked
FROM wf.presentation p
JOIN wf.workflow_state s ON s.presentation_ref = p.presentation_ref;
GO
