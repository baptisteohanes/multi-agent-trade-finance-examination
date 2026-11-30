-- ext/p09/002_apr_token_public_view.sql : the workbench's read of the approval token ledger WITHOUT the signed JWS, the nonce or the key id.
--   * apr.v_token_public   one row per ledger row with the columns the workbench shows (who signed which gate, with what decision, in which role, when). It exposes NO token_jws, NO nonce, NO kid and
--                          NO evidence_hash, so a read of the view can never replay or forge a token: the workbench holds no SELECT on apr.approval_token itself.
-- Owner: the workbench extension (P09). The view is owned by dbo like the table it reads, so ownership chaining lets the grantee read it without any grant on the base table (and in spite of the DENY
-- below). Idempotent (CREATE OR ALTER, alone in its batch). Never edit after the ops-runner applied it: add 003_... instead (the runner refuses a changed file).
-- Grants (grants.template.sql, `sql-users` mode; not applied by this file):
--   GRANT SELECT ON OBJECT::apr.v_token_public TO [id-workbench-{{ENV}}];           (conditional: only when the view exists)
--   DENY  SELECT ON OBJECT::apr.approval_token TO [id-workbench-{{ENV}}];           (the schema-wide SELECT on apr stays until its test is revised, so the table is denied explicitly)

CREATE OR ALTER VIEW apr.v_token_public
AS
SELECT
    t.token_id,
    t.gate_id,
    t.presentation_ref,
    t.gate,
    t.aud,
    t.decision,
    t.approver_oid,
    t.approver_upn,
    t.role,
    t.signed_at
FROM apr.approval_token t;
GO
