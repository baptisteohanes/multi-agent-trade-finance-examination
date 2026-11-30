# `sim-core-banking`: holds, the hold-release API and AML case management

Container App `ca-sim-core-banking-<env>`, port 8000, prefixes `/cbs/**` and `/aml/**`, schemas `cbs` and `aml` (owner). Plan task **the implementation**. Contracts: `interfaces.md` sections 4.3, 7.4, 10.1, 18.

## Routes (default deny; `GET /healthz` is the single anonymous route)

| Method and path | Caller (`roles`) | Purpose |
|---|---|---|
| `POST /cbs/holds` | `Svc.Adapters`, `Svc.Workflow` | `place_hold` (body = tool contract). Only for a **completed screening run of the same presentation that matched** (`scr.screening_run`, `scr.screening_result`), naming entities of that run; amount and currency are the value screened, never taken from the caller. Idempotent per run; one open hold per presentation. Starts the **24 h freeze clock** and the **5-working-day EOCN clock** from the instant of placement (`dir` settings and calendar; stored in `cbs.hold_clock`; never paused). No seeded calendar: 503, no hold |
| `GET /cbs/holds?presentation_ref=&status=`, `GET /cbs/holds/{hold_id}` | `Svc.Adapters`, `Svc.Workflow` | holds with clocks and `evidence_hash` (the digest the workflow opens the G3 gate with) |
| `POST /cbs/holds/{hold_id}/release` | **`Svc.Workflow` only** | hold-release API, body `{token}` (G3 `hold-release` token). See below |
| `POST /aml/alerts` | `Svc.Adapters` | `raise_aml_alert`, write-only (answer: `alert_ref`, `raised_at`). Unique per presentation, run and type (a repeat returns the same reference); the alert must be **supported by the run's data** (`SANCTIONS` needs a matched entity, `TBML` needs flags and known rule ids, `DUAL_USE` needs a dual-use or controlled classification); the caller cannot choose the severity (derived: sanctions high, TBML high when a referenced flag is `alert_recommended`, dual-use medium, other low). One AML case per presentation |
| `GET /cbs/console/**`, `GET /aml/console/**` | `Svc.Workbench` (+ forwarded persona only when `TF_CONSOLE_USER_SCOPE=true`) | read-only holds with seconds remaining, alerts, cases. Role scope: **`Compliance.Officer`, `Auditor.ReadOnly`** (workbench enforces it) |

## The release is verified here, independently

`CoreBankingService.release` runs `ApprovalTokenVerifier.authorise` in the transaction of the release: ES256 signature with the Key Vault public key by `kid`, `aud = hold-release`, `exp`, `presentation_ref`, `role = Compliance.Officer`, `evidence_hash` = the hold's digest recomputed from the stored row, the token is in the ledger, **the signer set is rebuilt from every verified token of `apr.approval_token`** (`apr.signer_history` is never read), the G2 signer cannot sign G3 (`SAME_PERSON_G2_G3`), the decision must be `release`, and the nonce goes into `cbs.used_nonce` in the same transaction. A refusal changes nothing: the hold stays open and the nonce is not consumed. A stored token that does not verify fails the whole check (fail closed). Agents hold no route here that releases.

## Configuration

`AZURE_CLIENT_ID`, `TF_TENANT_ID`, `TF_PLATFORM_AUDIENCES`, `TF_WORKBENCH_AUDIENCES`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, `TF_KV_URI`, `TF_SIGNING_KEY_NAME` (default `tf-approval-signing`), `TF_CONSOLE_USER_SCOPE` (optional). No secret.

## Schema and grants

`ext/p05` adds `aml.aml_case` and the alert columns `case_id`, `rule_ids_json`, `summary`. The SQL user needs `SELECT, INSERT, UPDATE, DELETE` on `cbs` and `aml`; read-only on `apr.approval_token` (section 10.3), on `dir`, and **new demo shortcut** read-only on `scr.screening_run`, `scr.screening_result` and `scr.goods_classification_result` (the run a hold or alert refers to). `id-sim-core-banking` also holds the custom role `tf-key-public-reader` on the signing key.

## Tests

```powershell
cd Demo/src/sim-core-banking
uv venv --python 3.12 .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

Offline: SQLite with attached databases `cbs`, `aml`, `apr`, `scr`, `dir`; ES256 approval tokens minted with a locally generated key.
