---
title: Demo interface contracts
description: The contracts between the components of the agentic trade finance demo, covering routes, tokens, workflow events, approvals, tools, data ownership, identities, configuration and the operations job
ms.topic: reference
---

## 0. How to read this file

This file is the reference for every contract between the demo's components. The [architecture](architecture.md) explains the design; this file gives the exact names, values and rules that the code follows.

| Concern                                  | Sections                                    |
| ---------------------------------------- | ------------------------------------------- |
| Services and routes                      | §1                                          |
| Identity, tokens and edge authentication | §2 to §5 (step-up and gate signing in §4.4) |
| Workflow                                 | §6                                          |
| Approvals                                | §7                                          |
| Kill switch                              | §8                                          |
| Agent tools                              | §9                                          |
| Data ownership and approval data         | §10, §11                                    |
| Managed identities and roles             | §12                                         |
| API Management named values              | §13                                         |
| Configuration keys                       | §14                                         |
| Notices and journal events               | §15, §16                                    |
| Fabric live event envelope (design only) | §16a                                        |
| Write-sets and segregation of duties     | §17, §18                                    |
| The `ops-runner` job                     | §20                                         |
| Network paths and data-plane access      | §21                                         |

Section numbers are stable because code comments and other documents cite them. Number 19 is not used.

To change a contract (a new caller, a new app role, a new cross-schema read, a new event or a changed claim), amend this file first, then build against it. Adding a route inside an existing route prefix, for a caller and role set this file already allows for that prefix, needs no change here: the route registry in code (§4.3) is the authority for route-level detail.

A "demo shortcut" is a direct SQL read across a system boundary that a real bank would serve through an API. Each one is listed in §10.3 with its reason.

## 1. Services, route prefixes and callers

The demo has nine compute apps and nine azd services: 8 Container Apps plus 1 Function app. Every app has public ingress (external ingress of the VNet-integrated Container Apps environment, or the Function app's public endpoint). Every app reaches SQL, Storage and Key Vault only through private endpoints in the VNet. Every app has a user-assigned managed identity `id-<service>-<env>` (§12.1 explains why user-assigned). The `ops-runner` Container Apps Job (§20) is not an app: it has no ingress and no azd service.

The "Called by" column is the Easy Auth `allowedApplications` list of the app.

| azd service         | Kind                                                     | Route prefix          | Called by                                                              | Purpose                                                                                                                                                                                               |
| ------------------- | -------------------------------------------------------- | --------------------- | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `workbench`         | Container App                                            | `/` (SPA), `/api/**`  | browsers only (no Easy Auth; in-code validation)                       | SPA and API for the 11 personas, role-scoped bank-systems console, notices feed, replay, stop control                                                                                                 |
| `approval-service`  | Container App                                            | `/approvals/**`       | `id-workbench`, `id-workflow`                                          | re-authentication check, SoD checks, ES256 signing through Key Vault, token ledger, gate records                                                                                                      |
| `docs-service`      | Container App (+ ClamAV sidecar)                         | `/docs/**`            | `id-workbench`, `id-workflow`, `id-mcp-adapters`                       | intake storage, malware scan, SHA-256, Prompt Shields, Document Intelligence layout (cached by SHA-256), extraction store, field review, page images                                                  |
| `mcp-adapters`      | Container App                                            | `/mcp-tf-<server>/**` | `id-apim` only                                                         | tool adapter layer for 8 MCP servers and 21 tools; deterministic modules (citation checker, Murabaha sequence, rulebook search, case state)                                                           |
| `sim-trade-finance` | Container App                                            | `/tf/**`              | `id-mcp-adapters`, `id-workflow`, `id-workbench`                       | LC master and amendments, Murabaha contracts and events, fee quotes, refusal intake (acknowledgement digest, §7.5), the approved-case record (only writer, `POST /tf/approved-cases`)                 |
| `sim-core-banking`  | Container App                                            | `/cbs/**`, `/aml/**`  | `id-mcp-adapters`, `id-workflow`, `id-workbench`                       | holds, hold-release API, AML case management                                                                                                                                                          |
| `sim-screening`     | Container App                                            | `/scr/**`             | `id-mcp-adapters`, `id-workflow`, `id-workbench`, `id-sim-payment-hub` | screening engine, TBML, goods classification, reference data, list versions                                                                                                                           |
| `sim-payment-hub`   | Container App                                            | `/pay/**`             | `id-mcp-adapters`, `id-workflow`, `id-workbench`                       | payment instructions, token verification, final re-screen, exception list                                                                                                                             |
| `workflow`          | Function app (Flex Consumption) + Durable Task Scheduler | `/api/**`             | `id-workbench`, `id-sim-screening`                                     | orchestrators, agent step activity, HTTP API to start, raise events, query, stop and re-arm, and resume a manual-queue case; writes the approved case at `CLEARED` through `sim-trade-finance` (§6.2) |

Health route:

* Every app exposes `GET /healthz`. It returns `{"status":"ok"}` from memory and never touches SQL, Key Vault or any downstream.
* It is the only anonymous route. Easy Auth lists it in `excludedPaths` and the route registry marks it `public`.
* Container Apps probes call it inside the replica.
* The Function app answers `GET /api/healthz` in code before authentication. Its registry is built with `with_health=False`, and Easy Auth excludes `/api/healthz`. One trigger serves every route of the Function app.

Ingress port:

* Every Container App listens on port 8000 (`PORT`, Bicep parameter `containerAppPort`) from the first `azd provision`.
* Until the real image ships, the placeholder image `mcr.microsoft.com/dotnet/samples:aspnetapp-10.0` is told to listen on the same port (`ASPNETCORE_HTTP_PORTS`) and is probed over TCP. With the real image, the probes are HTTP `/healthz`.
* The `ops-runner` job uses `mcr.microsoft.com/k8se/quickstart-jobs` as its placeholder (no ingress).

Easy Auth caller lists are narrower than the app roles:

* `Svc.BankSystems` is granted to all four `sim-*` identities, but only `id-sim-payment-hub` may call `sim-screening` and only `id-sim-screening` may call `workflow`.
* No `sim-*` identity is in the `approval-service` caller list. The optional `GET /approvals/jwks` route is therefore unreachable for `Svc.BankSystems` by design. Verifiers read the public key from Key Vault (§7.3).

## 2. Entra app registrations, audiences and token versions

All registrations live in the sandbox tenant (`AZURE_TENANT_ID`, `<TENANT_ID>`). They are created by `Demo/scripts/entra`, carry the tag `cs22-demo:<env>` and are recorded by object ID.

| Registration                          | App ID URI (preferred, fallback)                                        | Token version                    | App roles (member type)                                                                                                             | `appRoleAssignmentRequired` |
| ------------------------------------- | ----------------------------------------------------------------------- | -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- | --------------------------- |
| `tf-workbench-demo`                   | `api://tf-workbench-demo`, else `api://<tenantId>/tf-workbench-demo`    | `requestedAccessTokenVersion: 2` | 11 persona roles (§3), `User` only                                                                                                  | true                        |
| `tf-agent-tools-demo`                 | `api://tf-agent-tools-demo`, else tenant-qualified                      | 2                                | `Tools.Extraction`, `Tools.Examination`, `Tools.Sharia`, `Tools.Screening`, `Tools.Release`, `Tools.Supervisor`, `Application` only | true                        |
| `tf-platform-demo`                    | `api://tf-platform-demo`, else tenant-qualified                         | 2                                | `Svc.Apim`, `Svc.Adapters`, `Svc.Workflow`, `Svc.Workbench`, `Svc.Approval`, `Svc.Docs`, `Svc.BankSystems`, `Application` only      | true                        |
| `tf-demo-smoke` (optional, see below) | none (public client, delegated `access_as_user` on `tf-workbench-demo`) | n/a                              | none                                                                                                                                | n/a                         |

`tf-demo-smoke` is created only with `-IncludeSmokeClient`; it is not created by default because MFA refuses the password flow. It is usable only together with the runner's `ropc-optin` signing method and a Conditional Access exclusion that the tenant owner grants ([architecture §4.2](architecture.md#42-human-decisions-and-signed-approvals)).

Audience rule: with token version 2, Entra issues `iss = https://login.microsoftonline.com/<tid>/v2.0` and sets `aud` to the client ID (GUID) of the resource app, not to the App ID URI. Callers still request the token with the App ID URI as resource or scope.

* Every validator accepts, per resource, the set `{clientId, appIdUri}`. The set is configured, never hard-coded. The in-code middleware reads `TF_<RESOURCE>_AUDIENCES`; Easy Auth `allowedAudiences` lists both values. Platform and workbench tokens are v2.
* The API Management named value `tf-tools-audience` is the client ID of `tf-agent-tools-demo` (azd environment value `entraToolsClientId`, written by `preprovision`).
* The Foundry project connection keeps the App ID URI `api://tf-agent-tools-demo` in its `audience` field. Entra issues the token for that resource and puts the client ID in `aud`.
* The App ID URIs use the plain `api://tf-…-demo` form.

API Management accepts v1 and v2 tool tokens. Foundry project managed-identity tokens for the tools resource arrive in one of two forms:

* v2: `aud` = client ID, `iss` = `https://login.microsoftonline.com/<tid>/v2.0`.
* v1: `aud` = `api://tf-agent-tools-demo`, `iss` = `https://sts.windows.net/<tid>/`.

The MCP policy therefore:

* accepts both audiences: `{{tf-tools-audience}}` (client ID) and `{{tf-tools-audience-uri}}` (App ID URI), see §13;
* pins the issuer: `tid` must equal `{{tf-tenant-id}}` and `iss` must be one of the two forms above for that tenant (case-insensitive); anything else is 401 before the backend;
* keys the object-ID allow-list on `oid`, never on `appid` or `azp`;
* traces only `aud`, `ver` and `iss` on refusal, never the token.

Role assignment is required on all three registrations (`appRoleAssignmentRequired` = true). Entra therefore refuses the token request of an identity that holds no app role of the resource (`invalid_scope`). The negative test "token without role" asserts that refusal. An APIM or Easy Auth 401 is tested with no token.

Who creates the registrations: the certificate service principal `tf-demo-deployer-<env>` when `DEMO_AUTH_MODE=Spn`, or the interactive operator. The service principal owns the objects it creates, so `Application.ReadWrite.OwnedBy` suffices for them. The three registrations hold no client secret and no Graph application permission. The deployer's own registration carries the tag `cs22-demo-deployer:<env>`, deliberately different from the demo marker, so demo teardown never removes it.

## 3. Personas and app roles

`tf-workbench-demo` has eleven persona roles, with one demo user each (`tf.<short>@<primary domain>`):

* `TradeOps.Officer`
* `Examiner`
* `ExamTeamLead` (the user also holds `Examiner`)
* `HeadTradeOps`
* `ShariaBoard`
* `Compliance.Officer`
* `SecondApprover`
* `PaymentsOps`
* `Auditor.ReadOnly`
* `RelationshipManager`
* `ModelOwner`

Demo users hold no Azure RBAC and no Entra directory role.

`Svc.*` roles are application permissions on `tf-platform-demo`. The `postprovision` hook grants them to user-assigned identities:

| App role                   | Assigned to                                                                             | Used to call                                                                                                                    |
| -------------------------- | --------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| `Svc.Apim`                 | `id-apim`                                                                               | `mcp-adapters`                                                                                                                  |
| `Svc.Adapters`             | `id-mcp-adapters`                                                                       | `docs-service`, `sim-*`                                                                                                         |
| `Svc.Workflow`             | `id-workflow`                                                                           | `approval-service`, `docs-service`, `sim-*` (including `sim-trade-finance` `POST /tf/approved-cases` and `POST /tf/fee-quotes`) |
| `Svc.Workbench`            | `id-workbench`                                                                          | `approval-service`, `docs-service`, `sim-*` console routes, `workflow`                                                          |
| `Svc.BankSystems`          | `id-sim-trade-finance`, `id-sim-core-banking`, `id-sim-screening`, `id-sim-payment-hub` | `sim-screening` final re-screen (from the hub), `workflow` list-change notice (from screening)                                  |
| `Svc.Approval`, `Svc.Docs` | `id-approval-service`, `id-docs-service`                                                | reserved; no route accepts them today (they call no other app)                                                                  |

`Tools.<Agent>` is assigned only to the system-assigned identity of the Foundry project `proj-tf-<agent>`.

Foundry Agent ID objects: Foundry Agent Service also creates an Entra agent identity (and an agent-identity blueprint with its principal) for each agent it hosts. The demo does not use them for tool calls or for any authorization: APIM allow-lists the project identity.

## 4. Token validation: the `tfdemo_common.auth` middleware

### 4.1 Rules (fail closed)

1. Reject a request without `Authorization: Bearer` with 401, except routes marked `public` (`/healthz`).
2. Validate the signature against the tenant JWKS (cached, refreshed on an unknown `kid`). Check `iss` = `https://login.microsoftonline.com/<TENANT_ID>/v2.0`, `tid` = the tenant, `aud` ∈ the configured audience set of this app (§2), and `exp` and `nbf` with at most 5 minutes of skew. Any failure: 401.
3. Determine the token type. `idtyp = app` (or no `scp` and a `roles` claim with no `oid` user) is an app token; a token with `scp` is a user token. An app token on a human route, or a user token on a `Svc.*` or `Tools.*` route: 403.
4. Look up the route in the registry by method and path template. A route or method not in the registry: 403. The token's `roles` must intersect the route's allow-list, otherwise 403.
5. Put `oid`, `roles`, `appid`/`azp`, the token type and `auth_time` (if present) in the request context. Code never reads identity from the body or from headers. The single exception is `x-tf-agent` and `x-tf-agent-oid`, which are trusted only when the caller holds `Svc.Apim` (§9).
6. Log the decision without the token: route, status, caller `oid` or `appid`. Never log the bearer value.

### 4.2 Forwarded user token (approval and stop control)

Some actions need the identity of the human behind an app-to-app call: signing, stop, re-arm, field review and finding decision. For these, the workbench sends its own app token in `Authorization` and the user's access token, unchanged, in `X-TF-User-Assertion`.

The callee validates the forwarded token itself:

* It applies rules 2 and 3 of §4.1 with the audience set `TF_WORKBENCH_AUDIENCES` (`{workbench client ID, api://tf-workbench-demo}`; the v2 token carries the client ID).
* It takes `oid`, `upn`, `roles` and `auth_time` only from the forwarded token.
* It refuses app-only tokens in that header.
* It never accepts an ID token in that header. The v2 access token carries `auth_time`, so no ID token is needed.

### 4.3 Route registry

Each app declares its routes as data in one module (`routes.py` or equivalent): method, path template, `allowed_roles`, `token_type` (`user` | `app` | `public`), `forwarded_user_roles` (if §4.2 applies) and `step_up_seconds` (if `auth_time` must be fresh). The registry is exportable: it is not exposed over `GET`, the test imports the module. The auth-matrix test T1 is generated from it for every route of all nine apps: unauthenticated 401; wrong role or token type 403.

The allow-lists below come from the route registries in code: `workbench_api/routes.py`, `approval_service/routes.py`, `docs_service/routes.py`, `mcp_adapters/routes.py`, `sim_*/routes.py` and `tf_workflow/api/routes.py`. Every registry is default-deny: a method and path that is not listed answers 403 after authentication. The workbench rows are user routes. Every other app accepts app tokens only, plus a forwarded user token where stated (§4.2).

Workbench routes:

| Route                                                                                                                                                                                                                                                                                                                                                              | Token type          | Allowed roles                                                                                   |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------- | ----------------------------------------------------------------------------------------------- |
| `GET /api/me`, `GET /api/notices`, `GET /api/system/status` (malware-signature date label only)                                                                                                                                                                                                                                                                    | user                | any persona role                                                                                |
| `POST /api/presentations`, `POST /api/presentations/{ref}/documents` (raw file, or a JSON register-from-pack body with optional `complete_intake`, §4.3a), `POST /api/presentations/{ref}/submit` (see below), `POST /api/presentations/{ref}/refusal-issuance`, `POST /api/presentations/{ref}/manual-handoff`                                                    | user                | `TradeOps.Officer`                                                                              |
| `GET /api/presentations`, `GET /api/presentations/{ref}`                                                                                                                                                                                                                                                                                                           | user                | all personas; the response is a role projection (§6.4); RM receives the neutral projection only |
| `GET /api/presentations/{ref}/fields`, `GET /api/presentations/{ref}/documents/{document_id}/pages/{page}/image`, `GET /api/presentations/{ref}/documents/{document_id}/pages/{page}/boxes`, `PUT /api/presentations/{ref}/fields/{field_id}/review`, `POST /api/presentations/{ref}/fields-review-complete`, `PUT /api/presentations/{ref}/findings/{finding_id}` | user                | `Examiner`                                                                                      |
| `POST /api/presentations/{ref}/gates/{gate}/sign`, one literal route per gate: `G1` `Examiner`; `G2` and `HSA` `ShariaBoard`; `G3` `Compliance.Officer`; `G4` `SecondApprover`; an unknown gate name is not registered (403)                                                                                                                                       | user, step-up 300 s | the gate's own role                                                                             |
| `GET /api/queue` (manual-queue rows carry `manual_queue`: reason, area, since, resume requests, last outcome), `GET /api/kpi`, `GET /api/escalations`                                                                                                                                                                                                              | user                | `ExamTeamLead`, `HeadTradeOps`                                                                  |
| `POST /api/presentations/{ref}/manual-resume` (see below)                                                                                                                                                                                                                                                                                                          | user, step-up 300 s | `ExamTeamLead`, `HeadTradeOps`                                                                  |
| `GET /api/agents`                                                                                                                                                                                                                                                                                                                                                  | user                | `ModelOwner`, `HeadTradeOps`                                                                    |
| `POST /api/agents/{agent}/stop`                                                                                                                                                                                                                                                                                                                                    | user, step-up 300 s | `ModelOwner`, `HeadTradeOps`                                                                    |
| `POST /api/agents/{agent}/rearm`                                                                                                                                                                                                                                                                                                                                   | user, step-up 300 s | `HeadTradeOps`                                                                                  |
| `GET /api/replay/{ref}`, `GET /api/exports/{ref}`                                                                                                                                                                                                                                                                                                                  | user                | `Auditor.ReadOnly` (read only; every write route refuses this role)                             |
| `GET /api/console/tf/**`                                                                                                                                                                                                                                                                                                                                           | user                | `TradeOps.Officer`, `Examiner`, `ExamTeamLead`, `Auditor.ReadOnly`                              |
| `GET /api/console/cbs/**`, `GET /api/console/aml/**`                                                                                                                                                                                                                                                                                                               | user                | `Compliance.Officer`, `Auditor.ReadOnly`                                                        |
| `GET /api/console/pay/**`                                                                                                                                                                                                                                                                                                                                          | user                | `PaymentsOps`, `Auditor.ReadOnly`                                                               |
| `GET /api/console/scr/**`                                                                                                                                                                                                                                                                                                                                          | user                | `Auditor.ReadOnly`                                                                              |
| `GET /api/payments/exceptions`, `GET /api/payments/approved-cases`, `POST /api/payments/{instruction_id}/manual-release` (see below)                                                                                                                                                                                                                               | user                | `PaymentsOps` (manual release is subject to the same hub checks)                                |
| `POST /api/admin/screening-lists/{list_name}/entries`                                                                                                                                                                                                                                                                                                              | user, step-up 300 s | `Compliance.Officer` (list administration, synthetic lists only)                                |

Details of three workbench write routes:

* `POST /api/presentations/{ref}/submit` is "Submit for examination". It answers 404 for an unknown case and 409 `NO_DOCUMENTS` when no document is registered; otherwise it raises `intake_complete` (§6.2).
* `POST /api/presentations/{ref}/manual-resume` takes the body `{area?, note?}` (`area` `^[A-Za-z0-9_-]{1,32}$`, `note` 1 to 200 characters), one case per request. It answers 404 for an unknown case and a fast 409 `NOT_IN_MANUAL_QUEUE` from the database. Otherwise it forwards the user token to the workflow route of the same path and relays every workflow refusal code. The workbench writes nothing.
* `POST /api/payments/{instruction_id}/manual-release`: after the hub answers 200, the workbench raises `payment_manually_released` with the hub's `instruction_id` (§6.2) and adds `workflow_event: {status: raised, workflow}` or `{status: not_raised, code}` to its answer. The release is never undone. A repeat after a lost event gets the hub's `ALREADY_RELEASED`; the workbench then finds the presentation in the hub's `released` exception list, answers `status: already_released` and raises the event again.

`approval-service` routes:

| Route                                                                                                                                                                                                                       | Token type                                 | Allowed roles                                                                                                                                                                  |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `POST /approvals/gates` (open a gate with its evidence hash)                                                                                                                                                                | app                                        | `Svc.Workflow`                                                                                                                                                                 |
| `POST /approvals/sign`                                                                                                                                                                                                      | app + forwarded user (§4.2), step-up 300 s | app `Svc.Workbench`; forwarded user holds a gate role (`Examiner`, `ShariaBoard`, `Compliance.Officer`, `SecondApprover`); the gate's own role is checked again in the service |
| `GET /approvals/presentations/{ref}/**`                                                                                                                                                                                     | app                                        | `Svc.Workflow`, `Svc.Workbench`                                                                                                                                                |
| `GET /approvals/jwks` (optional way to publish the public key instead of reading it from Key Vault, §7.3; registered only when `TF_APPROVAL_JWKS` is on, off by default; unreachable for `Svc.BankSystems` at the edge, §1) | app                                        | `Svc.Workflow`, `Svc.BankSystems`                                                                                                                                              |

`docs-service` routes:

| Route                                                                                                                                                                                                       | Token type           | Allowed roles                                   |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------- | ----------------------------------------------- |
| `POST /docs/presentations/{ref}/files` (intake body: §4.3a)                                                                                                                                                 | app                  | `Svc.Workbench`                                 |
| `POST /docs/presentations/{ref}/analyse`, `GET /docs/presentations/{ref}/field-rules`, `GET /docs/presentations/{ref}/extraction-saved` (422 `BAD_ID` for a non-GUID id, below)                             | app                  | `Svc.Workflow`                                  |
| `GET /docs/presentations/{ref}/documents`                                                                                                                                                                   | app                  | `Svc.Adapters`, `Svc.Workbench`                 |
| `PUT /docs/presentations/{ref}/extraction`, `GET /docs/documents/{document_id}/layout`, `GET /docs/presentations/{ref}/fields` (reviewed fields only, for `get_extracted_fields`)                           | app                  | `Svc.Adapters`                                  |
| `GET /docs/presentations/{ref}/review-status` (`{complete, total, reviewed}`; used by the `fields_review_complete` gate and for the pending count of `get_case_state`)                                      | app                  | `Svc.Workflow`, `Svc.Adapters`, `Svc.Workbench` |
| `GET /docs/scan/status` (ClamAV version and signature date)                                                                                                                                                 | app                  | `Svc.Workflow`, `Svc.Workbench`                 |
| `PUT /docs/fields/{field_id}/review` (refused with 409 `FIELDS_LOCKED` once the workflow has locked the fields, §6.2)                                                                                       | app + forwarded user | `Svc.Workbench`; forwarded user `Examiner`      |
| `GET /docs/presentations/{ref}/review-fields` (every field with box, confidence and status), `GET /docs/documents/{document_id}/pages/{page}/image`, `GET /docs/documents/{document_id}/pages/{page}/boxes` | app                  | `Svc.Workbench`                                 |

`mcp-adapters` routes:

| Route                                                                                                                    | Token type | Allowed roles                                                    |
| ------------------------------------------------------------------------------------------------------------------------ | ---------- | ---------------------------------------------------------------- |
| `POST /mcp-tf-<server>/{operationId}` (all 21 tools are registered; a missing module answers 501 `TOOL_NOT_IMPLEMENTED`) | app        | `Svc.Apim`; plus `x-tf-agent` must match the server's agent (§9) |

`sim-trade-finance` routes:

| Route                                                                                                                                                            | Token type                                                | Allowed roles                                                                            |
| ---------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| `GET /tf/credits/{credit_ref}`, `GET /tf/credits/{credit_ref}/contracts`, `GET /tf/contracts/{contract_id}/events`, `GET /tf/approved-cases/{ref}` (tool routes) | app                                                       | `Svc.Adapters`                                                                           |
| `POST /tf/fee-quotes`                                                                                                                                            | app                                                       | `Svc.Adapters`, `Svc.Workflow` (G4 binds to the quote and a re-open fetches a fresh one) |
| `POST /tf/approved-cases` (the only writer of `tfs.approved_case`, §6.2)                                                                                         | app                                                       | `Svc.Workflow`                                                                           |
| `POST /tf/refusal-packages`, `GET /tf/refusal-packages/{package_id}`, `POST /tf/refusal-packages/{package_id}/issuance`                                          | app                                                       | `Svc.Workflow`                                                                           |
| `GET /tf/console/**`                                                                                                                                             | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench`                                                                          |

`sim-core-banking` routes:

| Route                                                           | Token type                                                | Allowed roles                                                                        |
| --------------------------------------------------------------- | --------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| `POST /cbs/holds`, `GET /cbs/holds`, `GET /cbs/holds/{hold_id}` | app                                                       | `Svc.Adapters`, `Svc.Workflow` (the workflow also places the fail-safe hold)         |
| `POST /cbs/holds/{hold_id}/release`                             | app                                                       | `Svc.Workflow` (G3 token in body, audience `hold-release`; no agent holds this role) |
| `POST /aml/alerts` (write only)                                 | app                                                       | `Svc.Adapters`                                                                       |
| `GET /cbs/console/**`, `GET /aml/console/**`                    | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench`                                                                      |

`sim-screening` routes:

| Route                                                                                                              | Token type                                                | Allowed roles                                                 |
| ------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------- | ------------------------------------------------------------- |
| `POST /scr/runs`, `GET /scr/reference/{dataset}`, `POST /scr/goods/classify`, `GET /scr/goods/{ref}` (tool routes) | app                                                       | `Svc.Adapters`                                                |
| `POST /scr/rescreen`                                                                                               | app                                                       | `Svc.Workflow`, `Svc.BankSystems` (the hub's final re-screen) |
| `POST /scr/admin/list-entries`                                                                                     | app + forwarded user, step-up 300 s                       | `Svc.Workbench`; forwarded user `Compliance.Officer`          |
| `GET /scr/console/**`                                                                                              | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench`                                               |

`sim-payment-hub` routes:

| Route                                                                                                                                                                      | Token type                                                | Allowed roles                                 |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- | --------------------------------------------- |
| `POST /pay/instructions`                                                                                                                                                   | app                                                       | `Svc.Adapters`                                |
| `GET /pay/instructions/{instruction_id}`, `GET /pay/presentations/{ref}`, `GET /pay/presentations/{ref}/intent` (the payment as the hub fills it and the G4 evidence hash) | app                                                       | `Svc.Adapters`, `Svc.Workflow`                |
| `GET /pay/exceptions`, `GET /pay/console/**`                                                                                                                               | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench`                               |
| `POST /pay/instructions/{instruction_id}/manual-release` (the answer carries `presentation_ref`, so the workbench can raise the workflow event)                            | app + forwarded user                                      | `Svc.Workbench`; forwarded user `PaymentsOps` |

`workflow` routes:

| Route                                                                                                                               | Token type                          | Allowed roles                                                                                  |
| ----------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------- | ---------------------------------------------------------------------------------------------- |
| `POST /api/presentations`, `GET /api/presentations/{ref}/status`, `POST /api/presentations/{ref}/events/{event}`, `GET /api/agents` | app                                 | `Svc.Workbench` (gate events carry no forwarded user: the signed token is the authority, §6.2) |
| `POST /api/presentations/{ref}/findings/{findingId}/decision`                                                                       | app + forwarded user                | `Svc.Workbench`; forwarded user `Examiner`                                                     |
| `POST /api/agents/{agent}/stop`, `POST /api/agents/{agent}/rearm`                                                                   | app + forwarded user, step-up 300 s | `Svc.Workbench`; forwarded user `ModelOwner` or `HeadTradeOps` (stop), `HeadTradeOps` (re-arm) |
| `POST /api/presentations/{ref}/manual-resume`, body `{area?, note?}`; contract in §6.2b                                             | app + forwarded user, step-up 300 s | `Svc.Workbench`; forwarded user `HeadTradeOps` or `ExamTeamLead`                               |
| `POST /api/screening/list-changed`                                                                                                  | app                                 | `Svc.BankSystems`                                                                              |
| `/runtime/webhooks/durabletask/**`                                                                                                  | none                                | no caller: Easy Auth denies every identity; the route is not in the registry                   |

Console user scope. The four `sim-*` registries can require the forwarded persona token on their console routes (`TF_CONSOLE_USER_SCOPE=true`; the persona sets above are then enforced a second time in the simulator). It is `false` in Bicep because the workbench sends only its app token on console reads. Turning it on while the workbench does not forward `X-TF-User-Assertion` would refuse every console read. As long as it is off, the workbench registry is the only persona check on console data.

`docs-service` error body. Every error that `docs-service` returns has the body `{"error": "<CODE>", "detail": "<text>"}`. This includes request-validation failures, which do not use FastAPI's default `{"detail": [...]}` body.

| Answer            | When                                                                                                                                                                                                                                        |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 422 `BAD_REQUEST` | a missing or malformed query or path parameter on any route; `detail` = `query.<name>: <reason>` (parameter names and reasons only, never the submitted value)                                                                              |
| 422 `BAD_ID`      | `GET /docs/presentations/{ref}/extraction-saved`: `document_id` or `extraction_result_id` is not a GUID (`detail` = `<param> is not a GUID`); the value never reaches the SQL conversion, where it would fail as a 500 that Durable retries |

The workflow's `docs-service` client reads `error` and `detail` (detail truncated to 200 characters) and treats a 422 as a refusal, not a transient fault: it is never retried. A 5xx or a connection failure raises and is retried (§6.2c). Scanner readiness is read with the authenticated `GET /docs/scan/status` (200 = clamd answers, 503 `SCAN_UNAVAILABLE` = not ready). There is no anonymous scanner check, because `/healthz` stays the only anonymous route (§1, §11).

### 4.3a `docs-service` intake body

`POST /docs/presentations/{ref}/files` takes the document as the raw request body (no multipart), with the query parameters `declared_type`, `language_hint` and `registered_by_oid`. A body with `Content-Type: application/json` is a register-from-pack request naming a file in `scenario-packs` (§10.2); it goes through exactly the same checks.

Order of checks:

1. The declared type must be PDF, PNG, JPEG or TIFF and agree with the leading bytes.
2. Streamed size cap `TF_UPLOAD_MAX_BYTES` (default 20 MiB; the workbench uses the same cap).
3. SHA-256.
4. The original is written to `docs/<sha256>`.
5. ClamAV `INSTREAM` scan on the sidecar (`127.0.0.1:3310`).
6. The row is written.

Infected or unscannable content is quarantined fail-closed: no Document Intelligence call, no agent step, and no route ever serves its bytes. `registered_by_oid` is informational and never an authorization input: the caller is `Svc.Workbench`, and the officer's identity is checked by the workbench route.

Register-from-pack at the workbench. The workbench route `POST /api/presentations/{ref}/documents` with a JSON body registers one pack document per call and accepts an optional `complete_intake` (boolean, default `false`). The workbench strips the flag before it calls `docs-service`, which never sees it. When it is `true`, the workbench raises `intake_complete` (§6.2) after the document is stored and adds `intake: "complete"` to its answer; the caller sets it on the last document of the pack. A failed raise is returned as the upstream error. Repeating the call is idempotent by SHA-256 and raises the event again. A hand upload (raw body) never raises it: the officer presses "Submit for examination" (`POST /api/presentations/{ref}/submit`).

### 4.4 Step-up and gate signing

The signing method is `recorded-interactive`: every gate decision is signed by a person in a real browser sign-in.

In the workbench (every run, demo or test):

* Routes with `step_up_seconds` (gate signing, stop, re-arm, screening-list administration and manual-queue resume) need a token whose `auth_time` is at most 300 s old (plus at most 60 s clock skew) when the callee checks it.
* Before such an action the SPA calls MSAL interactively (`acquireTokenRedirect` or `acquireTokenPopup`) for `api://tf-workbench-demo/<scope>` with `prompt: "login"` and `extraQueryParameters: { max_age: "180" }`. The `max_age` is always positive. `max_age=0` is never sent, because Entra cannot satisfy it once the user has authenticated and returns to the credential prompt again and again. `prompt=login` forces the credential step, so `auth_time` is fresh. The SPA still refuses a token whose `auth_time` is older than 240 s, and the callee still enforces 300 s. The SPA never serves this token from the cache and holds it in memory only for the one action.
* The workbench API checks `auth_time` first (fast refusal: 403 with reason `STALE_AUTH`, so the SPA prompts again). The callee (`approval-service`, `workflow`, `sim-screening`) checks it again itself.
* The access token has no `amr` claim, so no service checks or displays MFA. The label "`prompt=login` re-authentication shows the step-up pattern; it does not prove MFA" stays.

In the scenario runner (`Demo/tests/e2e/**`):

* The runner drives the deployed workbench in a headed browser (Playwright). The first sign-in of each persona uses `prompt=login` with no `max_age`. Every step-up uses `prompt=login` with a positive `max_age` (default 180 s, `TF_STEPUP_MAX_AGE`; never `max_age=0`). The runner refuses a step-up token whose `auth_time` is older than 200 s.
* By default the runner pauses at each sign-in, and the operator completes the Entra sign-in for that demo user at the keyboard (Temporary Access Pass, or MFA). The runner then resumes.
* With `-AutoSignIn` (unattended), the runner types the persona's user name and Temporary Access Pass itself in the same headed browser, at the first sign-in and at every step-up. The passes come once on stdin from the operator-only DPAPI file and are never an argument, environment variable, file or log entry. Nothing changes on the server side: every gate still gets a real, fresh sign-in. `-AutoSignIn` cannot be combined with `ropc-optin`. See [scenario runner, unattended sign-in](../runbook/scenario-runner.md#unattended-sign-in--autosignin).
* Forbidden by default: the password (ROPC) flow, storing or typing a demo-user password, minting or replaying user tokens outside the browser, and signing with an app token. The only scripted credential entry is the Temporary Access Pass with `-AutoSignIn`.
* The password flow exists only as a dormant opt-in, off by default (a demo simplification, see [architecture §11](architecture.md#11-what-the-demo-simplifies)). The client `tf-demo-smoke` exists only when `New-EntraApps.ps1 -IncludeSmokeClient` created it, and the runner uses it only with `-SigningMethod ropc-optin -IHaveACaExclusion` after the tenant owner has granted a Conditional Access exclusion for the demo users (architecture §4.2). The default estate has no such client, and the default method is `recorded-interactive`.
* Evidence per gate, written to the run folder (gitignored): `scenarioId`, `runId`, `presentation_ref`, `gate`, `token_id` (`jti`), `approver_oid`, `auth_time` age at signing (seconds), Durable instance ID, Foundry run IDs of the steps before the gate, outcome, and a browser trace or recording with credential fields masked. No token value, password, pass or document text is written.
* A gate scenario with no evidence record counts as failed, never as skipped. Non-gate assertions in the same scenario use the same browser session. API-level checks with app tokens are allowed only for read routes and negative tests.
* Each demo user needs an unexpired Temporary Access Pass (or a registered MFA method) before the session ([deploy step 6](../runbook/deploy.md#step-6-create-the-persona-users-and-sign-in-with-a-temporary-access-pass)).

## 5. Edge authentication (layer 1)

| App               | Platform authentication                                                                                                                                                        | `allowedAudiences`                          | `allowedApplications` (client IDs of)                                  | `excludedPaths` | Unauthenticated action |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------- | ---------------------------------------------------------------------- | --------------- | ---------------------- |
| workbench         | none (serves the SPA); in-code middleware only; MSAL auth code + PKCE; same-origin API; no CORS wildcard; CSP `default-src 'self'`                                             | n/a                                         | n/a                                                                    | n/a             | middleware 401         |
| approval-service  | Container Apps built-in auth, Entra provider                                                                                                                                   | `tf-platform-demo` client ID and App ID URI | `id-workbench`, `id-workflow`                                          | `/healthz`      | `Return401`            |
| docs-service      | same                                                                                                                                                                           | same                                        | `id-workbench`, `id-workflow`, `id-mcp-adapters`                       | `/healthz`      | `Return401`            |
| mcp-adapters      | same                                                                                                                                                                           | same                                        | `id-apim`                                                              | `/healthz`      | `Return401`            |
| sim-trade-finance | same                                                                                                                                                                           | same                                        | `id-mcp-adapters`, `id-workflow`, `id-workbench`                       | `/healthz`      | `Return401`            |
| sim-core-banking  | same                                                                                                                                                                           | same                                        | `id-mcp-adapters`, `id-workflow`, `id-workbench`                       | `/healthz`      | `Return401`            |
| sim-screening     | same                                                                                                                                                                           | same                                        | `id-mcp-adapters`, `id-workflow`, `id-workbench`, `id-sim-payment-hub` | `/healthz`      | `Return401`            |
| sim-payment-hub   | same                                                                                                                                                                           | same                                        | `id-mcp-adapters`, `id-workflow`, `id-workbench`                       | `/healthz`      | `Return401`            |
| workflow          | App Service built-in auth on Flex, Entra provider; HTTP triggers use `auth_level=ANONYMOUS` and the in-code middleware; no function, system or master key is ever a credential | same                                        | `id-workbench`, `id-sim-screening`                                     | `/api/healthz`  | `Return401`            |

`allowedApplications` uses the client ID of each user-assigned identity, known at deployment time (§12.1). Easy Auth (the platform's built-in authentication) cannot check app roles; the middleware (§4) does.

`allowedApplications` is mandatory. Container Apps built-in authentication answers every app-only token with an empty-body 403 when `defaultAuthorizationPolicy.allowedApplications` is not set. Every row above with Easy Auth therefore sets `properties.identityProviders.azureActiveDirectory.validation.defaultAuthorizationPolicy.allowedApplications` to the listed client IDs, and `validation.allowedAudiences` to `{tf-platform-demo client ID, api://tf-platform-demo}`. An empty-body 403 from an app is diagnosed as a missing caller in this list.

## 6. Workflow contract

### 6.1 Instance, states and overlays

There is one orchestration instance per presentation. The instance ID is `presentation_ref`.

* States: `RECEIVED → EXTRACTED → UNDER_EXAMINATION → AWAITING_DECISIONS → CLEARED → RELEASED | REFUSED → SEALED`.
* Parked state: `AWAITING_HSA_RULING`.
* Terminal state before the seal: `CLOSED_NO_RELEASE`.
* Overlays: `HOLD`, `STOPPED`, `MANUAL_QUEUE`.

See [schematic 03](../schematics/03-presentation-state-machine.svg).

Intake wait. The orchestration starts at registration, so the five-banking-day clock runs from registration and is never paused. The case stays in `RECEIVED` ("awaiting documents"; there is no separate state) until the `intake_complete` event (§6.2). Nothing is analysed before that event. The wait is bounded by the clock plan, not by a setting: an internal instant `intake_deadline` is armed at the next escalation or breach instant that has not fired yet. It has no `wf.clock` row and no notice of its own. When it comes first, the escalation fires as usual and the case enters `MANUAL_QUEUE` once (reason `INTAKE_NOT_COMPLETED`, area `intake`, with the deadline). The flow keeps waiting for `intake_complete` or for a `manual_resume` of area `intake` (§6.2b); either one clears the overlay. A back-dated case whose instants are all in the past has no bound and simply waits.

Parking for resume. A case sent to `MANUAL_QUEUE` by a failed step does not end its orchestration. It waits where it failed (extraction, case facts, a seal), with its clocks running, for a `manual_resume` (§6.2b).

### 6.2 External events

The `workflow` HTTP API raises these events after `approval-service` has recorded the signed token. The route is `POST /api/presentations/{ref}/events/{event}` with the body shown below. Before the orchestrator acts, the workflow resolves `token_id` to the stored compact JWS (§10.3, read of `apr.approval_token`), verifies it itself (§7.4) and records the nonce in `wf.used_nonce`.

| Event                       | Body                                                                   | Effect                                                                                                                                                                                                                                                                  |
| --------------------------- | ---------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `intake_complete`           | `{}` (any field: 422 `VALIDATION`)                                     | Accepted only while the case is `RECEIVED` (else 409 `NOT_AWAITING_INTAKE`). Ends the intake wait (§6.1). Details below the table                                                                                                                                       |
| `fields_review_complete`    | `{}` (any field: 422)                                                  | Allowed only in `EXTRACTED` (else 409 `NOT_AWAITING_REVIEW`) and only when the field review is complete (else 409 `FIELDS_NOT_REVIEWED`; unreachable: 503 `REVIEW_STATUS_UNAVAILABLE`). Sets the review lock. Moves to `UNDER_EXAMINATION`. Details below the table     |
| `g1_decision`               | `{token_id}`                                                           | The decision is taken from the stored token: `approve` (compliant sign-off, `aud workflow`) or `refuse` (refusal path, `aud notice`). It must match what the open G1 gate was opened for                                                                                |
| `g2_decision`               | `{token_id, outcome: approve \| refer_to_HSA}`                         | `approve` continues. `refer_to_HSA` parks in `AWAITING_HSA_RULING` (settlement blocked; clocks and holds run)                                                                                                                                                           |
| `hsa_ruling`                | `{token_id, ruling: endorsed \| rejected, hsa_reference}`              | `endorsed` resumes toward G3 or G4. `rejected` → `CLOSED_NO_RELEASE` → `SEALED`. `hsa_reference` is mandatory here and optional at signing. When the signer did not bind it into `evidence_hash`, the workflow records its own `ruling_record_digest` with the decision |
| `g3_release`                | `{token_id}` (decision `release`)                                      | The workflow calls `POST /cbs/holds/{holdId}/release` with the token (`aud hold-release`). No event keeps the hold. With several holds, the token's evidence hash selects the hold                                                                                      |
| `g4_decision`               | `{token_id}` (decision `approve`)                                      | Required when the USD equivalent exceeds `G4_LIMIT_USD`. The release agent's `submit_payment_instruction` is approved only with it. See "G4 re-open on fee-quote expiry" below                                                                                          |
| `refusal_issuance_recorded` | `{issued_at, bank_ref}` or `{cannot_issue: true}`                      | Only in `REFUSED` (else 409 `NOT_AWAITING_ISSUANCE`). `REFUSED → SEALED`                                                                                                                                                                                                |
| `manual_handoff_attested`   | `{}`                                                                   | Evidence, not approval. Allowed only when the refusal went to the manual export (else 409 `NO_MANUAL_HANDOFF`). Records `refusal_submitted` with `stage: manual_handoff_attested`. Changes no state and opens no gate                                                   |
| `payment_manually_released` | `{}` or `{instruction_id}` (a GUID; any other field: 422 `VALIDATION`) | Produced by the workbench manual-release route (§4.3). The workflow re-checks the payment hub before accepting. A case in `manual_payment` then reaches `RELEASED` and is sealed. Details below the table                                                               |

`intake_complete`:

* The workbench raises it on TradeOps "Submit for examination" (`POST /api/presentations/{ref}/submit`) or on `complete_intake: true` with the last register-from-pack document (§4.3a).
* After it, the documents are analysed (layout, Prompt Shields) and extracted.
* It writes nothing to the journal, because a second `RECEIVED` entry would read as a state change; the orchestration records its own transitions.
* A repeat while the case is still `RECEIVED` is consumed once and is harmless.

`fields_review_complete`:

* The completeness check is `docs-service` `GET /docs/presentations/{ref}/review-status` reporting `complete`. There is no bulk confirm.
* Review lock: accepting the event sets `fields_locked = 1` in `wf.v_case_state`. From then on `docs-service` refuses every field review with 409 `FIELDS_LOCKED`. It re-checks the lock inside its write transaction and fails closed if the read fails.

`payment_manually_released`:

* The workbench manual-release route sends it after the hub released the instruction, with the hub's `instruction_id`.
* The workflow does not trust the caller. It re-reads `sim-payment-hub` (as `Svc.Workflow`) and accepts only when the hub shows a released instruction of this presentation (else 409 `NOT_RELEASED`). When `instruction_id` is sent, that very instruction must be among them (else 409 `INSTRUCTION_NOT_RELEASED`).
* Hub unreachable: 503 `PAYMENT_STATE_UNAVAILABLE`.

Answers:

* 202: accepted.
* 200 `duplicate`: a token already accepted (the orchestrator drops it) or a replayed nonce.
* 404: `UNKNOWN_EVENT`, `TOKEN_UNKNOWN`.
* 409: `GATE_NOT_OPEN`; `LEDGER_MISMATCH` (the ledger row and the signed claims disagree; nothing is spent); `CASE_CLOSED` for every event once the case is `SEALED`.
* 422: `TOKEN_DOES_NOT_FIT_GATE`, `DECISION_MISMATCH`, `VALIDATION`.
* Verification failures of §7.4 keep their 403 reason codes.

Decision words (what a token's `decision` may be): G1 `approve` or `refuse`; G2 `approve` or `refer_to_HSA`; HSA `endorsed` or `rejected`; G3 `release`; G4 `approve`.

Event data on the wire. The adapter raises each event with `client.raise_event(instance_id, name, payload)`, where `payload` is the dict of the table above (always an object; `{}` for the events without a body). `azure-functions-durable` 1.7.0 JSON-encodes that value (`DurableOrchestrationClient.raise_event`) and then posts it with aiohttp `json=`, which encodes it a second time. The Python orchestrator therefore receives a JSON string, not a dict. The orchestration normalises every event in one place (`EventHub.wait_any` and `wait_event` call `decode_event_data`):

* a dict is kept;
* a string (also a doubly encoded one, at most two decodes) is parsed;
* `None` or `""` becomes `{}`;
* anything else is invalid.

An unreadable payload is logged with the event name and the Python type only, never the content. It is never read as a decision. The five gate events and the issuance record need their fields (`token_id`; G2 `outcome`; HSA `ruling`; `issued_at` and `bank_ref` or `cannot_issue`). Without them the case is parked in `MANUAL_QUEUE` with `EVENT_PAYLOAD_INVALID` while the gate stays open (fail closed). The same decision sent again is accepted (see the troubleshooting runbook). The sender cannot avoid the double encoding, because the library encodes whatever it is given, so the receiving side handles it. The test simulator delivers event data as a string for the same reason.

Other HTTP operations:

* `POST /api/presentations` starts a case. In one transaction it creates the presentation in `RECEIVED`, the five `wf.clock` rows, the first event and the first journal entry. The instance ID is `presentation_ref`. There is no daily ceiling on new presentations.
* `GET /api/presentations/{ref}/status`.
* `POST /api/presentations/{ref}/findings/{findingId}/decision` writes `wf.finding_decision` with the examiner `oid` from the forwarded token.
* `POST /api/screening/list-changed` re-screens open presentations (`moment = list_change`) and raises `list_changed` on each.
* `POST /api/presentations/{ref}/manual-resume` (§6.2b).

G4 re-open on fee-quote expiry. The G4 token's `exp` is bounded by the fee quote it signs over (§7.1). The workflow obtains the quote itself (`POST /tf/fee-quotes` as `Svc.Workflow`). If the quote is unavailable, G4 fails closed with `FEE_QUOTE_UNAVAILABLE`. A Durable timer `g4_quote` fires at the quote deadline. If G4 is still unsigned, activity `reopen_g4`:

1. fetches a fresh quote;
2. cancels the old gate, so a token signed on it can no longer be accepted;
3. opens a new gate instance (`reopen: {reopened, reason: fee_quote_expired, previous_gate_id, reopen_no}`);
4. sends `SecondApprover` a `gate_reopened` notice.

If the token was accepted just before the timer, nothing is re-opened. The number of re-opens is limited by the setting `TF_G4_MAX_REOPENS` (default 3, range 0 to 10, §14); the `reopen_g4` activity reads it and answers `limit` before touching a gate. Past the limit the case goes to `MANUAL_QUEUE` with `G4_QUOTE_EXPIRED_REOPEN_LIMIT`. A failed re-open gives `G4_REOPEN_FAILED:<code>`. A manual resume of that case re-opens G4 once more with a fresh quote (`reason: manual_resume`); this re-open is not counted against the limit (§6.2b). A live gate is never re-opened (`G4_NOT_EXPIRED`, 60 s skew allowed).

Approved case at `CLEARED`. When every applicable approval is present and no hold is open, the workflow calls `sim-trade-finance` `POST /tf/approved-cases` with exactly `{presentation_ref, credit_ref, amount, currency, settlement_ref}`, where `settlement_ref` = `STL-{presentation_ref}`. The simulator re-validates the gate tokens in `apr.approval_token`, derives the beneficiary, the FX amount, the G4 requirement and the instructions itself, and writes `tfs.approved_case`. It is the only writer of that table. Answers: 201 created; 200 for an identical duplicate. A 403, 404, 409 or 422 sends the case to `MANUAL_QUEUE` as `APPROVED_CASE_NOT_RECORDED:<code>`, and the case does not reach `CLEARED`. `sim-payment-hub` and the release tool read the record (§10.3).

Seal. Sealing writes `evidence/{ref}/decision-record-{sha16}.json`, stores its hash in `wf.decision_record`, records `sealed`, then deletes the presentation's Foundry conversations. Messages are not fetched at seal. The failed-intake signed export is the refusal package plus the G1 token.

### 6.2a Agent step retries

Foundry `429` on an agent step:

1. The workflow drops the conversation (best-effort delete, marked deleted).
2. It honours `retry-after`. Without it, it backs off exponentially from 5 s, at most 60 s per wait and 120 s in total.
3. It retries the whole step with a fresh conversation, at most three times.
4. Then the step fails (`agent_step_failed` with the retry count, the Foundry error code and message, and any `retry-after`), and the usual retry policy and `MANUAL_QUEUE` apply.

The wall-clock 429 budget of one agent step is `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S` = 600 s in the IaC (code default 180, range 30 to 900). It starts at the step's first 429. It also counts the 32 to 187 s for which the Foundry Agent Service holds a 429 before returning it.

Transport errors on REST calls (intermittent TLS `SSLError`, connection reset) are retried at 2, 4, 8 and 16 s. A `POST` is retried only when the error occurred before the request was sent. The agent send retries 429, 502, 503 and 504, up to five attempts. TLS verification is never relaxed.

Capacity behind these retries: GPT-5.1 (`2025-11-13`), Global Standard. Deployment `gpt-51-general` has 500K TPM (750K in the `demo` environment) and `gpt-51-exam` has 250K TPM (see [architecture §10](architecture.md#10-key-design-choices)). The deployment names are in the azd output `FOUNDRY_MODEL_DEPLOYMENTS`.

### 6.2b Manual-queue resume

`POST /api/presentations/{ref}/manual-resume` on `workflow` requires the app token `Svc.Workbench` plus the forwarded user token (§4.2) of `HeadTradeOps` or `ExamTeamLead`, with `auth_time` at most 300 s old.

Body: `{area?, note?}`. No other field is allowed.

* `area` names one failure as the queue shows it, for example `intake`, `extraction`, `case_facts` or an agent step's area. An area mapped to an agent checks that agent's kill switch. Without `area`, every recorded failure is considered.
* `note` is 1 to 200 characters. It is refused with `RESTRICTED_CONTENT` when it carries restricted wording.

One case per request; there is never a bulk action.

| Answer                                                               | When                                                                                                                                                                                                   |
| -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 202 `{status: accepted, event: manual_resume, resume_no, remaining}` | The request is journaled with the person's `oid` (`manual_queue_entered`, `stage: resume_requested`, `area`, `resume_no`, optional `note`) and the `manual_resume` event is raised to the orchestrator |
| 401 `MISSING_USER_ASSERTION`; 403                                    | No forwarded user; wrong role or stale `auth_time` (route registry); `IDENTITY_INCOMPLETE` (no usable `oid`)                                                                                           |
| 404 `NOT_FOUND`                                                      | Unknown case                                                                                                                                                                                           |
| 409 `CASE_CLOSED`, `NOT_IN_MANUAL_QUEUE`, `CASE_STOPPED`             | The case is sealed, not in the manual queue, or stopped                                                                                                                                                |
| 409 `AGENT_STOPPED`                                                  | Kill-switch layer 1 is set for the agent of the named area (§8)                                                                                                                                        |
| 409 `MANUAL_RESUME_LIMIT`                                            | `TF_MANUAL_RESUME_MAX` requests were already made for this presentation (default 3, range 1 to 10, §14); counted and written in one transaction                                                        |
| 422 `VALIDATION`, `RESTRICTED_CONTENT`                               | Malformed body or note                                                                                                                                                                                 |

The orchestrator then runs only what failed, from the case's own state:

* An agent step gets a new step ID, numbered from 51 (for example `STEP-EXM-51`), so it runs in a fresh conversation.
* Extraction and the case facts are retried where the flow parked.
* A gate is opened again only when the failure was that it could not be opened. An open or decided gate is never opened twice.
* A G4 that hit `TF_G4_MAX_REOPENS` is re-opened with a fresh quote (`reason: manual_resume`).
* A failed seal or refusal handoff is retried.
* A failed release is retried only after the payment hub shows that nothing was released.
* An `intake` resume clears the intake overlay and keeps waiting for `intake_complete`.

Not retried (journaled `resume_refused`, `NOT_RESUMABLE`): a refused signature, a payment the hub refused, a refusal package that was rejected or blocked.

The step re-checks the kill switch itself. Each outcome is journaled (§16). The overlay is taken off before the step runs again; a second failure puts it back with its own entry. A Murabaha case whose Sharia step is `manual` or `pending` is never treated as ready for release.

### 6.2c Extraction output rule and post-check

Output rule. In the extraction agent's output, each document's `extraction_result_id` is non-null if and only if `processing_status` is `"saved"`. The output schema (`Demo/src/workflow/runtime/schemas/tf-extraction.output.schema.json`) still accepts `null` with `"saved"`, so the workflow enforces the rule itself. Stating the rule in the schema or in the agent instructions is an open follow-up for the agent owner.

Post-check (`run_post_checks`, extraction). The workflow never assumes a document is saved:

| Failed check          | When                                                                                                                  |
| --------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `NOT_SAVED`           | The agent reports `processing_status: "saved"` with a null `extraction_result_id`; no request is sent                 |
| `INVALID_ID`          | `GET .../extraction-saved` answers 422 (`BAD_ID` or `BAD_REQUEST`, §4.3); the service `detail` is kept in the failure |
| `FIELD_RULES_REFUSED` | `GET .../field-rules` answers 422                                                                                     |

A failed check gives a proposal with `checks_passed` false. The extraction phase then sends the case to the manual queue once, as `POST_CHECKS_FAILED`, with the failed codes in the proposal's `post_checks_json`. The 422 does not escape the step, so Durable does not retry the activity on the same conversation (which would give the same output and the same 422).

### 6.3 Clocks

All instants come from data through `common.calendar`: place of presentation (default Dubai, `Asia/Dubai`), Saturday and Sunday weekend, `dir.holiday_calendar`. Day 0 is the presentation day.

* Escalations: 09:00 local on banking days 2, 3 and 4.
* `issue_by`: 17:00 local on day 5.
* `handoff_target_by` = `issue_by` − 4 h.
* Freeze clock: 24 h from a potential match. EOCN clock: 5 working days from a potential match. Neither is ever paused.

On start, the orchestrator fires every instant already in the past (event `caught_up: true`) and then chains durable timers of at most 5 days. The intake wait (§6.1) does not pause any clock; it only adds the internal `intake_deadline` instant.

### 6.4 Role projections and the neutral status

The workbench builds every response from a projection chosen by role, in the API data layer. The `RelationshipManager` projection exposes only:

| Internal state or overlay                                                                                                                             | Neutral status shown to RM |
| ----------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------- |
| `RECEIVED`, `EXTRACTED`, `UNDER_EXAMINATION`, `AWAITING_DECISIONS`, `AWAITING_HSA_RULING`, `CLEARED`, any `HOLD`, `STOPPED` or `MANUAL_QUEUE` overlay | `In review`                |
| `RELEASED`                                                                                                                                            | `Settled`                  |
| `REFUSED`                                                                                                                                             | `Discrepancies notified`   |
| `CLOSED_NO_RELEASE`, `SEALED`                                                                                                                         | `Closed`                   |

No gate name, hold, screening, AML, finding term or count reaches the RM in any response, error, count, notice or email. The multilingual term list lives in `common`.

RM tipping-off control as built ("tipping-off" means revealing to a relationship manager, and so possibly to the customer, that a case is under screening or AML review):

* The RM projection is exactly `{presentation_ref, status}` in the list, the detail, notices and errors. Overlays read `In review`.
* The RM holds no console route (§4.3) and is never an email recipient.
* The deterministic case-state projection used by the supervisor tool carries no names, holds, screening or alert state.
* The implementation runs a route-wide multilingual tipping-off sweep over every RM-reachable answer.

## 7. Approval service and approval tokens

### 7.1 Token format

An approval token is a compact JWS with header `{"alg":"ES256","typ":"JWT","kid":"<Key Vault key id with version>"}`. It is signed through Key Vault `keys/sign` (key `tf-approval-signing`, EC P-256, software-protected).

Claims: `v`, `jti`, `gate` (`G1 | G2 | G3 | G4 | HSA`), `aud` (`workflow | notice | hold-release | payment`), `presentation_ref`, `decision`, `evidence_hash`, `approver_upn`, `approver_oid`, `role`, `nonce`, `kid`, `iat`, `exp`, `auth_time`.

| Gate and decision     | `aud`          | `evidence_hash` covers                                              | Acting verifier                                       |
| --------------------- | -------------- | ------------------------------------------------------------------- | ----------------------------------------------------- |
| G1 compliant sign-off | `workflow`     | Presentation digest (documents and accepted findings)               | `workflow`                                            |
| G1 refusal            | `notice`       | Refusal package digest                                              | `sim-trade-finance` refusal intake                    |
| G2 approve or refer   | `workflow`     | Board memo digest                                                   | `workflow`; evidence for `sim-payment-hub` (Murabaha) |
| HSA ruling            | `workflow`     | Ruling record digest including `hsa_reference`                      | `workflow`                                            |
| G3 release            | `hold-release` | Hold record digest                                                  | `sim-core-banking`                                    |
| G4 approve            | `payment`      | Payment-instruction hash and fee-quote ID; `exp` ≤ fee-quote expiry | `sim-payment-hub`                                     |

### 7.2 Signing (`POST /approvals/sign`)

Body: `{presentation_ref, gate, decision, gate_id}`. Identity, role and `auth_time` come only from the forwarded user token (§4.2).

The service refuses with 403 and a reason code when:

* the token is app-only;
* `auth_time` is older than 300 s (`STALE_AUTH`);
* the role does not match the gate;
* the gate is not open;
* separation of duties (SoD) fails: `SELF_APPROVAL`, `PRIOR_SIGNER`, `SAME_PERSON_G2_G3` (§18).

On success it writes `apr.approval_token` (append-only) and `apr.signer_history`, then returns `{token_id}`. The workbench raises the workflow event with that ID.

Token lifetime: `TF_APPROVAL_TOKEN_TTL_SECONDS` = 1800 s (set in Bicep, equal to the code default). G4 tokens also expire no later than their fee quote. A gate cancelled by a G4 re-open (§6.2) refuses further signatures, and its tokens no longer fit any open gate.

### 7.3 Key access and `kid`

* Signer: only `id-approval-service` holds `Key Vault Crypto User` on the key resource (`keys/sign/action`).
* Verifiers (`id-workflow`, `id-sim-payment-hub`, `id-sim-core-banking`, `id-sim-trade-finance`) hold the custom role `tf-key-public-reader` (`Microsoft.KeyVault/vaults/keys/read` data action only) on the key. They fetch the public JWK by `kid` and cache it per `kid` for the process lifetime. An unknown `kid` triggers one Key Vault read. A `kid` not under `tf-approval-signing` is refused.
* Rotation creates a new key version. Tokens signed with the previous version stay verifiable until their `exp`.

### 7.4 Verification by the acting system

The acting system runs an independent second check. It verifies, in this order:

1. the signature, with the cached public key;
2. `aud` equals its own audience;
3. `exp`;
4. `presentation_ref`;
5. `role` against the gate;
6. `evidence_hash` against its own recomputation;
7. SoD from the signer set it rebuilds itself from every verified token of the presentation in `apr.approval_token` (never from `apr.signer_history` alone);
8. then it inserts `nonce` into its own `used_nonce` table in the same transaction as the action. A replayed nonce is refused (`NONCE_USED`).

Tokens of other gates of the same presentation are verified for signature, gate, role and presentation only. They are evidence, not the authorisation of this action.

Nonce stores: `wf.used_nonce`, `cbs.used_nonce`, `pay.used_nonce`, `tfs.used_nonce`.

### 7.5 Refusal intake acknowledgement: a digest, not a signature

`POST /tf/refusal-packages` verifies the G1 refusal token (`aud notice`, SoD from the rebuilt signer set, `finding_editor_oids`). It answers with an acknowledgement whose proof is `ack_sha256`: SHA-256 over the package ID, `presentation_ref`, the package body digest, the G1 `token_id` and the acknowledgement instant. It is stored in `tfs.refusal_ack`.

`ack_sha256` is not a cryptographic signature. The bank-systems tier holds only `keys/read` on `tf-approval-signing` (§7.3) and no signing key of its own, and giving a simulated system a signing key would widen the approval-token trust model. The signed object is the G1 token, which is bound to the package digest; the acknowledgement references it. Whether the demo needs a distinct signed acknowledgement, and with which key, is still open (a demo simplification, see [architecture §11](architecture.md#11-what-the-demo-simplifies)).

A refusal intake failure sends the case to the manual export path (`manual_handoff_attested`, §6.2).

## 8. Kill switch

| Item                         | Contract                                                                                                                                                                                                                                                                                                                                                                       |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Layers                       | Layer 1: `tf.agent_switch` row, checked by `workflow` before every agent step (stopped: the next step goes to `MANUAL_QUEUE`). Layer 2: APIM named value `tf-ks-<agent>`; any value other than exactly `running` returns 403 at APIM. Layer 3 (identity disable): not implemented (a demo simplification, see [architecture §11](architecture.md#11-what-the-demo-simplifies)) |
| Agents                       | `extraction`, `examination`, `sharia`, `screening`, `release`, `supervisor` (one switch per agent covers all of that agent's MCP servers)                                                                                                                                                                                                                                      |
| Single writer                | `workflow` (`id-workflow`) through the custom role `tf-killswitch-writer` (`Microsoft.ApiManagement/service/namedValues/read` and `/write`), assigned at each of the six `tf-ks-*` named-value scopes. `workbench` holds no APIM role                                                                                                                                          |
| Creation                     | Two-step arming during provisioning. Details below the table                                                                                                                                                                                                                                                                                                                   |
| Teardown guard               | The `predown` hook guards, snapshots and deletes the demo Foundry agents. Details below the table                                                                                                                                                                                                                                                                              |
| Stop and re-arm              | Workbench `POST /api/agents/{agent}/stop` or `/rearm` forwards the user token. `workflow` validates role, `auth_time` ≤ 300 s and `oid` itself, then writes both layers and the journal. Stop: `ModelOwner` or `HeadTradeOps`. Re-arm: `HeadTradeOps` only. Effect from the next step of every open presentation; clocks and holds continue                                    |
| Write order and confirmation | Layer 1 and layer 2 are written in a fixed order and layer 2 is confirmed by polling. On timeout: 504 `KS_UNCONFIRMED`. Details below the table                                                                                                                                                                                                                                |

Creation. APIM refuses a policy that references a named value which does not exist, and `tf-ks-*` must never be in Bicep. Provisioning is therefore two-step.

* Step 1 (Bicep). While `apimKillSwitchReady` = `false`, every MCP API gets a fail-closed bootstrap policy that answers 503 without calling the backend, and azd `APIM_POLICY_MODE` = `bootstrap`. `apimKillSwitchReady` comes from azd `APIM_KILLSWITCH_READY`, computed by `preprovision`: true only if the APIM of this group exists and all six `tf-ks-*` exist.
* Step 2 (`postprovision`), in this order:
  * (5) `GET` each `tf-ks-<agent>`; create it only if absent, with `running` (`secret: false`), and poll every 5 s up to 90 s. An existing `stopped` is never touched.
  * (6) Assign `tf-killswitch-writer` to `id-workflow` at each named-value scope.
  * (7) Deploy `infra/modules/apim/apim-mcp-policies.bicep` with `armed=true` (the generated pack policies) and verify `validate-azure-ad-token` on every MCP API.
  * (8) Only then set `APIM_KILLSWITCH_READY=true` and `APIM_POLICY_MODE=generated`.
* Later provisions deploy the generated policies directly from Bicep.
* Agent tests run after `postprovision`. `predeploy` refuses to ship images and code unless `APIM_POLICY_MODE` = `generated` and `OPS_RUNNER_EXISTS` = `true`.
* `postdown` resets `APIM_KILLSWITCH_READY=false`.
* Bicep never declares `tf-ks-*`, so `azd provision` never re-arms.

Teardown guard. The `predown` hook is a guard and a snapshot on the Azure side.

* It checks the deployment principal (the interactive MFA operator, or the certificate service principal with `DEMO_AUTH_MODE=Spn`), the sandbox subscription and the group.
* It records `APIM_NAME`, `KEY_VAULT_URI`, `FOUNDRY_ACCOUNT_NAME` and `CAE_INFRASTRUCTURE_RG` for `postdown`.
* It changes no ARM resource and does not touch the evidence immutability policy.
* It deletes every demo Foundry agent (data plane, §9.1) before `azd down` purges the account. A failure is a warning, never a stop. `-SkipAgentDelete` skips this step.
* The kill-switch values go with APIM.

Write order and confirmation. An APIM named-value `PUT` returns 202 and completes asynchronously, so a `GET` straight after it can still return the old value.

* Stop: (1) `tf.agent_switch` = `stopped` (immediate effect on the next step); (2) `PUT` `tf-ks-<agent>` = `stopped`; (3) `GET` every 5 s until the value is `stopped`, at most 90 s; (4) journal `agent_stopped` with `confirmed: true`.
* Re-arm: (1) `PUT` `tf-ks-<agent>` = `running`; (2) poll the same way until `running`; (3) `tf.agent_switch` = `running`; (4) journal `agent_rearmed` with `confirmed: true`.
* On timeout the route returns 504 with reason `KS_UNCONFIRMED`, journals the attempt with `confirmed: false` and leaves layer 1 as written. A stop stays effective through layer 1; a re-arm leaves the agent stopped.
* The kill-switch tooling and the check follow the same poll rule.
* Stop and re-arm belong to no presentation, so they are journaled in their own hash chain under `presentation_ref` = `SYS-KILLSWITCH`.

## 9. Tools: 21 tools on 8 MCP servers

The contracts are the pack's `tools/tool-catalogue.json` and the OpenAPI documents that the build generates into `Demo/src/agents/build/out/openapi/*.openapi.json` (the build output, not `Demo/src/agents/tools/`). They are kept byte-exact (`eol=lf`, hashed in `manifest.json`). The generated documents carry the placeholder origin `https://mcp-adapters.invalid`; Bicep replaces it with the external URL of `ca-mcp-adapters`.

Per server, APIM holds:

* a REST API `mcp-tf-<server>-rest` (`openapi+json`, `subscriptionRequired` false, service URL `<adapters>/<server>`);
* an MCP API `mcp-tf-<server>` (`type: mcp`, API version `2025-09-01-preview`) exposing the server's tools, with one policy per MCP API.

| MCP server                 | Agent (one `tf-ks-*`) | Tools                                                                                                                         | Backend that owns the logic                                                                 |
| -------------------------- | --------------------- | ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| `mcp-tf-extraction`        | extraction            | `get_presentation_documents`, `get_layout_result`, `save_extraction_result`                                                   | `docs-service`                                                                              |
| `mcp-tf-examination`       | examination           | `get_credit_terms`, `get_extracted_fields`, `search_rulebook`, `check_citations`                                              | `sim-trade-finance`, `docs-service`, adapters rulebook module, adapters citation checker    |
| `mcp-tf-sharia`            | sharia                | `get_transaction_events`, `get_contract_terms`, `check_murabaha_sequence`, `search_sharia_corpus`, `get_goods_classification` | `sim-trade-finance` (2), adapters sequence rules, adapters rulebook module, `sim-screening` |
| `mcp-tf-screening`         | screening             | `read_reference_data`, `classify_goods`, `submit_screening`                                                                   | `sim-screening`                                                                             |
| `mcp-tf-screening-actions` | screening             | `place_hold`, `raise_aml_alert`                                                                                               | `sim-core-banking` (`require_approval: always`)                                             |
| `mcp-tf-release`           | release               | `get_approved_case`, `get_sharia_fees`                                                                                        | `sim-trade-finance`                                                                         |
| `mcp-tf-release-actions`   | release               | `submit_payment_instruction`                                                                                                  | `sim-payment-hub` (`require_approval: always`)                                              |
| `mcp-tf-supervisor`        | supervisor            | `get_case_state`                                                                                                              | adapters case-state module                                                                  |

Adapter rules:

* Every tool is `POST /mcp-tf-<server>/{operationId}` with a JSON body. Schemas avoid `anyOf`, `allOf`, `oneOf`.
* The adapter accepts `x-tf-agent` and `x-tf-agent-oid` only from a `Svc.Apim` caller. It refuses (403) when `x-tf-agent` is not the agent that owns the server.
* The adapter reads the step lease (`tf.step_lease`, keyed by `presentation_ref` and agent, written by the workflow before the step). It refuses a call whose `presentation_ref` has no active lease for that agent (`NO_LEASE`). The runner, not the model, sets caller identity and presentation.
* Answer within 90 s or return `{"status":"pending"}` (the MCP non-streaming limit is 100 s).
* Tool results carry document text as delimited data (`tf-untrusted-content`), never as instructions.
* Action tools (`place_hold`, `raise_aml_alert`, `submit_payment_instruction`) run only after the workflow's deny-by-default `approval_policies` approve the MCP approval request in the agent run.

Foundry project connections:

* There is one connection per MCP server, created by the scripts in the agent's own project: category remote MCP tool, target = the APIM MCP endpoint of the server, auth `ProjectManagedIdentity`, audience `api://tf-agent-tools-demo`.
* Connection names are unique per Foundry account, not per project: a second project cannot create or update a connection that another project created. The name is `conn-<agent>-<server>`, for example `conn-extraction-mcp-tf-extraction` or `conn-screening-mcp-tf-screening-actions`. The negative test creates its throwaway connection to `mcp-tf-extraction` in `proj-tf-examination` as `conn-examination-mcp-tf-extraction` and removes it afterwards.
* A tool call refused by APIM reaches `workflow` as a Foundry `400` ("A user error occurred while executing a tool call") or `424`, never as 401 or 403. `workflow` records `agent_step_failed` with the Foundry run ID and never classifies the cause from that status. Operators and tests read the cause from `ApiManagementGatewayLogs` (§13).

### 9.1 Agent lifecycle and the Foundry agent identity

* Create. `postdeploy` runs `Demo/scripts/agents/Deploy-Agents.ps1`. It creates one agent `tf-<agent>` per project and its connections (§9), selected by azd `DEMO_AGENTS` (default `all`; a subset such as `extraction` is possible, and test agents are named `skeleton-*`). The operator or the deployment service principal needs Foundry User on the account. Agent versions are not pinned unless `TF_AGENT_VERSION_<AGENT>` is set (optional; unset means latest, and the proposal records the version used).
* Stale agents. Foundry gives each agent an Entra agent identity (§3). A Foundry account re-created under the same deterministic name after `azd down --purge` can return the old agents, whose agent identity is gone, and every call then fails with 403 `AgentIdentityDisabled`. `Deploy-Agents` therefore checks each stored agent's `instance_identity.principal_id` against Graph and deletes and re-creates an agent whose identity is missing or disabled. A smoke call that still gets `AgentIdentityDisabled` triggers one more re-creation.
* Delete. The `predown` hook deletes every demo agent (`tf-*` and `skeleton-*`, all versions) in every project before the account is purged, through `Deploy-Agents.ps1 -DeleteAll`, and records the result in `.azure/<env>/agents-deleted.json`. Foundry removes the agent's identity with the agent.
* Residue is reported, never deleted by the scripts. Foundry-created agent-identity blueprints, blueprint principals and agent identities that remain (for example after an aborted run) are discovered read-only by `verify-teardown`. They are reported as `warn` with their object IDs and app IDs and listed as `adminSteps`. A Global Administrator or Agent ID Administrator deletes them (portal, or `az rest --method DELETE` followed by the `deletedItems` purge). The deployment service principal gets 403 on them and holds no extra Graph permission for this (see [cost-and-teardown §6](cost-and-teardown.md#6-teardown), item 6b).

## 10. Data ownership

### 10.1 Schemas

The demo uses one Azure SQL serverless database, `sqldb-tfdemo`. It is Entra-only, has `publicNetworkAccess` Disabled and is reachable only through its private endpoint.

Each service connects as its own contained user, named after its user-assigned identity. A contained user is a database user that exists only in the database, with no server login. Each user holds `SELECT, INSERT, UPDATE, DELETE` on its own schema(s) only, plus the reads in §10.3.

`id-workbench` is the exception. It owns no schema and holds no SQL write at all. It has `SELECT` on the objects of §10.3 only, and `DENY INSERT, UPDATE, DELETE` on schemas `dir`, `wf`, `tf`, `doc` and `apr`. A DENY wins over any grant, including on a table that a later phase adds. Every change the workbench makes goes through the owning service's API.

The `ops-runner` job (mode `sql-users`, §20) creates the users by SID with `TYPE = E`:

* The statement is `CREATE USER [<identity name>] WITH SID = 0x<client ID bytes as hex>, TYPE = E`, run inside `EXEC(N'…')`.
* It is guarded by `DATABASE_PRINCIPAL_ID`.
* A user is re-created if its SID changed.
* The server therefore needs no Graph lookup and no Directory Readers role.
* The job's identity is the only SQL administrator.

The job also applies the schema DDL (mode `schema`) from `Demo/data/schema/**`, which is baked into its image. It runs every `NNN_*.sql` in name order, then `ext/<phase>/*.sql` in phase order. Schema and seed files are checked out `eol=lf` so their recorded SHA-256 is stable.

| Schema       | Owner (writer)                                                                              | SQL user                                                         | Objects added in this file                                                                                                                                                                                                        |
| ------------ | ------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `tf`         | workflow runtime                                                                            | `id-workflow-<env>`                                              | none                                                                                                                                                                                                                              |
| `wf`         | workflow                                                                                    | `id-workflow-<env>`                                              | `wf.used_nonce`, `wf.finding_decision`; views `wf.v_case_state` (with `fields_locked`), `wf.v_case_findings` and the eleven read views of §10.3 (`ext/p07/001` to `003`). The base table `wf.decision_record` holds the seal hash |
| `doc`        | docs-service                                                                                | `id-docs-service-<env>`                                          | `ext/p06/001` extraction support                                                                                                                                                                                                  |
| `tfs`        | sim-trade-finance                                                                           | `id-sim-trade-finance-<env>`                                     | `tfs.used_nonce` (`ext/p05`). Base tables used as built: `tfs.refusal_ack` holds the acknowledgement digest (§7.5); `tfs.approved_case` is written only through `POST /tf/approved-cases`                                         |
| `cbs`, `aml` | sim-core-banking                                                                            | `id-sim-core-banking-<env>`                                      | none                                                                                                                                                                                                                              |
| `scr`        | sim-screening                                                                               | `id-sim-screening-<env>`                                         | none                                                                                                                                                                                                                              |
| `pay`        | sim-payment-hub                                                                             | `id-sim-payment-hub-<env>`                                       | none                                                                                                                                                                                                                              |
| `apr`        | approval-service                                                                            | `id-approval-service-<env>`                                      | view `apr.v_gate_status`; view `apr.v_token_public`: `token_id, gate_id, presentation_ref, gate, aud, decision, approver_oid, approver_upn, role, signed_at`, without `token_jws`, nonce, `kid` or evidence hash                  |
| `dir`        | no application owner; written only by the `ops-runner` job as SQL administrator (see below) | none (every app user reads only; the workbench is denied writes) | `ext/p09/001` (applied by the job, not by the workbench)                                                                                                                                                                          |

The `ops-runner` job writes `dir` as follows. No app user writes to `dir`.

* Mode `schema` applies `ext/p09/001`, which inserts the workbench defaults `WORKBENCH_LIST_LIMIT` and `NOTICE_FEED_LIMIT` if they are absent.
* Mode `seed` writes the reference data and the simulator switches.
* Mode `sync-user-directory` writes `dir.user_directory`.

Only the seed writes the simulator switches. The simulators read five `SIM_*` keys from `dir.app_setting`: screening engine availability, trade-finance refusal faults and fee-quote lifetime. The `ops-runner` `seed` mode sets them to their defaults, together with `DEMO_RUN_DATE` and `DEMO_SEEDED_AT` (`updated_by = 'seed'`). Scenarios change them only through the seed operations `set-switch` (whitelisted keys, validated values) and `restore-switches`; `reset` restores them. No workbench route writes a switch, and no workbench grant can either (`DENY INSERT, UPDATE, DELETE ON SCHEMA::dir`).

`mcp-adapters` owns no schema and writes nothing to SQL. Every write it makes goes through a service API.

SQL client:

* Every app, the Function app and the job connect with `pyodbc` and the Microsoft ODBC Driver 18.
* They pass an Entra access token for `https://database.windows.net/.default` from `DefaultAzureCredential` (user-assigned identity, `AZURE_CLIENT_ID`) through `SQL_COPT_SS_ACCESS_TOKEN`, with `Encrypt=yes`.
* `python-tds` is not used, because it needs `pyOpenSSL`.
* Images that talk to SQL install ODBC Driver 18. Every image that installs it (the eight service images and the `ops-runner` image) verifies the Microsoft package-signing key against a pinned SHA-256 (`ARG MS_PKG_SIGNER_SHA256`, checked with `sha256sum -c` before `gpg --dearmor`) and installs the exact version `msodbcsql18=18.7.1.1-1` (`ARG MSODBCSQL18_VERSION`).
* `unixodbc` stays unpinned, because Debian security updates would break an exact pin; the base image digest and the signed Debian index bound it.
* `Test-Hooks.ps1` enforces one key hash and one version across all images.
* Ledger append-only tables work on the serverless database.

### 10.2 Blob storage

All blobs live in one storage account, `stcs22demo<env><tok>`. The account is private: it has `publicNetworkAccess` Disabled and blob, queue and table private endpoints. It holds the application data containers and also hosts the Functions host containers.

Every container is created as an ARM resource in Bicep. Only in-VNet identities write and read blobs: the apps, the Function app and the `ops-runner` job. The operator machine never reads or writes a blob.

| Container                                                              | Writer                                                       | Readers                                                                  | Notes                                                                                                                                                           |
| ---------------------------------------------------------------------- | ------------------------------------------------------------ | ------------------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `scenario-packs`                                                       | `ops-runner` (`blob-put`, `seed`)                            | `docs-service` (read-only, register-from-pack intake path), `ops-runner` | generated PDFs ready for intake; the trade operations officer still registers each presentation through the workbench (intake is never bypassed)                |
| `docs`                                                                 | `docs-service`                                               | `docs-service`                                                           | originals named by SHA-256                                                                                                                                      |
| `layout`                                                               | `docs-service`; `ops-runner` (seed-time cache pre-load only) | `docs-service`                                                           | Document Intelligence JSON named by source SHA-256; a cache hit skips Layout                                                                                    |
| `evidence`                                                             | `workflow`                                                   | `workflow`, `workbench` (read)                                           | decision records; time-based immutability unlocked; the immutability policy is an ARM resource, so a `predown` hook can remove it without a data-plane call     |
| `exports`                                                              | `workflow`                                                   | `workbench` (read)                                                       | auditor exports, downloaded by users only through the workbench API                                                                                             |
| `azure-webjobs-hosts`, `azure-webjobs-secrets`, `app-package-workflow` | Functions host and One Deploy (`id-workflow`)                | Functions host                                                           | host leases, host key store (keys are never used as credentials) and the deployment package; the queues and tables of the account hold Functions host data only |

Role assignments are scoped to the container (§12), never the account. The one exception is Queue and Table Data Contributor for the Functions host.

### 10.3 Cross-schema reads

All cross-schema reads are read-only, and each is a labelled demo shortcut. No cross-schema write exists. The grants file `Demo/data/schema/templates/grants.template.sql` is the executable authority: it is rendered into the job payload and applied by `sql-users`. This table mirrors it.

| Reader                                                                                | Object read                                                                                                                                                                                                                                                                               | Why                                                                                                                            | Demo shortcut label                                                                                    |
| ------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------ |
| `sim-payment-hub`, `sim-core-banking`, `sim-trade-finance`, `workflow`                | `apr.approval_token`                                                                                                                                                                                                                                                                      | rebuild the signer set and verify stored JWS independently                                                                     | "Acting systems read the token ledger directly; a bank would receive the tokens with the instruction." |
| `sim-payment-hub`                                                                     | `cbs.hold` (open holds by `presentation_ref`)                                                                                                                                                                                                                                             | refuse payment while a hold is open                                                                                            | "Payment hub reads core-banking holds directly."                                                       |
| `sim-payment-hub`                                                                     | `tfs.approved_case`, `tfs.lc_master`, `tfs.beneficiary_record`, `tfs.fee_quote`                                                                                                                                                                                                           | the instruction must rest on an approved case, its credit, the verified beneficiary and an unexpired fee quote                 | "Payment hub reads the trade-finance case record directly."                                            |
| `sim-core-banking`                                                                    | `scr.screening_run`, `scr.screening_result`, `scr.goods_classification_result`                                                                                                                                                                                                            | a hold or an AML alert must rest on its screening run                                                                          | "Core banking reads screening results directly."                                                       |
| `mcp-adapters` (every tool)                                                           | `tf.step_lease`                                                                                                                                                                                                                                                                           | refuse a tool call without an active lease for that agent and presentation                                                     | "Adapters read the workflow's step lease directly."                                                    |
| `mcp-adapters` (`get_case_state`)                                                     | views `wf.v_case_state`, `apr.v_gate_status`, `wf.v_case_findings` (finding IDs, category, severity, latest decision and time; no text, evidence or identities), `dir.holiday_calendar`, `dir.calendar_place`; plus `docs-service` `review-status` over HTTP for the pending-review count | supervisor case summary without a Flex cold start on the tool path                                                             | "Case-state tool reads workflow and approval tables directly."                                         |
| `mcp-adapters` (`search_rulebook`, `search_sharia_corpus`, `check_murabaha_sequence`) | `tfs.rulebook_passage` (full-text), `tfs.murabaha_rule` (the sequence rules are rows)                                                                                                                                                                                                     | rulebook search without AI Search; data-driven sequence rules                                                                  | "Rulebook lives in the trade-finance schema."                                                          |
| `sim-trade-finance` (approved case, refusal intake)                                   | `apr.v_gate_status`, `cbs.hold`; `dir.calendar_place`, `dir.holiday_calendar`, `dir.fx_rate`                                                                                                                                                                                              | approved-case validation; value dates and refusal clocks                                                                       | "Approved case joins approval and hold tables directly."                                               |
| `approval-service`                                                                    | `wf.finding_decision`, `wf.presentation`; `dir.user_directory`, `dir.fx_rate`                                                                                                                                                                                                             | G1 maker-checker (editor ≠ approver), gate context, G4 limit                                                                   | "Approval service reads finding edits directly."                                                       |
| `docs-service`                                                                        | `wf.v_case_state` (only `fields_locked` is used)                                                                                                                                                                                                                                          | refuse field reviews after `fields_review_complete` (§6.2)                                                                     | "Docs service reads the workflow's review lock directly."                                              |
| `workflow`                                                                            | eleven `dbo`-owned views in schema `wf` over other schemas (listed below)                                                                                                                                                                                                                 | deterministic gate logic, post-checks and the workflow-local citation and Murabaha checks without an HTTP round trip per check | "Workflow reads bank tables through narrow views."                                                     |
| `workbench`                                                                           | the workbench grants listed below                                                                                                                                                                                                                                                         | role projections and replay (replay, queue, KPI); the signed JWS, nonce and `kid` never reach the workbench                    | "Workbench reads case tables directly for replay."                                                     |
| every user of `tfdemo_common`                                                         | `dir.app_setting`; per service as listed above: `dir.holiday_calendar`, `dir.calendar_place`, `dir.fx_rate`                                                                                                                                                                               | calendar, synthetic FX, limits and simulator switches                                                                          | "Shared reference tables."                                                                             |
| `workflow`                                                                            | `dir.user_directory` (notice recipients), `dir.app_setting`, `dir.calendar_place`, `dir.holiday_calendar`, `dir.fx_rate`                                                                                                                                                                  | notices; clocks                                                                                                                | "Shared reference tables."                                                                             |

The eleven `wf` views that `workflow` reads, with their source tables:

* `wf.v_credit_terms` (`tfs.lc_master`)
* `wf.v_extracted_field` (`doc.extracted_field`, `doc.extraction_result`, `doc.document`)
* `wf.v_layout_page` (`doc.layout_page`, `doc.document`)
* `wf.v_screening_result` (`scr.screening_run`, `scr.screening_result`)
* `wf.v_aml_alert` (`aml.aml_alert`)
* `wf.v_goods_class` (`scr.goods_classification_result`)
* `wf.v_murabaha_event` (`tfs.murabaha_event`, `tfs.contract`)
* `wf.v_murabaha_rule` (`tfs.murabaha_rule`)
* `wf.v_rulebook_passage` (`tfs.rulebook_passage`)
* `wf.v_approved_case` (`tfs.approved_case`, `tfs.beneficiary_record`)
* `wf.v_fee_quote` (`tfs.fee_quote`)

`workflow` reads them through `SELECT ON SCHEMA::wf` and ownership chaining: because the views and the tables beneath them share the owner `dbo`, SQL Server checks permission on the view only. `id-workflow` holds no grant on `tfs`, `doc`, `scr` or `aml`.

The workbench grants:

* `SELECT` on schemas `wf`, `tf`, `doc`.
* `SELECT` on `apr.approval_gate` and `apr.v_token_public` only, with `DENY SELECT` on `apr.approval_token`.
* `SELECT` on `dir.app_setting`, `dir.calendar_place`, `dir.holiday_calendar`, `dir.fx_rate` only, with `DENY SELECT` on `dir.user_directory`.
* `DENY SELECT` on the eleven `wf.v_*` bank views and on `wf.used_nonce`.
* `DENY INSERT, UPDATE, DELETE` on `dir`, `wf`, `tf`, `doc`, `apr` (§10.1).

Ownership-chaining caveat: because the eleven `wf.v_*` views are owned by `dbo`, any principal with `SELECT ON SCHEMA::wf` can read them, and `id-workbench` holds that schema grant. The grants file therefore denies them explicitly: `DENY SELECT` on each of the eleven views and on `wf.used_nonce` to `id-workbench`, each behind an `OBJECT_ID` guard so the file can be applied again after every phase (`grants-deny-dev`). `test_grants_template.py` fails when a new view of `ext/p07/002` has no deny. The schema grant stays for the tables the workbench reads.

The owning phase creates its views in its `ext/<phase>/` folder. Where a service API exists for a write or a decision, it is always used (the approved case is written through `POST /tf/approved-cases`).

## 11. Approval gates and data in `apr`

`POST /approvals/gates` (called by workflow) creates `apr.approval_gate {gate_id, presentation_ref, gate, opened_at, evidence_hash, required_role, deadline}`. Signing requires an open gate whose `evidence_hash` matches.

Tokens are append-only in `apr.approval_token`. `apr.signer_history` is a convenience index. It is still written, but it is never the sole separation-of-duties (SoD) source for an acting system, and no check trusts it. `approval-service`'s own first SoD check also reads the ledger (`apr.approval_token`), not `apr.signer_history`.

A G4 re-open (§6.2) marks the old gate cancelled and opens a new `gate_id` with a `reopen` record (`reopened`, `reason`, `previous_gate_id`, `reopen_no`).

The workbench reads gates and token metadata through `apr.approval_gate` and `apr.v_token_public` only.

## 12. Managed identities and role assignments

### 12.1 Identity model

Every compute app, API Management and the `ops-runner` job use one user-assigned managed identity `id-<service>-<env>`. There are 11 such identities, including `id-ops-runner`. They are created before the apps.

The reasons for user-assigned identities:

* Easy Auth `allowedApplications` needs the client IDs of the callers. Easy Auth refuses every app-only caller that is not in `allowedApplications` (§5), so every caller's client ID must exist before the callee is configured.
* Some callers call each other (`workflow` and `sim-screening`). With system-assigned identities this would make a dependency cycle.
* Pre-created identities let ACR pull, SQL users and Key Vault roles exist before the first revision starts.

The six Foundry project identities stay system-assigned, one per project (each agent has its own Foundry project).

This section is the authority on identity type: user-assigned applies to every compute app, wherever another document says "system-assigned identity". The role grants for Foundry, Key Vault sign and verify, SQL by SID, ACS send and host storage depend on the role and scope, not on the identity type.

Every app sets `AZURE_CLIENT_ID`, so a token request always names its identity. A user-assigned token request without `client_id` fails.

### 12.2 Matrix

| Identity                                                                               | Role                                                                                                                                                                                                                                                                        | Scope                                                                                                                                                     | Created by                                                                                                                         |
| -------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| 8 Container App identities and `id-ops-runner`                                         | `AcrPull`                                                                                                                                                                                                                                                                   | registry                                                                                                                                                  | Bicep                                                                                                                              |
| `id-approval-service`                                                                  | `Key Vault Crypto User`                                                                                                                                                                                                                                                     | key `tf-approval-signing`                                                                                                                                 | Bicep                                                                                                                              |
| `id-workflow`, `id-sim-payment-hub`, `id-sim-core-banking`, `id-sim-trade-finance`     | custom `tf-key-public-reader` (data action `Microsoft.KeyVault/vaults/keys/read`)                                                                                                                                                                                           | key `tf-approval-signing`                                                                                                                                 | Bicep (role definition and assignment)                                                                                             |
| `id-workflow`                                                                          | custom `tf-killswitch-writer` (`namedValues/read`, `namedValues/write`)                                                                                                                                                                                                     | each `tf-ks-*` named value                                                                                                                                | `postprovision` hook after create-if-absent                                                                                        |
| `id-workflow`                                                                          | Cognitive Services User (`a97b65f3-24c7-4388-baec-2e87135dc908`), the narrowest role that works                                                                                                                                                                             | Foundry account                                                                                                                                           | Bicep, by role ID                                                                                                                  |
| `id-workflow`                                                                          | `Durable Task Data Contributor`                                                                                                                                                                                                                                             | task hub                                                                                                                                                  | Bicep                                                                                                                              |
| `id-workflow`                                                                          | `Storage Blob Data Owner` (host and deployment)                                                                                                                                                                                                                             | containers `azure-webjobs-hosts`, `azure-webjobs-secrets`, `app-package-workflow` of the one account (Bicep creates the containers before the app starts) | Bicep                                                                                                                              |
| `id-workflow`                                                                          | `Storage Queue Data Contributor`, `Storage Table Data Contributor`                                                                                                                                                                                                          | storage account (host data only)                                                                                                                          | Bicep                                                                                                                              |
| `id-workflow`                                                                          | `Storage Blob Data Contributor`                                                                                                                                                                                                                                             | containers `evidence`, `exports`                                                                                                                          | Bicep                                                                                                                              |
| `id-workflow`                                                                          | custom `tf-acs-email-sender (cs22demo-<env>)`: actions `Microsoft.Communication/CommunicationServices/Read`, `Microsoft.Communication/CommunicationServices/Write` (the narrowest role that works)                                                                          | ACS resource                                                                                                                                              | Bicep (role definition and assignment)                                                                                             |
| `id-docs-service`                                                                      | `Cognitive Services User` (`a97b65f3-24c7-4388-baec-2e87135dc908`)                                                                                                                                                                                                          | Foundry account (Document Intelligence and Content Safety both work with this role)                                                                       | Bicep                                                                                                                              |
| `id-docs-service`                                                                      | `Storage Blob Data Contributor`                                                                                                                                                                                                                                             | containers `docs`, `layout`                                                                                                                               | Bicep                                                                                                                              |
| `id-docs-service`                                                                      | `Storage Blob Data Reader`                                                                                                                                                                                                                                                  | container `scenario-packs`                                                                                                                                | Bicep                                                                                                                              |
| `id-ops-runner`                                                                        | `Storage Blob Data Contributor`                                                                                                                                                                                                                                             | containers `scenario-packs`, `layout`                                                                                                                     | Bicep                                                                                                                              |
| `id-ops-runner`                                                                        | SQL Entra administrator (server property; the only SQL admin)                                                                                                                                                                                                               | SQL server                                                                                                                                                | Bicep                                                                                                                              |
| `id-workbench`                                                                         | `Storage Blob Data Reader`                                                                                                                                                                                                                                                  | containers `evidence`, `exports`                                                                                                                          | Bicep                                                                                                                              |
| `id-apim`                                                                              | none on Azure resources; holds `Svc.Apim` app role                                                                                                                                                                                                                          | n/a                                                                                                                                                       | hook                                                                                                                               |
| Foundry project identities (6)                                                         | `Tools.<Agent>` app role only                                                                                                                                                                                                                                               | `tf-agent-tools-demo`                                                                                                                                     | hook                                                                                                                               |
| all 9 compute identities                                                               | SQL contained user (§10.1), created by SID                                                                                                                                                                                                                                  | database                                                                                                                                                  | `ops-runner` job, mode `sql-users` (started by `postprovision`)                                                                    |
| operator (or the deployment service principal)                                         | `Durable Task Data Contributor`; `Foundry User` (`53ca6127-db72-4b80-b1b0-d745d6d5456d`); job start; no data-plane role (details below)                                                                                                                                     | per resource                                                                                                                                              | Bicep (`principalId`), by role ID                                                                                                  |
| demo users                                                                             | none                                                                                                                                                                                                                                                                        |                                                                                                                                                           |                                                                                                                                    |
| deployment service principal `tf-demo-deployer-<env>` (only with `DEMO_AUTH_MODE=Spn`) | Owner; the operator roles; Microsoft Graph application permissions (details below)                                                                                                                                                                                          | subscription; tenant (Graph)                                                                                                                              | `Demo/scripts/identity/New-DeploymentPrincipal.ps1`, once, interactively, by the user; removed by `Remove-DeploymentPrincipal.ps1` |
| any workload                                                                           | no Microsoft Graph application permission; no APIM role except `id-workflow` above; no Key Vault secret read; no role on the `ops-runner` job. The Graph permissions above belong to the deployment identity, which is not a workload and runs only on the operator machine |                                                                                                                                                           |                                                                                                                                    |
| `id-workflow` (opt-in `fabricGoal3`, design only)                                      | Azure Event Hubs Data Sender (by role ID)                                                                                                                                                                                                                                   | hub `evh-workflow-events` only ([resource table](resource-table.md) row 36), never the namespace                                                          | Bicep                                                                                                                              |
| Fabric workspace identity (Fabric-managed Entra service principal, one per workspace)  | Azure Event Hubs Data Receiver (by role ID)                                                                                                                                                                                                                                 | hubs `evh-workflow-events` and, with Goal 1, `evh-diag` only                                                                                              | `postprovision` hook (ARM), after the identity exists; removed with the hub; no assignment may remain after teardown               |
| guard Logic App system identity                                                        | custom `tf-fabric-suspender (cs22demo-<env>)`: `Microsoft.Fabric/capacities/read`, `…/suspend/action` (to be confirmed)                                                                                                                                                     | the Fabric capacity only                                                                                                                                  | Bicep (role definition and assignment); the definition is deleted by `postdown`                                                    |
| deployment identity and operator                                                       | Fabric capacity administrator (`administration.members`); Fabric workspace Admin (deployer) and Contributor (operator); Fabric REST calls as the deployer, no token persisted                                                                                               | Fabric                                                                                                                                                    | Bicep (capacity members), hook (workspace roles)                                                                                   |
| any workload, Foundry project identity or persona                                      | no Fabric workspace role, no Event Hubs role other than the two rows above, no Owner, Contributor or Data Owner on a namespace; no agent tool reaches Fabric or Event Hubs (`FORBIDDEN_TOOL_MARKERS`)                                                                       |                                                                                                                                                           |                                                                                                                                    |

Operator roles (also held by the deployment service principal):

* `Durable Task Data Contributor`, for the dashboard.
* `Foundry User` (`53ca6127-db72-4b80-b1b0-d745d6d5456d`) on the Foundry account, for the agent and connection scripts. Owner alone cannot create agents.
* Job start through existing Owner or Contributor rights (`Microsoft.App/jobs/start/action`).
* No Key Vault, Storage or SQL data-plane role. The data planes are private and unreachable from the operator machine, so the scripts have no `-StoreInKeyVault` option.

Deployment service principal `tf-demo-deployer-<env>` (only with `DEMO_AUTH_MODE=Spn`):

* Owner at subscription scope, because `main.bicep` deploys at subscription scope and creates the resource group, the custom role definitions and the role assignments.
* The operator roles above, assigned through `principalId` with `AZURE_PRINCIPAL_TYPE=ServicePrincipal`.
* Eight Microsoft Graph application permissions: `Application.ReadWrite.OwnedBy`, `Application.Read.All`, `AppRoleAssignment.ReadWrite.All`, `User.ReadWrite.All`, `User.DeleteRestore.All`, `UserAuthenticationMethod.ReadWrite.All`, `Policy.ReadWrite.AuthenticationMethod` and `Group.ReadWrite.All`. The last three serve the persona Temporary Access Pass.
* Optionally `User-PasswordProfile.ReadWrite.All` plus the User Administrator directory role, only with `-EnablePasswordReset`.

Role assignment rule: built-in roles are always referenced by role definition ID, never by display name, in Bicep, hooks and scripts. Display names change ("Azure AI User" became "Foundry User" with the same ID), and a lookup by name then fails. Custom roles are referenced by the ID that Bicep outputs.

## 13. API Management named values

| Named value                | Value                                                                                                                                                                      | Set by                                                                       | Secret |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- | ------ |
| `tf-tenant-id`             | tenant ID (`tid` check and issuer pin)                                                                                                                                     | Bicep                                                                        | no     |
| `tf-tools-audience`        | client ID of `tf-agent-tools-demo` (azd env `entraToolsClientId`; Bicep `toolsTokenAudience`): the v2 `aud`                                                                | Bicep (azd env value)                                                        | no     |
| `tf-tools-audience-uri`    | App ID URI `api://tf-agent-tools-demo` (Bicep `toolsAudienceUri`, module default; the optional azd value `ENTRA_TOOLS_APP_ID_URI` is not yet passed through): the v1 `aud` | Bicep, before the policies                                                   | no     |
| `tf-adapters-audience`     | App ID URI of `tf-platform-demo` (used as resource in `authentication-managed-identity`)                                                                                   | Bicep                                                                        | no     |
| `tf-apim-client-id`        | client ID of `id-apim`; selects the user-assigned identity in `authentication-managed-identity` (without it every backend call fails at runtime)                           | Bicep                                                                        | no     |
| `tf-agent-oid-<agent>` (6) | principal ID of project `proj-tf-<agent>` (from the `FOUNDRY_PROJECTS` output)                                                                                             | Bicep (project outputs)                                                      | no     |
| `tf-ks-<agent>` (6)        | `running` or any other value                                                                                                                                               | hook only, create-if-absent (§8 step 2); written later only by `id-workflow` | no     |

The policy of each MCP server is the pack's generated policy from `Demo/src/agents/build/out/`, with `quota-by-key` kept. The `rate-limit-by-key` fallback is not used. On the Developer tier the policy returns 200 for the calling agent's own server, 403 for another agent, 401 without a token and 403 when the kill switch is set.

The build changes the pack text in two places:

* It adds `client-id="{{tf-apim-client-id}}"` to the backend authentication.
* `validate-azure-ad-token` accepts the two audiences of §2 with the tenant-pinned v1 or v2 issuer, and on refusal traces only `aud`, `ver` and `iss`.

Rollout is two-step (§8): a 503 bootstrap policy first, then the generated policy armed by `postprovision`. The APIM backend for every MCP API is the external FQDN of `ca-mcp-adapters`, because APIM is not VNet-injected. APIM child resources deploy serially (`@batchSize(1)`) to avoid 409 and 412 conflicts.

Named-value writes are asynchronous (HTTP 202); every writer that needs the new value polls it (§8).

Gateway logging consists of three resources. None of them exists after an ARM create, and without them a refused tool call cannot be diagnosed (§9):

* Logger `azuremonitor` (buffered).
* Service-level diagnostic `azuremonitor` for all APIs: `allErrors`, 100 % fixed sampling, verbosity `information`, client IP, no payload bodies, and only the backend-request header `x-tf-agent` (no credential headers).
* Diagnostic setting `diag-to-log` with the `GatewayLogs` category to the workspace, `Dedicated` destination (resource-specific table `ApiManagementGatewayLogs`).

## 14. Configuration keys (environment variables)

App settings:

| Key                                                                                                                                                                                                                                                 | Used by                                | Default and range                                                               | Meaning                                                                                                                                                                                                                                              |
| --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------- | ------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AZURE_CLIENT_ID`                                                                                                                                                                                                                                   | all compute apps                       | none                                                                            | client ID of the app's user-assigned identity (`DefaultAzureCredential` picks it up)                                                                                                                                                                 |
| `TF_TENANT_ID`                                                                                                                                                                                                                                      | all                                    | none                                                                            | tenant ID                                                                                                                                                                                                                                            |
| `TF_PLATFORM_AUDIENCES`, `TF_WORKBENCH_AUDIENCES`                                                                                                                                                                                                   | all validators                         | none                                                                            | comma-separated `{clientId, appIdUri}` per resource (§2)                                                                                                                                                                                             |
| `TF_PLATFORM_SCOPE`                                                                                                                                                                                                                                 | all callers                            | none                                                                            | `<App ID URI of tf-platform-demo>/.default`                                                                                                                                                                                                          |
| `TF_SQL_SERVER`, `TF_SQL_DATABASE`                                                                                                                                                                                                                  | apps with SQL                          | none                                                                            | FQDN and database name                                                                                                                                                                                                                               |
| `TF_KV_URI`, `TF_SIGNING_KEY_NAME`                                                                                                                                                                                                                  | approval-service, verifiers            | none                                                                            | vault URI and `tf-approval-signing`                                                                                                                                                                                                                  |
| `TF_URL_<SERVICE>`                                                                                                                                                                                                                                  | callers                                | none                                                                            | base URL of each callee (`TF_URL_APPROVAL`, `TF_URL_DOCS`, `TF_URL_TF`, `TF_URL_CBS`, `TF_URL_SCR`, `TF_URL_PAY`, `TF_URL_WORKFLOW`)                                                                                                                 |
| `TF_FOUNDRY_ENDPOINT`, `TF_PROJECT_ENDPOINT_<AGENT>`                                                                                                                                                                                                | docs-service, workflow                 | none                                                                            | account and project endpoints                                                                                                                                                                                                                        |
| `TF_APIM_NAME`, `TF_APIM_RG`                                                                                                                                                                                                                        | workflow                               | none                                                                            | for the kill-switch writer                                                                                                                                                                                                                           |
| `TF_SUBSCRIPTION_ID`                                                                                                                                                                                                                                | workflow                               | none                                                                            | for the ARM URL of the kill-switch writer                                                                                                                                                                                                            |
| `TF_ACS_ENDPOINT`, `TF_ACS_SENDER`                                                                                                                                                                                                                  | workflow                               | none                                                                            | email sender (`DoNotReply@<managed domain>`)                                                                                                                                                                                                         |
| `TF_WORKBENCH_URL`                                                                                                                                                                                                                                  | workflow                               | none                                                                            | `https://ca-workbench-<env>.<environment default domain>`, for notice deep links                                                                                                                                                                     |
| `TF_G4_MAX_REOPENS`                                                                                                                                                                                                                                 | workflow                               | `3`, range `0` to `10`                                                          | automatic G4 re-opens after a fee quote expires, then the manual queue (§6.2). Bicep `workflowG4MaxReopens` (`@minValue(0)`, `@maxValue(10)`), optional azd `TF_G4_MAX_REOPENS`. An invalid value stops the Function app at start-up (never clamped) |
| `TF_MANUAL_RESUME_MAX`                                                                                                                                                                                                                              | workflow                               | `3`, range `1` to `10`                                                          | `manual_resume` requests accepted per presentation (§6.2b). Bicep `workflowManualResumeMax`, optional azd `TF_MANUAL_RESUME_MAX`. Same start-up rule as `TF_G4_MAX_REOPENS`                                                                          |
| `TF_STORAGE_ACCOUNT`                                                                                                                                                                                                                                | apps with Blob access, `ops-runner`    | none                                                                            | storage account name; clients build `https://<name>.blob.core.windows.net` and resolve it through the private zone (no private IP in any setting)                                                                                                    |
| `AzureWebJobsStorage__accountName`, `AzureWebJobsStorage__credential` (`managedidentity`), `AzureWebJobsStorage__clientId`                                                                                                                          | workflow (Functions host)              | none                                                                            | identity-based host storage through the private endpoints, on the same account as the data                                                                                                                                                           |
| `DURABLE_TASK_SCHEDULER_CONNECTION_STRING`, `TASKHUB_NAME`                                                                                                                                                                                          | workflow                               | none                                                                            | DTS endpoint with `Authentication=ManagedIdentity` and the workflow client ID; task hub name                                                                                                                                                         |
| `APPLICATIONINSIGHTS_CONNECTION_STRING`                                                                                                                                                                                                             | all                                    | none                                                                            | telemetry (an identifier, not a secret)                                                                                                                                                                                                              |
| `PORT`                                                                                                                                                                                                                                              | every Container App                    | `8000`                                                                          | `containerAppPort` (§1)                                                                                                                                                                                                                              |
| `TF_APPROVAL_TOKEN_TTL_SECONDS`                                                                                                                                                                                                                     | approval-service                       | `1800`                                                                          | set in Bicep; equals the code default                                                                                                                                                                                                                |
| `TF_APPROVAL_JWKS`                                                                                                                                                                                                                                  | approval-service, workflow             | off                                                                             | enables the JWKS-based alternative to the approval-token key access of §7.3; not set in Bicep                                                                                                                                                        |
| `TF_CONSOLE_USER_SCOPE`                                                                                                                                                                                                                             | the four `sim-*`                       | `false` in Bicep                                                                | §4.3; `true` only after the workbench forwards the user token on console calls                                                                                                                                                                       |
| `TF_AGENT_VERSION_<AGENT>`                                                                                                                                                                                                                          | workflow                               | unset (latest)                                                                  | optional agent-version pin; no Bicep source, because versions exist only after `postdeploy`                                                                                                                                                          |
| `TF_UPLOAD_MAX_BYTES`, `TF_CLAMAV_HOST`, `TF_CLAMAV_PORT`, `TF_LOW_CONFIDENCE_THRESHOLD`, `TF_FIELD_CATALOGUE_PATH`, `TF_CONTRACT_DIR`, `TF_TOOL_DEADLINE_SECONDS`, `TF_RULEBOOK_FULLTEXT`, `TF_WORKBENCH_STATIC_DIR`, `TF_WORKBENCH_SCOPE`         | docs-service, workbench, mcp-adapters  | code defaults: 20 MiB; `127.0.0.1:3310`; 0.85; 80 s tool deadline; full-text on | not set in Bicep                                                                                                                                                                                                                                     |
| `TF_LIVE_EVENTS_ENABLED`                                                                                                                                                                                                                            | workflow (Fabric overlay, design only) | `false`                                                                         | publisher kill switch (§16a); set `true` by Bicep only when `fabricRti` and `fabricGoal3` are `true`; `false` means no Event Hubs client is constructed and `submit()` is a no-op                                                                    |
| `TF_LIVE_EVENTS_NAMESPACE`, `TF_LIVE_EVENTS_HUB`                                                                                                                                                                                                    | workflow (Fabric overlay, design only) | none                                                                            | fully qualified namespace name (`evhns-cs22demo-<env>-<tok>.servicebus.windows.net`) and hub `evh-workflow-events`; identifiers, not secrets. No key, SAS token or connection string exists for this path                                            |
| `TF_LIVE_EVENTS_ENV`                                                                                                                                                                                                                                | workflow (Fabric overlay, design only) | none                                                                            | environment label copied into the envelope `env` (at most 24 characters; for example `demo`)                                                                                                                                                         |
| `TF_LIVE_EVENTS_TRANSPORT`                                                                                                                                                                                                                          | workflow (Fabric overlay, design only) | `AmqpOverWebsocket`                                                             | AMQP over WebSocket on port 443, pinned; `Amqp` (port 5671) only after the `snet-func` egress on that port is proven                                                                                                                                 |
| `TF_LIVE_EVENTS_QUEUE_MAX`, `TF_LIVE_EVENTS_BATCH_MAX`, `TF_LIVE_EVENTS_FLUSH_S`, `TF_LIVE_EVENTS_SEND_TIMEOUT_S`, `TF_LIVE_EVENTS_RETRY_TOTAL`, `TF_LIVE_EVENTS_BREAKER_FAILURES`, `TF_LIVE_EVENTS_BREAKER_COOLDOWN_S`, `TF_LIVE_EVENTS_MAX_BYTES` | workflow (Fabric overlay, design only) | `1000`, `100`, `1`, `5`, `1`, `5`, `60`, `8192`                                 | §16a sender contract; an invalid value disables the publisher with one warning line and never stops the Function app                                                                                                                                 |

No key holds a secret. `Demo/.gitignore` covers `.azure/`. Every required app setting has a Bicep source. No app setting carries the warm flag: the warm window uses the azd key `DEMO_WARM` below.

Operator-side azd environment keys (used by hooks and scripts, never app settings):

| Key                                                                                                                                                                                                | Set by                                                                                             | Meaning                                                                                                                                                                                                                                                                                                                                                                                    |
| -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `DEMO_AUTH_MODE` (`Interactive` default, `Spn`), `DEMO_DEPLOYER_CLIENT_ID`, `DEMO_DEPLOYER_CERT_THUMBPRINT`                                                                                        | user, `New-DeploymentPrincipal.ps1`                                                                | deployment identity; no secret, the certificate stays in the user's store                                                                                                                                                                                                                                                                                                                  |
| `AZURE_PRINCIPAL_ID`, `AZURE_PRINCIPAL_TYPE` (`User` or `ServicePrincipal`)                                                                                                                        | `Sync-DemoPrincipalEnv`                                                                            | the `principalId` and `principalType` Bicep parameters follow the active deployment identity                                                                                                                                                                                                                                                                                               |
| `APIM_KILLSWITCH_READY`, `APIM_POLICY_MODE` (`bootstrap`, `generated`)                                                                                                                             | `preprovision`, `postprovision`, `postdown`                                                        | two-step policy arming (§8)                                                                                                                                                                                                                                                                                                                                                                |
| `OPS_RUNNER_EXISTS`                                                                                                                                                                                | `postprovision`; cleared by `postdown`                                                             | azd "exists" pattern for the job image                                                                                                                                                                                                                                                                                                                                                     |
| `OPS_RUNNER_JOB_NAME`, `AZURE_RESOURCE_GROUP`                                                                                                                                                      | azd env, read by `Invoke-OpsRunner` (operator side)                                                | job name and resource group                                                                                                                                                                                                                                                                                                                                                                |
| `CLAMAV_IMAGE_DIGEST`                                                                                                                                                                              | `preprovision` (step 8); cleared by `postdown`                                                     | informational: the pinned digest of `Demo/infra/clamav-image.json` that `preprovision` imported into the estate ACR. Bicep does not read it: the sidecar image is `<acr>/clamav/clamav@<digest>` from that JSON file, and `postprovision` only verifies that the digest is in ACR                                                                                                          |
| `FOUNDRY_NAME_SALT`                                                                                                                                                                                | `preprovision` (step 7) when absent; cleared by `postdown`                                         | six characters `[a-z0-9]`; the Foundry account is `aif-cs22demo-<env>-<salt>` ([resource table §2](resource-table.md#2-resource-table), row 21). See the rules below the table                                                                                                                                                                                                             |
| `MODEL_CAPACITY_GENERAL`, `MODEL_CAPACITY_EXAM`                                                                                                                                                    | operator (optional)                                                                                | thousand TPM per deployment (`gpt-51-general`, `gpt-51-exam`, both GPT-5.1 Global Standard). Bicep default `500` for general (range 1 to 1000; `750` in the `demo` environment) and `250` for exam (range 1 to 250). See the rules below the table                                                                                                                                         |
| `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`                                                                                                                                                                | operator (optional)                                                                                | read by `main.bicepparam` (default `600`, range 30 to 900) and passed to the Function app setting of the same name; a change restarts the Function app                                                                                                                                                                                                                                     |
| `TF_AGENT_STEP_MAX_CONCURRENCY`, `TF_AGENT_STEP_SLOT_WAIT_S`                                                                                                                                       | operator (optional)                                                                                | read by `main.bicepparam` (defaults `2`, range 0 to 20 with 0 = no cap, and `180` s, range 0 to 900; equal to the code defaults) into Bicep `workflowAgentStepMaxConcurrency` / `workflowAgentStepSlotWaitS` and the Function app settings of the same names. The evaluation sets the cap to `4`. Set them before a run, never while one is in flight (a change restarts the Function app) |
| `TF_AGENT_SEND_MAX_OUTPUT_TOKENS`                                                                                                                                                                  | operator (optional)                                                                                | read by `main.bicepparam` (default `true`) into Bicep `workflowSendMaxOutputTokens` and the Function app setting of the same name (`true`/`false`). See the rules below the table                                                                                                                                                                                                          |
| `WORKFLOW_PYTHON_THREADS`                                                                                                                                                                          | operator (optional)                                                                                | read by `main.bicepparam` (default `16`, range 1 to 32) and passed to the Function app setting `PYTHON_THREADPOOL_THREAD_COUNT` (worker threads of the synchronous activities); a change restarts the Function app                                                                                                                                                                         |
| `TF_G4_MAX_REOPENS`, `TF_MANUAL_RESUME_MAX`                                                                                                                                                        | operator (optional)                                                                                | read by `main.bicepparam` (default `3` each) and passed to the Function app settings of the same name; ARM enforces the ranges at validation                                                                                                                                                                                                                                               |
| `DEMO_AGENTS`, `DEMO_SEED_ON_DEPLOY`                                                                                                                                                               | operator                                                                                           | which agents `postdeploy` deploys (`all`); seed after deploy                                                                                                                                                                                                                                                                                                                               |
| `DEMO_WARM`                                                                                                                                                                                        | operator; reset to `false` by `postdown`                                                           | `true` for a demonstration window (then `azd provision`): Bicep `demoWarm` (`minReplicas`) keeps one replica of the six `warm: true` apps (`docs-service`, `mcp-adapters` and the four `sim-*`), and `warm-up.ps1` reads it. The demo runs warm                                                                                                                                            |
| `TF_TLS_GROUPS`                                                                                                                                                                                    | operator process environment (not azd, not an app setting)                                         | TLS key-exchange groups offered by the operator-side Python clients. See the rules below the table                                                                                                                                                                                                                                                                                         |
| `DEMO_DEFER_POSTDEPLOY`                                                                                                                                                                            | the `Demo/scripts/skeleton` harness only                                                           | `true` makes `postdeploy` return at once for the services deployed before the last one; unset by default, so `azd up` runs it normally. It defers only the project-level `postdeploy`; the service hook `postdeploy` (`Pin-ServiceImages.ps1`) of each Container App always runs                                                                                                           |
| `SERVICE_<SVC>_IMAGE_NAME`                                                                                                                                                                         | azd after `azd deploy <svc>` (a tag), then the service hook `postdeploy` (`Pin-ServiceImages.ps1`) | `<acr>/<repo>@sha256:<digest>` once the app is pinned; the authority is the live app image (`container-app.bicep` keeps it on re-provision)                                                                                                                                                                                                                                                |
| `FOUNDRY_PROJECTS`, `FOUNDRY_MODEL_DEPLOYMENTS`, `FOUNDRY_ACCOUNT_NAME`, `APIM_MCP_ENDPOINTS`, `ID_APIM_PRINCIPAL_ID`, `ID_WORKFLOW_PRINCIPAL_ID`, `KILLSWITCH_WRITER_ROLE_ID`                     | Bicep outputs                                                                                      | consumed by the hooks and the agent scripts; shapes below the table                                                                                                                                                                                                                                                                                                                        |
| `FABRIC_RTI`, `FABRIC_GOAL2`, `FABRIC_GOAL3`, `FABRIC_GOAL1_APIM`, `FABRIC_GOAL1_FUNCLOGS`, `FABRIC_GOAL1_BILLABLE`, `FABRIC_DIAG_AUTH` (`Keyless`, `SasRule`), `FABRIC_CAPACITY_SKU` (`F2`, `F4`) | operator (Fabric overlay, design only)                                                             | the switches of [resource table §5](resource-table.md#5-parameters-mainbicepparam-defaults); every switch defaults to `false`; read by `main.bicepparam` and the hooks                                                                                                                                                                                                                     |
| `FABRIC_NAME_SALT`                                                                                                                                                                                 | `preprovision` when absent; cleared by `postdown` (Fabric overlay, design only)                    | six `[a-z0-9]` characters; workspace `ws-cs22demo-<env>-<fsalt>`; never changed under a live workspace                                                                                                                                                                                                                                                                                     |
| `FABRIC_WORKSPACE_ID`                                                                                                                                                                              | `postprovision`; cleared by `postdown` (Fabric overlay, design only)                               | the workspace the hooks adopt; item IDs in `.azure/<env>/fabric-items.json`                                                                                                                                                                                                                                                                                                                |
| `FABRIC_WINDOW_START`, `FABRIC_WINDOW_END`                                                                                                                                                         | `Start-FabricWindow`, `Stop-FabricWindow`; cleared by `postdown` (Fabric overlay, design only)     | the declared demo window (at most 24 hours); `FABRIC_WINDOW_END` is also the capacity tag `fabric-window-end` read by the guard; ledger `.azure/<env>/fabric-window-ledger.json`                                                                                                                                                                                                           |

Rules for `FOUNDRY_NAME_SALT`:

* `main.bicepparam` requires it: a provision without it fails at parameter compilation.
* Never change or clear it while the account exists. `preprovision` stops if the group holds an `aif-cs22demo-<env>-*` account with another name or with an empty salt.

Rules for `MODEL_CAPACITY_GENERAL` and `MODEL_CAPACITY_EXAM`:

* An environment that holds an explicit value keeps it until changed.
* Set general to `250` where the `OpenAI.GlobalStandard.gpt-5.1` quota has less than 750 free.

Rules for `TF_AGENT_SEND_MAX_OUTPUT_TOKENS`:

* `false` means the agent calls carry no per-request `max_output_tokens`; the stream deadline and the runaway stop still apply.
* It must be `true` on GPT-5.1, whose output caps are measured (`Demo/src/agents/DESIGN-NOTES.md`, note A25). Use `false` only to measure a new model.
* A change restarts the Function app.

Rules for `TF_TLS_GROUPS`:

* The operator-side Python clients are `Deploy-Agents`, the scenario runner, the `Demo/scripts/skeleton` Foundry tool and the `predown` agent delete.
* Default `X25519:P-256`; `off` restores the OpenSSL defaults.
* It is applied through `Demo/scripts/agents/tf_tls.py` and `openssl-groups.cnf` for the Python child only. It has no effect inside Azure or on `az` and `azd`, and certificate verification is unchanged.

Shapes of the Bicep outputs:

* `FOUNDRY_PROJECTS`: JSON map `{name, endpoint, principalId}` per agent.
* `FOUNDRY_MODEL_DEPLOYMENTS`: JSON map from `general` and `exam` to `{deploymentName, model, version, sku, capacity, raiPolicyName}`; today `gpt-51-general` / `gpt-51-exam`, model `gpt-5.1` version `2025-11-13`.
* `APIM_MCP_ENDPOINTS`: server to `<gateway>/<server>/mcp`.

No `FABRIC_*` key holds a token, key or connection string; Fabric REST output passes through `Hide-Secrets`.

## 15. Notices

Notices are written to `wf.notice` (the in-app feed) and sent by `workflow` through ACS Email with its managed identity, with the sender on the Azure-managed domain.

* Body: case reference, gate, deadline and deep link only, after the tipping-off filter (the filter that keeps a customer-facing party from learning about a screening concern). Never screening, hold, finding or party wording. Approval is never possible from email.
* Recipients: holders of the gate's role, from `dir.user_directory.notify_address` (synchronised from each demo user's `otherMails`). The `RelationshipManager` is never a recipient.
* The send status is recorded on the notice row.
* Notice kinds include `gate_opened` and `gate_reopened` (G4 re-open, §6.2). Deep links use `TF_WORKBENCH_URL`.

## 16. Journal and workflow event names

`wf.journal` is hash-chained: `seq`, `presentation_ref`, `event_type`, `actor` (`oid` or app ID), `payload_hash`, `prev_hash`, `entry_hash`, `at`. Each journal entry also carries the Foundry run ID where an agent step is involved, so replay correlates Foundry traces with the Durable instance.

The `wf.workflow_event.event_type` values (18 types) are: `state_changed`, `gate_opened`, `gate_decided`, `escalation_fired`, `breach_fired` (both with `caught_up`), `agent_step_started`, `agent_step_completed`, `agent_step_failed`, `tool_approval_decided`, `hold_placed`, `hold_released`, `notice_sent`, `agent_stopped`, `agent_rearmed`, `manual_queue_entered`, `refusal_submitted`, `payment_submitted`, `sealed`.

Rules on these types:

* The event types stay within this list.
* There is no finding-decision event: replay reads `wf.finding_decision`.
* `gate_decided` for HSA carries `hsa_reference` and the workflow's `ruling_record_digest`.
* A G4 re-open is a `gate_opened` with a `reopen` detail.
* `manual_handoff_attested` is recorded as `refusal_submitted` with `stage: manual_handoff_attested`.
* `agent_step_failed` carries the Foundry error code and message, any `retry-after` and the rate-limit retry count (§6.2a).
* Kill-switch actions are journaled under `SYS-KILLSWITCH` (§8).
* `list_changed` and `payment_manually_released` are external events raised to the orchestrator (§6.2); their effects are journaled with the types above.

The `stage` convention: the list of event types is closed (`tfdemo_common.journal.EVENT_TYPES`), so a sub-step is a `stage` in the detail of an existing type.

| Event type             | `detail.stage`            | Meaning                                                                                                                                               |
| ---------------------- | ------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `manual_queue_entered` | none                      | the case entered the manual queue; detail carries `reason`, `area` and the failure. See the list below the table                                      |
| `manual_queue_entered` | `resume_requested`        | an accepted `manual-resume` request: actor = the person's `oid`, `area`, `resume_no`, optional `note` (§6.2b); counted against `TF_MANUAL_RESUME_MAX` |
| `manual_queue_entered` | `resumed`                 | the orchestrator runs the failed step again (or the intake wait was released)                                                                         |
| `manual_queue_entered` | `resume_refused`          | nothing was retried; carries the reason (`NOT_RESUMABLE`, `NOTHING_TO_RESUME`, and others)                                                            |
| `manual_queue_entered` | `cleared`                 | the manual-queue overlay was taken off                                                                                                                |
| `refusal_submitted`    | `manual_handoff_attested` | the officer's handover statement                                                                                                                      |

Detail of `manual_queue_entered` without a stage:

* `area` examples: `intake` with `INTAKE_NOT_COMPLETED` and the deadline; `extraction`, `case_facts`, `G1` to `G4`, `HSA` or `refusal` with `EVENT_PAYLOAD_INVALID`; `refusal` with `REFUSAL_EXPORT_FAILED`; `G3` with `HOLD_RELEASE_FAILED`.
* For `EVENT_PAYLOAD_INVALID` the failure is the `event` and `field` name, never a value.

`intake_complete` itself writes nothing (§6.2); the transitions that follow it are journaled as usual.

The Fabric overlay (§16a) changes nothing in this section: the closed `EVENT_TYPES` list (18 types), the hash-chained `wf.journal`, `wf.workflow_event` and the `EventRecorder.record` contract (caller's cursor, caller commits, `None` return) stay as they are. What leaves the application is defined in §16a.

## 16a. Fabric live event envelope and allow-list

The Fabric Real-Time Intelligence overlay is designed but not built: it is opt-in and off by default. This section is the contract for its future publisher, which sends live workflow events after commit. The KQL queries and dashboard tiles are not part of this contract.

Publish contract:

* Publish only after commit. `Db.tx()` binds a transaction scope in a `contextvars.ContextVar`. `record` adds `(journal entry with seq and at, caught_up, foundry_run_id, a read-only detail snapshot, a local actor_kind)` to it only if a scope is bound. After commit `Db.tx()` hands the list to `publisher.submit()`; on rollback the list is discarded.
* No bound scope means no publish. Never publish inside `record`; no outbox, no timer or poll. The publisher never reads SQL.
* A failed or dropped publish never changes a response, a journal entry or a transaction. The publisher swallows and counts every failure and never raises into the caller.
* The allow-list below is enforced at the publisher, not in KQL. An unlisted key is dropped; an unlisted `event_type` is not published; a value that fails its validator is dropped, never truncated or coerced. `journal._check_payload` and `redact.SENSITIVE_KEYS` are deny-lists and are not the egress control.
* Every journal entry of a case is published, as a minimal envelope when nothing is allow-listed, so a `seq` gap always means a lost envelope, never a filtered type.
* `SYS-KILLSWITCH` and any `SYS-` reference are never enqueued, and the KQL gap function ignores them. The kill-switch path (§8) never imports or waits on the publisher and is unchanged.
* The Fabric tier is observation only and never a source of truth; the journal and the workbench stay authoritative.

Sender contract (non-blocking):

* One `EventHubProducerClient` per process on one background thread, with `ManagedIdentityCredential` and the `id-workflow` client ID. Local auth is off on the namespace.
* Bounded queue of `TF_LIVE_EVENTS_QUEUE_MAX` (1,000), `put_nowait`, drop on full.
* Batches of 100 or 1 s; send timeout 5 s; `retry_total` 1.
* Circuit breaker opens after 5 consecutive failures and goes half-open after 60 s.
* Added latency per `submit()`: p95 at most 1 ms, p99 at most 5 ms (target about 0 ms).
* Transport AMQP over WebSocket, port 443 (§21.1).
* Drain at most 2 s at shutdown.
* Event Hubs `partition_key` = `presentation_ref`.

Logging goes only through `tfdemo_common.redact` (logger `tfdemo.live_events`):

* One `live_events_stats` summary line per 60 s with counts and the breaker state.
* `live_events_send_failed` and `live_events_breaker` warnings with an error class and counts.
* A per-event `live_events_dropped` line only at DEBUG; it is the only line that carries `presentation_ref`.
* Never the envelope, `detail`, a connection string, a token or an exception message body.

Envelope (`schema_version` 1): one envelope is one Event Hubs event, flat UTF-8 JSON. The publisher cap is 8 KB (an oversize envelope is rebuilt minimal and counted); the Eventstream limit is 1 MB.

| Field              | Type                               | Rule                                                                               |
| ------------------ | ---------------------------------- | ---------------------------------------------------------------------------------- |
| `schema_version`   | int                                | `1`; a rename or removal bumps it                                                  |
| `event_key`        | string                             | `"{presentation_ref}:{seq}"` (idempotency key)                                     |
| `presentation_ref` | string, 1 to 32                    | the case reference (pseudonymous business key)                                     |
| `seq`              | int                                | the journal `seq` of the entry                                                     |
| `event_type`       | string                             | one of the 18 `EVENT_TYPES`                                                        |
| `occurred_at`      | ISO-8601 UTC                       | the journal entry's `at`                                                           |
| `emitted_at`       | ISO-8601 UTC                       | publisher clock at enqueue                                                         |
| `env`              | string, at most 24                 | `TF_LIVE_EVENTS_ENV`                                                               |
| `caught_up`        | bool or null                       | only on `escalation_fired`, `breach_fired`                                         |
| `foundry_run_id`   | string at most 64 or null          | the Responses run ID where one exists                                              |
| `actor_kind`       | `human`, `service`, `system`       | derived locally; never the `actor` value, an `oid`, a hash of it or a persona role |
| `attrs`            | object of scalars, at most 16 keys | the per-type allow-list below                                                      |

Validators:

* `ENUM`: closed set held in the publisher.
* `GUID`, `BOOL`, `ISO`, `INT(lo,hi)`.
* `IDENT`: `^[A-Za-z0-9_.:-]{1,48}$`.
* `CODE`: `^[A-Z][A-Z0-9_]{2,47}$` and member of a closed list built from source.

Universal exclusions for every type: `actor`, `oid`, `upn`, `instance_id`, `entry_hash`, `payload_hash`, `prev_hash`, any `*_sha256`, `*_jws`, `token*`, any `note`, `reason`, `error_detail`, `message` or other free text, any blob name and every `**extra` key not listed.

| #   | `event_type`            | `attrs` kept                                                                                                                                                                                                                   | Excluded by name (beyond universal)                                                                                                                                           | Visibility                                                                 |
| --- | ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| 1   | `state_changed`         | `from`, `to` (`ENUM` states)                                                                                                                                                                                                   | `reason`                                                                                                                                                                      | operator; `AWAITING_HSA_RULING` and `CLOSED_NO_RELEASE` screening-adjacent |
| 2   | `gate_opened`           | `gate` (`ENUM` G1 to G4, HSA), `gate_id` (`GUID`), `deadline_at` (`ISO`), `outcome` (only for G1 and G4)                                                                                                                       | `reopened`, `reason`, `previous_gate_id`, `reopen_no`, `hold_id`, other `**extra`; `outcome` for G2, G3, HSA                                                                  | operator; G3 and HSA screening                                             |
| 3   | `gate_decided`          | `gate`, `gate_id` (`GUID`; carried by `api/events.py`), `decision` (only for G1 and G4)                                                                                                                                        | `token_id`, `hsa_reference`, `ruling_record_digest`; `decision` for G2, G3, HSA                                                                                               | as row 2                                                                   |
| 4   | `escalation_fired`      | `clock` (`ENUM` `escalation_2`, `escalation_3`, `escalation_4`, `issue_by`, or `hold` for every hold-scope clock), `due_at`                                                                                                    | `hold_id`, `scope`, `supervisor_risk`; raw hold clock names `freeze`, `eocn`                                                                                                  | operator, screening                                                        |
| 5   | `breach_fired`          | as row 4                                                                                                                                                                                                                       | as row 4                                                                                                                                                                      | operator, screening                                                        |
| 6   | `agent_step_started`    | `agent` (`ENUM` six agents), `step_id` (`IDENT`), `mode` (`ENUM` shadow, live)                                                                                                                                                 | `instance_id`                                                                                                                                                                 | operator; `agent = screening` screening                                    |
| 7   | `agent_step_completed`  | `agent`, `step_id`, `mode`, `status` (`ENUM` from the output schema, to be confirmed), `checks_passed` (`BOOL`), `failed_check_count` (`INT 0..64`), `output_cap_reached` (`BOOL`), `rate_limit_retries`, token counts (`INT`) | `failed_checks` (replaced by the count), `max_output_tokens`, `reasoning_effort`, `instance_id`; for `agent = screening` also `status`, `checks_passed`, `failed_check_count` | as row 6                                                                   |
| 8   | `agent_step_failed`     | `agent`, `step_id`, `mode`, `http_status` (`INT 100..599`), `error_code` (`IDENT`), `rate_limit_retries`, `retry_after_s`, `throttle` (`BOOL`)                                                                                 | `reason`, `error_detail`, `error_message`, any message text                                                                                                                   | as row 6                                                                   |
| 9   | `tool_approval_decided` | `agent`, `step_id`, `mode`, `tool` (`IDENT`), `approved` (`BOOL`)                                                                                                                                                              | `reason`                                                                                                                                                                      | operator                                                                   |
| 10  | `hold_placed`           | none (minimal envelope)                                                                                                                                                                                                        | `hold_id`, `reason_code`, `status` (AML-06)                                                                                                                                   | operator, screening                                                        |
| 11  | `hold_released`         | none (minimal envelope)                                                                                                                                                                                                        | `hold_id`, `token_id`                                                                                                                                                         | operator, screening                                                        |
| 12  | `notice_sent`           | `kind` (`IDENT`), `gate` (`ENUM`), `status` (`ENUM` sent, failed, skipped)                                                                                                                                                     | `reason`, `recipient_role`, any recipient identifier                                                                                                                          | operator; G3 and HSA screening                                             |
| 13  | `agent_stopped`         | none; written only under `SYS-KILLSWITCH`, so never published (the entry exists for the coverage test)                                                                                                                         | `agent`, `confirmed`, `layer1`, `layer2`, `split`, `error`                                                                                                                    | n/a                                                                        |
| 14  | `agent_rearmed`         | as row 13                                                                                                                                                                                                                      | as row 13                                                                                                                                                                     | n/a                                                                        |
| 15  | `manual_queue_entered`  | `stage` (`ENUM` §16 stages), `area` (`ENUM` closed list from source), `resume_no` (`INT 1..20`), `reason_code` (`CODE`; free text such as "agent stopped" is dropped)                                                          | `note`, `reason`, `error`, `error_detail`, other `**detail` keys                                                                                                              | operator                                                                   |
| 16  | `refusal_submitted`     | `stage` (`ENUM`), `attempts` (`INT 0..20`), `result` (`IDENT`), `cannot_issue`, `delivered_to_intake` (`BOOL`)                                                                                                                 | `refusal_id`, `export_sha256`, `export_blob`, `reason`                                                                                                                        | operator                                                                   |
| 17  | `payment_submitted`     | `manual` (`BOOL`)                                                                                                                                                                                                              | `submission_ref`                                                                                                                                                              | operator                                                                   |
| 18  | `sealed`                | `outcome` (`ENUM` closed list from source)                                                                                                                                                                                     | `record_sha256`, `blob`                                                                                                                                                       | operator; `closed_no_release` screening                                    |

"Operator" is the only audience: every Fabric surface is operator-only ([security posture §1](security-posture.md#1-endpoints-and-how-each-is-protected)). "Screening" marks signals that stay operator-only even as totals. A totals tier for a wider audience would need a new decision and minimum-count suppression at 3.

Required tests for the future build:

* The allow-list keys equal `EVENT_TYPES` (set equality, so a 19th type fails the build).
* Unknown keys and types are dropped.
* The named exclusions never appear in any envelope built from every call-site `detail` shape.
* Validators drop and never coerce.
* The actor is never copied.
* `gate_decided` carries a GUID `gate_id`.
* `SYS-` references are never enqueued.
* Minimal envelopes still consume a `seq`.
* Publish happens only after commit and never inside `Db.tx()`, with no SQL read.
* p99 `submit()` is at most 5 ms under 16 threads against a stalled sender.
* The kill switch is unaffected.
* The switches default to off.
* Log hygiene holds.

## 17. Write-sets

A write-set is the set of paths that one unit of work may change. Each line below is one write-set:

* `Demo/scripts/probes/**` (own `.gitignore`)
* `Demo/docs/architecture/**`, `Demo/docs/adr/**`, `Demo/docs/schematics/**`
* `Demo/infra/**`, `Demo/azure.yaml`
* `Demo/src/common/**`, `Demo/data/schema/**` except `Demo/data/schema/ext/**`, `Demo/.gitignore`, `Demo/.dockerignore`
* `Demo/src/sim-*/**`, `Demo/data/schema/ext/p05/**`
* `Demo/src/docs-service/**`, `Demo/src/mcp-adapters/**`, `Demo/data/schema/ext/p06/**`
* `Demo/src/approval-service/**`, `Demo/src/workflow/**`, `Demo/data/schema/ext/p07/**`
* `Demo/src/agents/**`, `Demo/scripts/agents/**`, `Demo/data/schema/ext/p08/**`
* `Demo/src/workbench/**`, `Demo/data/schema/ext/p09/**`
* `Demo/scripts/entra/**`, `Demo/scripts/hooks/**` (including `Demo/scripts/hooks/ops-runner/**`, the job image, entrypoint and `Invoke-OpsRunner`), `Demo/data/schema/ext/p10/**`
* `Demo/data/dataset/**`, `Demo/data/generator/**`, `Demo/scripts/seed/**` (including the job payload `Demo/scripts/seed/payload/**`, §20.5), `Demo/data/schema/ext/p11/**`
* `Demo/scripts/skeleton/**`
* Deployment identity: `Demo/scripts/identity/**` (`New-DeploymentPrincipal.ps1`, `Remove-DeploymentPrincipal.ps1`)
* `Demo/tests/e2e/**`, `Demo/scripts/smoke/**`, `Demo/README.md`, `Demo/docs/runbook/**`, `Demo/docs/scenarios.md`

Rule: a schema change adds `Demo/data/schema/ext/<phase>/<NNN>_<name>.sql` (append-only, phase-prefixed); it never edits another phase's file. Every `ext/<phase>/` folder has exactly one writer. The views and tables added in §6.2, §7.4 and §10 land in `ext/p05` and `ext/p07`.

The Fabric overlay (design only) adds no SQL schema, grant, view, cross-schema read (§10.3) or write-set change. The publisher reads nothing from SQL. A future build uses the existing write-sets `Demo/infra/**`, `Demo/src/workflow/**` and `Demo/scripts/hooks/**`, plus one proposed folder for Fabric item definitions and KQL, `Demo/fabric/**`.

## 18. Segregation of duties (server-side, compared by `oid`)

The first rule (FR-APR-07, BR-08) is that the editor of a finding is never its approver. It is compared by lower-cased `oid`; the team lead holds `Examiner`. It has two checks, (a) and (b), both on any `edit` row, never just the latest decision.

| Rule                                                                                                                                                                                                                                                                                  | Enforced by (first check)                                                                                                           | Independent second check                                                                                |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| (a) G1 signature: an editor of any finding of the case cannot sign G1 (`SELF_APPROVAL`, 403)                                                                                                                                                                                          | `approval-service` (reads `wf.finding_decision`); `workbench` pre-check (advisory, same rule)                                       | refusal intake (`sim-trade-finance`) for refusals; `workflow` token verification for compliant sign-off |
| (b) Per-finding accept: the editor of a finding cannot `accept` it (`SELF_APPROVAL`, 403, checked before `DECISIONS_LOCKED`). A further `edit` and a `reject` by the same editor stay allowed, because neither approves anything; the editor remains the maker at G1 whatever they do | `workflow` (`PUT /api/presentations/{ref}/findings/{id}`, `decide_finding`); the SPA disables Accept on a finding the caller edited | n/a (the G1 check in (a) is the independent control)                                                    |
| G3 only `Compliance.Officer`                                                                                                                                                                                                                                                          | `approval-service`                                                                                                                  | `sim-core-banking` hold-release                                                                         |
| The same person cannot sign G2 and G3                                                                                                                                                                                                                                                 | `approval-service`                                                                                                                  | `sim-core-banking` (rebuilds signer set)                                                                |
| The G4 approver is none of the earlier signers of the presentation                                                                                                                                                                                                                    | `approval-service`                                                                                                                  | `sim-payment-hub` (rebuilds signer set)                                                                 |
| Nonce single-use per acting system                                                                                                                                                                                                                                                    | each acting system's `used_nonce`                                                                                                   | n/a                                                                                                     |
| Agents hold no approval                                                                                                                                                                                                                                                               | no `Tools.*` or project identity is accepted by `/approvals/**`                                                                     | Easy Auth `allowedApplications`                                                                         |

`-GrantExtraRole` (optional live G4 refusal) is off by default, journaled when used, and reverted by the removal script.

## 20. `ops-runner` job contract

`ops-runner` is a manually started Container Apps job. It is the only component that reaches the SQL and Blob data planes on behalf of the operator, because those data planes refuse the operator machine (§21.2).

### 20.1 Resource and identity

| Property           | Value                                                                                                                                                                                                                                           |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Resource           | `Microsoft.App/jobs` `job-ops-runner-<env>` in the Container Apps environment (subnet `snet-cae`), row 33 of the [resource table](resource-table.md#2-resource-table)                                                                           |
| Trigger            | Manual only. Parallelism 1, completions 1, `replicaTimeout` 1800 s, `replicaRetryLimit` 0. No schedule, no event trigger, no ingress                                                                                                            |
| Identity           | User-assigned `id-ops-runner-<env>` (`AZURE_CLIENT_ID` set). SQL Entra administrator of the server; `Storage Blob Data Contributor` on `scenario-packs` and `layout`; `AcrPull`. No Key Vault role, Graph permission, APIM role or Foundry role |
| Who can start it   | The deployment identity only (`Microsoft.App/jobs/start/action` through Owner or Contributor). See below                                                                                                                                        |
| Image              | `ops-runner` in the demo ACR, referenced by digest, no secret in the image. See below                                                                                                                                                           |
| Static environment | `AZURE_CLIENT_ID`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, `TF_STORAGE_ACCOUNT`, `APPLICATIONINSIGHTS_CONNECTION_STRING`. Nothing secret                                                                                                            |

Who can start the job:

* The deployment identity is either the interactive operator or, with `DEMO_AUTH_MODE=Spn`, the deployment service principal.
* Start is therefore not operator-exclusive: the deployment service principal holds subscription Owner and can start the job unattended.
* No workload identity holds any role on the job. A negative check verifies this.

Image:

* Python 3.12 with the Microsoft ODBC Driver 18 (`msodbcsql18=18.7.1.1-1`).
* The base image is pinned by digest: the same `python:3.12-slim-bookworm@sha256:…` as the eight service images.
* The Microsoft signing key is verified by SHA-256 before `gpg --dearmor`.
* `postprovision` builds the image with `az acr build` from `Demo/scripts/hooks/ops-runner/`. The call passes an explicit context path and a `--file` path relative to that context; it never relies on the working directory.
* `OpsRunnerImage.ps1` stages the build context. The context copies (read only) `Demo/data/schema/**`, `Demo/data/dataset/**`, `Demo/data/generator/**`, `Demo/scripts/seed/payload/**` and `Demo/src/common/**`. The image tag is a hash of the staged tree.
* Bicep holds a placeholder image, `mcr.microsoft.com/k8se/quickstart-jobs`, until the first build (`opsRunnerExists` pattern).

### 20.2 Invocation

```text
Invoke-OpsRunner -Mode <mode>[,<mode>...] [-Arguments <hashtable or JSON>] [-TimeoutSeconds 900]
```

Start:

* The helper starts one execution through ARM. It takes the resource group and the job name from `AZURE_RESOURCE_GROUP` and `OPS_RUNNER_JOB_NAME`.
* It overrides only the container arguments: `--mode <m1,m2,…> --args-b64 <base64 of the JSON arguments> --run-id <guid>`.
* If the helper calls ARM directly (`az rest`) instead of `az containerapp job start`, it posts to the full URL `https://management.azure.com/<job resource ID>/start?api-version=<pinned>`, because a bare resource ID has no token audience.
* The body is `{"containers": [ … ]}`, with no `template` wrapper (ARM rejects it).
* An execution override replaces the container definition. Each container entry therefore repeats `name`, `image` (by digest), `resources` and the full static `env` of §20.1, and adds `args`. `AZURE_CLIENT_ID` must be present, because the user-assigned token request fails without it. The helper reads the current template from ARM and changes only `args`.

Culture and string handling:

* Every timestamp the helper parses or writes uses ISO 8601 with the invariant culture (`[DateTimeOffset]::Parse($s, [Globalization.CultureInfo]::InvariantCulture)`), so the operator machine's locale (for example fr-FR) cannot break it.
* PowerShell strings that follow a variable with `?` or `:` use `${name}`.

Modes and timing:

* Several modes in one call run in order in one execution and stop at the first failure. Batch where possible (`schema,sql-users,sql-ping`).
* Typical timings: 0.4 to 0.7 s from the start request to a running execution, 28 to 44 s of execution for a small batch, and 1 to 3 minutes until the result line is queryable in Log Analytics.

Arguments:

* Arguments are non-secret JSON of at most 16 KB: identity names, client IDs, UPNs, object IDs, role sets, notify addresses, run date, scenario IDs.
* They are visible in the execution resource to anyone with read on the resource group.
* **Passwords, tokens, keys, connection strings and document text are forbidden in arguments.** The helper refuses arguments that match the redaction patterns, and refuses payloads over 16 KB, before the start.

Result:

* The helper polls the execution every 10 s up to the timeout and then reads the log.
* It reads the result only from Log Analytics, table `ContainerAppConsoleLogs` (the `_CL` form is also accepted), filtered on the run ID, and waits for ingestion. The job log stream is not used.
* It returns `{ RunId, ExecutionName, Status, ExitCode, Result, Steps, LogTail, RequestToStartSec, DurationSec, Warnings }`. `Result` is the parsed final result line (it carries `exitCode`), `Steps` the step lines, and `LogTail` the last 50 lines after redaction.
* It throws a clear error when the job or the image is missing, and it fails on timeout.

The helper is the only way any phase reaches the SQL or Blob data plane.

### 20.3 Modes

| Mode                              | Arguments                                                                                                                                             | Effect                                                                                                                                                                                                                                                     | Idempotent              |
| --------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------- |
| `schema`                          | `{ "phases": ["p04", "p05", …] }` (optional; default all present)                                                                                     | Applies every `/payload/schema/NNN_*.sql` in name order, then each `ext/<phase>/*.sql` in phase order. Records the file name and the SHA-256 (over LF-normalised text) in `dbo.schema_migration`. A changed file that is already applied fails with exit 4 | yes                     |
| `sql-users`                       | `{ "identities": { "id-workflow-<env>": "<clientId>", … }, "env": "<env>" }` (`env` optional, otherwise derived from the names)                       | Creates one contained user per pair, then applies the grants file `/payload/grants/grants.sql`. See below                                                                                                                                                  | yes                     |
| `sql-ping`                        | `{}`                                                                                                                                                  | One `SELECT 1` with retry for up to 120 s while serverless SQL resumes; reports the resume time. Used only as the warm-up before scenario runs, never on a timer                                                                                           | yes                     |
| `seed`                            | `{ "runDate": "YYYY-MM-DD", "scenarios": ["HP-1", …] }` (scenarios optional)                                                                          | Calls the payload `main("seed", args)` (§20.5)                                                                                                                                                                                                             | yes (contract)          |
| `reset`                           | `{ "runDate": "YYYY-MM-DD", "keepLayoutCache": true }`                                                                                                | `main("reset", args)`                                                                                                                                                                                                                                      | yes                     |
| `sync-user-directory`             | `{ "users": [ { "upn": …, "oid": …, "roles": [ … ], "notify": [ … ] } ] }` (read from Entra on the operator machine; the job has no Graph permission) | `main("sync-user-directory", args)` writes `dir.user_directory`                                                                                                                                                                                            | yes                     |
| `blob-put`                        | `{ "source": "scenario-packs" \| "layout-cache", "runDate": "YYYY-MM-DD" }`                                                                           | Uploads files generated in this execution, or baked under `/payload/`, to the named container. No caller-supplied path or URL: sources are an allow-list                                                                                                   | yes (overwrite by name) |
| `net-check` (optional diagnostic) | `{ "keyVaultHost": …, "targets": […], "egress": … }` (all optional)                                                                                   | Resolves the five private FQDNs and reports whether each address is in `snet-pe`, plus a TCP connect on 443 or 1433. No authenticated call                                                                                                                 | yes                     |

`sql-users` details:

* For each pair it runs `CREATE USER [name] WITH SID = 0x<client ID bytes as hex>, TYPE = E` inside `EXEC(N'…')`, guarded by `DATABASE_PRINCIPAL_ID`.
* A user whose SID changed is re-created.
* The grants file mirrors §10.1 and §10.3.

Argument convention: when several modes run in one execution, keys named after a mode carry that mode's arguments. The seed modes call `tfdemo_seed.main(mode, args)`. `/payload/PAYLOAD.json` lists which optional payload parts are present.

If the seed payload is absent from the image, `seed`, `reset` and `sync-user-directory` return `status: "not-built"` with exit 0, and the helper reports a warning.

### 20.4 Output and exit codes

* stdout carries one JSON object per line: `{"ops":"step","runId":…,"mode":…,"status":…,"counts":{…}}`, then a final `{"ops":"result","runId":…,"modes":[…],"status":"ok"|"failed"|"not-built","counts":{…},"durationMs":…}`.
* Lines carry counts, names and statuses only. They never carry tokens, connection strings, SQL result rows of case data, or document text. The job applies the `tfdemo_common` redaction filter, and the helper applies it again.

| Exit code | Meaning                                 |
| --------- | --------------------------------------- |
| `0`       | ok or not-built                         |
| `2`       | invalid arguments                       |
| `3`       | dependency unreachable (DNS or connect) |
| `4`       | SQL error                               |
| `5`       | Blob error                              |
| `6`       | payload error                           |
| `7`       | timeout inside the job                  |

### 20.5 Payload entry contract

* Package `tfdemo_seed` lives under `Demo/scripts/seed/payload/` and is copied to `/payload/seed/` in the image.
* Entry: `main(mode: str, args: dict) -> dict`, with `mode` ∈ {`seed`, `reset`, `sync-user-directory`}. It returns `{"status": "ok" | "failed", "counts": {<table or container>: <int>}}` and raises on failure. The job maps a raised exception to exit 6.
* Connections come from the job's helper module `ops_runner.context`:
  * `sql_connection()`: Entra token of the job identity, through the private endpoint.
  * `blob_container(name)`: only `scenario-packs` and `layout`.
  * `logger`: redacting.
* The payload never builds credentials itself and never reads environment secrets (there are none). It makes no network calls outside SQL, those two containers and local files.
* The payload must be deterministic for a given `runDate`. It must enforce the calendar coverage check: a run date outside the banking calendar coverage of the dataset is refused before any write.
* Unit tests run the payload against a local SQL container or an in-memory double inside the implementation's `tests/`. They never run against the private estate from the operator machine.

## 21. Network paths and data-plane access matrix

### 21.1 Paths

Egress to the internet from the delegated subnets uses default outbound access (`defaultOutboundAccess` = `true` on both delegated subnets). There is no NAT gateway. This path is verified from the job, the Flex Function app and a Container App.

| From                                                             | To                                                                                                               | Path                                                                                      | Auth                                                                                                                        |
| ---------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| Browsers                                                         | `workbench`                                                                                                      | internet → environment public IP (NSG 443)                                                | user token                                                                                                                  |
| Foundry Agent Service                                            | APIM MCP servers                                                                                                 | internet → APIM public gateway                                                            | project MI token, `Tools.<Agent>`                                                                                           |
| APIM                                                             | `mcp-adapters`                                                                                                   | internet → external FQDN of the environment                                               | `id-apim` token, Easy Auth `allowedApplications`                                                                            |
| Container Apps, Function app, `ops-runner`                       | SQL, Storage (blob, queue, table), Key Vault                                                                     | VNet → private endpoints in `snet-pe`, names resolved by the linked private zones         | managed identity                                                                                                            |
| Container Apps, Function app                                     | Foundry, Entra, ACS, DTS, Document Intelligence, ACR, APIM ARM (kill-switch writer), Application Insights        | VNet → internet egress through default outbound access                                    | managed identity                                                                                                            |
| Operator machine                                                 | ARM, Entra (Graph), ACR build, Foundry data plane (agent scripts), DTS dashboard, Log Analytics query, job start | internet                                                                                  | interactive MFA user, or the certificate deployment service principal                                                       |
| Operator machine                                                 | SQL, Storage, Key Vault data planes                                                                              | refused (`DenyPublicEndpointEnabled`, `ForbiddenByConnection`, 403)                       | n/a                                                                                                                         |
| Function app (`workflow` publisher; opt-in, design only)         | Event Hubs namespace `evhns-cs22demo-<env>-<tok>`, hub `evh-workflow-events`                                     | VNet → default outbound access → public namespace endpoint, AMQP over WebSocket on 443    | `id-workflow` Entra token, Data Sender at hub scope; local auth off                                                         |
| Fabric Eventstream (opt-in)                                      | the same hub, and `evh-diag` for the diagnostic export                                                           | Fabric service → public namespace endpoint                                                | workspace identity, Data Receiver at hub scope                                                                              |
| Azure Monitor diagnostic export (opt-in; diagnostic export only) | hub `evh-diag`                                                                                                   | platform path                                                                             | Branch A keyless (to be confirmed); Branch B SAS rule `diag-export` referenced by resource ID (no key anywhere in the demo) |
| Fabric Real-Time dashboard and KQL queryset (opt-in)             | Log Analytics and Application Insights query endpoints (`ade.loganalytics.io`, `ade.applicationinsights.io`)     | Fabric service → public query endpoints (`publicNetworkAccessForQuery: Enabled` required) | viewer or stored author identity (to be confirmed); operator-only workspace                                                 |
| Guard Logic App (opt-in)                                         | ARM (`Microsoft.Fabric/capacities` read and suspend)                                                             | platform                                                                                  | system-assigned identity, `tf-fabric-suspender` at capacity scope                                                           |
| Operator machine (opt-in)                                        | Fabric REST API (`api.fabric.microsoft.com`), Fabric portal                                                      | internet                                                                                  | deployer (certificate service principal or interactive operator); no token persisted                                        |

Notes on the Event Hubs path:

* Port 5671 (plain AMQP) is used only after the `snet-func` egress on that port is proven.
* A namespace forced private by policy is a stop for user input.

The Fabric rows belong to the optional Fabric overlay, which is off by default (see [architecture §12](architecture.md#12-optional-extension-fabric-real-time-intelligence)).

### 21.2 Who may do what on each data plane

| Data plane                 | Operator machine                                                         | `ops-runner` job                                                       | Apps and the Function app                                                                                                 | Through ARM (operator, control plane)                                   |
| -------------------------- | ------------------------------------------------------------------------ | ---------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| SQL                        | no (network refused)                                                     | admin: schema, users by SID, seed, reset, directory sync, warm-up ping | own contained user; own schema plus listed read-only grants                                                               | server, database, admin property and private endpoint only; no data     |
| Blob                       | no                                                                       | write `scenario-packs` and `layout`                                    | per container (§10.2, §12.2)                                                                                              | account, containers, immutability policy                                |
| Queue, Table               | no                                                                       | none                                                                   | Functions host (`id-workflow`) only                                                                                       | account settings                                                        |
| Key Vault                  | no                                                                       | none                                                                   | `approval-service` signs; four verifiers read the public key                                                              | vault and the key `tf-approval-signing` as ARM resources                |
| Foundry                    | yes (agent and connection scripts, with Foundry User)                    | none                                                                   | `workflow` invokes agents (Cognitive Services User); `docs-service` calls DI and Content Safety (Cognitive Services User) | account, projects, deployments, guardrails                              |
| APIM                       | named values through ARM (create-if-absent hook; poll after every write) | none                                                                   | `id-workflow` writes `tf-ks-*` only (custom role)                                                                         | everything else in Bicep                                                |
| DTS                        | dashboard (Durable Task Data Contributor)                                | none                                                                   | `workflow`                                                                                                                | scheduler and task hub                                                  |
| ACS                        | none                                                                     | none                                                                   | `workflow` sends with `tf-acs-email-sender`                                                                               | service, email service, domain                                          |
| ACR                        | `az acr build` and import                                                | pull                                                                   | pull                                                                                                                      | registry                                                                |
| Event Hubs (opt-in)        | none (no data-plane role)                                                | none                                                                   | `workflow` sends to `evh-workflow-events` only (Data Sender, hub scope); the Fabric workspace identity receives           | namespaces, hubs, conditional SAS rule by resource ID                   |
| Fabric Eventhouse (opt-in) | yes: the operator queries it in Fabric                                   | none                                                                   | none (no workload identity has a Fabric role)                                                                             | capacity only; workspace and items through the Fabric REST API by hooks |

The Fabric Eventhouse gives the operator a new data plane that holds case state. This is an accepted risk (see [security posture §4](security-posture.md#4-demo-acceptable-risks-accepted-and-labelled)).

The Foundry account keeps public network access `Enabled`, and no private endpoint is deployed. **A Foundry account forced private by policy `AzTB 16` would turn the "Foundry, operator machine: yes" cell into "no" and break the agent scripts.** That is a stop for user input; the `foundryPrivateEndpoint` parameter alone does not resolve it.
