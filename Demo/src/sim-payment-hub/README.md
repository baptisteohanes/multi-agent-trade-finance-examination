# `sim-payment-hub`: payment instructions, token verification, final re-screen, exception list

Container App `ca-sim-payment-hub-<env>`, port 8000, prefix `/pay/**`, schema `pay` (owner). Plan task **the implementation**. Contracts: `interfaces.md` sections 4.3, 7.1, 7.4, 10.1, 10.3, 18.

## Routes (default deny; `GET /healthz` is the single anonymous route)

| Method and path | Caller (`roles`) | Purpose |
|---|---|---|
| `POST /pay/instructions` | `Svc.Adapters` | `submit_payment_instruction` (body and answer = tool contract). Business refusals are `200` with `status: refused`, a reason code and a short detail, **and a recorded instruction and exception item**; unknown presentation is 404, schema errors 422. The body has no amount, currency, value date or token |
| `GET /pay/instructions/{instruction_id}`, `GET /pay/presentations/{ref}` | `Svc.Adapters`, `Svc.Workflow` | status reads |
| `GET /pay/presentations/{ref}/intent[?fee_quote_id=]` | `Svc.Adapters`, `Svc.Workflow` | the payment as the hub fills it, `instruction_sha256` and **`g4_evidence_hash`** = SHA-256 of canonical JSON of `{instruction_sha256, fee_quote_id}`; the workflow opens the G4 gate with it. 409 `NO_FEE_QUOTE` until a quote exists |
| `GET /pay/exceptions[?status=]` | `Svc.Workbench` (+ forwarded persona only when `TF_CONSOLE_USER_SCOPE=true`) | exception items. Role scope: **`PaymentsOps`, `Auditor.ReadOnly`** (workbench enforces it) |
| `POST /pay/instructions/{instruction_id}/manual-release` | `Svc.Workbench` + forwarded **`PaymentsOps`** | re-runs the same checks on the stored request; releases only when they now pass; `409 STILL_BLOCKED` with `reason_code` otherwise. Resolves the exception with the user's `oid` |
| `GET /pay/console/**` | `Svc.Workbench` (+ forwarded persona only when `TF_CONSOLE_USER_SCOPE=true`) | read-only instructions, exceptions and the effective payment rules (limit, synthetic FX table, labelled) |

## The checks (`service.py`; the first failure is the reason code)

`SETTLEMENT_REF_MISMATCH`, `BENEFICIARY_UNVERIFIED` / `BENEFICIARY_MISMATCH` (RL-2: record or creditor-agent BIC differs), `REMITTANCE_INVALID` / `RESTRICTED_CONTENT`, `ALREADY_SUBMITTED`, `OPEN_HOLD` (SC-9), `FEE_QUOTE_UNKNOWN` / `FEE_QUOTE_EXPIRED` (RL-3), `LEDGER_TOKEN_INVALID` (fail closed), `G1_REQUIRED`, `G2_REQUIRED` / `HSA_RULING_REQUIRED` / `HSA_REJECTED` (SH-1, SH-7, SH-8; a Murabaha is `tfs.lc_master.product`), `G3_REQUIRED` (a hold existed: every hold released by a verified G3 token of the ledger), `G4_REQUIRED` (RL-1: above the limit, none), the G4 token's own codes (`EVIDENCE_MISMATCH` RL-5, `NONCE_USED` RL-4, `PRIOR_SIGNER` RL-1b, `EXP_EXCEEDS_QUOTE`, ...), `RESCREEN_HIT` / `RESCREEN_UNAVAILABLE` (SC-7: pending or unreachable is never a pass).

* **G4 limit**: `FxTable.requires_g4` with the rates of `dir.fx_rate` and `dir.app_setting` `G4_LIMIT_USD`; strictly greater than the limit; exact (367,250.00 AED needs none, 367,250.01 does).
* **Independent second check**: every stored token of the presentation is verified (`rebuild`), the signer set comes from those tokens only, never from `apr.signer_history`; the G4 approver is none of the other signers; the nonce is checked early and recorded in `pay.used_nonce` **in the transaction that writes the released instruction** (a refused payment never consumes it); a hold placed meanwhile is re-checked in that transaction.
* **Server-side values**: amount, currency, beneficiary and settlement reference come from `tfs.approved_case`; the value date is the first banking day on or after today (`dir` calendar).
* **Final re-screen**: `POST /scr/rescreen` (`moment=final`) with the hub's own parties (beneficiary, beneficiary bank, applicant from the verified records), caller role `Svc.BankSystems`.
* **Idempotency**: an identical resubmission after release returns the released instruction; an identical refusal is not recorded twice.

## Configuration

`AZURE_CLIENT_ID`, `TF_TENANT_ID`, `TF_PLATFORM_AUDIENCES`, `TF_WORKBENCH_AUDIENCES`, `TF_PLATFORM_SCOPE`, `TF_URL_SCR`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, `TF_KV_URI`, `TF_SIGNING_KEY_NAME`, `TF_CONSOLE_USER_SCOPE` (optional). No secret.

## Schema and grants

`ext/p05` adds `pay.payment_instruction` columns `value_date`, `request_json`, `refusal_detail`, `attempt_no`. The SQL user needs `SELECT, INSERT, UPDATE, DELETE` on `pay`; read-only on `apr.approval_token`, `cbs.hold`, `dir` (section 10.3) and **new demo shortcut** on `tfs.approved_case`, `tfs.lc_master`, `tfs.beneficiary_record`, `tfs.fee_quote`. `id-sim-payment-hub` holds `tf-key-public-reader` and the app role `Svc.BankSystems`; Easy Auth of `sim-screening` already lists it.

## Tests

```powershell
cd Demo/src/sim-payment-hub
uv venv --python 3.12 .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

Offline: SQLite with attached databases `pay`, `tfs`, `cbs`, `apr`, `dir`; a fake screening engine; ES256 approval tokens minted with a locally generated key.
