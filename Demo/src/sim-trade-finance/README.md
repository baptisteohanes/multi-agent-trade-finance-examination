# `sim-trade-finance`: LC master, Murabaha, fee quotes, approved-case view and the refusal intake

Container App `ca-sim-trade-finance-<env>`, port 8000, prefix `/tf/**`, schema `tfs` (owner). Plan task **the implementation**. Contracts: `interfaces.md` sections 4.3, 7.4, 9, 10.1, 10.3, 18.

## Routes (default deny; `GET /healthz` is the single anonymous route)

The adapter layer resolves a presentation to its credit or contract (it reads the workflow's tables) and calls these routes with its own identity.

| Method and path | Caller (`roles`) | Tool or purpose |
|---|---|---|
| `GET /tf/credits/{credit_ref}` | `Svc.Adapters` | `get_credit_terms`: LC master and amendments; 46A/47A text as `untrusted_fields` (item per line); `rules` label from `dir.app_setting` `LC_RULES_LABEL` (default `UCP 600`) |
| `GET /tf/credits/{credit_ref}/contracts` | `Svc.Adapters` | `get_contract_terms`: contracts with terms (`untrusted_text`), sale figures, `qualifying_clause_present` |
| `GET /tf/contracts/{contract_id}/events` | `Svc.Adapters` | `get_transaction_events`: Murabaha events in recorded order (the sequence rules are evaluated by `mcp-adapters` from `tfs.murabaha_rule`) |
| `GET /tf/approved-cases/{presentation_ref}` | `Svc.Adapters` | `get_approved_case`: gates **from the verified ledger tokens**, hold status from `cbs.hold`, `above_second_approval_limit` recomputed with the shared FX table and `G4_LIMIT_USD`, value dates from the calendar, and `credit_ref` (the release agent's only source of the credit number that sim-payment-hub requires in the remittance information) and `untrusted_credit_charges` (field 71D of the credit, `tfs.lc_master.field_71d_text`: who bears the charges, free text, `""` when the credit is silent; the release agent derives the payment instruction's `charge_bearer` from it, see `tfdemo_common/charges.py`). Nothing is read from a stored verdict |
| `POST /tf/fee-quotes` | `Svc.Adapters`, `Svc.Workflow` | `get_sharia_fees`: fee lines from the active `tfs.fee_rule` rows of the case currency (rate, flat, minimum, maximum), expiry from `SIM_TF_FEE_QUOTE_TTL_MINUTES` (default 60); the unexpired quote is reused. The workflow calls it to bind G4 to a quote (and for a fresh quote when it re-opens G4) |
| `POST /tf/approved-cases` | `Svc.Workflow` | the **only writer of `tfs.approved_case`** (below) |
| `POST /tf/refusal-packages` | `Svc.Workflow` | refusal intake (below) |
| `GET /tf/refusal-packages/{package_id}` | `Svc.Workflow` | acknowledgement and issuance status |
| `POST /tf/refusal-packages/{package_id}/issuance` | `Svc.Workflow` | `refusal_issuance_recorded`: `{issued_at, bank_ref}` or `{cannot_issue: true}`; idempotent, 409 on a different record |
| `GET /tf/console/**` | `Svc.Workbench` (+ forwarded persona only when `TF_CONSOLE_USER_SCOPE=true`) | read-only credits, contracts, approved cases, refusals, fee quotes and the labelled **simulator settings**. Role scope: **`TradeOps.Officer`, `Examiner`, `ExamTeamLead`, `Auditor.ReadOnly`** (workbench enforces it) |

## Refusal intake

Body `{package, g1_token, finding_editor_oids?}`. Answers: `201 accepted`, `200 duplicate` (same body, same acknowledgement), `422 rejected` with a stable `reason_code`, `409 BODY_CONFLICT` (a different body for the same presentation, or a refusal id of another presentation), `503` only from the simulated fault mode.

* **Allow-list schema** (`refusal.py`, `refusal-package-v1`): a key naming screening, an alert, a hold, a memo, an agent, AML, a run, a token or a gate is `FORBIDDEN_FIELD`; any other unknown key `UNKNOWN_FIELD`; every free-text value goes through the multilingual tipping-off filter (a hit is `RESTRICTED_CONTENT`; nothing is redacted).
* **Token** (independent second check): the G1 `notice` token is verified here (signature by `kid`, audience, `exp`, presentation, role `Examiner`, `evidence_hash` = SHA-256 of the canonical JSON of `package`), the **signer set is rebuilt from the ledger** (never `apr.signer_history`), the editor of a finding cannot be the approver (`finding_editor_oids`, `SELF_APPROVAL`), and the nonce goes into `tfs.used_nonce` in the transaction that stores the package.
* **Acknowledgement**: `ack_sha256` is the SHA-256 of the acknowledgement content (package id, presentation, body digest, token id, instant). It is an integrity digest, not a signature: the bank-systems tier holds no signing key (deviation recorded in the change record).
* **Fault modes (RJ-11)**: `dir.app_setting` `SIM_TF_REFUSAL_FAULT` = `none` (default) | `http_5xx` | `rejected`, optional `SIM_TF_REFUSAL_FAULT_FIRST_N` (n > 0: only the first n calls fail, so a retry succeeds). A faulted call has no side effect. The console shows these as **simulator settings**.

## Approved-case record (`POST /tf/approved-cases`, workflow only)

Body `{presentation_ref, credit_ref, amount, currency, settlement_ref}` plus the optional `instructions_presentation` (no other key; `amount` a decimal string with at most four decimals, `settlement_ref` = `STL-{presentation_ref}`). The service derives the rest from its own data: `beneficiary_id` from the LC master, `amount_usd` and `g4_required` from the synthetic FX table and `G4_LIMIT_USD`, `untrusted_instructions_credit` from the credit's field 47A text, `approved_at` = now. `untrusted_instructions_presentation` is the optional `instructions_presentation` of the body (at most 4000 characters, trimmed): the workflow sends the reviewed draft payee text, the settlement instruction the presentation itself carries, and the service stores it as received and returns it to the release agent as third-party text (`untrusted_output`; the service never interprets it and never lets it change the beneficiary, the bank or any amount). It is stored empty when the workflow sends none (a presentation without a draft payee): never invented. The text is not part of the idempotency comparison (a replay with a different text answers `200` with the stored record). The release agent compares it with the verified beneficiary and bank records and returns `needs_human` on a conflict (RL-2); the payment hub still checks only the verified records.

* **Gates are verified here, not taken on the workflow's word** (`gates.require_cleared_for_record`): from `apr.approval_token`, each token verified (signature by `kid`, gate, role, presentation; `exp` is not a condition, the record comes after the signing): G1 `approve` (audience `workflow`); for a Murabaha credit G2 `approve`, or `refer_to_HSA` plus an HSA `endorsed` ruling; for the held cases a G3 `release` token on every released hold (an open hold, or a hold released by something that is not a ledger token, is not cleared). G4 is not a precondition: it is signed after the record exists.
* **Segregation of duties** from the signer set rebuilt from every verified token (never `apr.signer_history`): the G2 signer is not a G3 signer, in either order (`SAME_PERSON_G2_G3`). One stored token that does not verify fails the check (`LEDGER_TOKEN_INVALID`, fail closed). G1 maker-checker (editor of a finding is not its approver) is enforced at the refusal intake, where `finding_editor_oids` travel; this route has no such input.
* **Answers:** `201 created`; `200` identical duplicate (same credit, amount, currency and settlement reference; nothing is rewritten, `approved_at` is the first one); `409 CASE_CONFLICT` a different record exists; `422` `GATES_NOT_CLEARED` (with `missing`), `LEDGER_TOKEN_INVALID`, `HSA_REJECTED`, `SAME_PERSON_G2_G3`, `SETTLEMENT_REF_MISMATCH`, `CURRENCY_UNKNOWN`, `NO_BENEFICIARY`, `INVALID_ARGUMENTS`; `404 CREDIT_NOT_FOUND`; `403` any other caller.
* The SQL user needs `INSERT` on `tfs.approved_case` (already covered by its `SELECT, INSERT, UPDATE, DELETE` on `tfs`).

## Configuration

`AZURE_CLIENT_ID`, `TF_TENANT_ID`, `TF_PLATFORM_AUDIENCES`, `TF_WORKBENCH_AUDIENCES`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, `TF_KV_URI`, `TF_SIGNING_KEY_NAME`, `TF_CONSOLE_USER_SCOPE` (optional). No secret.

## Schema and grants

`ext/p05` adds `tfs.used_nonce` (same columns as `cbs.used_nonce`), `tfs.sim_fault_state` and the columns `beneficiary_record.bank_bic`, `approved_case.settlement_ref`, `approved_case.untrusted_instructions_*`, `fee_quote.items_json`, `fee_quote.fee_service_version`. The SQL user needs `SELECT, INSERT, UPDATE, DELETE` on `tfs`; read-only on `apr.approval_token`, `cbs.hold` (section 10.3) and `dir`. `id-sim-trade-finance` also holds `tf-key-public-reader`.

## Tests

```powershell
cd Demo/src/sim-trade-finance
uv venv --python 3.12 .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

Offline: SQLite with attached databases `tfs`, `apr`, `cbs`, `dir`; ES256 approval tokens minted with a locally generated key.
