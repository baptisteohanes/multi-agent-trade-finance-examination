# Demo: interface contracts

| Field | Value |
|---|---|
| Status | Current design. The revision history of this document is kept in the authors' private records and is not published. |
| Owner | azure-architect |
| Authority | This file is the authority for every contract in Details §2 to §7. Where it differs from the details file, this file wins. Rows marked **(new)** or **(changed)** are such differences. |
| Companion | [architecture.md](architecture.md), [resource-table.md](resource-table.md), [security-posture.md](security-posture.md), [deviations.md](deviations.md), [cost-and-teardown.md](cost-and-teardown.md), [fabric-rti-design.md](fabric-rti-design.md) (new), [ADR-001 to ADR-008](../adr/README.md) |

## 0. How to read and change this file

* Contracts are grouped by concern: services and routes (§1), identity and tokens (§2 to §5, with step-up and gate signing in §4.4), workflow (§6), approvals (§7), kill switch (§8), tools (§9), data (§10 and §11), roles (§12), API Management named values (§13), configuration (§14), notices (§15), journal events (§16), **the Fabric live event envelope (§16a, new; design only)**, write-sets (§17), segregation of duties (§18), changes (§19), the `ops-runner` job (§20) and the network and data-plane access matrix (§21).
* **Change procedure.** A developer phase that needs a new contract (a new caller, a new app role, a new cross-schema read, a new event, a changed claim) asks the implementation to amend this file first and then builds against it. The change is listed in §19. Adding a route **inside an existing prefix**, for a caller and role set that this file already allows for that prefix, does not need the change; the route registry in code (§4.3) is the executable authority for route-level detail.
* "Demo shortcut" marks a direct SQL read across a system boundary that a real bank would serve through an API. Each one is listed in §10.3 with its reason.

## 1. Services, route prefixes and callers

Nine compute apps and nine azd services: **8 Container Apps plus 1 Function app** ([ADR-003](../adr/ADR-003-app-boundary.md)). Every app has **public ingress** (external ingress of the VNet-integrated Container Apps environment, or the Function app's public endpoint) and reaches SQL, Storage and Key Vault **only through private endpoints** in the VNet **(changed, ADR-006)**. Every app has a user-assigned managed identity `id-<service>-<env>` (see §12.1 for why user-assigned). The `ops-runner` Container Apps Job (§20) is not an app: it has no ingress and no azd service.

| azd service | Kind | Route prefix | Called by (Easy Auth `allowedApplications`) | Purpose |
|---|---|---|---|---|
| `workbench` | Container App | `/` (SPA), `/api/**` | browsers only (no Easy Auth; in-code validation) | SPA and API for the 11 personas, role-scoped bank-systems console, notices feed, replay, stop control |
| `approval-service` | Container App | `/approvals/**` | `id-workbench`, `id-workflow` | re-authentication check, SoD checks, ES256 signing through Key Vault, token ledger, gate records |
| `docs-service` | Container App (+ ClamAV sidecar) | `/docs/**` | `id-workbench`, `id-workflow`, `id-mcp-adapters` | intake storage, malware scan, SHA-256, Prompt Shields, Document Intelligence layout (cached by SHA-256), extraction store, field review, page images |
| `mcp-adapters` | Container App | `/mcp-tf-<server>/**` | `id-apim` only | tool adapter layer for 8 MCP servers and 21 tools; deterministic modules (citation checker, Murabaha sequence, rulebook search, case state) |
| `sim-trade-finance` | Container App | `/tf/**` | `id-mcp-adapters`, `id-workflow`, `id-workbench` | LC master and amendments, Murabaha contracts and events, fee quotes, refusal intake (acknowledgement digest, §7.5), **the approved-case record (only writer, `POST /tf/approved-cases`; changed)** |
| `sim-core-banking` | Container App | `/cbs/**`, `/aml/**` | `id-mcp-adapters`, `id-workflow`, `id-workbench` | holds, hold-release API, AML case management |
| `sim-screening` | Container App | `/scr/**` | `id-mcp-adapters`, `id-workflow`, `id-workbench`, `id-sim-payment-hub` **(changed: hub added)** | screening engine, TBML, goods classification, reference data, list versions |
| `sim-payment-hub` | Container App | `/pay/**` | `id-mcp-adapters`, `id-workflow`, `id-workbench` | payment instructions, token verification, final re-screen, exception list |
| `workflow` | Function app (Flex Consumption) + Durable Task Scheduler; **one anonymous catch-all HTTP trigger `{*rest}` that dispatches through the route registry (changed, D-B2)** | `/api/**` | `id-workbench`, `id-sim-screening` **(changed: screening added for list change)** | orchestrators, agent step activity, HTTP API to start, raise events, query, stop and re-arm, and resume a manual-queue case; writes the approved case at `CLEARED` through `sim-trade-finance` (§6.2) |

Health route: every app exposes `GET /healthz`, which returns `{"status":"ok"}` from memory and **never touches SQL, Key Vault or any downstream**. It is the only anonymous route; Easy Auth lists it in `excludedPaths` and the route registry marks it `public`. Container Apps probes call it inside the replica. **(changed)** The Function app answers `GET /api/healthz` in code before authentication (its registry is built with `with_health=False`; Easy Auth excludes `/api/healthz`); one trigger serves every route, so the "one function per route" picture of earlier revisions does not apply.

**Ingress port (new, DEV-036).** Every Container App listens on **port 8000** (`PORT`, Bicep parameter `containerAppPort`) from the first `azd provision`. Until the real image ships, the placeholder image `mcr.microsoft.com/dotnet/samples:aspnetapp-10.0` is told to listen on the same port (`ASPNETCORE_HTTP_PORTS`) and is probed over TCP; with the real image the probes are HTTP `/healthz`. Walking-skeleton an earlier run needed a second provision because the placeholder listened on port 80; that failure path is gone. The `ops-runner` job keeps `mcr.microsoft.com/k8se/quickstart-jobs` as its placeholder (no ingress).

**Easy Auth caller lists re-checked against the built code: unchanged.** `Svc.BankSystems` is granted to all four `sim-*` identities, but Easy Auth stays narrower: only `id-sim-payment-hub` may call `sim-screening` and only `id-sim-screening` may call `workflow`. No `sim-*` is in the `approval-service` caller list, so the optional `GET /approvals/jwks` route is unreachable for `Svc.BankSystems` by design (verifiers read the public key from Key Vault, §7.3).

## 2. Entra app registrations, audiences and token versions

All registrations live in the sandbox tenant (`AZURE_TENANT_ID`, `<TENANT_ID>`), are created by `Demo/scripts/entra`, carry the tag `cs22-demo:<env>` and are recorded by object ID.

| Registration | App ID URI (preferred, fallback) | Token version | App roles (member type) | `appRoleAssignmentRequired` |
|---|---|---|---|---|
| `tf-workbench-demo` | `api://tf-workbench-demo`, else `api://<tenantId>/tf-workbench-demo` | `requestedAccessTokenVersion: 2` | 11 persona roles (§3), `User` only | true |
| `tf-agent-tools-demo` | `api://tf-agent-tools-demo`, else tenant-qualified | 2 (as the pack) | `Tools.Extraction`, `Tools.Examination`, `Tools.Sharia`, `Tools.Screening`, `Tools.Release`, `Tools.Supervisor`, `Application` only | true |
| `tf-platform-demo` | `api://tf-platform-demo`, else tenant-qualified | 2 **(new: fixed)** | `Svc.Apim`, `Svc.Adapters`, `Svc.Workflow`, `Svc.Workbench`, `Svc.Approval`, `Svc.Docs`, `Svc.BankSystems` **(new)**, `Application` only | true |
| `tf-demo-smoke` (only with `-IncludeSmokeClient`; **dormant opt-in, off by default (wording changed, deviation 12)**: not created by default, because PR-09 showed MFA refuses the password flow; usable only when created with `-IncludeSmokeClient`, with the runner's `ropc-optin` signing method and a Conditional Access exclusion the tenant owner grants, architecture §13 Q12) | none (public client, delegated `access_as_user` on `tf-workbench-demo`) | n/a | none | n/a |

**Audience rule (from the probe finding; confirmed by the G0 re-run).** With token version 2, Entra issues `iss = https://login.microsoftonline.com/<tid>/v2.0` and sets `aud` to the **client ID** (GUID) of the resource app, not to the App ID URI. Callers still request the token with the App ID URI as resource or scope. PR-04 observed this for the tools and platform resources, and PR-09 for the workbench. Therefore:

* Every validator accepts, per resource, the set `{clientId, appIdUri}` (configured, never hard-coded). The in-code middleware reads `TF_<RESOURCE>_AUDIENCES`; Easy Auth `allowedAudiences` lists both values.
* **(changed; extended an earlier revision)** API Management named value `tf-tools-audience` = the **client ID of `tf-agent-tools-demo`** (azd environment value `entraToolsClientId`, written by `preprovision`). It is no longer the only accepted value: see the next bullet.
* **(new, A17, DEV-039) APIM accepts v1 and v2 tool tokens.** Walking-skeleton an earlier run saw intermittent APIM 401 "Audience is not valid" on the first MCP call of a run: Foundry project managed-identity tokens for the tools resource arrive either as **v2** (`aud` = client ID, `iss` = `https://login.microsoftonline.com/<tid>/v2.0`) or as **v1** (`aud` = `api://tf-agent-tools-demo`, `iss` = `https://sts.windows.net/<tid>/`). The MCP policy therefore accepts **both audiences** (`{{tf-tools-audience}}` = client ID and `{{tf-tools-audience-uri}}` = App ID URI, §13) and **pins the issuer**: `tid` must equal `{{tf-tenant-id}}` and `iss` must be one of the two forms above for that tenant (case-insensitive); anything else is 401 before the backend. The object-ID allow-list stays keyed on `oid`, never `appid` or `azp`. On refusal the policy traces only `aud`, `ver` and `iss` (never the token). The v1 issuer path is unit-tested but **not yet live-proven [GS]**: the next skeleton run checks `ApiManagementGatewayLogs | where TraceRecords has "token refused"`.
* The in-code middleware (§4.1) and Easy Auth already accept `{clientId, appIdUri}` per resource; the platform and workbench tokens observed so far were all v2.
* **(new)** The Foundry project connection keeps the **App ID URI** `api://tf-agent-tools-demo` in its `audience` field. Entra issues the token for that resource and puts the client ID in `aud`.
* **(new)** All three registrations have `appRoleAssignmentRequired` = true. Entra therefore refuses the token request of an identity that holds no app role of the resource (`invalid_scope`). A negative test "token without role" asserts that refusal; an APIM or Easy Auth 401 is tested with **no** token.
* The App ID URI form: G0 (first run and re-run) accepted the plain `api://tf-…-demo` form; PR-01 still records `entra.usedTenantQualifiedAudience` and the value flows into the azd environment.
* **(new) Who creates the registrations.** `Demo/scripts/entra` runs under the deployment identity of [ADR-007](../adr/ADR-007-deployment-identity.md): the certificate service principal `tf-demo-deployer-<env>` when `DEMO_AUTH_MODE=Spn` (it owns the objects it creates, so `Application.ReadWrite.OwnedBy` suffices for them), or the interactive operator. The three registrations hold no client secret and no Graph application permission. The deployer's own registration carries the tag `cs22-demo-deployer:<env>`, deliberately different from the demo marker, so demo teardown never removes it.

## 3. Personas and app roles

Eleven persona roles on `tf-workbench-demo`, one demo user each (`tf.<short>@<primary domain>`), as in Details §10: `TradeOps.Officer`, `Examiner`, `ExamTeamLead` (user also holds `Examiner`), `HeadTradeOps`, `ShariaBoard`, `Compliance.Officer`, `SecondApprover`, `PaymentsOps`, `Auditor.ReadOnly`, `RelationshipManager`, `ModelOwner`. Demo users hold no Azure RBAC and no Entra directory role.

`Svc.*` assignments (application permissions on `tf-platform-demo`, granted by the `postprovision` hook to user-assigned identities):

| App role | Assigned to | Used to call |
|---|---|---|
| `Svc.Apim` | `id-apim` | `mcp-adapters` |
| `Svc.Adapters` | `id-mcp-adapters` | `docs-service`, `sim-*` |
| `Svc.Workflow` | `id-workflow` | `approval-service`, `docs-service`, `sim-*` (including `sim-trade-finance` `POST /tf/approved-cases` and `POST /tf/fee-quotes`) |
| `Svc.Workbench` | `id-workbench` | `approval-service`, `docs-service`, `sim-*` console routes, `workflow` |
| `Svc.BankSystems` **(new)** | `id-sim-trade-finance`, `id-sim-core-banking`, `id-sim-screening`, `id-sim-payment-hub` | `sim-screening` final re-screen (from the hub), `workflow` list-change notice (from screening) |
| `Svc.Approval`, `Svc.Docs` | `id-approval-service`, `id-docs-service` | reserved; no route accepts them today (they call no other app) |

`Tools.<Agent>` is assigned to the system-assigned identity of Foundry project `proj-tf-<agent>` only.

**(new) Foundry Agent ID objects.** Foundry Agent Service also creates an Entra **agent identity** (and an agent-identity blueprint with its principal) for each agent it hosts. The demo does **not** use them for tool calls or any authorization: APIM allow-lists the project identity (ADR-001, deviation 6). They matter only for the agent lifecycle (§9.1) and teardown ([cost-and-teardown §6](cost-and-teardown.md)).

## 4. Token validation: the `tfdemo_common.auth` middleware

### 4.1 Rules (fail closed)

1. Reject a request without `Authorization: Bearer` with **401**, except routes marked `public` (`/healthz`).
2. Validate signature against the tenant JWKS (cached, refreshed on unknown `kid`), `iss` = `https://login.microsoftonline.com/<TENANT_ID>/v2.0`, `tid` = the tenant, `aud` ∈ the configured audience set of this app (§2), `exp` and `nbf` with 5 minutes of skew at most. Any failure: **401**.
3. Token type: `idtyp = app` (or no `scp` and a `roles` claim with no `oid` user) is an **app token**; a token with `scp` is a **user token**. App tokens on human routes and user tokens on `Svc.*` or `Tools.*` routes: **403**.
4. Look up the route in the registry by method and path template. A route or method not in the registry: **403**. The token's `roles` must intersect the route's allow-list: otherwise **403**.
5. Put `oid`, `roles`, `appid`/`azp`, token type and `auth_time` (if present) in the request context. Code never reads identity from the body or from headers, with the single exception of `x-tf-agent` and `x-tf-agent-oid`, which are trusted only when the caller holds `Svc.Apim` (§9).
6. Log the decision without the token: route, status, caller `oid` or `appid`, never the bearer value.

### 4.2 Forwarded user token (approval and stop control)

Where an action needs the human's identity behind an app-to-app call (signing, stop, re-arm, field review, finding decision), the workbench sends its own app token in `Authorization` and the user's access token, unchanged, in `X-TF-User-Assertion`. The callee validates the forwarded token itself with rules 2 and 3 above, audience set `TF_WORKBENCH_AUDIENCES` (`{workbench client ID, api://tf-workbench-demo}`; the v2 token carries the client ID), and takes `oid`, `upn`, `roles` and `auth_time` **only** from it. App-only tokens in that header are refused. **(changed)** The ID-token fallback is withdrawn: PR-09 showed that the v2 access token carries `auth_time`, so an ID token is never accepted in this header.

### 4.3 Route registry

Each app declares its routes in one module (`routes.py` or equivalent) as data: method, path template, `allowed_roles`, `token_type` (`user` | `app` | `public`), `forwarded_user_roles` (if §4.2 applies) and `step_up_seconds` (if `auth_time` must be fresh). The registry is exportable (`GET` is not exposed; imports the module) so generates the auth-matrix test T1 for every route of all nine apps: unauthenticated 401; wrong role or token type 403.

Route-level allow-lists **(changed: an earlier revision: rebuilt from the route registries in code: `workbench_api/routes.py`, `approval_service/routes.py`, `docs_service/routes.py`, `mcp_adapters/routes.py`, `sim_*/routes.py`, `tf_workflow/api/routes.py`)**. Every registry is default-deny: a method and path that is not listed answers 403 after authentication. The workbench rows are user routes; every other app accepts app tokens only (plus a forwarded user token where stated, §4.2).

| App | Route | Token type | Allowed roles |
|---|---|---|---|
| workbench | `GET /api/me`, `GET /api/notices`, `GET /api/system/status` **(new; malware-signature date label only)** | user | any persona role |
| workbench | `POST /api/presentations`, `POST /api/presentations/{ref}/documents` (raw file, or a JSON register-from-pack body with optional `complete_intake`, §4.3a), **`POST /api/presentations/{ref}/submit` (new; "Submit for examination": 404 unknown case, 409 `NO_DOCUMENTS` when no document is registered, otherwise raises `intake_complete`, §6.2)**, `POST /api/presentations/{ref}/refusal-issuance`, `POST /api/presentations/{ref}/manual-handoff` | user | `TradeOps.Officer` |
| workbench | `GET /api/presentations`, `GET /api/presentations/{ref}` | user | all personas; the response is a **role projection** (§6.4); RM receives the neutral projection only |
| workbench | `GET /api/presentations/{ref}/fields`, `GET /api/presentations/{ref}/documents/{document_id}/pages/{page}/image` **(new)**, `GET /api/presentations/{ref}/documents/{document_id}/pages/{page}/boxes` **(new)**, `PUT /api/presentations/{ref}/fields/{field_id}/review`, `POST /api/presentations/{ref}/fields-review-complete`, `PUT /api/presentations/{ref}/findings/{finding_id}` | user | `Examiner` |
| workbench | `POST /api/presentations/{ref}/gates/{gate}/sign`, **one literal route per gate (changed)**: `G1` `Examiner`; `G2` and `HSA` `ShariaBoard`; `G3` `Compliance.Officer`; `G4` `SecondApprover`; an unknown gate name is not registered (403) | user, step-up 300 s | the gate's own role |
| workbench | `GET /api/queue` (manual-queue rows carry `manual_queue`: reason, area, since, resume requests, last outcome), `GET /api/kpi`, `GET /api/escalations` | user | `ExamTeamLead`, `HeadTradeOps` |
| workbench | **`POST /api/presentations/{ref}/manual-resume` (new)**, body `{area?, note?}` (`area` `^[A-Za-z0-9_-]{1,32}$`, `note` 1 to 200 characters); one case per request; 404 unknown case, fast 409 `NOT_IN_MANUAL_QUEUE` from the database, then the user token is forwarded to the workflow route of the same path and every workflow refusal code is relayed; the workbench writes nothing | user, step-up 300 s | `ExamTeamLead`, `HeadTradeOps` |
| workbench | `GET /api/agents` | user | `ModelOwner`, `HeadTradeOps` |
| workbench | `POST /api/agents/{agent}/stop` | user, step-up 300 s | `ModelOwner`, `HeadTradeOps` |
| workbench | `POST /api/agents/{agent}/rearm` | user, step-up 300 s | `HeadTradeOps` |
| workbench | `GET /api/replay/{ref}`, `GET /api/exports/{ref}` | user | `Auditor.ReadOnly` (read only; every write route refuses this role) |
| workbench | `GET /api/console/tf/**` | user | `TradeOps.Officer`, `Examiner`, `ExamTeamLead`, `Auditor.ReadOnly` |
| workbench | `GET /api/console/cbs/**`, `GET /api/console/aml/**` | user | `Compliance.Officer`, `Auditor.ReadOnly` |
| workbench | `GET /api/console/pay/**` | user | `PaymentsOps`, `Auditor.ReadOnly` |
| workbench | `GET /api/console/scr/**` | user | `Auditor.ReadOnly` |
| workbench | `GET /api/payments/exceptions`, `GET /api/payments/approved-cases` **(new)**, `POST /api/payments/{instruction_id}/manual-release` | user | `PaymentsOps` (manual release is subject to the same hub checks). **(changed)** After the hub answers 200 the workbench raises `payment_manually_released` with the hub's `instruction_id` (§6.2) and adds `workflow_event: {status: raised, workflow}` or `{status: not_raised, code}` to its answer (the release is never undone). A repeat after a lost event gets the hub's `ALREADY_RELEASED`; the workbench then finds the presentation in the hub's `released` exception list, answers `status: already_released` and raises the event again |
| workbench | `POST /api/admin/screening-lists/{list_name}/entries` **(new, SC-8)** | user, step-up 300 s | `Compliance.Officer` (list administration, synthetic lists only) |
| approval-service | `POST /approvals/gates` (open a gate with its evidence hash) | app | `Svc.Workflow` |
| approval-service | `POST /approvals/sign` | app + forwarded user (§4.2), step-up 300 s | app `Svc.Workbench`; forwarded user holds a gate role (`Examiner`, `ShariaBoard`, `Compliance.Officer`, `SecondApprover`); the gate's own role is checked again in the service |
| approval-service | `GET /approvals/presentations/{ref}/**` | app | `Svc.Workflow`, `Svc.Workbench` |
| approval-service | `GET /approvals/jwks` (alternative of ADR-005; **registered only when `TF_APPROVAL_JWKS` is on, off by default**; unreachable for `Svc.BankSystems` at the edge, §1) | app | `Svc.Workflow`, `Svc.BankSystems` |
| docs-service | `POST /docs/presentations/{ref}/files` (intake body: §4.3a) | app | `Svc.Workbench` |
| docs-service | `POST /docs/presentations/{ref}/analyse`, `GET /docs/presentations/{ref}/field-rules` **(new)**, `GET /docs/presentations/{ref}/extraction-saved` **(new; 422 `BAD_ID` for a non-GUID id, below)** | app | `Svc.Workflow` |
| docs-service | `GET /docs/presentations/{ref}/documents` | app | `Svc.Adapters`, `Svc.Workbench` **(changed, D-B4)** |
| docs-service | `PUT /docs/presentations/{ref}/extraction`, `GET /docs/documents/{document_id}/layout`, `GET /docs/presentations/{ref}/fields` (reviewed fields only, for `get_extracted_fields`) | app | `Svc.Adapters` |
| docs-service | `GET /docs/presentations/{ref}/review-status` (`{complete, total, reviewed}`; the `fields_review_complete` gate and the pending count of `get_case_state`) | app | `Svc.Workflow`, `Svc.Adapters`, `Svc.Workbench` **(changed)** |
| docs-service | `GET /docs/scan/status` **(new; ClamAV version and signature date)** | app | `Svc.Workflow`, `Svc.Workbench` |
| docs-service | `PUT /docs/fields/{field_id}/review` (refused with 409 `FIELDS_LOCKED` once the workflow has locked the fields, §6.2) | app + forwarded user | `Svc.Workbench`; forwarded user `Examiner` |
| docs-service | `GET /docs/presentations/{ref}/review-fields` **(new; every field with box, confidence and status)**, `GET /docs/documents/{document_id}/pages/{page}/image`, `GET /docs/documents/{document_id}/pages/{page}/boxes` **(new)** | app | `Svc.Workbench` |
| mcp-adapters | `POST /mcp-tf-<server>/{operationId}` (all 21 tools registered from the first build; a missing module answers 501 `TOOL_NOT_IMPLEMENTED`) | app | `Svc.Apim`; plus `x-tf-agent` must match the server's agent (§9) |
| sim-trade-finance | `GET /tf/credits/{credit_ref}`, `GET /tf/credits/{credit_ref}/contracts`, `GET /tf/contracts/{contract_id}/events`, `GET /tf/approved-cases/{ref}` (tool routes) | app | `Svc.Adapters` |
| sim-trade-finance | `POST /tf/fee-quotes` | app | `Svc.Adapters`, **`Svc.Workflow` (new; G4 binds to the quote and a re-open fetches a fresh one)** |
| sim-trade-finance | `POST /tf/approved-cases` **(new; the only writer of `tfs.approved_case`, §6.2)** | app | `Svc.Workflow` |
| sim-trade-finance | `POST /tf/refusal-packages`, `GET /tf/refusal-packages/{package_id}`, `POST /tf/refusal-packages/{package_id}/issuance` **(new)** | app | `Svc.Workflow` |
| sim-trade-finance | `GET /tf/console/**` | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench` |
| sim-core-banking | `POST /cbs/holds`, `GET /cbs/holds`, `GET /cbs/holds/{hold_id}` | app | `Svc.Adapters`, `Svc.Workflow` (the workflow also places the fail-safe hold) |
| sim-core-banking | `POST /cbs/holds/{hold_id}/release` | app | `Svc.Workflow` (G3 token in body, audience `hold-release`; no agent holds this role) |
| sim-core-banking | `POST /aml/alerts` (write only) | app | `Svc.Adapters` |
| sim-core-banking | `GET /cbs/console/**`, `GET /aml/console/**` | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench` |
| sim-screening | `POST /scr/runs`, `GET /scr/reference/{dataset}`, `POST /scr/goods/classify`, `GET /scr/goods/{ref}` (tool routes) | app | `Svc.Adapters` |
| sim-screening | `POST /scr/rescreen` | app | `Svc.Workflow`, `Svc.BankSystems` (the hub's final re-screen) |
| sim-screening | `POST /scr/admin/list-entries` **(new)** | app + forwarded user, step-up 300 s | `Svc.Workbench`; forwarded user `Compliance.Officer` |
| sim-screening | `GET /scr/console/**` | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench` |
| sim-payment-hub | `POST /pay/instructions` | app | `Svc.Adapters` |
| sim-payment-hub | `GET /pay/instructions/{instruction_id}`, `GET /pay/presentations/{ref}`, `GET /pay/presentations/{ref}/intent` **(new; the payment as the hub fills it and the G4 evidence hash)** | app | `Svc.Adapters`, `Svc.Workflow` |
| sim-payment-hub | `GET /pay/exceptions`, `GET /pay/console/**` | app (+ forwarded persona only if `TF_CONSOLE_USER_SCOPE`) | `Svc.Workbench` |
| sim-payment-hub | `POST /pay/instructions/{instruction_id}/manual-release` (the answer carries `presentation_ref`, **changed: an earlier revision**, so the workbench can raise the workflow event) | app + forwarded user | `Svc.Workbench`; forwarded user `PaymentsOps` |
| workflow | `POST /api/presentations`, `GET /api/presentations/{ref}/status`, `POST /api/presentations/{ref}/events/{event}`, `GET /api/agents` | app | `Svc.Workbench` (gate events carry no forwarded user: the signed token is the authority, §6.2) |
| workflow | `POST /api/presentations/{ref}/findings/{findingId}/decision` **(new)** | app + forwarded user | `Svc.Workbench`; forwarded user `Examiner` |
| workflow | `POST /api/agents/{agent}/stop`, `POST /api/agents/{agent}/rearm` | app + forwarded user, step-up 300 s | `Svc.Workbench`; forwarded user `ModelOwner` or `HeadTradeOps` (stop), `HeadTradeOps` (re-arm) |
| workflow | **`POST /api/presentations/{ref}/manual-resume` (new)**, body `{area?, note?}`; contract in §6.2b | app + forwarded user, step-up 300 s | `Svc.Workbench`; forwarded user `HeadTradeOps` or `ExamTeamLead` |
| workflow | `POST /api/screening/list-changed` **(new)** | app | `Svc.BankSystems` |
| workflow | `/runtime/webhooks/durabletask/**` | none | **no caller**: Easy Auth denies every identity; the route is not in the registry |

**Console user scope (new).** The four `sim-*` registries can require the forwarded persona token on their console routes (`TF_CONSOLE_USER_SCOPE=true`, then the persona sets above are enforced a second time in the simulator). It is **`false`** in Bicep because the workbench sends only its app token on console reads; turning it on before the workbench forwards `X-TF-User-Assertion` would refuse every console read. Until then the workbench registry is the only persona check on console data.

**`docs-service` error body (new, DEV-079).** Every error that `docs-service` returns has the body `{"error": "<CODE>", "detail": "<text>"}`, including request-validation failures, which FastAPI used to answer with its default `{"detail": [...]}` body:

| Answer | When |
|---|---|
| 422 `BAD_REQUEST` | a missing or malformed query or path parameter on any route; `detail` = `query.<name>: <reason>` (parameter names and reasons only, never the submitted value) |
| 422 `BAD_ID` | `GET /docs/presentations/{ref}/extraction-saved`: `document_id` or `extraction_result_id` is not a GUID (`detail` = `<param> is not a GUID`). Before an earlier revision a non-GUID value failed the SQL conversion as a 500, which Durable retried |

The workflow's `docs-service` client reads `error` and `detail` (detail truncated to 200 characters) and treats a 422 as a refusal, not a transient fault: it is never retried, and a 5xx or a connection failure still raises and is retried as before (§6.2c). The readiness of the scanner is read with the authenticated `GET /docs/scan/status` (200 = clamd answers, 503 `SCAN_UNAVAILABLE` = not ready); no anonymous scanner probe exists, because `/healthz` stays the only anonymous route (§1, §11).

### 4.3a `docs-service` intake body (new, D-B5)

`POST /docs/presentations/{ref}/files` takes the document as the **raw request body** (no multipart), with query parameters `declared_type`, `language_hint` and `registered_by_oid`. A body with `Content-Type: application/json` is a **register-from-pack** request naming a file in `scenario-packs` (§10.2); it goes through exactly the same checks. Order: declared type must be PDF, PNG, JPEG or TIFF **and** agree with the leading bytes; streamed size cap `TF_UPLOAD_MAX_BYTES` (default 20 MiB, equal in the workbench); SHA-256; original written to `docs/<sha256>`; ClamAV `INSTREAM` scan on the sidecar (`127.0.0.1:3310`); then the row. Infected or unscannable content is quarantined fail-closed: no Document Intelligence call, no agent step, and no route ever serves its bytes. `registered_by_oid` is informational and **never an authorization input** (the caller is `Svc.Workbench`; the officer's identity is checked by the workbench route).

**Register-from-pack at the workbench (new).** The workbench route `POST /api/presentations/{ref}/documents` with a JSON body registers **one pack document per call** and accepts an optional `complete_intake` (boolean, default `false`). The workbench strips the flag before it calls `docs-service` (which never sees it). When it is `true`, the workbench raises `intake_complete` (§6.2) after the document is stored and adds `intake: "complete"` to its answer; the caller sets it on the last document of the pack. A failed raise is returned as the upstream error; repeating the call is idempotent by SHA-256 and raises the event again. A hand upload (raw body) never raises it: the officer presses "Submit for examination" (`POST /api/presentations/{ref}/submit`).

### 4.4 Step-up and gate signing (new; `signingMethod = recorded-interactive`)

**In the workbench (every run, demo or test):**

* Routes with `step_up_seconds` (gate signing, stop, re-arm, screening-list administration and **manual-queue resume, an earlier revision**) need a token whose `auth_time` is at most **300 s** old (plus at most 60 s clock skew) when the callee checks it.
* Before such an action the SPA calls MSAL interactively (`acquireTokenRedirect` or `acquireTokenPopup`) for `api://tf-workbench-demo/<scope>` with `prompt: "login"` and `extraQueryParameters: { max_age: "180" }` (a **positive** `max_age`; `max_age=0` is never sent, **an earlier revision**: it cannot be satisfied once the user has authenticated, and Entra then returns to the credential prompt again and again, which was seen with a Temporary Access Pass). `prompt=login` forces the credential step, so `auth_time` is fresh; the SPA still refuses a token whose `auth_time` is older than 240 s, and the callee still enforces 300 s. It never serves this token from the cache, and it holds it in memory only for the one action.
* The workbench API checks `auth_time` first (fast refusal: 403 with reason `STALE_AUTH`, so the SPA prompts again); the callee (`approval-service`, `workflow`, `sim-screening`) checks it again itself.
* The access token has no `amr` claim (PR-09), so no service checks or displays MFA. The label "`prompt=login` re-authentication shows the step-up pattern; it does not prove MFA" stays.

**In the scenario runner (`Demo/tests/e2e/**`):**

* Method: **`recorded-interactive`**. The runner drives the deployed workbench in a **headed** browser (Playwright). At the first sign-in of each persona (`prompt=login`, no `max_age`) and at every step-up prompt (`prompt=login` with a positive `max_age`, default 180 s, `TF_STEPUP_MAX_AGE`; never `max_age=0`) it pauses, and the operator completes the Entra sign-in (Temporary Access Pass, or MFA) for that demo user at the keyboard. The runner refuses a step-up token whose `auth_time` is older than 200 s. The runner then resumes.
* Forbidden by default: the password (ROPC) flow, any unattended or scripted credential entry, storing or typing a demo-user password, minting or replaying user tokens outside the browser, and signing with an app token. **(changed)** A password-flow path exists only as a **dormant opt-in, off by default** (deviation 12): the client `tf-demo-smoke` exists only when `New-EntraApps.ps1 -IncludeSmokeClient` created it, and the runner uses it only with `-SigningMethod ropc-optin -IHaveACaExclusion` after the tenant owner has granted a Conditional Access exclusion for the demo users (architecture §13 Q12). The default estate has no such client, and the default method stays `recorded-interactive`.
* Evidence per gate, written to the run folder (gitignored): `scenarioId`, `runId`, `presentation_ref`, `gate`, `token_id` (`jti`), `approver_oid`, `auth_time` age at signing (seconds), Durable instance ID, Foundry run IDs of the steps before the gate, outcome, and a browser trace or recording with credential fields masked. No token value, password or document text is written.
* A gate scenario with no evidence record counts as **failed**, never as skipped. Non-gate assertions in the same scenario use the same browser session; API-level checks with app tokens are allowed only for read routes and negative tests.
* Demo users must have an MFA method registered before the session (architecture §13 Q16).

## 5. Edge authentication (layer 1)

| App | Platform authentication | `allowedAudiences` | `allowedApplications` (client IDs of) | `excludedPaths` | Unauthenticated action |
|---|---|---|---|---|---|
| workbench | none (serves the SPA); in-code middleware only; MSAL auth code + PKCE; same-origin API; no CORS wildcard; CSP `default-src 'self'` | n/a | n/a | n/a | middleware 401 |
| approval-service | Container Apps built-in auth, Entra provider | `tf-platform-demo` client ID and App ID URI | `id-workbench`, `id-workflow` | `/healthz` | `Return401` |
| docs-service | same | same | `id-workbench`, `id-workflow`, `id-mcp-adapters` | `/healthz` | `Return401` |
| mcp-adapters | same | same | `id-apim` | `/healthz` | `Return401` |
| sim-trade-finance | same | same | `id-mcp-adapters`, `id-workflow`, `id-workbench` | `/healthz` | `Return401` |
| sim-core-banking | same | same | `id-mcp-adapters`, `id-workflow`, `id-workbench` | `/healthz` | `Return401` |
| sim-screening | same | same | `id-mcp-adapters`, `id-workflow`, `id-workbench`, `id-sim-payment-hub` | `/healthz` | `Return401` |
| sim-payment-hub | same | same | `id-mcp-adapters`, `id-workflow`, `id-workbench` | `/healthz` | `Return401` |
| workflow | App Service built-in auth on Flex, Entra provider; HTTP triggers use `auth_level=ANONYMOUS` and the in-code middleware; **no function, system or master key is ever a credential** | same | `id-workbench`, `id-sim-screening` | `/api/healthz` | `Return401` |

`allowedApplications` uses the **client ID** of each user-assigned identity, known at deployment time (§12.1). Easy Auth cannot check app roles; the middleware (§4) does.

**(changed) `allowedApplications` is mandatory.** G0 showed that Container Apps built-in authentication answers **every** app-only token with an empty-body 403 when `defaultAuthorizationPolicy.allowedApplications` is not set (D21). Every row above with Easy Auth therefore sets `properties.identityProviders.azureActiveDirectory.validation.defaultAuthorizationPolicy.allowedApplications` to the listed client IDs, and `validation.allowedAudiences` to `{tf-platform-demo client ID, api://tf-platform-demo}`. An empty-body 403 from an app is diagnosed as a missing caller in this list.

## 6. Workflow contract

### 6.1 Instance, states and overlays

One orchestration instance per presentation, instance ID = `presentation_ref`. States: `RECEIVED → EXTRACTED → UNDER_EXAMINATION → AWAITING_DECISIONS → CLEARED → RELEASED | REFUSED → SEALED`; parked `AWAITING_HSA_RULING`; terminal-before-seal `CLOSED_NO_RELEASE`; overlays `HOLD`, `STOPPED`, `MANUAL_QUEUE`. See [schematic 03](../schematics/03-presentation-state-machine.svg).

**Intake wait (new).** The orchestration starts at registration (so the five-banking-day clock runs from registration and is never paused) but stays in `RECEIVED` ("awaiting documents"; no new state) until the `intake_complete` event (§6.2); nothing is analysed before. The wait is bounded by the clock plan, not by a setting: an internal instant `intake_deadline` (no `wf.clock` row, no notice of its own) is armed at the next escalation or breach instant that has not fired. When it comes first, the escalation fires as usual and the case enters `MANUAL_QUEUE` once (reason `INTAKE_NOT_COMPLETED`, area `intake`, with the deadline); the flow keeps waiting for `intake_complete` or a `manual_resume` of area `intake` (§6.2b), either of which clears the overlay. A back-dated case whose instants are all past has no bound and simply waits.

**Parking for resume (new).** A case sent to `MANUAL_QUEUE` by a failed step no longer ends its orchestration: it waits where it failed (extraction, case facts, a seal, with its clocks) for a `manual_resume` (§6.2b).

### 6.2 External events (raised by `workflow` HTTP API, after `approval-service` has recorded the signed token)

`POST /api/presentations/{ref}/events/{event}` with body below. The workflow resolves `token_id` to the stored compact JWS (§10.3, read of `apr.approval_token`), **verifies it itself** (§7.4) and records the nonce in `wf.used_nonce` **(new)** before the orchestrator acts.

| Event | Body | Effect |
|---|---|---|
| `intake_complete` **(new)** | `{}` (any field: 422 `VALIDATION`) | raised by the workbench: TradeOps "Submit for examination" (`POST /api/presentations/{ref}/submit`) or `complete_intake: true` on the last register-from-pack document (§4.3a). Accepted only while the case is `RECEIVED` (else 409 `NOT_AWAITING_INTAKE`). Ends the intake wait (§6.1): the documents are analysed (layout, Prompt Shields) and extracted. Writes nothing to the journal (a second `RECEIVED` entry would read as a state change; the orchestration records its own transitions). A repeat while still `RECEIVED` is consumed once and is harmless |
| `fields_review_complete` | `{}` (any field: 422) | allowed only in `EXTRACTED` (else 409 `NOT_AWAITING_REVIEW`) and only when `docs-service` `GET /docs/presentations/{ref}/review-status` reports `complete` (else 409 `FIELDS_NOT_REVIEWED`; unreachable: 503 `REVIEW_STATUS_UNAVAILABLE`); no bulk confirm. **(new) Review lock:** accepting it sets `fields_locked = 1` in `wf.v_case_state`; from then on `docs-service` refuses every field review with 409 `FIELDS_LOCKED`, re-checking the lock inside its write transaction and failing closed if the read fails. Moves to `UNDER_EXAMINATION` |
| `g1_decision` | `{token_id}` | the decision is taken from the stored token: `approve` (compliant sign-off, `aud workflow`) or `refuse` (refusal path, `aud notice`); it must match what the open G1 gate was opened for |
| `g2_decision` | `{token_id, outcome: approve \| refer_to_HSA}` | `approve` continues; `refer_to_HSA` parks in `AWAITING_HSA_RULING` (settlement blocked; clocks and holds run) |
| `hsa_ruling` | `{token_id, ruling: endorsed \| rejected, hsa_reference}` | `endorsed` resumes toward G3 or G4; `rejected` → `CLOSED_NO_RELEASE` → `SEALED`. `hsa_reference` is mandatory here and optional at signing; when the signer did not bind it into `evidence_hash`, the workflow records its own `ruling_record_digest` with the decision **(changed)** |
| `g3_release` | `{token_id}` (decision `release`) | workflow calls `POST /cbs/holds/{holdId}/release` with the token (`aud hold-release`); no event keeps the hold. With several holds the token's evidence hash selects the hold |
| `g4_decision` | `{token_id}` (decision `approve`) | required when the USD equivalent exceeds `G4_LIMIT_USD`; the release agent's `submit_payment_instruction` is approved only with it. **(new) G4 re-open on fee-quote expiry**: below |
| `refusal_issuance_recorded` | `{issued_at, bank_ref}` or `{cannot_issue: true}` | only in `REFUSED` (else 409 `NOT_AWAITING_ISSUANCE`); `REFUSED → SEALED` |
| `manual_handoff_attested` **(new)** | `{}` | evidence, not approval: allowed only when the refusal went to the manual export (else 409 `NO_MANUAL_HANDOFF`); records `refusal_submitted` with `stage: manual_handoff_attested`; changes no state, opens no gate |
| `payment_manually_released` **(new; changed)** | `{}` or `{instruction_id}` (a GUID; any other field: 422 `VALIDATION`) | **producer: the workbench manual-release route** (§4.3), after the hub released the instruction, sending the hub's `instruction_id`. The workflow does not trust the caller: it re-reads `sim-payment-hub` (`Svc.Workflow`) and accepts only when the hub shows a released instruction of this presentation (else 409 `NOT_RELEASED`) and, when `instruction_id` is sent, that very instruction is among them (else 409 `INSTRUCTION_NOT_RELEASED`); hub unreachable: 503 `PAYMENT_STATE_UNAVAILABLE`. A case in `manual_payment` then reaches `RELEASED` and is sealed |

Answers **(new)**: 202 accepted; **200 `duplicate`** for a token already accepted (the orchestrator drops it) or a replayed nonce; 404 `UNKNOWN_EVENT`, `TOKEN_UNKNOWN`; 409 `GATE_NOT_OPEN`, `LEDGER_MISMATCH` (ledger row and signed claims disagree; nothing is spent), **`CASE_CLOSED` for every event once the case is `SEALED`**; 422 `TOKEN_DOES_NOT_FIT_GATE`, `DECISION_MISMATCH`, `VALIDATION`; verification failures of §7.4 keep their 403 reason codes. Decision words (what a token's `decision` may be): G1 `approve` or `refuse`; G2 `approve` or `refer_to_HSA`; HSA `endorsed` or `rejected`; G3 `release`; G4 `approve`.

**Event data on the wire (new: an earlier revision).** The adapter raises each event with `client.raise_event(instance_id, name, payload)` where `payload` is the dict of the table above (always an object; `{}` for the events without a body). `azure-functions-durable` 1.7.0 JSON-encodes that value (`DurableOrchestrationClient.raise_event`) and then posts it with aiohttp `json=`, which encodes it a second time, so the **Python orchestrator receives a JSON string, not a dict**. The orchestration normalises every event in one place (`EventHub.wait_any` and `wait_event` call `decode_event_data`): a dict is kept, a string (also a doubly encoded one, at most two decodes) is parsed, `None` or `""` is `{}`, anything else is invalid. An unreadable payload is logged (event name and Python type only, never the content) and **never read as a decision**: the five gate events and the issuance record need their fields (`token_id`; G2 `outcome`; HSA `ruling`; `issued_at` and `bank_ref` or `cannot_issue`) and otherwise park the case in `MANUAL_QUEUE` with `EVENT_PAYLOAD_INVALID` while the gate stays open (fail closed; the same decision sent again is accepted, see the troubleshooting runbook). The sender cannot avoid the double encoding (the library encodes whatever it is given), so the receiving side is the fix; the test simulator delivers event data as a string for the same reason.

Other HTTP operations: `POST /api/presentations` (start; **(changed, 2026-11-27)** no daily ceiling: the former refusal at `MAX_PRESENTATIONS_PER_DAY` with HTTP 429 `DAILY_CEILING` was removed at the product owner's request, §19 row 83; creates the presentation, `RECEIVED`, the five `wf.clock` rows, the first event and journal entry in one transaction; instance ID = `presentation_ref`), `GET /api/presentations/{ref}/status`, `POST /api/presentations/{ref}/findings/{findingId}/decision` (writes `wf.finding_decision` **(new)** with the examiner `oid` from the forwarded token), `POST /api/screening/list-changed` (re-screens open presentations, `moment = list_change`; raises `list_changed` on each), **`POST /api/presentations/{ref}/manual-resume` (new, §6.2b)**.

**G4 re-open on fee-quote expiry (new).** The G4 token's `exp` is bounded by the fee quote it signs over (§7.1). The workflow obtains the quote itself (`POST /tf/fee-quotes` as `Svc.Workflow`; unavailable: G4 fails closed with `FEE_QUOTE_UNAVAILABLE`). A Durable timer `g4_quote` fires at the quote deadline; if G4 is still unsigned, activity `reopen_g4` fetches a fresh quote, cancels the old gate (a token signed on it can no longer be accepted), opens a **new gate instance** (`reopen: {reopened, reason: fee_quote_expired, previous_gate_id, reopen_no}`) and sends `SecondApprover` a `gate_reopened` notice. If the token was accepted just before the timer, nothing is re-opened. At most **`TF_G4_MAX_REOPENS`** re-opens (**changed: an earlier revision**: a setting, default 3, range 0 to 10, §14; the `reopen_g4` activity reads it and answers `limit` before touching a gate); then `MANUAL_QUEUE` with `G4_QUOTE_EXPIRED_REOPEN_LIMIT` (a failed re-open: `G4_REOPEN_FAILED:<code>`). A manual resume of that case re-opens G4 once more with a fresh quote (`reason: manual_resume`), not counted against the limit (§6.2b). A live gate is never re-opened (`G4_NOT_EXPIRED`, 60 s skew allowed).

**Approved case at `CLEARED` (new).** When every applicable approval is present and no hold is open, the workflow calls `sim-trade-finance` `POST /tf/approved-cases` with exactly `{presentation_ref, credit_ref, amount, currency, settlement_ref}` (`settlement_ref` = `STL-{presentation_ref}`). The simulator re-validates the gate tokens in `apr.approval_token`, derives beneficiary, FX amount, the G4 requirement and instructions itself, and writes `tfs.approved_case` (**the only writer**). 201 created, 200 for an identical duplicate; 403, 404, 409 or 422 send the case to `MANUAL_QUEUE` as `APPROVED_CASE_NOT_RECORDED:<code>` and it does not reach `CLEARED`. `sim-payment-hub` and the release tool read the record (§10.3).

**Seal (new).** Sealing writes `evidence/{ref}/decision-record-{sha16}.json`, stores its hash in `wf.decision_record`, records `sealed`, then deletes the presentation's Foundry conversations (messages are not fetched at seal). The failed-intake signed export is the refusal package plus the G1 token.

### 6.2a Agent step retries (new, D-GS3)

A Foundry `429` on an agent step drops the conversation (best-effort delete, marked deleted), honours `retry-after` (else exponential from 5 s, at most 60 s per wait and 120 s in total) and retries the **whole step with a fresh conversation**, at most three times; then the step fails (`agent_step_failed` with the retry count, the Foundry error code and message and any `retry-after`) and the usual retry policy and `MANUAL_QUEUE` apply. Transport errors (intermittent TLS `SSLError`, connection reset) on REST calls are retried at 2, 4, 8 and 16 s, and a `POST` only when the error occurred before the request was sent; the agent send retries 429, 502, 503 and 504 up to five attempts. TLS verification is never relaxed. Capacity behind these retries: 500K TPM on `gpt-51-general` (750K in the `demo` environment, DEV-007) and 250K TPM on `gpt-51-exam` (architecture §12.5; DEV-006; deployment names in the azd output `FOUNDRY_MODEL_DEPLOYMENTS`, DEV-094; GPT-5.1 again since 2026-11-28 after the GPT-6-sol trial was rolled back, DEV-095). **(new)** The wall-clock 429 budget of one agent step is `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S` = **600 s** in the IaC (code default 180, range 30 to 900); it starts at the step's first 429 and also counts the 32 to 187 s for which the Foundry Agent Service holds a 429 before returning it.

### 6.2b Manual-queue resume (new)

`POST /api/presentations/{ref}/manual-resume` on `workflow`: app token `Svc.Workbench` plus the forwarded user token (§4.2) of **`HeadTradeOps` or `ExamTeamLead`**, `auth_time` at most 300 s old. Body `{area?, note?}` (no other field): `area` names one failure as the queue shows it (for example `intake`, `extraction`, `case_facts` or an agent step's area; an area mapped to an agent checks that agent's kill switch); `note` is 1 to 200 characters and refused with `RESTRICTED_CONTENT` when it carries restricted wording. Without `area` every recorded failure is considered. One case per request, never a bulk action.

| Answer | When |
|---|---|
| 202 `{status: accepted, event: manual_resume, resume_no, remaining}` | the request is journaled with the person's `oid` (`manual_queue_entered`, `stage: resume_requested`, `area`, `resume_no`, optional `note`) and the `manual_resume` event is raised to the orchestrator |
| 401 `MISSING_USER_ASSERTION`; 403 | no forwarded user; wrong role or stale `auth_time` (route registry); `IDENTITY_INCOMPLETE` (no usable `oid`) |
| 404 `NOT_FOUND` | unknown case |
| 409 `CASE_CLOSED`, `NOT_IN_MANUAL_QUEUE`, `CASE_STOPPED` | the case is sealed, not in the manual queue, or stopped |
| 409 `AGENT_STOPPED` | kill-switch layer 1 is set for the agent of the named area (§8) |
| 409 `MANUAL_RESUME_LIMIT` | `TF_MANUAL_RESUME_MAX` requests were already made for this presentation (default 3, range 1 to 10, §14); counted and written in one transaction |
| 422 `VALIDATION`, `RESTRICTED_CONTENT` | malformed body or note |

The orchestrator then runs **only what failed**, from the case's own state: an agent step gets a **new step ID** (numbered from 51, for example `STEP-EXM-51`, so a fresh conversation); extraction and the case facts are retried where the flow parked; a gate is opened again only when the failure was that it could not be opened (an open or decided gate is never opened twice); a G4 that hit `TF_G4_MAX_REOPENS` is re-opened with a fresh quote (`reason: manual_resume`); a failed seal or refusal handoff is retried; a failed release is retried only after the payment hub shows that nothing was released; an `intake` resume clears the intake overlay and keeps waiting for `intake_complete`. **Not retried** (journaled `resume_refused`, `NOT_RESUMABLE`): a refused signature, a payment the hub refused, a refusal package that was rejected or blocked. The step re-checks the kill switch itself. Each outcome is journaled (§16) and the overlay is taken off before the step runs again (a second failure puts it back with its own entry). A Murabaha case whose Sharia step is `manual` or `pending` is never treated as ready for release.

### 6.2c Extraction output rule and post-check (new, DEV-079)

**Output rule.** In the extraction agent's output, each document's `extraction_result_id` is **non-null if and only if** `processing_status` is `"saved"`. The output schema (`Demo/src/workflow/runtime/schemas/tf-extraction.output.schema.json`) still accepts `null` with `"saved"`, so the workflow enforces the rule itself; stating it in the schema or the agent instructions is an open agent-owner follow-up.

**Post-check (`run_post_checks`, extraction).** The workflow never assumes a document is saved:

| Failed check | When |
|---|---|
| `NOT_SAVED` | the agent reports `processing_status: "saved"` with a null `extraction_result_id`; no request is sent |
| `INVALID_ID` | `GET .../extraction-saved` answers 422 (`BAD_ID` or `BAD_REQUEST`, §4.3); the service `detail` is kept in the failure |
| `FIELD_RULES_REFUSED` | `GET .../field-rules` answers 422 |

A failed check gives a proposal with `checks_passed` false, and the extraction phase sends the case to the manual queue **once** as `POST_CHECKS_FAILED` with the failed codes in the proposal's `post_checks_json`. Before an earlier revision the 422 escaped the step, Durable retried the activity three times on the same conversation (the same output, so the same 422) and the case reached the manual queue as `AGENT_STEP_FAILED`.

### 6.3 Clocks

All instants come from data through `common.calendar` (place of presentation, default Dubai `Asia/Dubai`, Saturday and Sunday weekend, `dir.holiday_calendar`). Day 0 = presentation day. Escalations 09:00 local on banking days 2, 3 and 4; `issue_by` 17:00 local on day 5; `handoff_target_by` = `issue_by` − 4 h; freeze clock 24 h and EOCN clock 5 working days from a potential match, never paused. On start the orchestrator fires every instant already in the past (event `caught_up: true`) and then chains durable timers of at most 5 days. **(new)** The intake wait (§6.1) does not pause any clock; it only adds the internal `intake_deadline` instant.

### 6.4 Role projections and the neutral status

The workbench builds every response from a projection chosen by role, in the API data layer. The `RelationshipManager` projection exposes only:

| Internal state or overlay | Neutral status shown to RM |
|---|---|
| `RECEIVED`, `EXTRACTED`, `UNDER_EXAMINATION`, `AWAITING_DECISIONS`, `AWAITING_HSA_RULING`, `CLEARED`, any `HOLD`, `STOPPED` or `MANUAL_QUEUE` overlay | `In review` |
| `RELEASED` | `Settled` |
| `REFUSED` | `Discrepancies notified` |
| `CLOSED_NO_RELEASE`, `SEALED` | `Closed` |

No gate name, hold, screening, AML, finding term or count reaches the RM in any response, error, count, notice or email; the multilingual term list lives in `common`.

**RM tipping-off control as built (new).** The RM projection is exactly `{presentation_ref, status}` in the list, the detail, notices and errors (overlays read `In review`). The RM holds no console route (§4.3) and is **never an email recipient**. The deterministic case-state projection used by the supervisor tool carries no names, holds, screening or alert state. the implementation run a route-wide multilingual tipping-off sweep over every RM-reachable answer.

## 7. Approval service and approval tokens

### 7.1 Token format

Compact JWS, header `{"alg":"ES256","typ":"JWT","kid":"<Key Vault key id with version>"}`, signed through Key Vault `keys/sign` (key `tf-approval-signing`, EC P-256, software-protected). Claims as Details §6: `v`, `jti`, `gate` (`G1 | G2 | G3 | G4 | HSA`), `aud` (`workflow | notice | hold-release | payment`), `presentation_ref`, `decision`, `evidence_hash`, `approver_upn`, `approver_oid`, `role`, `nonce`, `kid`, `iat`, `exp`, `auth_time`.

| Gate and decision | `aud` | `evidence_hash` covers | Acting verifier |
|---|---|---|---|
| G1 compliant sign-off | `workflow` | presentation digest (documents and accepted findings) | `workflow` |
| G1 refusal | `notice` | refusal package digest | `sim-trade-finance` refusal intake |
| G2 approve or refer | `workflow` | board memo digest | `workflow`; evidence for `sim-payment-hub` (Murabaha) |
| HSA ruling | `workflow` | ruling record digest including `hsa_reference` | `workflow` |
| G3 release | `hold-release` | hold record digest | `sim-core-banking` |
| G4 approve | `payment` | payment-instruction hash and fee-quote ID; `exp` ≤ fee-quote expiry | `sim-payment-hub` |

### 7.2 Signing (`POST /approvals/sign`)

Body: `{presentation_ref, gate, decision, gate_id}`. Identity, role and `auth_time` come only from the forwarded user token (§4.2). The service refuses (**403** with a reason code) when: the token is app-only; `auth_time` is older than 300 s (`STALE_AUTH`); the role does not match the gate; the gate is not open; SoD fails (`SELF_APPROVAL`, `PRIOR_SIGNER`, `SAME_PERSON_G2_G3`, §18). On success it writes `apr.approval_token` (append-only) and `apr.signer_history`, then returns `{token_id}`; the workbench raises the workflow event with that ID. **(new)** Token lifetime `TF_APPROVAL_TOKEN_TTL_SECONDS` = 1800 s (set in Bicep, equal to the code default); G4 tokens additionally expire no later than their fee quote. A gate cancelled by a G4 re-open (§6.2) refuses further signatures, and its tokens no longer fit any open gate.

### 7.3 Key access and `kid` ([ADR-005](../adr/ADR-005-approval-token-trust-model.md))

* Signer: only `id-approval-service` holds `Key Vault Crypto User` on the key resource (`keys/sign/action`).
* Verifiers (`id-workflow`, `id-sim-payment-hub`, `id-sim-core-banking`, `id-sim-trade-finance`): custom role `tf-key-public-reader` (`Microsoft.KeyVault/vaults/keys/read` data action only) on the key. They fetch the public JWK by `kid` and cache it per `kid` for the process lifetime. An unknown `kid` triggers one Key Vault read; a `kid` not under `tf-approval-signing` is refused.
* Rotation: a new key version; tokens signed with the previous version stay verifiable until their `exp`.

### 7.4 Verification by the acting system (independent second check)

The acting system verifies, in this order: signature with the cached public key; `aud` equals its own audience; `exp`; `presentation_ref`; `role` against the gate; `evidence_hash` against its own recomputation; **SoD from the signer set it rebuilds itself** from every verified token of the presentation in `apr.approval_token` (never from `apr.signer_history` alone); then it inserts `nonce` into its own `used_nonce` table in the same transaction as the action. A replayed nonce is refused (`NONCE_USED`). Tokens of other gates of the same presentation are verified for signature, gate, role and presentation only (they are evidence, not the authorisation of this action).

Nonce stores: `wf.used_nonce` **(new)**, `cbs.used_nonce`, `pay.used_nonce`, `tfs.used_nonce` **(new)**.

### 7.5 Refusal intake acknowledgement: a digest, not a signature (new; deviation label "Refusal acknowledgement is a digest")

`POST /tf/refusal-packages` verifies the G1 refusal token (`aud notice`, SoD from the rebuilt signer set, `finding_editor_oids`) and answers with an acknowledgement whose proof is **`ack_sha256`**: SHA-256 over the package ID, `presentation_ref`, the package body digest, the G1 `token_id` and the acknowledgement instant, stored in `tfs.refusal_ack`. It is **not a cryptographic signature**. Reason: the bank-systems tier holds only `keys/read` on `tf-approval-signing` (§7.3) and no signing key of its own; giving a simulated system a signing key would widen the ADR-005 trust model. The signed object is the G1 token, which is bound to the package digest; the acknowledgement references it. Whether the demo needs a distinct signed acknowledgement (and with which key) is an open decision ([deviations.md](deviations.md), honesty labels; architecture §13 Q17). A refusal intake failure sends the case to the manual export path (`manual_handoff_attested`, §6.2).

## 8. Kill switch ([ADR-002](../adr/ADR-002-kill-switch-writer.md))

| Item | Contract |
|---|---|
| Layers | Layer 1: `tf.agent_switch` row checked by `workflow` before every agent step (stopped → next step goes to `MANUAL_QUEUE`). Layer 2: APIM named value `tf-ks-<agent>`; any value other than exactly `running` returns 403 at APIM. Layer 3 (identity disable): **not implemented** (deviation 8). |
| Agents | `extraction`, `examination`, `sharia`, `screening`, `release`, `supervisor` (one switch per agent covers all of that agent's MCP servers) |
| Single writer | `workflow` (`id-workflow`) through custom role `tf-killswitch-writer` (`Microsoft.ApiManagement/service/namedValues/read` and `/write`) assigned at each of the six `tf-ks-*` named-value scopes. `workbench` holds **no** APIM role. |
| Creation **(changed, two-step arming; accepted an earlier revision, IaC DEV-118)** | APIM refuses a policy that references a named value which does not exist, and `tf-ks-*` must never be in Bicep. Provisioning is therefore two-step. **Step 1 (Bicep):** while `apimKillSwitchReady` = `false` (azd `APIM_KILLSWITCH_READY`, computed by `preprovision`: true only if the APIM of this group exists **and** all six `tf-ks-*` exist), every MCP API gets a **fail-closed bootstrap policy that answers 503 without calling the backend**; azd `APIM_POLICY_MODE` = `bootstrap`. **Step 2 (`postprovision`):** (5) `GET` each `tf-ks-<agent>`, create it **only if absent** with `running` (`secret: false`) and poll every 5 s up to 90 s; an existing `stopped` is never touched; (6) assign `tf-killswitch-writer` to `id-workflow` at each named-value scope; (7) deploy `infra/modules/apim/apim-mcp-policies.bicep` with `armed=true` (the generated pack policies) and verify `validate-azure-ad-token` on every MCP API; (8) only then set `APIM_KILLSWITCH_READY=true` and `APIM_POLICY_MODE=generated`. Later provisions deploy the generated policies directly from Bicep. Agent tests run after `postprovision`; `predeploy` refuses to ship images and code unless `APIM_POLICY_MODE` = `generated` and `OPS_RUNNER_EXISTS` = `true`. `postdown` resets `APIM_KILLSWITCH_READY=false`. Bicep never declares `tf-ks-*`, so `azd provision` never re-arms |
| Teardown guard **(new, IaC DEV-120; extended an earlier revision)** | The `predown` hook is a **guard and snapshot** on the Azure side: it checks the deployment principal (interactive MFA operator, or the certificate service principal with `DEMO_AUTH_MODE=Spn`, [ADR-007](../adr/ADR-007-deployment-identity.md)), the sandbox subscription and the group, and records `APIM_NAME`, `KEY_VAULT_URI`, `FOUNDRY_ACCOUNT_NAME` and `CAE_INFRASTRUCTURE_RG` for `postdown`. It changes no ARM resource and does not touch the evidence immutability policy (PR-08). Since an earlier walking-skeleton run (DEV-032) it also **deletes every demo Foundry agent** (data plane, §9.1) before `azd down` purges the account; a failure is a warning, never a stop (`-SkipAgentDelete` skips it). The kill-switch values go with APIM |
| Stop and re-arm | Workbench `POST /api/agents/{agent}/stop` or `/rearm` forwards the user token; `workflow` validates role, `auth_time` ≤ 300 s and `oid` itself, then writes both layers and the journal. Stop: `ModelOwner` or `HeadTradeOps`. Re-arm: `HeadTradeOps` only. Effect from the next step of every open presentation; clocks and holds continue. |
| Write order and confirmation **(changed)** | An APIM named-value `PUT` returns **202** and completes asynchronously; a `GET` straight after can still return the old value (G0 D22). **Stop:** (1) `tf.agent_switch` = `stopped` (immediate effect on the next step); (2) `PUT` `tf-ks-<agent>` = `stopped`; (3) `GET` every 5 s until the value is `stopped`, at most 90 s; (4) journal `agent_stopped` with `confirmed: true`. **Re-arm:** (1) `PUT` `tf-ks-<agent>` = `running`; (2) poll the same way until `running`; (3) `tf.agent_switch` = `running`; (4) journal `agent_rearmed` with `confirmed: true`. On timeout the route returns **504** with reason `KS_UNCONFIRMED`, journals the attempt with `confirmed: false` and leaves layer 1 as written (a stop stays effective through layer 1; a re-arm leaves the agent stopped). The kill-switch tooling and the check follow the same poll rule. **(new, D-B3)** Stop and re-arm belong to no presentation, so they are journaled in their own hash chain under `presentation_ref` = `SYS-KILLSWITCH`. |

## 9. Tools: 21 tools on 8 MCP servers

Contracts are the pack's `tools/tool-catalogue.json` and OpenAPI documents, generated by the build into **`Demo/src/agents/build/out/openapi/*.openapi.json` (changed, DEV-121; the build output, not `Demo/src/agents/tools/`)**, kept byte-exact (`eol=lf`, hashed in `manifest.json`). The generated documents carry the placeholder origin `https://mcp-adapters.invalid`; Bicep replaces it with the external URL of `ca-mcp-adapters`. APIM holds, per server, a REST API `mcp-tf-<server>-rest` (`openapi+json`, `subscriptionRequired` false, service URL `<adapters>/<server>`) and an MCP API `mcp-tf-<server>` (`type: mcp`, API version `2025-09-01-preview`) exposing the server's tools; one policy per MCP API.

| MCP server | Agent (one `tf-ks-*`) | Tools | Backend that owns the logic |
|---|---|---|---|
| `mcp-tf-extraction` | extraction | `get_presentation_documents`, `get_layout_result`, `save_extraction_result` | `docs-service` |
| `mcp-tf-examination` | examination | `get_credit_terms`, `get_extracted_fields`, `search_rulebook`, `check_citations` | `sim-trade-finance`, `docs-service`, adapters rulebook module, adapters citation checker |
| `mcp-tf-sharia` | sharia | `get_transaction_events`, `get_contract_terms`, `check_murabaha_sequence`, `search_sharia_corpus`, `get_goods_classification` | `sim-trade-finance` (2), adapters sequence rules, adapters rulebook module, `sim-screening` |
| `mcp-tf-screening` | screening | `read_reference_data`, `classify_goods`, `submit_screening` | `sim-screening` |
| `mcp-tf-screening-actions` | screening | `place_hold`, `raise_aml_alert` | `sim-core-banking` (`require_approval: always`) |
| `mcp-tf-release` | release | `get_approved_case`, `get_sharia_fees` | `sim-trade-finance` |
| `mcp-tf-release-actions` | release | `submit_payment_instruction` | `sim-payment-hub` (`require_approval: always`) |
| `mcp-tf-supervisor` | supervisor | `get_case_state` | adapters case-state module |

Adapter rules:

* Every tool is `POST /mcp-tf-<server>/{operationId}` with a JSON body; schemas avoid `anyOf`, `allOf`, `oneOf`.
* The adapter accepts `x-tf-agent` and `x-tf-agent-oid` only from a `Svc.Apim` caller and refuses (403) when `x-tf-agent` is not the agent that owns the server.
* The adapter reads the **step lease** (`tf.step_lease`, keyed by `presentation_ref` and agent, written by the workflow before the step) and refuses a call whose `presentation_ref` has no active lease for that agent (`NO_LEASE`). The runner, not the model, sets caller identity and presentation.
* Answer within 90 s or return `{"status":"pending"}` (MCP non-streaming limit 100 s).
* Tool results carry document text as delimited data (`tf-untrusted-content`), never as instructions.
* Action tools (`place_hold`, `raise_aml_alert`, `submit_payment_instruction`) run only after the workflow's deny-by-default `approval_policies` approve the MCP approval request in the agent run.

Foundry project connections **(new)**:

* One connection per MCP server, created by the scripts in the agent's own project: category remote MCP tool, target = APIM MCP endpoint of the server, auth `ProjectManagedIdentity`, audience `api://tf-agent-tools-demo`.
* **Connection names are unique per Foundry account, not per project** (G0 D18: a second project cannot create or update a connection that another project created). Name = **`conn-<agent>-<server>`**, for example `conn-extraction-mcp-tf-extraction`, `conn-screening-mcp-tf-screening-actions`. The negative test creates its throwaway connection to `mcp-tf-extraction` in `proj-tf-examination` as `conn-examination-mcp-tf-extraction` and removes it afterwards.
* A tool call refused by APIM reaches `workflow` as a Foundry `400` ("A user error occurred while executing a tool call") or `424`, never as 401 or 403 (G0 D23). `workflow` records `agent_step_failed` with the Foundry run ID and never classifies the cause from that status; operators and tests read the cause from `ApiManagementGatewayLogs` (§13).

### 9.1 Agent lifecycle and the Foundry agent identity (new, DEV-032)

* **Create.** `postdeploy` runs `Demo/scripts/agents/Deploy-Agents.ps1`: one agent `tf-<agent>` per project, its connections (above), selected by azd `DEMO_AGENTS` (default `all`; the skeleton uses `extraction` and its own `skeleton-*` agent). The operator or the deployment service principal needs **Foundry User** on the account. Agent versions are not pinned unless `TF_AGENT_VERSION_<AGENT>` is set (optional; unset = latest, and the proposal records the version used).
* **Stale agents.** Foundry gives each agent an Entra agent identity (§3). A Foundry account re-created under the same deterministic name after `azd down --purge` returned the **old** agents whose agent identity was gone, and every call failed with 403 `AgentIdentityDisabled`. Therefore `Deploy-Agents` checks each stored agent's `instance_identity.principal_id` against Graph and **deletes and re-creates** an agent whose identity is missing or disabled; a smoke call that still gets `AgentIdentityDisabled` triggers one more re-creation.
* **Delete.** The `predown` hook deletes every demo agent (`tf-*` and `skeleton-*`, all versions) in every project **before** the account is purged, through `Deploy-Agents.ps1 -DeleteAll`, and records the result in `.azure/<env>/agents-deleted.json`. Foundry removes the agent's identity with the agent.
* **Residue is reported, never deleted by the scripts.** Foundry-created agent-identity blueprints, blueprint principals and agent identities that remain (for example after an aborted run) are discovered read-only by `verify-teardown`, reported as `warn` with their object IDs and app IDs, and listed as **`adminSteps`**: a Global Administrator or Agent ID Administrator deletes them (portal, or `az rest --method DELETE` then the `deletedItems` purge). The deployment service principal gets 403 on them and holds no extra Graph permission for it (project decision; [cost-and-teardown §6](cost-and-teardown.md) item 6b).

## 10. Data ownership

### 10.1 Schemas

One Azure SQL serverless database `sqldb-tfdemo`, Entra-only, **`publicNetworkAccess` Disabled, reachable only through its private endpoint (changed)**. Schema owners and tables as Details §4, plus the additions below. Each service connects as its own contained user (named after its user-assigned identity) with `SELECT, INSERT, UPDATE, DELETE` on its own schema(s) only, plus the reads in §10.3. **(changed, decision) Exception: `id-workbench` owns no schema and holds no SQL write at all**: `SELECT` on the objects of §10.3 only, and `DENY INSERT, UPDATE, DELETE` on schemas `dir`, `wf`, `tf`, `doc` and `apr` (a DENY wins over any grant, including on a table a later phase adds); every change it makes goes through the owning service's API. **Users are created by the `ops-runner` job (mode `sql-users`, §20) by SID, `TYPE = E` (changed, D-S5: `CREATE USER [<identity name>] WITH SID = 0x<client ID bytes as hex>, TYPE = E` inside `EXEC(N'…')`, guarded by `DATABASE_PRINCIPAL_ID`, re-created if the SID changed; the earlier `CAST(… AS uniqueidentifier)` form is withdrawn)**, so the server needs no Graph lookup or Directory Readers role; the job's identity is the only SQL administrator. Schema DDL is applied by the job (mode `schema`) from `Demo/data/schema/**` baked into its image: every `NNN_*.sql` in name order, then `ext/<phase>/*.sql` in phase order; schema and seed files are checked out `eol=lf` so their recorded SHA-256 is stable.

| Schema | Owner (writer) | SQL user | Additions in this file |
|---|---|---|---|
| `tf` | workflow runtime | `id-workflow-<env>` | none |
| `wf` | workflow | `id-workflow-<env>` | `wf.used_nonce`, `wf.finding_decision`; views `wf.v_case_state` (with `fields_locked`), `wf.v_case_findings` and the eleven read views of §10.3 (`ext/p07/001` to `003`). The base table `wf.decision_record` holds the seal hash |
| `doc` | docs-service | `id-docs-service-<env>` | `ext/p06/001` extraction support |
| `tfs` | sim-trade-finance | `id-sim-trade-finance-<env>` | `tfs.used_nonce` (`ext/p05`). Base tables used as built: `tfs.refusal_ack` holds the acknowledgement digest (§7.5); `tfs.approved_case` is written only through `POST /tf/approved-cases` |
| `cbs`, `aml` | sim-core-banking | `id-sim-core-banking-<env>` | none |
| `scr` | sim-screening | `id-sim-screening-<env>` | none |
| `pay` | sim-payment-hub | `id-sim-payment-hub-<env>` | none |
| `apr` | approval-service | `id-approval-service-<env>` | view `apr.v_gate_status`; view **`apr.v_token_public`**: `token_id, gate_id, presentation_ref, gate, aud, decision, approver_oid, approver_upn, role, signed_at`, without `token_jws`, nonce, `kid` or evidence hash |
| `dir` | **no application owner (changed)**: written by the `ops-runner` job as SQL administrator (`schema` mode applies `ext/p09/001` workbench defaults `WORKBENCH_LIST_LIMIT`, `NOTICE_FEED_LIMIT` insert-if-absent; `seed` mode writes the reference data and the simulator switches, `sync-user-directory` writes `dir.user_directory`); no app user writes to `dir` (**changed, 2026-11-27:** `id-workflow`'s `SELECT, INSERT, UPDATE` on `dir.daily_counter` is gone with the table, §19 row 83) | none (every app user reads only; the workbench is denied writes) | `ext/p09/001` (applied by the job, not by the workbench) |

**Simulator switches are written by the seed only (new).** The switches the simulators read from `dir.app_setting` (screening engine availability, trade-finance refusal faults, fee-quote lifetime: five `SIM_*` keys) are set to their defaults, together with `DEMO_RUN_DATE` and `DEMO_SEEDED_AT`, by the `ops-runner` `seed` mode (`updated_by = 'seed'`). Scenarios change them only through the seed operations `set-switch` (whitelisted keys, validated values) and `restore-switches`; `reset` restores them. No workbench route writes a switch (an earlier proposal of workbench-writable switches is not current), **and since an earlier revision no workbench grant can either (`DENY INSERT, UPDATE, DELETE ON SCHEMA::dir`)**.

`mcp-adapters` owns no schema and writes nothing to SQL; every write it makes goes through a service API.

**SQL client (new).** Every app, the Function app and the job connect with `pyodbc` and the Microsoft ODBC Driver 18, passing an Entra access token for `https://database.windows.net/.default` from `DefaultAzureCredential` (user-assigned identity, `AZURE_CLIENT_ID`) through `SQL_COPT_SS_ACCESS_TOKEN`, with `Encrypt=yes`. `python-tds` is not used (G0 D20: it needs `pyOpenSSL`). Images that talk to SQL install ODBC Driver 18. **(changed, decisions)** Every image that installs it (the eight service images and the `ops-runner` image) verifies the Microsoft package-signing key against a pinned SHA-256 (`ARG MS_PKG_SIGNER_SHA256`, checked with `sha256sum -c` before `gpg --dearmor`) and installs the exact version `msodbcsql18=18.7.1.1-1` (`ARG MSODBCSQL18_VERSION`); `unixodbc` stays unpinned (Debian security updates would break an exact pin; the base image digest and the signed Debian index bound it). `Test-Hooks.ps1` enforces one key hash and one version across all images. Ledger append-only tables work on the serverless database (PR-08).

### 10.2 Blob storage (account `stcs22demo<env><tok>`, private; data and Functions host) **(changed)**

The account has `publicNetworkAccess` Disabled and blob, queue and table private endpoints. **Every container is created as an ARM resource in Bicep**; blobs are written and read only by in-VNet identities (the apps, the Function app and the `ops-runner` job). The operator machine never reads or writes a blob.

| Container | Writer | Readers | Notes |
|---|---|---|---|
| `scenario-packs` | **`ops-runner` (`blob-put`, `seed`) (changed: was operator)** | **`docs-service` (read-only, register-from-pack intake path) (new)**, `ops-runner` | generated PDFs ready for intake; the trade operations officer still registers each presentation through the workbench (intake is never bypassed) |
| `docs` | `docs-service` | `docs-service` | originals named by SHA-256 |
| `layout` | `docs-service`; **`ops-runner` (seed-time cache pre-load only) (new)** | `docs-service` | Document Intelligence JSON named by source SHA-256; cache hit skips Layout |
| `evidence` | `workflow` | `workflow`, `workbench` (read) | decision records; time-based immutability **unlocked**; the immutability policy is an ARM resource, so a `predown` hook can remove it without a data-plane call |
| `exports` | `workflow` | `workbench` (read) | auditor exports, downloaded by users only through the workbench API |
| `azure-webjobs-hosts`, `azure-webjobs-secrets`, `app-package-workflow` **(new)** | Functions host and One Deploy (`id-workflow`) | Functions host | host leases, host key store (keys are never used as credentials) and the deployment package; queues and tables of the account hold Functions host data only |

Role assignments are scoped to the container (§12), never the account, except Queue and Table Data Contributor for the Functions host.

### 10.3 Cross-schema reads (all read-only, each a demo shortcut) **(changed: an earlier revision: aligned with `Demo/data/schema/templates/grants.template.sql` as built)**

The grants file (rendered into the job payload and applied by `sql-users`) is the executable authority; this table mirrors it. Every row is a labelled demo shortcut; no cross-schema **write** exists.

| Reader | Object read | Why | Demo shortcut label |
|---|---|---|---|
| `sim-payment-hub`, `sim-core-banking`, `sim-trade-finance`, `workflow` | `apr.approval_token` | rebuild the signer set and verify stored JWS independently | "Acting systems read the token ledger directly; a bank would receive the tokens with the instruction." |
| `sim-payment-hub` | `cbs.hold` (open holds by `presentation_ref`) | refuse payment while a hold is open | "Payment hub reads core-banking holds directly." |
| `sim-payment-hub` **(new)** | `tfs.approved_case`, `tfs.lc_master`, `tfs.beneficiary_record`, `tfs.fee_quote` | the instruction must rest on an approved case, its credit, the verified beneficiary and an unexpired fee quote | "Payment hub reads the trade-finance case record directly." |
| `sim-core-banking` **(new)** | `scr.screening_run`, `scr.screening_result`, `scr.goods_classification_result` | a hold or an AML alert must rest on its screening run | "Core banking reads screening results directly." |
| `mcp-adapters` (every tool) | `tf.step_lease` | refuse a tool call without an active lease for that agent and presentation | "Adapters read the workflow's step lease directly." |
| `mcp-adapters` (`get_case_state`) | views `wf.v_case_state`, `apr.v_gate_status`, **`wf.v_case_findings` (new; finding IDs, category, severity, latest decision and time; no text, evidence or identities)**, `dir.holiday_calendar`, `dir.calendar_place`; plus `docs-service` `review-status` over HTTP for the pending-review count | supervisor case summary without a Flex cold start on the tool path | "Case-state tool reads workflow and approval tables directly." |
| `mcp-adapters` (`search_rulebook`, `search_sharia_corpus`, `check_murabaha_sequence`) | `tfs.rulebook_passage` (full-text), **`tfs.murabaha_rule` (new; the sequence rules are rows)** | rulebook search without AI Search; data-driven sequence rules | "Rulebook lives in the trade-finance schema." |
| `sim-trade-finance` (approved case, refusal intake) | `apr.v_gate_status`, `cbs.hold`; `dir.calendar_place`, `dir.holiday_calendar`, `dir.fx_rate` | approved-case validation; value dates and refusal clocks | "Approved case joins approval and hold tables directly." |
| `approval-service` | `wf.finding_decision`, `wf.presentation`; `dir.user_directory`, `dir.fx_rate` | G1 maker-checker (editor ≠ approver), gate context, G4 limit | "Approval service reads finding edits directly." |
| `docs-service` **(new)** | `wf.v_case_state` (`fields_locked` only is used) | refuse field reviews after `fields_review_complete` (§6.2) | "Docs service reads the workflow's review lock directly." |
| `workflow` **(new)** | eleven **dbo-owned views in schema `wf`** over other schemas: `wf.v_credit_terms` (`tfs.lc_master`), `wf.v_extracted_field` (`doc.extracted_field`, `doc.extraction_result`, `doc.document`), `wf.v_layout_page` (`doc.layout_page`, `doc.document`), `wf.v_screening_result` (`scr.screening_run`, `scr.screening_result`), `wf.v_aml_alert` (`aml.aml_alert`), `wf.v_goods_class` (`scr.goods_classification_result`), `wf.v_murabaha_event` (`tfs.murabaha_event`, `tfs.contract`), `wf.v_murabaha_rule` (`tfs.murabaha_rule`), `wf.v_rulebook_passage` (`tfs.rulebook_passage`), `wf.v_approved_case` (`tfs.approved_case`, `tfs.beneficiary_record`), `wf.v_fee_quote` (`tfs.fee_quote`) | deterministic gate logic, post-checks and the workflow-local citation and Murabaha checks without an HTTP round trip per check. Covered by `SELECT ON SCHEMA::wf` through **ownership chaining**; `id-workflow` holds no grant on `tfs`, `doc`, `scr` or `aml` | "Workflow reads bank tables through narrow views." |
| `workbench` | `SELECT` on schemas `wf`, `tf`, `doc`; **`apr.approval_gate` and `apr.v_token_public` only, with `DENY SELECT` on `apr.approval_token` (changed)**; **`dir.app_setting`, `dir.calendar_place`, `dir.holiday_calendar`, `dir.fx_rate` only, with `DENY SELECT` on `dir.user_directory` (changed; the deny on `dir.daily_counter` went with the table on 2026-11-27)**; **`DENY SELECT` on the eleven `wf.v_*` bank views and `wf.used_nonce` (changed; applied in an earlier revision)**; `DENY INSERT, UPDATE, DELETE` on `dir`, `wf`, `tf`, `doc`, `apr` (§10.1) (replay, queue, KPI) | role projections and replay; the signed JWS, nonce and `kid` never reach the workbench | "Workbench reads case tables directly for replay." |
| every user of `tfdemo_common` | `dir.app_setting`; per service as listed above: `dir.holiday_calendar`, `dir.calendar_place`, `dir.fx_rate` | calendar, synthetic FX, limits and simulator switches | "Shared reference tables." |
| `workflow` | `dir.user_directory` (notice recipients), `dir.app_setting`, `dir.calendar_place`, `dir.holiday_calendar`, `dir.fx_rate` | notices; clocks | "Shared reference tables." |

**Ownership-chaining caveat (new; closed: an earlier revision).** Because the eleven `wf.v_*` views are owned by `dbo`, **any** principal with `SELECT ON SCHEMA::wf` can read them, and `id-workbench` holds that schema grant. The grants file now denies them explicitly: `DENY SELECT` on each of the eleven views and on `wf.used_nonce` to `id-workbench`, each behind an `OBJECT_ID` guard so the file can be re-run after every phase (`grants-deny-dev`; `test_grants_template.py` fails when a new view of `ext/p07/002` has no deny). The schema grant is kept for the tables the workbench reads. Architecture §13 Q18 is answered.

Views are created by the owning phase in its `ext/<phase>/` folder.
Where a service API exists for a write or a decision, it is always used (the approved case is written through `POST /tf/approved-cases`).

## 11. Approval gates and data in `apr`

`POST /approvals/gates` (workflow) creates `apr.approval_gate {gate_id, presentation_ref, gate, opened_at, evidence_hash, required_role, deadline}`. Signing requires an open gate whose `evidence_hash` matches. Tokens are append-only in `apr.approval_token`; `apr.signer_history` is a convenience index, never the sole SoD source for an acting system. **(changed)** `approval-service`'s own first SoD check also reads the ledger (`apr.approval_token`), not `apr.signer_history`; the index is still written but no check trusts it. **(new)** A G4 re-open (§6.2) marks the old gate cancelled and opens a new `gate_id` with a `reopen` record (`reopened`, `reason`, `previous_gate_id`, `reopen_no`); the workbench reads gates and token metadata through `apr.approval_gate` and `apr.v_token_public` only.

## 12. Managed identities and role assignments

### 12.1 Identity model (changed: user-assigned)

Every compute app, API Management and the `ops-runner` job use one **user-assigned** managed identity `id-<service>-<env>` (**11 identities; changed: an earlier revision adds `id-ops-runner`**), created before the apps. Reason: Easy Auth `allowedApplications` needs the client IDs of the callers, and some callers call each other (`workflow` and `sim-screening`), which would make a dependency cycle with system-assigned identities; pre-created identities also let ACR pull, SQL users and Key Vault roles exist before the first revision starts. The six Foundry project identities stay **system-assigned** (one per project, [ADR-001](../adr/ADR-001-per-agent-foundry-projects.md)).

**Authority (changed).** This section is the authority on identity type. Where the plan or the details file says "system-assigned identity" for a compute app (for example plan the implementation "Each app has a system-assigned identity", or the probe estate's system-assigned Function identity), **user-assigned applies**. The G0 re-run turned this from a convenience into a requirement: Easy Auth refuses every app-only caller that is not in `allowedApplications` (§5), so every caller's client ID must exist before the callee is configured. The G0 findings proven with system-assigned probe identities (Foundry role, Key Vault sign and verify, SQL by SID, ACS send, host storage roles) depend on the role and scope, not on the identity type, and carry over unchanged. Every app sets `AZURE_CLIENT_ID`, so a token request always names its identity (G0 D16: a user-assigned token request without `client_id` fails).

### 12.2 Matrix

| Identity | Role | Scope | Created by |
|---|---|---|---|
| 8 Container App identities and `id-ops-runner` | `AcrPull` | registry | Bicep |
| `id-approval-service` | `Key Vault Crypto User` | key `tf-approval-signing` | Bicep |
| `id-workflow`, `id-sim-payment-hub`, `id-sim-core-banking`, `id-sim-trade-finance` | custom `tf-key-public-reader` (data action `Microsoft.KeyVault/vaults/keys/read`) | key `tf-approval-signing` | Bicep (role definition and assignment) |
| `id-workflow` | custom `tf-killswitch-writer` (`namedValues/read`, `namedValues/write`) | each `tf-ks-*` named value | `postprovision` hook after create-if-absent |
| `id-workflow` | **Cognitive Services User** (`a97b65f3-24c7-4388-baec-2e87135dc908`) **(changed; narrowest role proven by PR-04)** | Foundry account | Bicep, by role ID |
| `id-workflow` | `Durable Task Data Contributor` | task hub | Bicep |
| `id-workflow` | `Storage Blob Data Owner` (host and deployment) **(changed, container scope; confirmed an earlier revision, G0 Q7)** | containers `azure-webjobs-hosts`, `azure-webjobs-secrets`, `app-package-workflow` of the one account (Bicep creates the containers before the app starts) | Bicep |
| `id-workflow` | `Storage Queue Data Contributor`, `Storage Table Data Contributor` **(new)** | storage account (host data only) | Bicep |
| `id-workflow` | `Storage Blob Data Contributor` | containers `evidence`, `exports` | Bicep |
| `id-workflow` | custom **`tf-acs-email-sender (cs22demo-<env>)`**: actions `Microsoft.Communication/CommunicationServices/Read`, `Microsoft.Communication/CommunicationServices/Write` **(changed; narrowest role proven by PR-07)** | ACS resource | Bicep (role definition and assignment) |
| `id-docs-service` | `Cognitive Services User` (`a97b65f3-24c7-4388-baec-2e87135dc908`) | Foundry account (Document Intelligence, Content Safety; proven by PR-03 and PR-06 with the same role) | Bicep |
| `id-docs-service` | `Storage Blob Data Contributor` | containers `docs`, `layout` | Bicep |
| `id-docs-service` | `Storage Blob Data Reader` **(new)** | container `scenario-packs` | Bicep |
| `id-ops-runner` **(new)** | `Storage Blob Data Contributor` | containers `scenario-packs`, `layout` | Bicep |
| `id-ops-runner` **(new)** | SQL Entra administrator (server property; the only SQL admin) | SQL server | Bicep |
| `id-workbench` | `Storage Blob Data Reader` | containers `evidence`, `exports` | Bicep |
| `id-apim` | none on Azure resources; holds `Svc.Apim` app role | n/a | hook |
| Foundry project identities (6) | `Tools.<Agent>` app role only | `tf-agent-tools-demo` | hook |
| all 9 compute identities | SQL contained user (§10.1), created by SID | database | `ops-runner` job, mode `sql-users` (started by `postprovision`) |
| operator **(changed: or the deployment service principal, ADR-007)** | `Durable Task Data Contributor` (dashboard); **`Foundry User` (`53ca6127-db72-4b80-b1b0-d745d6d5456d`, formerly "Azure AI User") on the Foundry account, for the agent and connection scripts (new; G0 D10: Owner alone cannot create agents)**; job start through existing Owner or Contributor rights (`Microsoft.App/jobs/start/action`); **no** Key Vault, Storage or SQL data-plane role (the data planes are private and unreachable from the operator machine; `-StoreInKeyVault` is removed, plan D18) | per resource | Bicep (`principalId`), by role ID |
| demo users | none | | |
| **deployment service principal `tf-demo-deployer-<env>` (new, [ADR-007](../adr/ADR-007-deployment-identity.md); only with `DEMO_AUTH_MODE=Spn`)** | **Owner** at **subscription** scope (`main.bicep` deploys at subscription scope, creates the group, custom role definitions and role assignments); the operator roles of the row above through `principalId` with `AZURE_PRINCIPAL_TYPE=ServicePrincipal`; **Microsoft Graph application permissions** `Application.ReadWrite.OwnedBy`, `Application.Read.All`, `AppRoleAssignment.ReadWrite.All`, `User.ReadWrite.All`, `User.DeleteRestore.All` and, since then ([ADR-007 amendment 1](../adr/ADR-007-deployment-identity.md); persona Temporary Access Pass), `UserAuthenticationMethod.ReadWrite.All`, `Policy.ReadWrite.AuthenticationMethod` and `Group.ReadWrite.All` (eight in all; optional `User-PasswordProfile.ReadWrite.All` plus the User Administrator directory role only with `-EnablePasswordReset`) | subscription; tenant (Graph) | `Demo/scripts/identity/New-DeploymentPrincipal.ps1`, once, interactively, by the user; removed by `Remove-DeploymentPrincipal.ps1` |
| any workload | **no** Microsoft Graph application permission; **no** APIM role except `id-workflow` above; **no** Key Vault secret read; **no** role on the `ops-runner` job. The Graph permissions above belong to the deployment identity, which is not a workload and runs only on the operator machine | | |
| `id-workflow` **(new; opt-in `fabricGoal3`, design only)** | **Azure Event Hubs Data Sender** (by role ID) | **hub `evh-workflow-events` only** (resource-table row 36), never the namespace | Bicep |
| Fabric workspace identity **(new; Fabric-managed Entra service principal, one per workspace)** | **Azure Event Hubs Data Receiver** (by role ID) | hubs `evh-workflow-events` and, with Goal 1, `evh-diag` only | `postprovision` hook (ARM), after the identity exists; removed with the hub; no assignment may remain after teardown |
| guard Logic App system identity **(new)** | custom `tf-fabric-suspender (cs22demo-<env>)`: `Microsoft.Fabric/capacities/read`, `…/suspend/action` **[verify]** | the Fabric capacity only | Bicep (role definition and assignment); the definition is deleted by `postdown` |
| deployment identity and operator **(new)** | Fabric capacity administrator (`administration.members`); Fabric workspace Admin (deployer) and Contributor (operator); Fabric REST calls as the deployer, no token persisted | Fabric | Bicep (capacity members), hook (workspace roles) |
| any workload, Foundry project identity or persona **(new)** | **no** Fabric workspace role, **no** Event Hubs role other than the two rows above, **no** Owner, Contributor or Data Owner on a namespace; no agent tool reaches Fabric or Event Hubs (`FORBIDDEN_TOOL_MARKERS` unchanged) | | |

**Role assignment rule (new).** Built-in roles are always referenced by **role definition ID**, never by display name, in Bicep, hooks and scripts. Display names change (G0: "Azure AI User" became "Foundry User" with the same ID, and a name lookup failed). Custom roles are referenced by the ID that Bicep outputs.

## 13. API Management named values

| Named value | Value | Set by | Secret |
|---|---|---|---|
| `tf-tenant-id` | tenant ID (`tid` check and issuer pin) | Bicep | no |
| `tf-tools-audience` | **client ID of `tf-agent-tools-demo`** (azd env `entraToolsClientId`; Bicep `toolsTokenAudience`): the v2 `aud` **(changed)** | Bicep (azd env value) | no |
| `tf-tools-audience-uri` **(new, A17, DEV-039)** | App ID URI `api://tf-agent-tools-demo` (Bicep `toolsAudienceUri`, module default; optional azd `ENTRA_TOOLS_APP_ID_URI` not yet threaded through): the v1 `aud` | Bicep, before the policies | no |
| `tf-adapters-audience` | App ID URI of `tf-platform-demo` (used as resource in `authentication-managed-identity`) | Bicep | no |
| `tf-apim-client-id` **(new)** | client ID of `id-apim`; selects the user-assigned identity in `authentication-managed-identity` (without it every backend call fails at runtime) | Bicep | no |
| `tf-agent-oid-<agent>` (6) | principal ID of project `proj-tf-<agent>` (from the `FOUNDRY_PROJECTS` output) | Bicep (project outputs) | no |
| `tf-ks-<agent>` (6) | `running` or any other value | **hook only**, create-if-absent (§8 step 2); written later only by `id-workflow` | no |

Policy per MCP server = the pack's generated policy from `Demo/src/agents/build/out/`, with `quota-by-key` kept (changed): the G0 first run accepted it at the control plane and the re-run proved it at runtime on Developer (agent A 200, agent B 403, no token 401, kill switch 403; [ADR-004](../adr/ADR-004-apim-tier-and-quota.md)). The `rate-limit-by-key` fallback is closed. **(changed)** The generated policy is no longer the pack text unmodified: the build adds `client-id="{{tf-apim-client-id}}"` to the backend authentication and, after A17, `validate-azure-ad-token` accepts the two audiences of §2 with the tenant-pinned v1 or v2 issuer and traces only `aud`, `ver` and `iss` on refusal. Rollout is two-step (§8): a 503 bootstrap policy first, the generated policy armed by `postprovision`. The APIM backend for every MCP API is the **external FQDN** of `ca-mcp-adapters` (APIM is not VNet-injected, ADR-006). APIM child resources deploy serially (`@batchSize(1)`) to avoid 409 and 412 conflicts.

Named-value writes are asynchronous (HTTP 202); every writer that needs the new value polls it (§8). **Gateway logging (new):** an `azuremonitor` logger, the service-level diagnostic `azuremonitor` (all APIs, no payload bodies, headers limited to non-credential names) and a diagnostic setting with the `GatewayLogs` category to the workspace (resource-specific table `ApiManagementGatewayLogs`). None of the three exists after an ARM create, and without them a refused tool call cannot be diagnosed (§9). **(new)** As built: logger `azuremonitor` (buffered); service diagnostic `azuremonitor` with `allErrors`, 100 % fixed sampling, verbosity `information`, client IP, no bodies, backend-request header `x-tf-agent` only; diagnostic setting `diag-to-log` with `GatewayLogs`, `Dedicated` destination.

## 14. Configuration keys (environment variables)

| Key | Used by | Meaning |
|---|---|---|
| `AZURE_CLIENT_ID` | all compute apps | client ID of the app's user-assigned identity (`DefaultAzureCredential` picks it up) |
| `TF_TENANT_ID` | all | tenant ID |
| `TF_PLATFORM_AUDIENCES`, `TF_WORKBENCH_AUDIENCES` | all validators | comma-separated `{clientId, appIdUri}` per resource (§2) |
| `TF_PLATFORM_SCOPE` | all callers | `<App ID URI of tf-platform-demo>/.default` |
| `TF_SQL_SERVER`, `TF_SQL_DATABASE` | apps with SQL | FQDN and database name |
| `TF_KV_URI`, `TF_SIGNING_KEY_NAME` | approval-service, verifiers | vault URI and `tf-approval-signing` |
| `TF_URL_<SERVICE>` | callers | base URL of each callee (`TF_URL_APPROVAL`, `TF_URL_DOCS`, `TF_URL_TF`, `TF_URL_CBS`, `TF_URL_SCR`, `TF_URL_PAY`, `TF_URL_WORKFLOW`) |
| `TF_FOUNDRY_ENDPOINT`, `TF_PROJECT_ENDPOINT_<AGENT>` | docs-service, workflow | account and project endpoints |
| `TF_APIM_NAME`, `TF_APIM_RG` | workflow | for the kill-switch writer |
| `TF_ACS_ENDPOINT`, `TF_ACS_SENDER` | workflow | email sender (`DoNotReply@<managed domain>`) |
| ~~`TF_DEMO_WARM`~~ | **removed** | no service read it. The warm-up reads the azd variable `DEMO_WARM`, which also sets the Bicep parameter `demoWarm` (`minReplicas`); see the operator-side keys below |
| `TF_G4_MAX_REOPENS` **(new)** | workflow | automatic G4 re-opens after a fee quote expires, then the manual queue (§6.2); default **3**, range **0 to 10**. Bicep `workflowG4MaxReopens` (`@minValue(0)`, `@maxValue(10)`), optional azd `TF_G4_MAX_REOPENS`. An invalid value stops the Function app at start-up (never clamped) |
| `TF_MANUAL_RESUME_MAX` **(new)** | workflow | `manual_resume` requests accepted per presentation (§6.2b); default **3**, range **1 to 10**. Bicep `workflowManualResumeMax`, optional azd `TF_MANUAL_RESUME_MAX`. Same start-up rule |
| `TF_STORAGE_ACCOUNT` **(new)** | apps with Blob access, `ops-runner` | storage account name; clients build `https://<name>.blob.core.windows.net` and resolve it through the private zone (no private IP in any setting) |
| `AzureWebJobsStorage__accountName`, `AzureWebJobsStorage__credential` (`managedidentity`), `AzureWebJobsStorage__clientId` **(changed, same account as data)** | workflow (Functions host) | identity-based host storage through the private endpoints |
| `OPS_RUNNER_JOB_NAME`, `AZURE_RESOURCE_GROUP` **(changed, DEV-102; were `OPS_RUNNER_JOB`, `OPS_RUNNER_RG`)** | `Invoke-OpsRunner` (operator side, from azd env) | job name and resource group |
| `APPLICATIONINSIGHTS_CONNECTION_STRING` | all | telemetry (an identifier, not a secret) |
| `PORT` **(new)** | every Container App | `8000` (`containerAppPort`, §1) |
| `TF_WORKBENCH_URL` **(new)** | workflow | `https://ca-workbench-<env>.<environment default domain>`, for notice deep links |
| `TF_SUBSCRIPTION_ID` **(new)** | workflow | for the ARM URL of the kill-switch writer |
| `DURABLE_TASK_SCHEDULER_CONNECTION_STRING`, `TASKHUB_NAME` **(new, DEV-106)** | workflow | DTS endpoint with `Authentication=ManagedIdentity` and the workflow client ID; task hub name |
| `TF_APPROVAL_TOKEN_TTL_SECONDS` **(new)** | approval-service | `1800` (set in Bicep; equals the code default) |
| `TF_APPROVAL_JWKS` **(new)** | approval-service, workflow | off by default (ADR-005 alternative; not set in Bicep) |
| `TF_CONSOLE_USER_SCOPE` **(new)** | the four `sim-*` | `false` in Bicep (§4.3); `true` only after the workbench forwards the user token on console calls |
| `TF_AGENT_VERSION_<AGENT>` **(new, D-B10)** | workflow | optional agent-version pin; no Bicep source (versions exist only after `postdeploy`); unset = latest |
| `TF_UPLOAD_MAX_BYTES`, `TF_CLAMAV_HOST`, `TF_CLAMAV_PORT`, `TF_LOW_CONFIDENCE_THRESHOLD`, `TF_FIELD_CATALOGUE_PATH`, `TF_CONTRACT_DIR`, `TF_TOOL_DEADLINE_SECONDS`, `TF_RULEBOOK_FULLTEXT`, `TF_WORKBENCH_STATIC_DIR`, `TF_WORKBENCH_SCOPE` **(new)** | docs-service, workbench, mcp-adapters | code defaults, not set in Bicep (20 MiB; `127.0.0.1:3310`; 0.85; 80 s tool deadline; full-text on) |
| `TF_LIVE_EVENTS_ENABLED` **(new; design only)** | workflow | publisher kill switch (§16a); default **`false`**; set `true` by Bicep only when `fabricRti` and `fabricGoal3` are `true`; `false` = no Event Hubs client is constructed and `submit()` is a no-op |
| `TF_LIVE_EVENTS_NAMESPACE`, `TF_LIVE_EVENTS_HUB` **(new)** | workflow | fully qualified namespace name (`evhns-cs22demo-<env>-<tok>.servicebus.windows.net`) and hub `evh-workflow-events`; identifiers, not secrets; **no key, SAS token or connection string exists for this path** |
| `TF_LIVE_EVENTS_ENV` **(new)** | workflow | environment label copied into the envelope `env` (at most 24 characters; for example `demo`) |
| `TF_LIVE_EVENTS_TRANSPORT` **(new)** | workflow | `AmqpOverWebsocket` (port 443, pinned, A6); `Amqp` (5671) only after the lab proves the `snet-func` egress |
| `TF_LIVE_EVENTS_QUEUE_MAX`, `TF_LIVE_EVENTS_BATCH_MAX`, `TF_LIVE_EVENTS_FLUSH_S`, `TF_LIVE_EVENTS_SEND_TIMEOUT_S`, `TF_LIVE_EVENTS_RETRY_TOTAL`, `TF_LIVE_EVENTS_BREAKER_FAILURES`, `TF_LIVE_EVENTS_BREAKER_COOLDOWN_S`, `TF_LIVE_EVENTS_MAX_BYTES` **(new)** | workflow | `1000`, `100`, `1`, `5`, `1`, `5`, `60`, `8192` (§16a sender contract); an invalid value disables the publisher with one warning line, never stops the Function app |

No key holds a secret. `Demo/.gitignore` covers `.azure/`. Every required app setting has a Bicep source; the app-by-app matrix is in the settings record.

**Operator-side azd environment keys (new)** (hooks and scripts, never app settings):

| Key | Set by | Meaning |
|---|---|---|
| `DEMO_AUTH_MODE` (`Interactive` default, `Spn`), `DEMO_DEPLOYER_CLIENT_ID`, `DEMO_DEPLOYER_CERT_THUMBPRINT` | user, `New-DeploymentPrincipal.ps1` | deployment identity ([ADR-007](../adr/ADR-007-deployment-identity.md)); no secret, the certificate stays in the user's store |
| `AZURE_PRINCIPAL_ID`, `AZURE_PRINCIPAL_TYPE` (`User` or `ServicePrincipal`) | `Sync-DemoPrincipalEnv` | the `principalId` and `principalType` Bicep parameters follow the active deployment identity |
| `APIM_KILLSWITCH_READY`, `APIM_POLICY_MODE` (`bootstrap`, `generated`) | `preprovision`, `postprovision`, `postdown` | two-step policy arming (§8) |
| `OPS_RUNNER_EXISTS` | `postprovision`; cleared by `postdown` | azd "exists" pattern for the job image |
| `CLAMAV_IMAGE_DIGEST` **(changed)** | `preprovision` (step 8); cleared by `postdown` | informational: the pinned digest of `Demo/infra/clamav-image.json` that `preprovision` imported into the estate ACR. Bicep no longer reads it: the sidecar image is `<acr>/clamav/clamav@<digest>` from that JSON file, and `postprovision` only verifies that the digest is in ACR |
| `FOUNDRY_NAME_SALT` **(new, DEV-062)** | `preprovision` (step 7) when absent; cleared by `postdown` | six characters `[a-z0-9]`; the Foundry account is `aif-cs22demo-<env>-<salt>` (resource-table row 21). Required by `main.bicepparam` (a provision without it fails at parameter compilation). Never change or clear it while the account exists: `preprovision` stops if the group holds an `aif-cs22demo-<env>-*` account with another name or with an empty salt |
| `MODEL_CAPACITY_GENERAL`, `MODEL_CAPACITY_EXAM` | operator (optional) | thousand TPM per deployment (`gpt-51-general`, `gpt-51-exam`; GPT-5.1 again since 2026-11-28, DEV-095); Bicep default **500** for general (1 to 1000, DEV-006; **750** in the `demo` environment) and **250** for exam (1 to 250). An environment that holds an explicit value keeps it until changed; set general to `250` where the `OpenAI.GlobalStandard.gpt-5.1` quota has less than 750 free |
| `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S` **(new: an earlier revision)** | operator (optional) | read by `main.bicepparam` (default `600`, range 30 to 900) and passed to the Function app setting of the same name; a change restarts the Function app |
| `TF_AGENT_STEP_MAX_CONCURRENCY`, `TF_AGENT_STEP_SLOT_WAIT_S` **(new: 2026-11-28, DEV-116)** | operator (optional) | read by `main.bicepparam` (defaults `2`, range 0 to 20 with 0 = no cap, and `180` s, range 0 to 900: the code defaults) into Bicep `workflowAgentStepMaxConcurrency` / `workflowAgentStepSlotWaitS` and the Function app settings of the same names; they are no longer left at the code defaults. The evaluation sets the cap to `4`; set them before a run, never while one is in flight (a change restarts the Function app) |
| `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` **(new: an earlier revision, DEV-094)** | operator (optional) | read by `main.bicepparam` (default `true`) into Bicep `workflowSendMaxOutputTokens` and the Function app setting of the same name (`true`/`false`); `false` = the agent calls carry no per-request `max_output_tokens` (the stream deadline and the runaway stop still apply). **Must be `true` on GPT-5.1** (its caps were measured, `DESIGN-NOTES.md` A25): the `demo` environment held `false` during the GPT-6-sol trial and returns to `true` with the GPT-5.1 fallback (2026-11-28, DEV-095); `false` only to measure a new model. A change restarts the Function app |
| `WORKFLOW_PYTHON_THREADS` **(new: an earlier revision)** | operator (optional) | read by `main.bicepparam` (default `16`, range 1 to 32) and passed to the Function app setting `PYTHON_THREADPOOL_THREAD_COUNT` (worker threads of the synchronous activities); a change restarts the Function app |
| `DEMO_AGENTS`, `DEMO_SEED_ON_DEPLOY` | operator | which agents `postdeploy` deploys (`all`); seed after deploy |
| `DEMO_WARM` **(changed)** | operator; reset to `false` by `postdown` | `true` for a demonstration window (then `azd provision`): Bicep `demoWarm` keeps one replica of the **six** `warm: true` apps (`docs-service`, `mcp-adapters` and the four `sim-*`), and `warm-up.ps1` reads it. The demo runs warm (project decisions; deviations O1). Replaces the removed app setting `TF_DEMO_WARM` |
| `TF_TLS_GROUPS` **(new, DEV-005)** | operator process environment (not azd, not an app setting) | TLS key-exchange groups offered by the operator-side Python clients (`Deploy-Agents`, the scenario runner, the skeleton Foundry tool, the `predown` agent delete); default `X25519:P-256`; `off` restores the OpenSSL defaults. Applied through `Demo/scripts/agents/tf_tls.py` and `openssl-groups.cnf` for the Python child only; no effect inside Azure or on `az` and `azd`; certificate verification unchanged (deviations O6) |
| `DEMO_DEFER_POSTDEPLOY` **(new)** | walking-skeleton harness only | `true` makes `postdeploy` return at once for the services deployed before the last one; unset by default, so `azd up` runs it as before. It defers only the project-level `postdeploy`; the S10 service hook `postdeploy` (`Pin-ServiceImages.ps1`) of each Container App always runs |
| `SERVICE_<SVC>_IMAGE_NAME` **(changed: an earlier revision, S10)** | azd after `azd deploy <svc>` (a tag), then the service hook `postdeploy` (`Pin-ServiceImages.ps1`) | `<acr>/<repo>@sha256:<digest>` once the app is pinned; the authority is the live app image (container-app.bicep keeps it on re-provision) |
| `TF_G4_MAX_REOPENS`, `TF_MANUAL_RESUME_MAX` **(new)** | operator (optional) | read by `main.bicepparam` (default `3` each) and passed to the Function app settings of the same name; ARM enforces the ranges at validation |
| `FOUNDRY_PROJECTS` (JSON map `{name, endpoint, principalId}` per agent), `FOUNDRY_MODEL_DEPLOYMENTS` (**new, DEV-094**: JSON map `general`/`exam` → `{deploymentName, model, version, sku, capacity, raiPolicyName}`; today `gpt-51-general` / `gpt-51-exam`, `gpt-5.1` `2025-11-13`, DEV-095), `FOUNDRY_ACCOUNT_NAME`, `APIM_MCP_ENDPOINTS` (server → `<gateway>/<server>/mcp`), `ID_APIM_PRINCIPAL_ID`, `ID_WORKFLOW_PRINCIPAL_ID`, `KILLSWITCH_WRITER_ROLE_ID` | Bicep outputs (DEV-102, DEV-119) | consumed by the hooks and the agent scripts; `FOUNDRY_PROJECTS` replaces the twelve `PROJECT_<AGENT>_*` outputs |
| `FABRIC_RTI`, `FABRIC_GOAL2`, `FABRIC_GOAL3`, `FABRIC_GOAL1_APIM`, `FABRIC_GOAL1_FUNCLOGS`, `FABRIC_GOAL1_BILLABLE`, `FABRIC_DIAG_AUTH` (`Keyless`, `SasRule`), `FABRIC_CAPACITY_SKU` (`F2`, `F4`) **(new; design only)** | operator | the switches of resource-table §5; **every switch defaults to `false`**; read by `main.bicepparam` and the hooks |
| `FABRIC_NAME_SALT` **(new)** | `preprovision` when absent; cleared by `postdown` | six `[a-z0-9]` characters; workspace `ws-cs22demo-<env>-<fsalt>`; never changed under a live workspace |
| `FABRIC_WORKSPACE_ID` **(new)** | `postprovision`; cleared by `postdown` | the workspace the hooks adopt; item IDs in `.azure/<env>/fabric-items.json` |
| `FABRIC_WINDOW_START`, `FABRIC_WINDOW_END` **(new)** | `Start-FabricWindow`, `Stop-FabricWindow`; cleared by `postdown` | the declared demo window (at most 24 hours); `FABRIC_WINDOW_END` is also the capacity tag `fabric-window-end` read by the guard; ledger `.azure/<env>/fabric-window-ledger.json` |

No `FABRIC_*` key holds a token, key or connection string; Fabric REST output passes through `Hide-Secrets`.

## 15. Notices

Written to `wf.notice` (in-app feed) and sent by `workflow` through ACS Email with its managed identity, sender on the Azure-managed domain. Body = case reference, gate, deadline and deep link only, after the tipping-off filter; never screening, hold, finding or party wording; approval is never possible from email. Recipients = holders of the gate's role, from `dir.user_directory.notify_address` (synchronised from each demo user's `otherMails`). The send status is recorded on the notice row. **(new)** Notice kinds include `gate_opened` and `gate_reopened` (G4 re-open, §6.2); deep links use `TF_WORKBENCH_URL`. The `RelationshipManager` is never a recipient.

## 16. Journal and workflow event names

`wf.journal` is hash-chained: `seq`, `presentation_ref`, `event_type`, `actor` (`oid` or app ID), `payload_hash`, `prev_hash`, `entry_hash`, `at`. `wf.workflow_event.event_type` values: `state_changed`, `gate_opened`, `gate_decided`, `escalation_fired`, `breach_fired` (both with `caught_up`), `agent_step_started`, `agent_step_completed`, `agent_step_failed`, `tool_approval_decided`, `hold_placed`, `hold_released`, `notice_sent`, `agent_stopped`, `agent_rearmed`, `manual_queue_entered`, `refusal_submitted`, `payment_submitted`, `sealed`. Each journal entry also carries the Foundry run ID where an agent step is involved, so replay correlates Foundry traces with the Durable instance.

**As built (new).** The event types stay within this list. There is **no finding-decision event**: replay reads `wf.finding_decision`. `gate_decided` for HSA carries `hsa_reference` and the workflow's `ruling_record_digest`; a G4 re-open is a `gate_opened` with a `reopen` detail. `manual_handoff_attested` is recorded as `refusal_submitted` with `stage: manual_handoff_attested`. `agent_step_failed` carries the Foundry error code and message, any `retry-after` and the rate-limit retry count (§6.2a). Kill-switch actions are journaled under `SYS-KILLSWITCH` (§8). `list_changed` and `payment_manually_released` are external events raised to the orchestrator (§6.2); their effects are journaled with the types above.

**`stage` convention (new).** The list of event types is closed (`tfdemo_common.journal.EVENT_TYPES`), so sub-steps are a `stage` in the detail of an existing type, as `manual_handoff_attested` already was:

| Event type | `detail.stage` | Meaning |
|---|---|---|
| `manual_queue_entered` | none | the case entered the manual queue; detail carries `reason`, `area` (for example `intake` with `INTAKE_NOT_COMPLETED` and the deadline, `extraction`, `case_facts`, `G1` to `G4`, `HSA` or `refusal` with `EVENT_PAYLOAD_INVALID`; `refusal` with `REFUSAL_EXPORT_FAILED`; `G3` with `HOLD_RELEASE_FAILED`) and the failure (`event` and `field` name, never a value, for `EVENT_PAYLOAD_INVALID`) |
| `manual_queue_entered` | `resume_requested` | an accepted `manual-resume` request: actor = the person's `oid`, `area`, `resume_no`, optional `note` (§6.2b); counted against `TF_MANUAL_RESUME_MAX` |
| `manual_queue_entered` | `resumed` | the orchestrator runs the failed step again (or the intake wait was released) |
| `manual_queue_entered` | `resume_refused` | nothing was retried; carries the reason (`NOT_RESUMABLE`, `NOTHING_TO_RESUME`, …) |
| `manual_queue_entered` | `cleared` | the manual-queue overlay was taken off |
| `refusal_submitted` | `manual_handoff_attested` | the officer's handover statement |

`intake_complete` itself writes nothing (§6.2); the transitions that follow it are journaled as usual.

**(new)** The Fabric overlay changes nothing in this section: the closed `EVENT_TYPES` list (18 types), the hash-chained `wf.journal`, `wf.workflow_event` and the `EventRecorder.record` contract (caller's cursor, caller commits, `None` return) stay as they are. What leaves the application is defined in §16a.

## 16a. Fabric live event envelope and allow-list (new)

Design only; the authority for the future publisher (Goal 3 of [fabric-rti-design §4](fabric-rti-design.md#4-goal-3-live-workflow-events-after-commit)). Source: observability plan §2 to §5 and §11; KQL and tiles stay there.

**Publish contract.**

* Publish **only after commit**. `Db.tx()` binds a transaction scope in a `contextvars.ContextVar`; `record` adds `(journal entry with seq and at, caught_up, foundry_run_id, a read-only detail snapshot, a local actor_kind)` to it **only if a scope is bound**; after commit `Db.tx()` hands the list to `publisher.submit()`; on rollback the list is discarded. **No bound scope means no publish.** Never inside `record`, never an outbox, never a timer or poll, and the publisher never reads SQL.
* A failed or dropped publish **never changes a response, a journal entry or a transaction**; the publisher swallows and counts every failure and never raises into the caller.
* The allow-list below is enforced **at the publisher**, not in KQL. An unlisted key is dropped; an unlisted `event_type` is not published; a value that fails its validator is dropped, never truncated or coerced. `journal._check_payload` and `redact.SENSITIVE_KEYS` are deny-lists and are **not** the egress control.
* **Every journal entry of a case is published**, as a minimal envelope when nothing is allow-listed, so a `seq` gap always means a lost envelope, never a filtered type. **`SYS-KILLSWITCH` and any `SYS-` reference are never enqueued** and the KQL gap function ignores them; the kill-switch path never imports or waits on the publisher ([ADR-002](../adr/ADR-002-kill-switch-writer.md) unchanged).
* The Fabric tier is **observation only** and never a source of truth; the journal and the workbench stay authoritative.

**Sender contract (non-blocking).** One `EventHubProducerClient` per process on one background thread (`ManagedIdentityCredential` with the `id-workflow` client ID; local auth off on the namespace); bounded queue of `TF_LIVE_EVENTS_QUEUE_MAX` (1,000), `put_nowait`, drop on full; batches of 100 or 1 s; send timeout 5 s; `retry_total` 1; circuit breaker open after 5 consecutive failures, half-open probe after 60 s; **added latency per `submit()` p95 at most 1 ms, p99 at most 5 ms** (target about 0 ms); transport **AMQP over WebSocket, port 443** (§21.1); drain at most 2 s at shutdown. Event Hubs `partition_key` = `presentation_ref`.

**Logging.** Only through `tfdemo_common.redact` (logger `tfdemo.live_events`): one `live_events_stats` summary line per 60 s with counts and the breaker state; `live_events_send_failed` and `live_events_breaker` warnings with an error class and counts; a per-event `live_events_dropped` line only at DEBUG (the only line that carries `presentation_ref`). Never the envelope, `detail`, a connection string, a token or an exception message body.

**Envelope (`schema_version` 1).** One envelope = one Event Hubs event; UTF-8 JSON, flat; publisher cap 8 KB (an oversize envelope is rebuilt minimal and counted); Eventstream limit 1 MB.

| Field | Type | Rule |
|---|---|---|
| `schema_version` | int | `1`; a rename or removal bumps it |
| `event_key` | string | `"{presentation_ref}:{seq}"` (idempotency key) |
| `presentation_ref` | string, 1 to 32 | the case reference (pseudonymous business key) |
| `seq` | int | the journal `seq` of the entry |
| `event_type` | string | one of the 18 `EVENT_TYPES` |
| `occurred_at` | ISO-8601 UTC | the journal entry's `at` |
| `emitted_at` | ISO-8601 UTC | publisher clock at enqueue |
| `env` | string, at most 24 | `TF_LIVE_EVENTS_ENV` |
| `caught_up` | bool or null | only on `escalation_fired`, `breach_fired` |
| `foundry_run_id` | string at most 64 or null | the Responses run ID where one exists |
| `actor_kind` | `human`, `service`, `system` | derived locally; **never** the `actor` value, an `oid`, a hash of it or a persona role (D16) |
| `attrs` | object of scalars, at most 16 keys | the per-type allow-list below |

Validators: `ENUM` (closed set held in the publisher), `GUID`, `INT(lo,hi)`, `BOOL`, `ISO`, `IDENT` (`^[A-Za-z0-9_.:-]{1,48}$`), `CODE` (`^[A-Z][A-Z0-9_]{2,47}$` and member of a closed list built from source). Universal exclusions for every type: `actor`, `oid`, `upn`, `instance_id`, `entry_hash`, `payload_hash`, `prev_hash`, any `*_sha256`, `*_jws`, `token*`, any `note`, `reason`, `error_detail`, `message` or other free text, any blob name and every `**extra` key not listed.

| # | `event_type` | `attrs` kept | Excluded by name (beyond universal) | Visibility |
|---|---|---|---|---|
| 1 | `state_changed` | `from`, `to` (`ENUM` states) | `reason` | operator; `AWAITING_HSA_RULING` and `CLOSED_NO_RELEASE` screening-adjacent |
| 2 | `gate_opened` | `gate` (`ENUM` G1 to G4, HSA), `gate_id` (`GUID`), `deadline_at` (`ISO`), `outcome` (only for G1 and G4) | `reopened`, `reason`, `previous_gate_id`, `reopen_no`, `hold_id`, other `**extra`; `outcome` for G2, G3, HSA | operator; G3 and HSA screening |
| 3 | `gate_decided` | `gate`, **`gate_id`** (`GUID`; carried by `api/events.py`), `decision` (only for G1 and G4) | `token_id`, `hsa_reference`, `ruling_record_digest`; `decision` for G2, G3, HSA | as row 2 |
| 4 | `escalation_fired` | `clock` (`ENUM` `escalation_2`, `escalation_3`, `escalation_4`, `issue_by`, or `hold` for every hold-scope clock), `due_at` | `hold_id`, `scope`, `supervisor_risk`; raw hold clock names `freeze`, `eocn` | operator, screening |
| 5 | `breach_fired` | as row 4 | as row 4 | operator, screening |
| 6 | `agent_step_started` | `agent` (`ENUM` six agents), `step_id` (`IDENT`), `mode` (`ENUM` shadow, live) | `instance_id` | operator; `agent = screening` screening |
| 7 | `agent_step_completed` | `agent`, `step_id`, `mode`, `status` (`ENUM` from the output schema **[verify]**), `checks_passed` (`BOOL`), `failed_check_count` (`INT 0..64`), `output_cap_reached` (`BOOL`), `rate_limit_retries`, token counts (`INT`) | `failed_checks` (replaced by the count), `max_output_tokens`, `reasoning_effort`, `instance_id`; for `agent = screening` also `status`, `checks_passed`, `failed_check_count` | as row 6 |
| 8 | `agent_step_failed` | `agent`, `step_id`, `mode`, `http_status` (`INT 100..599`), `error_code` (`IDENT`), `rate_limit_retries`, `retry_after_s`, `throttle` (`BOOL`) | `reason`, `error_detail`, `error_message`, any message text | as row 6 |
| 9 | `tool_approval_decided` | `agent`, `step_id`, `mode`, `tool` (`IDENT`), `approved` (`BOOL`) | `reason` | operator |
| 10 | `hold_placed` | none (minimal envelope) | `hold_id`, `reason_code`, `status` (AML-06) | operator, screening |
| 11 | `hold_released` | none (minimal envelope) | `hold_id`, `token_id` | operator, screening |
| 12 | `notice_sent` | `kind` (`IDENT`), `gate` (`ENUM`), `status` (`ENUM` sent, failed, skipped) | `reason`, `recipient_role`, any recipient identifier | operator; G3 and HSA screening |
| 13 | `agent_stopped` | none; written only under `SYS-KILLSWITCH`, so **never published** (entry exists for the coverage test) | `agent`, `confirmed`, `layer1`, `layer2`, `split`, `error` | n/a |
| 14 | `agent_rearmed` | as row 13 | as row 13 | n/a |
| 15 | `manual_queue_entered` | `stage` (`ENUM` §16 stages), `area` (`ENUM` closed list from source), `resume_no` (`INT 1..20`), `reason_code` (`CODE`; free text such as "agent stopped" is dropped) | `note`, `reason`, `error`, `error_detail`, other `**detail` keys | operator |
| 16 | `refusal_submitted` | `stage` (`ENUM`), `attempts` (`INT 0..20`), `result` (`IDENT`), `cannot_issue`, `delivered_to_intake` (`BOOL`) | `refusal_id`, `export_sha256`, `export_blob`, `reason` | operator |
| 17 | `payment_submitted` | `manual` (`BOOL`) | `submission_ref` | operator |
| 18 | `sealed` | `outcome` (`ENUM` closed list from source) | `record_sha256`, `blob` | operator; `closed_no_release` screening |

"Operator" is the only audience today: every Fabric surface is operator-only (security-posture §1). "Screening" marks signals that stay operator-only even as totals (S5); a totals tier for a wider audience would need a new decision and minimum-count suppression at 3.

**Required tests (future build).** Allow-list keys equal `EVENT_TYPES` (set equality, so a 19th type fails the build); unknown keys and types dropped; the named exclusions never appear in any envelope built from every call-site `detail` shape; validators drop and never coerce; actor never copied; `gate_decided` carries a GUID `gate_id`; `SYS-` references never enqueued; minimal envelopes still consume a `seq`; publish only after commit and never inside `Db.tx()`, no SQL read; p99 `submit()` at most 5 ms under 16 threads against a stalled sender; kill switch unaffected; switches default off; log hygiene (observability plan §11, T-01 to T-20).

## 17. Write-sets

| Phase | Write-set |
|---|---|
| — | `Demo/scripts/probes/**` (own `.gitignore`) |
| — | `Demo/docs/architecture/**`, `Demo/docs/adr/**`, `Demo/docs/schematics/**` |
| — | `Demo/infra/**`, `Demo/azure.yaml` |
| — | `Demo/src/common/**`, `Demo/data/schema/**` **except** `Demo/data/schema/ext/**`, `Demo/.gitignore`, `Demo/.dockerignore` |
| — | `Demo/src/sim-*/**`, `Demo/data/schema/ext/p05/**` |
| — | `Demo/src/docs-service/**`, `Demo/src/mcp-adapters/**`, `Demo/data/schema/ext/p06/**` |
| — | `Demo/src/approval-service/**`, `Demo/src/workflow/**`, `Demo/data/schema/ext/p07/**` |
| — | `Demo/src/agents/**`, `Demo/scripts/agents/**`, `Demo/data/schema/ext/p08/**` |
| — | `Demo/src/workbench/**`, `Demo/data/schema/ext/p09/**` |
| — | `Demo/scripts/entra/**`, `Demo/scripts/hooks/**` (including `Demo/scripts/hooks/ops-runner/**`, the job image, entrypoint and `Invoke-OpsRunner`), `Demo/data/schema/ext/p10/**` |
| — | `Demo/data/dataset/**`, `Demo/data/generator/**`, `Demo/scripts/seed/**` (including the job payload `Demo/scripts/seed/payload/**`, §20.5), `Demo/data/schema/ext/p11/**` |
| — | `Demo/scripts/skeleton/**` |
| deployment identity **(new)** | `Demo/scripts/identity/**` (`New-DeploymentPrincipal.ps1`, `Remove-DeploymentPrincipal.ps1`) |
| — | `Demo/tests/e2e/**`, `Demo/scripts/smoke/**`, `Demo/README.md`, `Demo/docs/runbook/**`, `Demo/docs/scenarios.md` |

Rule: a phase that needs a schema change adds `Demo/data/schema/ext/<phase>/<NNN>_<name>.sql` (append-only, phase-prefixed); it never edits another phase's file. Every `ext/<phase>/` folder has exactly one writer. The views and tables added in §6.2, §7.4 and §10 land in `ext/p05` and `ext/p07`.

**(new) Fabric overlay:** no SQL schema, grant, view, cross-schema read (§10.3) or write-set change. The publisher reads nothing from SQL. A future build uses the existing write-sets `Demo/infra/**`, `Demo/src/workflow/**` and `Demo/scripts/hooks/**` plus one proposed folder for Fabric item definitions and KQL, `Demo/fabric/**`.

## 18. Segregation of duties (server-side, compared by `oid`)

| Rule | Enforced by (first check) | Independent second check |
|---|---|---|
| Editor of a finding ≠ approver of that finding (FR-APR-07, BR-08; compared by lower-cased `oid`; the team lead holds `Examiner`). Two checks, both on **any** `edit` row (never just the latest decision): **(a) G1 signature**: an editor of any finding of the case cannot sign G1 (`SELF_APPROVAL`, 403) | `approval-service` (reads `wf.finding_decision`); `workbench` pre-check (advisory, same rule) | refusal intake (`sim-trade-finance`) for refusals; `workflow` token verification for compliant sign-off |
| **(b) per-finding accept**: the editor of a finding cannot `accept` it (`SELF_APPROVAL`, 403, checked before `DECISIONS_LOCKED`). A further `edit` and a `reject` by the same editor stay allowed (neither approves anything; the editor remains the maker at G1 whatever they do) | `workflow` (`PUT /api/presentations/{ref}/findings/{id}`, `decide_finding`); the SPA disables Accept on a finding the caller edited | n/a (the G1 check in (a) is the independent control) |
| G3 only `Compliance.Officer` | `approval-service` | `sim-core-banking` hold-release |
| Same person cannot sign G2 and G3 | `approval-service` | `sim-core-banking` (rebuilds signer set) |
| G4 approver ∉ every earlier signer of the presentation | `approval-service` | `sim-payment-hub` (rebuilds signer set) |
| Nonce single-use per acting system | each acting system's `used_nonce` | n/a |
| Agents hold no approval | no `Tools.*` or project identity is accepted by `/approvals/**` | Easy Auth `allowedApplications` |

`-GrantExtraRole` (optional live G4 refusal) is off by default, journaled when used, and reverted by the removal script.

## 19. Changes against Details §2 to §7 (this file is the new authority)

| # | Change | Reason | Affected phases |
|---|---|---|---|
| 1 | All three registrations use token version 2; validators accept `{clientId, appIdUri}`; `tf-tools-audience` = observed `aud` | finding: v2 `aud` = client ID | — |
| 2 | User-assigned identities `id-<service>-<env>` for the 9 compute apps and APIM | Easy Auth caller list without dependency cycles; roles before first start | — |
| 3 | New app role `Svc.BankSystems` for the four `sim-*` identities | hub → screening re-screen; screening → workflow list change | — |
| 4 | `sim-screening` accepts `id-sim-payment-hub`; `workflow` accepts `id-sim-screening` | as 3 | — |
| 5 | New tables `wf.used_nonce`, `tfs.used_nonce`, `wf.finding_decision`; views `wf.v_case_state`, `apr.v_gate_status` | nonce per acting system; SoD source; narrow cross-schema reads | — |
| 6 | New routes: `POST /api/presentations/{ref}/findings/{id}/decision` (workflow), `POST /api/screening/list-changed` (workflow), `POST /scr/admin/list-entries` and workbench `POST /api/admin/screening-lists/{list}/entries` (SC-8) | owner for finding decisions; SC-8 trigger without SQL polling (K1) | — |
| 7 | `GET /healthz` is the single anonymous route on every app and never touches SQL | warm-up and probes without keeping SQL awake | all |
| 8 | Forwarded user token header name fixed as `X-TF-User-Assertion` | one contract for S2 | — |
| 9 | Kill-switch role assignment is made by the hook at named-value scope after creation | the scope does not exist when Bicep runs | — |
| 10 | ~~Two storage accounts~~ **(changed; confirmed an earlier revision)** One storage account for data and the Functions host (five private endpoints, not eight); `id-workflow` holds Blob Data Owner only on the three host containers, plus Queue and Table Data Contributor | keeps the Wave 0 rationale (host Blob Data Owner must not cover documents or evidence) with fewer endpoints; G0 Q7 proved the host runs this way, so the second-account fallback is closed | — |
| 11 | **(new)** Storage, Key Vault and SQL are private (`publicNetworkAccess` Disabled, private endpoints, no SQL firewall rule); apps and the Function app are VNet-integrated; everything else stays public | MG Modify policy; ADR-006 | — |
| 12 | **(new)** `ops-runner` job and identity `id-ops-runner` (11th identity); the only SQL admin; the only operator path to SQL and Blob data planes (§20) | closed operator data plane | — |
| 13 | **(new)** SQL contained users created by SID (`TYPE = E`) by the job, not `FROM EXTERNAL PROVIDER` by a local script | no Graph lookup or Directory Readers role on the server; the operator cannot reach SQL | — |
| 14 | **(new)** Key Vault key and every Storage container (and the immutability policy) are ARM resources in Bicep | the operator cannot make data-plane calls | — |
| 15 | **(new)** Demo-user passwords are not stored in Key Vault; `-StoreInKeyVault` and the operator's Secrets Officer role are removed; DPAPI file only with `-IncludeSmokeClient` | plan D18 | — |
| 16 | **(new)** `scenario-packs` is written by the job and read by `docs-service` (register-from-pack intake); `layout` cache may be pre-loaded by the job | operator cannot upload or download blobs; intake is never bypassed | — |
| 17 | **(new)** APIM backends are the external `ca-mcp-adapters` FQDN; APIM is not injected | ADR-006 APIM trade-off | — |
| 18 | **(new)** `quota-by-key` kept on every MCP API | accepted at the control plane in the G0 first run (ADR-004) | — |
| 19 | **(new; superseded in an earlier revision by row 58)** ~~The operator signs in interactively with MFA for every `azd`, hook and script run; no OIDC deployment identity~~ Interactive MFA remains the default mode and is still the only way to sign gates as a persona | tenant policies `sys.mfa-write`, `sys.mfa-delete` (plan D17); they apply to user sign-ins only | — |
| 20 | **(changed)** `tf-tools-audience` = client ID of `tf-agent-tools-demo`; Foundry connection audience = App ID URI (§2, §13) | PR-04: v2 `aud` = client ID; the URI value refuses every agent | — |
| 21 | **(new)** `appRoleAssignmentRequired` means a role-less identity gets no token; the "token without role" test asserts `invalid_scope` (§2) | PR-04, D19 | — |
| 22 | **(changed)** Forwarded user token: v2 access token only; the ID-token fallback is withdrawn (§4.2) | PR-09: the access token carries `auth_time` | — |
| 23 | **(new)** Step-up rule and `signingMethod = recorded-interactive` for the runner; no password flow; `tf-demo-smoke` not created (§4.4) | PR-09: `AADSTS50079` | — |
| 24 | **(changed)** Easy Auth `allowedApplications` mandatory on every Easy Auth app (§5) | G0 D21: empty-body 403 without it | — |
| 25 | **(changed)** Kill-switch write order and poll-until-confirmed, `KS_UNCONFIRMED` on timeout (§8) | named-value `PUT` is asynchronous (D22) | — |
| 26 | **(new)** Foundry connection naming `conn-<agent>-<server>`; tool refusals arrive as Foundry 400 or 424 and are diagnosed from APIM gateway logs (§9) | D18, D23 | — |
| 27 | **(new)** SQL client `pyodbc` + ODBC Driver 18 with an Entra token (§10.1) | D20 | — |
| 28 | **(changed)** User-assigned identity type is authoritative over plan text that says "system-assigned" (§12.1) | Easy Auth needs caller client IDs before deploy (D21) | — |
| 29 | **(changed)** `id-workflow` Foundry role = Cognitive Services User at the account (§12.2) | PR-04 narrowest role | — |
| 30 | **(changed)** ACS sender = custom `tf-acs-email-sender` (`CommunicationServices/Read`, `/Write`) (§12.2) | PR-07 narrowest role | — |
| 31 | **(new)** Operator holds Foundry User on the account; every role referenced by ID (§12.2) | D10 | — |
| 32 | **(new)** APIM gateway logging (logger, diagnostic, diagnostic setting) (§13) | Foundry masks APIM 401 and 403 (D23) | — |
| 33 | **(changed)** `ops-runner` start request shape, full ARM URL, invariant culture, measured timings (§20.2) | D12, D13, D15, D16 | — |
| 34 | **(new)** Image builds pass an explicit context and a context-relative Dockerfile (§20.1) | D11 | — |
| 35 | **(changed)** Egress through default outbound access only; no NAT gateway (§21.1) | PR-11 | — |
| 36 | **(changed)** Function app code deployed with `azd deploy`, fallback config-zip, never `az functionapp deploy` ([architecture §3.5](architecture.md)) | 502 on Flex (D24) | — |
| 37 | **(changed)** The Function app has one anonymous catch-all HTTP trigger `{*rest}` dispatching through the registry; `/api/healthz` answered in code (§1) | D-B2 | — |
| 38 | **(new)** Container Apps listen on port 8000 from the first provision; placeholder `aspnetapp-10.0` with `ASPNETCORE_HTTP_PORTS` and TCP probes, HTTP `/healthz` probes with the real image (§1) | DEV-036, an earlier run needed a second provision | — |
| 39 | **(changed)** §4.3 rebuilt from the code registries: workbench `system/status`, page `boxes`, `payments/approved-cases`, one sign route per gate; docs-service `field-rules`, `extraction-saved`, `scan/status`, `review-fields`, `boxes`, `documents` also for `Svc.Workbench`, `review-status` also for adapters and workbench; sim tool routes by name; hub `intent`; refusal `issuance` | routes added inside existing prefixes for admitted callers (§0) | — |
| 40 | **(new)** `docs-service` intake is a raw body with `declared_type`, `language_hint`, `registered_by_oid` (informational only); JSON body = register-from-pack (§4.3a) | D-B5 | — |
| 41 | **(new)** `TF_CONSOLE_USER_SCOPE` = `false` on the sims until the workbench forwards the user token on console calls (§4.3) | workbench sends its app token only | — |
| 42 | **(new)** Review lock: `fields_locked` in `wf.v_case_state`; `docs-service` refuses reviews with 409 `FIELDS_LOCKED`; `docs-service` reads that view (§6.2, §10.3) | examination input frozen at `fields_review_complete` | — |
| 43 | **(new)** Event answers (202, 200 duplicate, `CASE_CLOSED`, …), decision words, events `manual_handoff_attested` and `payment_manually_released` (§6.2) | as built | — |
| 44 | **(new)** G4 re-open on fee-quote expiry (new gate instance, `gate_reopened` notice, at most 3, then `MANUAL_QUEUE`); `Svc.Workflow` on `POST /tf/fee-quotes` (§6.2, §11) | a G4 token cannot outlive its quote | — |
| 45 | **(new)** Approved-case writer: workflow → `POST /tf/approved-cases` at `CLEARED`; failure → `APPROVED_CASE_NOT_RECORDED:<code>` (§6.2) | the hub needs a recorded case; nobody wrote it before | — |
| 46 | **(new)** Agent step: 429 backoff with a fresh conversation (three step retries); TLS and connection retries without relaxing verification (§6.2a) | an earlier run: model 429s and intermittent `SSLError` | — |
| 47 | **(new)** Refusal acknowledgement is `ack_sha256`, a digest, not a signature (§7.5); labelled | no signing key for the bank-systems tier (ADR-005) | — |
| 48 | **(changed)** Two-step APIM policy arming: 503 bootstrap policy, `postprovision` creates `tf-ks-*` and arms the generated policies; `predeploy` gate (§8, §13; ADR-002 addendum) | APIM refuses policies naming absent named values; `tf-ks-*` stay out of Bicep (DEV-118) | — |
| 49 | **(new)** `predown` hook: guard and snapshot only on the Azure side; deletes the demo Foundry agents before the purge (§8, §9.1) | `postdown` cannot read names after the group is gone (DEV-120); stale agents | — |
| 50 | **(changed)** APIM accepts the v2 audience (`tf-tools-audience`, client ID) **and** the v1 audience (`tf-tools-audience-uri`, App ID URI) with a tenant-pinned v1 or v2 issuer (§2, §13; ADR-004 note) | A17, DEV-039: intermittent 401 "Audience is not valid" | — |
| 51 | **(new)** Named value `tf-apim-client-id`; the generated policy sets `client-id` in `authentication-managed-identity` (§13) | user-assigned `id-apim` must be named | — |
| 52 | **(changed)** OpenAPI source = `Demo/src/agents/build/out/openapi/`; per server a REST API `mcp-tf-<server>-rest` and an MCP API `mcp-tf-<server>` (§9) | DEV-121 | — |
| 53 | **(new)** Agent lifecycle: identity check and re-create, delete in `predown`, Agent ID residue reported with `adminSteps`, never deleted by scripts (§9.1) | DEV-032; project decision | — |
| 54 | **(changed)** Cross-schema reads aligned with the grants file: hub and core-banking reads, adapters `tfs.murabaha_rule` and `wf.v_case_findings`, docs-service `wf.v_case_state`, eleven dbo-owned `wf.v_*` views read by the workflow through ownership chaining, workbench `apr.v_token_public` with `DENY` on the ledger; ownership-chaining caveat open (§10.3; closed in an earlier revision, row 71) | as built | — |
| 55 | **(new)** Simulator switches in `dir.app_setting` are written by the seed only (`set-switch`, `restore-switches`) (§10.1) | — | — |
| 56 | **(changed)** SQL users `WITH SID = 0x<hex>, TYPE = E` inside `EXEC`, re-created on SID change (§10.1, §20.3) | D-S5 | — |
| 57 | **(new)** RM projection exactly `{presentation_ref, status}`; RM never an email recipient; no console (§6.4, §15) | tipping-off control as built | — |
| 58 | **(new)** Deployment identity: certificate service principal `tf-demo-deployer-<env>` (`DEMO_AUTH_MODE=Spn`) with subscription Owner and Graph application permissions; interactive MFA remains the default (§12.2, §14, §21; [ADR-007](../adr/ADR-007-deployment-identity.md)) | project decision: no MFA prompts for unattended deploys | — |
| 59 | **(changed)** Configuration: `OPS_RUNNER_JOB_NAME` and `AZURE_RESOURCE_GROUP`; `FOUNDRY_PROJECTS` map; new app settings and operator-side azd keys (§14) | DEV-102, DEV-106, settings record | — |
| 60 | **(changed)** `Invoke-OpsRunner` reads the result from Log Analytics (`ContainerAppConsoleLogs`, `_CL` accepted) by run ID, never the log stream; richer return object; argument conventions (§20) | D-S2, D-S4, DEV-103 | — |
| 61 | **(changed)** Model capacity 250K TPM per deployment by default (architecture §12.5) | earlier-run 429s; quota limit 1000 | — |
| 62 | **(new)** Kill-switch actions journaled under `SYS-KILLSWITCH`; no finding-decision journal event (§8, §16) | D-B3; replay reads `wf.finding_decision` | — |
| 63 | **(changed)** ACR Basic: public, default action `Allow`, no network rule set; ARM deployment names `<parent module>-<resource>` (unique, ≤ 64); Foundry blocklist items written by `postprovision`, not ARM ([resource-table.md](resource-table.md)) | an earlier run: `NetworkRuleNotSupported`, `DeploymentActive`, `raiBlocklistItems` what-if errors | — |
| 64 | **(new)** Intake wait: the orchestration stays in `RECEIVED` until `intake_complete`; bounded by the next escalation or breach instant (`intake_deadline`), then `MANUAL_QUEUE` `INTAKE_NOT_COMPLETED` (area `intake`) and keeps waiting (§6.1, §6.2, §6.3) | intake race: analysis started before the documents were registered (discrepancies 1 and 2) | — |
| 65 | **(new)** Workbench `POST /api/presentations/{ref}/submit` (TradeOps, 409 `NO_DOCUMENTS`) and `complete_intake` on the register-from-pack body (§4.3, §4.3a) | the officer (or the runner on the last pack document) declares intake complete | — |
| 66 | **(new)** Manual-queue resume: workbench and workflow `POST /api/presentations/{ref}/manual-resume`, `ExamTeamLead` or `HeadTradeOps`, step-up 300 s, bounded per presentation; only the failed step runs again; failed steps park instead of ending (§4.3, §6.1, §6.2b) | (implemented in an earlier revision without a contract row); decision | — |
| 67 | **(new)** Settings `TF_G4_MAX_REOPENS` (default 3, 0 to 10) and `TF_MANUAL_RESUME_MAX` (default 3, 1 to 10) on the Function app; Bicep parameters and optional azd variables (§6.2, §14) | the G4 limit and the resume bound become configurable; an earlier revision ratified the G4 limit of 3 | — |
| 68 | **(changed)** `payment_manually_released`: produced by the workbench manual-release route with `instruction_id`; the workflow re-reads the hub (`NOT_RELEASED`, `INSTRUCTION_NOT_RELEASED`, `PAYMENT_STATE_UNAVAILABLE`); the hub's manual-release answer carries `presentation_ref`; the workbench answer carries `workflow_event` (§4.3, §6.2) | the event had no producer, so a manually released case never completed | — |
| 69 | **(changed)** A `refused` payment submission reported by the release agent is not a post-check misreport, so the case reaches `manual_payment` (§6.2) | found with H1 (decision, point 3) | — |
| 70 | **(changed)** The workbench holds **no SQL write**: `SELECT` on four `dir` objects, `DENY INSERT, UPDATE, DELETE` on `dir`, `wf`, `tf`, `doc`, `apr`; `ext/p09/001` defaults applied by the job's `schema` mode; `dir` has no application owner (§10.1, §10.3) | decision, point 2 (supersedes "insert-if-absent by the workbench") | — |
| 71 | **(changed)** Ownership-chaining caveat closed: `DENY SELECT` on the eleven `wf.v_*` views and `wf.used_nonce` to `id-workbench` (§10.3) | architecture §13 Q18; an earlier revision | — |
| 72 | **(changed)** `approval-service` first SoD check reads `apr.approval_token`, not `apr.signer_history` (§11) | — | — |
| 73 | **(changed)** App setting `TF_DEMO_WARM` removed; `DEMO_WARM` is the operator key (§14) | no reader | — |
| 74 | **(new)** Journal `stage` convention on `manual_queue_entered` (`resume_requested`, `resumed`, `resume_refused`, `cleared`); `intake_complete` writes no entry (§16) | the event-type list is closed (`tfdemo_common`) | — |
| 75 | **(changed)** Image inputs pinned: every `FROM` by digest (including `ops-runner`); Microsoft package key verified by SHA-256 and `msodbcsql18=18.7.1.1-1` in the eight service images and `ops-runner`; `unixodbc` unpinned; `Test-Hooks.ps1` asserts both (§10.1, §20.1) | decisions (point 5) and 198 | — |
| 76 | **(changed)** Password flow: `tf-demo-smoke` is a dormant opt-in (`-IncludeSmokeClient`, `ropc-optin`, Conditional Access exclusion), off by default (§2, §4.4) | "no password-flow client exists" was inaccurate | — |
| 77 | **(new)** `docs-service` error body `{"error", "detail"}` for every error, including request validation (422 `BAD_REQUEST`, `detail` = `query.<name>: <reason>`) (§4.3) | DEV-079: FastAPI's default 422 body had no `error` key, so the workflow saw `422 ERROR` | — |
| 78 | **(new)** `GET .../extraction-saved` answers 422 `BAD_ID` when `document_id` or `extraction_result_id` is not a GUID (§4.3) | DEV-079: a non-GUID id failed the SQL conversion as a 500 and was retried | — |
| 79 | **(new)** Extraction output rule: `extraction_result_id` non-null if and only if `processing_status == "saved"`; the workflow post-check fails `NOT_SAVED`, `INVALID_ID` or `FIELD_RULES_REFUSED` and sends the case to the manual queue once (`POST_CHECKS_FAILED`), with no retry of a 422 (§6.2c) | DEV-079: an inconsistent agent output killed the step three times | — |
| 80 | **(new)** Operator key `FOUNDRY_NAME_SALT`; Foundry account `aif-cs22demo-<env>-<salt>` (§14; resource-table row 21) | DEV-062, project decision | — |
| 81 | **(changed)** `CLAMAV_IMAGE_DIGEST` written by `preprovision` (informational); the sidecar image comes from `Demo/infra/clamav-image.json` through the estate ACR, never from Docker Hub at run time (§14; resource-table row 6) | DEV-065, project decision | — |
| 82 | **(changed)** `DEMO_WARM` keeps six apps warm and is reset by `postdown`; new operator process variable `TF_TLS_GROUPS` (§14) | project decisions | — |
| 83 | **(changed, 2026-11-27)** Daily presentation ceiling removed: `POST /api/presentations` no longer answers 429 `DAILY_CEILING`; `ext/p07/005_drop_daily_ceiling.sql` drops `dir.daily_counter` and the `MAX_PRESENTATIONS_PER_DAY` setting; the grants no longer name the table; the scenario runner runs every scenario in one pass (§6.2, §10.1, §10.3) | product owner decision of 2026-11-27: the cost-limit requirement is dropped | — |
| 84 | **(new; design only)** Fabric live event envelope `schema_version` 1 and the per-type allow-list for all 18 event types; allow-list enforced at the publisher; minimal envelope per journal entry; `SYS-` chains excluded (§16a) | Fabric RTI Goal 3 ([ADR-008](../adr/ADR-008-fabric-rti-integration.md), Proposed), S12 | future build (write-set) |
| 85 | **(new)** After-commit publish through a `contextvars` transaction scope on `Db.tx()`; no scope, no publish; `EventRecorder.record` contract unchanged (§16, §16a) | review condition; D11 | future build |
| 86 | **(new)** Non-blocking sender: one client on one thread, bounded queue with drop on full, 5 s timeout, `retry_total` 1, circuit breaker, p95 at most 1 ms per `submit()`; kill-switch path independent (§16a) | review condition | future build |
| 87 | **(new)** App settings `TF_LIVE_EVENTS_*` (publisher kill switch default `false`) and operator keys `FABRIC_*` (every switch default `false`); no key or connection string (§14) | review condition | future build (write-sets) |
| 88 | **(new)** Roles: `id-workflow` Azure Event Hubs Data Sender at hub scope; Fabric workspace identity Data Receiver at hub scope (hook); guard identity `tf-fabric-suspender` at capacity scope; Fabric workspace roles deployer Admin and operator Contributor only (§12.2) | review condition; B2 | future build |
| 89 | **(new)** Network paths: Function app to Event Hubs over AMQP over WebSocket 443; Eventstream to Event Hubs with workspace identity; Fabric to Log Analytics and Application Insights query endpoints; Azure Monitor diagnostic export to Event Hubs (§21.1) | review condition | future build |
| 90 | **(new)** No SQL schema, grant or write-set change; proposed folder `Demo/fabric/**` (§17) | out-of-scope SQL read; review condition | future build |

## 20. `ops-runner` job contract (new; interface between the implementation)

### 20.1 Resource and identity

| Property | Value |
|---|---|
| Resource | `Microsoft.App/jobs` `job-ops-runner-<env>` in the Container Apps environment (subnet `snet-cae`), resource-table row 33 |
| Trigger | **manual only**; parallelism 1, completions 1, `replicaTimeout` 1800 s, `replicaRetryLimit` 0; no schedule, no event trigger, **no ingress** |
| Identity | user-assigned `id-ops-runner-<env>` (`AZURE_CLIENT_ID` set); **SQL Entra administrator** of the server; `Storage Blob Data Contributor` on `scenario-packs` and `layout`; `AcrPull`. **No** Key Vault role, Graph permission, APIM role or Foundry role |
| Who can start it | the deployment identity only: the interactive operator or, with `DEMO_AUTH_MODE=Spn`, the deployment service principal ([ADR-007](../adr/ADR-007-deployment-identity.md)) (`Microsoft.App/jobs/start/action` through Owner or Contributor). Start is therefore not operator-exclusive: the deployment service principal holds subscription Owner and can start the job unattended. No workload identity holds any role on the job; proves it with a negative check |
| Image | `ops-runner` in the demo ACR, Python 3.12 with the Microsoft ODBC Driver 18, **base image pinned by digest (the same `python:3.12-slim-bookworm@sha256:…` as the eight service images), Microsoft key verified by SHA-256 before `gpg --dearmor`, `msodbcsql18=18.7.1.1-1` (changed)**, built by `postprovision` with `az acr build` from `Demo/scripts/hooks/ops-runner/`, with a build context that copies (read only) `Demo/data/schema/**`, `Demo/data/dataset/**`, `Demo/data/generator/**`, `Demo/scripts/seed/payload/**` and `Demo/src/common/**`; referenced by digest; no secret in the image. Bicep holds a placeholder until the first build (`opsRunnerExists` pattern). **(new)** `az acr build` is called with an explicit context path and a `--file` path relative to that context, never relying on the working directory (G0 D11). **(new)** The context is staged by `OpsRunnerImage.ps1`; the image tag is a hash of the staged tree; an earlier walking-skeleton run failed on a wrong Dockerfile path inside that context (DEV-017), fixed in an earlier run. Bicep's placeholder is `mcr.microsoft.com/k8se/quickstart-jobs` |
| Static environment | `AZURE_CLIENT_ID`, `TF_SQL_SERVER`, `TF_SQL_DATABASE`, `TF_STORAGE_ACCOUNT`, `APPLICATIONINSIGHTS_CONNECTION_STRING`; nothing secret |

### 20.2 Invocation

```text
Invoke-OpsRunner -Mode <mode>[,<mode>...] [-Arguments <hashtable or JSON>] [-TimeoutSeconds 900]
```

* Starts one execution through ARM (resource group and job from `AZURE_RESOURCE_GROUP` and `OPS_RUNNER_JOB_NAME`, **changed: an earlier revision**), overriding only the container **arguments**: `--mode <m1,m2,…> --args-b64 <base64 of the JSON arguments> --run-id <guid>`.
* **Start request shape (changed, G0 D12, D13, D16).** If the helper calls ARM directly (`az rest`) instead of `az containerapp job start`, it posts to the **full URL** `https://management.azure.com/<job resource ID>/start?api-version=<pinned>` (a bare resource ID has no token audience). The body is `{"containers": [ … ]}` (no `template` wrapper; ARM rejects it). An execution override **replaces** the container definition, so each container entry repeats `name`, `image` (by digest), `resources` and the full static `env` of §20.1 (including `AZURE_CLIENT_ID`, without which the user-assigned token request fails) and adds `args`. The helper reads the current template from ARM and changes only `args`.
* **Culture (new, G0 D15).** Every timestamp the helper parses or writes uses ISO 8601 with the invariant culture (`[DateTimeOffset]::Parse($s, [Globalization.CultureInfo]::InvariantCulture)`), so the operator machine's locale (for example fr-FR) cannot break it. PowerShell strings that follow a variable with `?` or `:` use `${name}` (G0 D17).
* Several modes in one call run **in order in one execution** and stop at the first failure. Batch where possible (`schema,sql-users,sql-ping`). **G0 measured (changed):** 0.4 to 0.7 s from the start request to a running execution, 28 to 44 s execution for a small batch, and 1 to 3 minutes until the result line is queryable in Log Analytics.
* Arguments are **non-secret JSON of at most 16 KB**: identity names, client IDs, UPNs, object IDs, role sets, notify addresses, run date, scenario IDs. They are visible in the execution resource to anyone with read on the group. **Passwords, tokens, keys, connection strings and document text are forbidden in arguments**, and the helper refuses arguments that match the redaction patterns.
* The helper polls the execution every 10 s up to the timeout and then reads the log. **(changed, D-S2, DEV-103)** It reads the result **only from Log Analytics**, table `ContainerAppConsoleLogs` (the `_CL` form is also accepted), filtered on the run ID, waiting for ingestion; the job log stream is not used.
* It returns `{ RunId, ExecutionName, Status, ExitCode, Result, Steps, LogTail, RequestToStartSec, DurationSec, Warnings }` **(changed)**. `Result` is the parsed final result line (it carries `exitCode`), `Steps` the step lines, and `LogTail` the last 50 lines after redaction. It throws a clear error when the job or the image is missing, and it fails on timeout. Payloads over 16 KB and secret-looking arguments are refused before the start.
* It is the **only** way any phase reaches the SQL or Blob data plane.

### 20.3 Modes

| Mode | Arguments | Effect | Idempotent |
|---|---|---|---|
| `schema` | `{ "phases": ["p04", "p05", …] }` (optional; default all present) | applies every `/payload/schema/NNN_*.sql` in name order, then each `ext/<phase>/*.sql` in phase order; records file name and SHA-256 (over LF-normalised text, ) in `dbo.schema_migration`; a changed file that is already applied fails with exit 4 | yes |
| `sql-users` | `{ "identities": { "id-workflow-<env>": "<clientId>", … }, "env": "<env>" }` (`env` optional, otherwise derived from the names) | for each pair: **`CREATE USER [name] WITH SID = 0x<client ID bytes as hex>, TYPE = E` inside `EXEC(N'…')`, guarded by `DATABASE_PRINCIPAL_ID`, re-created if the SID changed (changed, D-S5)**, then applies the grants file `/payload/grants/grants.sql`. owns that file and it mirrors §10.1 and §10.3 | yes |
| `sql-ping` | `{}` | one `SELECT 1` with retry for up to 120 s while serverless resumes; reports the resume time. Used only as the warm-up before scenario runs, never on a timer | yes |
| `seed` | `{ "runDate": "YYYY-MM-DD", "scenarios": ["HP-1", …] }` (scenarios optional) | calls the payload `main("seed", args)` (§20.5) | yes (contract) |
| `reset` | `{ "runDate": "YYYY-MM-DD", "keepLayoutCache": true }` | `main("reset", args)` | yes |
| `sync-user-directory` | `{ "users": [ { "upn": …, "oid": …, "roles": [ … ], "notify": [ … ] } ] }` (read from Entra on the operator machine; the job has no Graph permission) | `main("sync-user-directory", args)` writes `dir.user_directory` | yes |
| `blob-put` | `{ "source": "scenario-packs" \| "layout-cache", "runDate": "YYYY-MM-DD" }` | uploads files generated in this execution, or baked under `/payload/`, to the named container. **No caller-supplied path or URL**: sources are an allow-list | yes (overwrite by name) |
| `net-check` (optional diagnostic) | `{ "keyVaultHost": …, "targets": […], "egress": … }` (all optional, **an earlier revision, D-S4**) | resolves the five private FQDNs and reports whether each address is in `snet-pe`, plus a TCP connect on 443 or 1433; no authenticated call | yes |

Argument convention **(new, D-S4)**: keys named after a mode carry that mode's arguments when several modes run in one execution. The seed modes call `tfdemo_seed.main(mode, args)`; `/payload/PAYLOAD.json` lists which optional payload parts are present.

If the seed payload is absent from the image, `seed`, `reset` and `sync-user-directory` return `status: "not-built"` with exit 0, and the helper reports a warning (skeleton tolerance).

### 20.4 Output and exit codes

* stdout carries one JSON object per line: `{"ops":"step","runId":…,"mode":…,"status":…,"counts":{…}}`, then a final `{"ops":"result","runId":…,"modes":[…],"status":"ok"|"failed"|"not-built","counts":{…},"durationMs":…}`.
* Lines carry counts, names and statuses only, never tokens, connection strings, SQL result rows of case data, or document text. The job applies the `tfdemo_common` redaction filter, and the helper applies it again.
* Exit codes: `0` ok or not-built, `2` invalid arguments, `3` dependency unreachable (DNS or connect), `4` SQL error, `5` Blob error, `6` payload error, `7` timeout inside the job.

### 20.5 Payload entry contract

* Package `tfdemo_seed` under `Demo/scripts/seed/payload/`, copied to `/payload/seed/` in the image.
* Entry `main(mode: str, args: dict) -> dict`, with `mode` ∈ {`seed`, `reset`, `sync-user-directory`}. It returns `{"status": "ok" | "failed", "counts": {<table or container>: <int>}}` and raises on failure (the job maps that to exit 6).
* Connections come from the job's helper module `ops_runner.context`: `sql_connection()` (Entra token of the job identity, through the private endpoint), `blob_container(name)` (only `scenario-packs` and `layout`), `logger` (redacting). The payload never builds credentials itself, never reads environment secrets (there are none), and never makes network calls outside SQL, those two containers and local files.
* The payload must be deterministic for a given `runDate` and must enforce the calendar coverage check (Details §11).
* Unit tests run the payload against a local SQL container or an in-memory double inside the implementation's `tests/`. They never run against the private estate from the operator machine.

## 21. Network paths and data-plane access matrix (new)

### 21.1 Paths

| From | To | Path | Auth |
|---|---|---|---|
| Browsers | `workbench` | internet → environment public IP (NSG 443) | user token |
| Foundry Agent Service | APIM MCP servers | internet → APIM public gateway | project MI token, `Tools.<Agent>` |
| APIM | `mcp-adapters` | internet → external FQDN of the environment | `id-apim` token, Easy Auth `allowedApplications` |
| Container Apps, Function app, `ops-runner` | SQL, Storage (blob, queue, table), Key Vault | VNet → private endpoints in `snet-pe`, names resolved by the linked private zones | managed identity |
| Container Apps, Function app | Foundry, Entra, ACS, DTS, Document Intelligence, ACR, APIM ARM (kill-switch writer), Application Insights | VNet → internet egress through **default outbound access** (`defaultOutboundAccess` = `true` on both delegated subnets; **no NAT gateway**, proven from the job, the Flex app and a Container App by PR-11) **(changed)** | managed identity |
| Operator machine | ARM, Entra (Graph), ACR build, Foundry data plane (agent scripts), DTS dashboard, Log Analytics query, job start | internet | interactive MFA user, **or the certificate deployment service principal (changed, [ADR-007](../adr/ADR-007-deployment-identity.md))** |
| Operator machine | SQL, Storage, Key Vault **data planes** | **refused** (`DenyPublicEndpointEnabled`, `ForbiddenByConnection`, 403) | n/a |
| Function app (`workflow` publisher) **(new; opt-in, design only)** | Event Hubs namespace `evhns-cs22demo-<env>-<tok>`, hub `evh-workflow-events` | VNet → default outbound access → public namespace endpoint, **AMQP over WebSocket on 443** (5671 only after a lab proof of the `snet-func` egress); a namespace forced private by policy is a stop for user input | `id-workflow` Entra token, Data Sender at hub scope; local auth off |
| Fabric Eventstream **(new)** | the same hub (and `evh-diag` for Goal 1) | Fabric service → public namespace endpoint | workspace identity, Data Receiver at hub scope |
| Azure Monitor diagnostic export **(new; Goal 1 only)** | hub `evh-diag` | platform path | Branch A keyless **[verify]**; Branch B SAS rule `diag-export` referenced by resource ID (no key anywhere in the demo) |
| Fabric Real-Time dashboard and KQL queryset **(new; Goal 2)** | Log Analytics and Application Insights query endpoints (`ade.loganalytics.io`, `ade.applicationinsights.io`) | Fabric service → public query endpoints (`publicNetworkAccessForQuery: Enabled` required) | viewer or stored author identity **[verify]**; operator-only workspace |
| Guard Logic App **(new)** | ARM (`Microsoft.Fabric/capacities` read and suspend) | platform | system-assigned identity, `tf-fabric-suspender` at capacity scope |
| Operator machine **(new)** | Fabric REST API (`api.fabric.microsoft.com`), Fabric portal | internet | deployer (certificate service principal or interactive operator); no token persisted |

### 21.2 Who may do what on each data plane

| Data plane | Operator machine | `ops-runner` job | Apps and the Function app | Through ARM (operator, control plane) |
|---|---|---|---|---|
| SQL | **no** (network refused) | **admin**: schema, users by SID, seed, reset, directory sync, warm-up ping | own contained user; own schema plus listed read-only grants | server, database, admin property and private endpoint only; no data |
| Blob | **no** | write `scenario-packs` and `layout` | per container (§10.2, §12.2) | account, containers, immutability policy |
| Queue, Table | **no** | none | Functions host (`id-workflow`) only | account settings |
| Key Vault | **no** | none | `approval-service` signs; four verifiers read the public key | vault and the key `tf-approval-signing` as ARM resources |
| Foundry | yes (agent and connection scripts, with **Foundry User**) | none | `workflow` invokes agents (Cognitive Services User); `docs-service` calls DI and Content Safety (Cognitive Services User) | account, projects, deployments, guardrails |
| APIM | named values through ARM (create-if-absent hook; poll after every write) | none | `id-workflow` writes `tf-ks-*` only (custom role) | everything else in Bicep |
| DTS | dashboard (Durable Task Data Contributor) | none | `workflow` | scheduler and task hub |
| ACS | none | none | `workflow` sends with `tf-acs-email-sender` | service, email service, domain |
| ACR | `az acr build` and import | pull | pull | registry |
| Event Hubs **(new; opt-in)** | none (no data-plane role) | none | `workflow` sends to `evh-workflow-events` only (Data Sender, hub scope); the Fabric workspace identity receives | namespaces, hubs, conditional SAS rule by resource ID |
| Fabric Eventhouse **(new; opt-in)** | **yes**: the operator queries it in Fabric (a new operator data plane holding case state; accepted risk, security-posture §4) | none | none (no workload identity has a Fabric role) | capacity only; workspace and items through the Fabric REST API by hooks |

A Foundry account forced private by policy `AzTB 16` would turn the "Foundry, operator machine: yes" cell into "no" and break the agent scripts. That is a **stop for user input** (ADR-006), not something the `foundryPrivateEndpoint` parameter alone resolves. **G0 re-run:** the account stayed `Enabled` from create to the end of the run; no private endpoint is deployed.
