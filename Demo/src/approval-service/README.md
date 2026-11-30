# `approval-service`: signed gate tokens, step-up and segregation of duties

Container App `ca-approval-service-<env>`, port 8000, schema `apr` (owner). Plan task **the implementation**. Contracts: `interfaces.md` sections 7, 10.1, 18. **Only this service signs**: ES256 through Key Vault `keys/sign` (key `tf-approval-signing`, EC P-256) with the user-assigned identity; verifiers get the public keys by `kid` (`tf-key-public-reader`). The service returns `token_id`, never the JWS; the token is stored in `apr.approval_token` (the ledger) and verified by the workflow, the hold-release API and the payment hub themselves.

## Routes (default deny; `GET /healthz` is the single anonymous route)

| Method and path | Caller | Purpose |
|---|---|---|
| `POST /approvals/gates` | `Svc.Workflow` | open a gate: `{presentation_ref, gate, evidence_hash, deadline?, allowed_decisions}`; a stale open gate (deadline passed) is expired on re-open |
| `POST /approvals/sign` | `Svc.Workbench` **with the forwarded user token** in `X-TF-User-Assertion` | sign: body `{presentation_ref, gate, decision, gate_id}` (plus an optional `hsa_reference` for the HSA gate) |
| `GET /approvals/presentations/{ref}/**` | `Svc.Workflow`, `Svc.Workbench` | gate and ledger status of a presentation |
| `GET /approvals/jwks` | `Svc.Workflow`, `Svc.BankSystems` | public keys by `kid` (verifiers never call Key Vault) |

## Rules

* **Identity** comes only from the validated user token (`oid`, `upn`, roles, `auth_time`); an app-only call is refused (`MISSING_USER_ASSERTION`). Step-up: `auth_time` at most **300 s** old (`STALE_AUTH`); the shared middleware allows 60 s of skew.
* **Roles:** G1 `Examiner`, G2 and HSA `ShariaBoard`, G3 `Compliance.Officer`, G4 `SecondApprover`.
* **Decisions and audiences:** G1 `approve` (`workflow`) or `refuse` (`notice`); G2 `approve` or `refer_to_HSA` (`workflow`); HSA `endorsed` or `rejected` (`workflow`); G3 `release` (`hold-release`); G4 `approve` (`payment`).
* **SoD by object ID:** G1 maker-checker (the approver is not an editor of any finding decision of the case); G2 and G3 cannot be signed by the same person in either order; G4 approver is not a signer of any earlier gate; **USD 100,000** limit (`G4_LIMIT_USD`, synthetic `dir.fx_rate` table). A G4 token never outlives its fee quote (`GATE_EXPIRED`).
* **HSA reference:** the workbench sends it in the `hsa_ruling` workflow event, not in the sign body; the token then covers the gate's evidence hash. If a caller does send `hsa_reference` when signing, the token covers `hsa_ruling_digest(gate evidence, ruling, reference)` (golden vector pinned in `tests/test_signing.py`); the workflow accepts either and always journals the reference with its own record digest.
* Claims: `v, jti, gate, aud, presentation_ref, decision, evidence_hash, approver_upn, approver_oid, role, nonce, kid, iat, exp, auth_time`. Default lifetime 1800 s.

## Tests

```powershell
cd Demo/src/approval-service
uv venv --python 3.12 .venv ; uv pip install --python .venv\Scripts\python.exe --require-hashes -r requirements-dev.lock
.venv\Scripts\python.exe -m pytest
```

Signing, claims, SoD negatives (G1 maker-checker, G2/G3, G4 prior signer, limit, app-only token, step-up), concurrency (one signer per gate), Key Vault unavailable (gate stays open), the HSA digest vector. The container build context is `Demo/src` (`Dockerfile` pinned by digest; locks by `Demo/src/common/tools/locks.py`).
