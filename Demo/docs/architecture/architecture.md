# Agentic Trade Finance demo: architecture

| Field | Value |
|---|---|
| Status | Current design. The revision history of this document is kept in the authors' private records and is not published. |
| Owner | azure-architect |
| Region and scope | subscription `<SUBSCRIPTION_ID>`, tenant `<TENANT_ID>`, **one resource group `rg-cs22demo-<env>-sdc` in `swedencentral`** (plus the platform-created Container Apps infrastructure group) |
| Posture | **Demo posture, synthetic data only.** Storage, Key Vault and SQL are reachable only through private endpoints (an organisational policy requires it). Foundry, API Management, Communication Services, Durable Task Scheduler, the container registry and the application ingress are public and protected by Entra ID and managed identity. No hub-spoke network, Application Gateway, WAF, Firewall, ExpressRoute or PIM. Not validated, not compliant, not production-ready. |

## Document set

| Document | Purpose | Audience |
|---|---|---|
| **architecture.md** (this file) | what the demo is, how its parts fit, what Gate G0 proved (§12) and the final contract values | everyone |
| [interfaces.md](interfaces.md) | **authoritative contracts**: services, routes, audiences, token rules, **step-up and gate signing (§4.4)**, events, approval tokens, kill switch, tools, schema ownership, roles, named values, configuration, write-sets, **`ops-runner` job (§20)**, **network and data-plane access matrix (§21)** | developers, iac-author |
| [resource-table.md](resource-table.md) | every Azure resource with name pattern, SKU, AVM module and version, parameters, roles, outputs, azd service; **network rows N1 to N12**; final parameter defaults | iac-author, deployer |
| [cost-and-teardown.md](cost-and-teardown.md) | priced idle and envelope (snapshot 2026-11-20), **measured G0 probe cost**, guardrails, `azd down` path, **teardown checklist (twelve items plus Foundry agents, Agent ID residue and deployer removal) with the proven deletion order** | user, deployer |
| [security-posture.md](security-posture.md) | endpoints (private and public) and their protection, keys, custom roles, accepted demo risks | security reviewer, user |
| [deviations.md](deviations.md) | the complete **15-item** HLD deviation register and labels; proposed items 16 and 17 (Fabric overlay, not built) and O12 | everyone, README and UI |
| [fabric-rti-design.md](fabric-rti-design.md) **(new)** | design only, opt-in: Fabric Real-Time Intelligence overlay (three goals, lifecycle and residue, security and viewer model, calendar-month cost envelope, spend guards, lab plan, future build backlog) | review panel, user, future iac-author and developer |
| [../adr/](../adr/README.md) | ADR-001 to **ADR-008** (ADR-008 Proposed) | reviewers, implementers |
| [../schematics/](../schematics/README.md) | **six** schematics (draw.io and Mermaid, SVG and PNG; 06 Mermaid only) | presenters, readers |

## 1. What the demo shows

A trade-finance documentary-credit presentation is designed to go through the HLD's control shape; the walking skeleton proves part of this (see "Gaps and open items" in the [README](../../README.md)). Documents are malware-scanned, checked for prompt injection and read by Document Intelligence; six GPT-5.1 agents on Foundry Agent Service (a GPT-6-sol trial on 2026-11-28 was rolled back, DEV-095, §12.5) propose fields, findings, a Sharia memo, a screening view, a payment instruction and a case summary; a deterministic Durable workflow owns states, gates and banking-day clocks; humans review and sign in a workbench; and the systems that act (hold release, refusal intake, payment hub) verify ES256 approval tokens signed through Key Vault before they act. Bank systems are simulated systems of record over a synthetic SQL dataset. The estate deploys with `azd` and leaves with `azd down` plus a standalone Entra removal.

Stages covered: intake and extraction (EP-01, EP-02), UCP 600 examination and G1 (EP-03), Murabaha and G2 with HSA referral and resume (EP-04), screening, holds and G3 (EP-05), second approval and settlement G4 (EP-06), deadlines and escalation (EP-07), evidence and replay (EP-08), agent stop control (EP-09).

## 2. Logical view

![Logical and component view](../schematics/01-context-components.svg)

Nine compute apps ([ADR-003](../adr/ADR-003-app-boundary.md)) plus one operations job:

| Component | Kind | Responsibility | HLD anchor |
|---|---|---|---|
| `workbench` | Container App (SPA + API) | the only place people decide; 11 persona projections; bank-systems console (read-only, role-scoped); notices feed; replay; stop and re-arm | D19 |
| `approval-service` | Container App | re-authentication check, SoD, ES256 signing through Key Vault, append-only token ledger, gate records | D5 |
| `workflow` | Functions Flex (VNet-integrated) + Durable Task Scheduler | one orchestration per presentation; states, gates, clocks, retries; runs agent steps; single writer of the kill switch; sends notices | D4, D16 |
| `docs-service` | Container App + ClamAV sidecar | intake, malware scan before any parser, SHA-256, Prompt Shields, Document Intelligence layout (cached by hash), extraction store, per-field review, page images | D7 |
| `mcp-adapters` | Container App | backend of the 8 MCP servers and 21 tools; deterministic citation checker, Murabaha sequence rules, rulebook search, case state | D6, D8, D10 |
| `sim-trade-finance`, `sim-core-banking`, `sim-screening`, `sim-payment-hub` | Container Apps | simulated systems of record; the hold-release API, refusal intake and payment hub verify approval tokens themselves | D5, D9, D11 |
| `ops-runner` (new) | Container Apps Job, manual trigger, no ingress | the operator's only path to the private SQL and Blob data planes: schema, SQL users by SID, seed, reset, directory sync, warm-up ([interfaces §20](interfaces.md)) | (operations; no HLD anchor) |
| Foundry account, 6 projects | AIServices (public, Entra only; no private endpoint) | one agent per project and identity; 2 GPT-5.1 Global Standard deployments (`gpt-51-general`, `gpt-51-exam`; the GPT-6-sol trial of 2026-11-28 was rolled back, DEV-095); guardrails and the `bl-tipping-off` blocklist; Document Intelligence and Content Safety (Prompt Shields) | D2, D3, D6 |
| API Management Developer | gateway, not VNet-injected | the single tool door: token validation, per-agent object-ID allow-list, kill switch, rate limit and `quota-by-key`; **gateway logs to Log Analytics (the only place a tool refusal is visible, §3.1)** | D6 |

Principles kept from the HLD: agents only propose; deterministic code and signed human decisions drive every transition; agents hold no approval; every human decision is verified by the system that acts; every transition is journaled in a hash chain; the RM sees neutral status only.

## 3. Runtime flows

### 3.1 Agent step and tool call

![Tool-call and auth chain](../schematics/02-tool-call-auth-chain.mermaid.svg)

1. `workflow` checks `tf.agent_switch` (kill switch layer 1, SQL through the private endpoint), writes a step lease, then calls the agent in its project through Responses with `agent_reference`, using its own identity (`id-workflow`) with **Cognitive Services User on the Foundry account** (the narrowest role PR-04 proved).
2. The agent calls its MCP server on API Management with the project identity's token (`Tools.<Agent>`). PR-04 observed a v2 token whose `aud` is the **client ID** of `tf-agent-tools-demo`, although the project connection names the App ID URI `api://tf-agent-tools-demo` as its audience; **an earlier walking-skeleton run also saw v1 tokens (`aud` = App ID URI, `iss` = `sts.windows.net`), so the policy accepts both audiences with a tenant-pinned issuer (A17)**. The policy validates tenant, audience (`tf-tools-audience` = client ID or `tf-tools-audience-uri` = App ID URI), role, object ID on the allow-list and `tf-ks-<agent>` = `running` (layer 2), applies the rate limit and `quota-by-key`, then calls `mcp-adapters` on its **external FQDN** with API Management's identity (`Svc.Apim`, `client-id` = `id-apim`).
3. `mcp-adapters` accepts only `id-apim` at the edge (Easy Auth `allowedApplications`), checks that `x-tf-agent` owns the server and that a lease exists, then calls the backend with its own identity (`Svc.Adapters`). It answers within 90 s or returns `pending`.
4. Action tools raise an MCP approval request; the workflow's deny-by-default `approval_policies` decide. The proposal returns as strict JSON; post-checks run; the journal records the Foundry run ID. PR-05 measured one full round trip (list tools, approval request, tool call, message) at 4.3 s.
5. **(new) Refusals are masked.** Foundry reports an APIM 401 or 403 to the caller as `400 A user error occurred while executing a tool call` (or 424), never as 401 or 403 (G0 finding 7). `workflow` therefore treats any tool-call error as a failed step (`agent_step_failed`, retry policy, then `MANUAL_QUEUE`) and never infers "stopped" or "not allowed" from the Foundry status. The cause is read from the APIM gateway logs (`ApiManagementGatewayLogs` in Log Analytics), which Bicep enables (resource-table row 26). The negative tests (agent B, kill switch, missing token) assert on those logs, not on the Foundry status.
6. **(new) Rate limits and transport errors.** A model `429` drops the conversation and retries the whole step with a fresh one (`retry-after` honoured, at most three step retries); intermittent TLS errors on REST calls are retried with backoff, never by relaxing verification ([interfaces §6.2a](interfaces.md)). `gpt-51-general` runs at **500K TPM** (750K in the `demo` environment) and `gpt-51-exam` at **250K TPM** (§12.5; changed an earlier revision, DEV-006; restored with GPT-5.1 on 2026-11-28, DEV-095).

### 3.2 Human decision and verification by the acting system

1. The user signs in the workbench; for a gate, a stop or a re-arm the SPA forces re-authentication (`prompt=login` with a positive `max_age` of 180 s; **(changed)** it was `max_age=0`, which looped back to the credential prompt during a multi-step Temporary Access Pass sign-in, probable cause) and obtains a fresh v2 access token for `tf-workbench-demo` (`aud` = workbench client ID) that carries `auth_time`. `prompt=login` is what forces the fresh credential step; the SPA refuses a token whose `auth_time` is older than 240 s and `approval-service` still requires ≤ 300 s. PR-09 observed a fresh `auth_time` (3 s old). The token has no `amr` claim, so the demo cannot show that MFA was used; the honesty label says so.
2. Workbench calls `POST /approvals/sign` with its own token and the user's token in `X-TF-User-Assertion`. `approval-service` validates the user token itself, checks role, `auth_time` ≤ 300 s, gate state and SoD, signs through Key Vault (private endpoint) and stores the token.
3. Workbench raises the event on `workflow` with the `token_id`. The acting system (workflow, refusal intake, hold-release API or payment hub) verifies the token with the Key Vault public key, its own audience, `evidence_hash`, role and an SoD check on a signer set it rebuilds from verified tokens, then consumes the nonce in its own table ([ADR-005](../adr/ADR-005-approval-token-trust-model.md)).

### 3.2a Gate signing in tests: `signingMethod = recorded-interactive` (new)

PR-09 decided the method: the password flow is refused for demo users (`AADSTS50079`, MFA required) and an unattended browser would hit the same MFA prompt, so **no password flow and no unattended sign-in is used**. The scenario runner signs gates in a **recorded interactive operator session**: it drives the real workbench in a headed browser, pauses at every Entra prompt (first sign-in of each persona, `prompt=login` with no `max_age`, and every step-up, `prompt=login` with a positive `max_age`, default 180 s, `TF_STEPUP_MAX_AGE` in the runner), and the operator completes the sign-in for that demo user (with the persona's Temporary Access Pass, deviation O9, or MFA). The runner refuses a step-up token whose `auth_time` is older than 200 s. The runner never handles a password, never requests a user token itself and never signs with an app token. For each gate it records the scenario ID, run ID, `presentation_ref`, gate, `token_id` (`jti`), approver `oid`, `auth_time` age at signing, Durable instance ID and Foundry run IDs, plus a browser trace with credential fields masked. Gate scenarios are never skipped; a gate scenario without that record counts as failed. Contract: [interfaces §4.4](interfaces.md).

### 3.3 Stop and re-arm

The workbench forwards the user token to `workflow`, which validates role and step-up itself and then writes both kill-switch layers, `tf-ks-<agent>` (custom role scoped to the six named values, through ARM over internet egress) and `tf.agent_switch`, and the journal, in the order below. Stop: `ModelOwner` or `HeadTradeOps`; re-arm: `HeadTradeOps`. Re-provisioning never re-arms because `tf-ks-*` are created only if absent by a hook ([ADR-002](../adr/ADR-002-kill-switch-writer.md)).

**(changed)** An APIM named-value `PUT` is asynchronous (HTTP 202): a read straight after it can still show the old value (G0 finding 8). Therefore a **stop** writes `tf.agent_switch` first (immediate effect on the next step), then the named value, and polls it until it reads `stopped`; a **re-arm** writes the named value first, polls until it reads `running`, and only then clears `tf.agent_switch`. The journal entry carries `confirmed: true` only after the read-back matches. Order, poll interval and timeout: [interfaces §8](interfaces.md).

### 3.4 Clocks and notices

No demo clock. Seeded dates are relative to the run date through a banking calendar (Dubai). On start the orchestrator fires overdue escalations (`caught_up: true`) and chains durable timers of at most 5 days. Notices go to the in-app feed and through ACS Email (managed identity) with case reference, gate, deadline and link only, after the tipping-off filter.

### 3.5 Operator operations (new)

The operator signs in interactively with MFA (tenant policies on writes and deletes; G0 re-run confirmed that interactive `az` writes and deletes succeed under them) and runs `azd up`, the hooks and the scripts. **(changed) Deployment identity ([ADR-007](../adr/ADR-007-deployment-identity.md)):** with `DEMO_AUTH_MODE=Spn` the same commands run unattended as the certificate service principal `tf-demo-deployer-<env>` (subscription Owner plus Microsoft Graph application permissions for the demo's app registrations, users and role grants), because the two MFA policies apply to user sign-ins only; interactive mode stays the default, and persona gate signing is always interactive. Walking-skeleton earlier runs ran in service-principal mode. Control-plane work (ARM, Entra, ACR build, APIM named values, Foundry agent scripts with the deployment identity's **Foundry User** role) runs from the operator machine. **Every SQL and Blob data-plane step** (schema, SQL users, seed, reset, directory sync, warm-up ping, pack upload) runs in the `ops-runner` job, started with `Invoke-OpsRunner` ([interfaces §20](interfaces.md)); G0 measured 0.4 to 0.7 s to start, 28 to 44 s to run and 1 to 3 minutes until the result is in Log Analytics. The operator machine never reaches SQL, Storage or Key Vault data planes; the Key Vault key and every container are ARM resources.

**(new) Function app deployment.** The Function app code is deployed with `azd deploy workflow`; if that call fails, the fallback is `az functionapp deployment source config-zip`, which G0 proved through the private deployment container (149 s and 121 s). `az functionapp deploy` is **never** used: it returned 502 on Flex twice before creating a deployment record. The azd path is re-proven in the walking skeleton **[GS]** (an earlier run was blocked by lockfile hashes, DEV-019, fixed for an earlier run).

**(new) Hook chain as built.** `preprovision` (tenant, principal, Entra apps and users, `APIM_KILLSWITCH_READY`; the Foundry name salt `FOUNDRY_NAME_SALT`, then the resource group and ACR through the bootstrap template and the import of the pinned ClamAV image by digest) → Bicep (MCP APIs get a 503 bootstrap policy on a fresh estate; the `docs-service` sidecar runs the ACR copy from the first provision) → `postprovision` (0 Foundry blocklist items, 1 **read-only check of the ClamAV digest in ACR**, 2 `ops-runner` image, 3 app roles, 4 SQL through the job, 5 and 6 `tf-ks-*` and their writer role, 7 arm the generated MCP policies, 8 flags) → `predeploy` (refuses unless policies are armed and the job image exists) → `azd deploy` → `postdeploy` (agents and connections; seed on request). Teardown: `predown` (guard, snapshot, delete Foundry agents) → `azd down --force --purge` → `postdown` (an earlier revision: also clears `FOUNDRY_NAME_SALT`, resets `DEMO_WARM` and deletes the resource-group budget) → `verify-teardown` ([cost-and-teardown §6](cost-and-teardown.md)). Before Gate B the walking-skeleton harness also saves every generated MCP policy on the standing policy-probe API Management (deviations O5).

### 3.6 Intake, manual-queue resume and manual payment release (new)

**Intake.** TradeOps registers the presentation, which starts the orchestration and the five-banking-day clock at once. The documents follow: each upload (or register-from-pack call) is malware-scanned and hashed by `docs-service` when it is stored, but nothing is analysed yet. The case stays in `RECEIVED` until TradeOps presses **"Submit for examination"** (`POST /api/presentations/{ref}/submit`, refused with `NO_DOCUMENTS` when nothing is registered) or the last pack document is registered with `complete_intake: true`; the workbench then raises `intake_complete` and the workflow runs layout, Prompt Shields and the extraction agent. The clock is never paused: if the next escalation instant comes before the submission, the escalation fires as usual and the case enters the manual queue (`INTAKE_NOT_COMPLETED`), still waiting for the submission. This closes the intake race of the implementation, where analysis could start before any document existed ([interfaces §6.1, §6.2](interfaces.md)).

**Manual-queue resume.** `ExamTeamLead` or `HeadTradeOps` asks for a case's failed step to run again from the deadline queue (step-up, one case per request). The workbench forwards the user token; the workflow checks role, step-up, the kill switch, the per-presentation bound `TF_MANUAL_RESUME_MAX` and that the case is in the manual queue, journals the request with the person's `oid`, and the orchestrator runs **only what failed** (a new step ID for an agent step, so a fresh conversation). A refused signature, a refused payment or a rejected refusal package is never retried. Failed steps now park the case instead of ending its orchestration ([interfaces §6.2b](interfaces.md)).

**Manual payment release.** When the hub refuses the release agent's instruction (expired fee quote, open hold, re-screen hit), the case waits in `manual_payment`. `PaymentsOps` releases the instruction by hand at the hub through the workbench (the hub re-runs its own checks); the workbench then raises `payment_manually_released` with the instruction ID, and the workflow re-reads the hub before it accepts: only a released instruction of that presentation completes the case to `RELEASED` and the seal.

## 4. Workflow state machine

![Presentation workflow state machine](../schematics/03-presentation-state-machine.svg)

`RECEIVED → EXTRACTED → UNDER_EXAMINATION → AWAITING_DECISIONS → CLEARED → RELEASED | REFUSED → SEALED`; G2 `refer_to_HSA` parks in `AWAITING_HSA_RULING`, resumed by an `endorsed` ruling or closed by `rejected` (`CLOSED_NO_RELEASE → SEALED`, no payment). Overlays `HOLD`, `STOPPED`, `MANUAL_QUEUE`. G3 has one outcome (release); no decision keeps the hold. G4 applies above USD 100,000 equivalent (fixed synthetic FX) and the approver must not be an earlier signer. `RECEIVED` now includes the intake wait: nothing is analysed until `intake_complete`, and an unsubmitted case enters `MANUAL_QUEUE` (`INTAKE_NOT_COMPLETED`) at its next escalation while it keeps waiting. A case in `MANUAL_QUEUE` waits where it failed until a `manual_resume` runs the failed step again (bounded by `TF_MANUAL_RESUME_MAX`); the automatic G4 re-open is bounded by `TF_G4_MAX_REOPENS` (default 3). No new state was added. Events and payloads: [interfaces §6](interfaces.md).

## 5. Deployment view

![Deployment view](../schematics/04-deployment-resources.svg)

* **Landing zone:** `none-with-rationale`. A single sandbox resource group with one VNet, no hub or spoke, no platform subscription; the HLD's ALZ placement (HLD 3.5) is out of scope for a removable demo and is covered by deviations 3, 4 and 9.
* **Network:** see §5.1 to §5.3 ([ADR-006](../adr/ADR-006-private-networking-under-mg-policy.md)).
* **Compute:** Container Apps workload-profiles environment on the Consumption profile only, VNet-integrated with external ingress (8 apps, min 0, max 3, `demoWarm` for a demo window, plus the `ops-runner` job; **every app listens on port 8000 from the first provision, an earlier revision**); Functions Flex (always-ready 0, max 4), VNet-integrated, with Durable Task Scheduler **Consumption** (G0: a durable orchestration with two chained timers completed from the VNet-integrated Flex app); one catch-all HTTP trigger dispatches the workflow API.
* **AI:** one AIServices account (named `aif-cs22demo-<env>-<salt>` with a per-estate random salt, deviations O3; **public, Entra only, no private endpoint**: policy `AzTB 16` did not act in G0), six projects (Basic setup), `gpt-51-general` and `gpt-51-exam` (gpt-5.1 `2025-11-13`, GlobalStandard, `NoAutoUpgrade`; **(2026-11-28, DEV-095)** restored after the GPT-6-sol trial, `gpt-6-sol-general` / `gpt-6-sol-exam`, which was rolled back, see §12.5). Capacity default **500K / 250K TPM** (750K general in the `demo` environment), from the regional `OpenAI.GlobalStandard.gpt-5.1` quota limit of 1,000K in swedencentral; GlobalStandard is pay-per-token, so capacity adds no standing cost. Guardrails `rai-tf-strict` and `rai-tf-strict-outbound` and the `bl-tipping-off` blocklist are in Bicep; **the 38 blocklist items are written by `postprovision`** (ARM what-if cannot read them). Agents are created by `postdeploy` and deleted by `predown` ([interfaces §9.1](interfaces.md)).
* **Data (private):** SQL serverless (`GP_S_Gen5`, 0.5 to 2 vCore, auto-pause 60 min, 10 GB, Entra-only, admin = `id-ops-runner`; ledger append-only tables proven on serverless), **one** storage account for data and the Functions host (containers per [interfaces §10.2](interfaces.md); container-scoped host roles proven, G0 Q7), Key Vault with the signing key only (**`networkAcls.bypass` `AzureServices`**, required for the ARM key create); all three with `publicNetworkAccess` Disabled and private endpoints.
* **Integration (public):** API Management Developer (1 unit, user-assigned identity, not injected, **gateway logs to Log Analytics**), ACS Email with an Azure-managed domain (sender role: custom `CommunicationServices/Read` + `Write`), ACR Basic (**an earlier revision: public with network default action `Allow` and no network rule set, because Basic rejects any rule set; admin user and anonymous pull off; pull by `AcrPull` only**).
* **Governance:** Log Analytics with a 1 GB daily cap, Application Insights, budget USD 300 per month with alerts, tags `workload=cs22-demo`, `data=synthetic-only`, `teardown=azd-down` (G0: no policy requires another tag). **(changed; project decision)** The demo resource groups, not the resources, also carry the tenant governance policy opt-out tags `SecurityControl`, `TrustControl`, `Automation`, `CostControl` = `Ignore` (deviations O4).
* **Outside the estate (new):** a standing Consumption API Management in `rg-tfdemo-policyprobe` that compiles the generated MCP policies before a provision (about USD 0 idle; removed at the final cleanup), the deployment service principal and the subscription deployment records ([resource-table §9](resource-table.md#9-standing-resources-outside-the-estate-new)).
* **Entra objects** (3 app registrations, 11 users, app-role assignments) are created by scripts and hooks under the deployment identity, never by Bicep; `tf-ks-*` are created by the `postprovision` hook; SQL users are created by the `ops-runner` job. Foundry creates one Entra agent identity per agent itself; the demo does not use it ([interfaces §3](interfaces.md)).

Full inventory: [resource-table.md](resource-table.md).

### 5.1 Address plan (new)

| Range | Name | Delegation | Holds | Sizing rule |
|---|---|---|---|---|
| `10.60.0.0/22` | `vnet-cs22demo-<env>` | | the three subnets and a reserved range | Azure-provided DNS (resolves the linked private zones) |
| `10.60.0.0/24` | `snet-cae` | `Microsoft.App/environments` | Container Apps environment (8 apps, `ops-runner` job) | workload-profiles minimum `/27`; `/24` for 8 apps × 3 replicas, job executions and platform-reserved addresses |
| `10.60.1.0/26` | `snet-func` | `Microsoft.App/environments` (own subnet, not shared) | Flex Function app integration | guidance `/27` for one app, `/26` with headroom |
| `10.60.1.64/27` | `snet-pe` | none | 5 private endpoints (+1 Foundry contingency) | 27 usable addresses |
| `10.60.1.96/27`, `10.60.3.0/24` | free | | | |
| `10.60.2.0/24` | reserved | | follow-up: VNet-injected APIM (ADR-006 Option D) | |

NSGs: `nsg-cae` allows inbound TCP 443 and 80 from `Internet` (external ingress) plus default rules; `nsg-func` and `nsg-pe` keep the default rules (no inbound internet allow). Egress **(final)**: `defaultOutboundAccess` = `true`, set explicitly on `snet-cae` and `snet-func`. PR-11 proved egress to Entra, Foundry, Document Intelligence and ACS from the job, the Flex app and a Container App with this setting, so **no NAT gateway is deployed**. The `natGateway` parameter stays (default `false`) only as a contingency if the platform or a policy later removes default outbound access. The first run's "NAT needed" was a false negative caused by a missing Easy Auth `allowedApplications` list (D21).

### 5.2 Private endpoints and DNS (new)

| Target | Group ID | Private DNS zone | `publicNetworkAccess` |
|---|---|---|---|
| Storage `stcs22demo<env><tok>` | `blob`, `queue`, `table` | `privatelink.blob.core.windows.net`, `privatelink.queue.core.windows.net`, `privatelink.table.core.windows.net` | **Disabled** (default action Deny) |
| Key Vault `kv-cs22demo-<env>-<tok>` | `vault` | `privatelink.vaultcore.azure.net` | **Disabled**, default action Deny, **`bypass` `AzureServices` (new)**: with `None`, ARM's key `PUT` is refused (`ForbiddenByConnection`, D9); with `AzureServices` the key is created and the operator machine is still refused |
| SQL server `sql-cs22demo-<env>-<tok>` | `sqlServer` | `privatelink.database.windows.net` | **Disabled**, no firewall rule |
| Foundry account | none (**not deployed**; `foundryPrivateEndpoint` = `false`) | (`privatelink.cognitiveservices.azure.com`, `privatelink.openai.azure.com`, `privatelink.services.ai.azure.com` only if a later project decision enables it) | **Enabled**; G0: stayed `Enabled` from create to end of run, `AzTB 16` did not act; a later flip to `Disabled` is a stop for user input |

Each zone is linked to the VNet (no auto-registration); each endpoint has a DNS zone group, so records are managed by the platform, not by scripts. G0 measured every private FQDN resolving into the endpoint subnet and connecting in 3 to 11 ms from the job, the Flex app and a Container App. Deletion: a zone can be deleted only after its VNet link delete has **finished** (D25); the teardown waits for the link operation rather than deleting the zone straight after (cost-and-teardown item 11).

### 5.3 Public paths that remain (new)

| Service | Why public | Protection |
|---|---|---|
| API Management Developer (not injected) | Foundry Agent Service (Microsoft-managed) must reach the MCP servers | `validate-azure-ad-token` (audience = tools client ID **or App ID URI, tenant-pinned v1 or v2 issuer, an earlier revision**), object-ID allow-list, kill switch, rate limit, `quota-by-key`; G0: agent A 200, agent B 403, no token 401, kill switch 403 |
| Container Apps ingress (8 apps) | browsers reach the workbench; the non-injected APIM reaches `mcp-adapters` on its external FQDN | Easy Auth on every non-workbench app with **`allowedApplications` = the caller client IDs (required: without it Easy Auth returns an empty 403 to every app-only token, G0 D21)** and `allowedAudiences` = {client ID, App ID URI}; in-code route roles |
| Function app | the workbench and `sim-screening` call its HTTP API | Easy Auth with the same lists plus in-code validation; no keys |
| Foundry, ACS, DTS, ACR | consumed as managed services over Entra; ACR private would need Premium | Entra only, local auth off; G0 PR-10: no policy forced any of them private (DTS has an IP allow-list `0.0.0.0/0` and no `publicNetworkAccess` property; ACS has none) |

The APIM trade-off and the internal-environment alternative are recorded in [ADR-006](../adr/ADR-006-private-networking-under-mg-policy.md).

### 5.4 Fabric Real-Time Intelligence overlay (new)

**Design only, opt-in, default off; [ADR-008](../adr/ADR-008-fabric-rti-integration.md) Proposed.** Full design: [fabric-rti-design.md](fabric-rti-design.md); flows: [schematic 06](../schematics/06-fabric-rti-flows.mmd).

* **Goal 2 (first build step):** a Real-Time dashboard and KQL queryset read the existing Log Analytics workspace and Application Insights in place through the Azure Monitor data source. Retrieval only, no Activator, operator-only, needs a running capacity (F2 candidate).
* **Goal 3:** the workflow publishes an allow-listed envelope for every committed journal entry, **after commit and best-effort**, to its own Event Hubs namespace (local auth off; `id-workflow` Data Sender at hub scope); an Eventstream (workspace identity) lands it in an Eventhouse; `seq` gaps mean lost envelopes; the `EventRecorder.record` contract, the journal and SQL are unchanged.
* **Goal 1 (conditional):** diagnostic export of APIM `GatewayLogs` (optionally `FunctionAppLogs`; both "Costs to export: No") to Event Hubs; keyless if lab R1 allows, else a user-accepted SAS rule on a diagnostics-only namespace, else not built; Azure Monitor alert rules on Log Analytics are the default alert path.
* **Capacity:** new `Microsoft.Fabric/capacities` in swedencentral, F4 planning value (F2 measured), overage Disabled, life follows the estate, runs only in declared windows of at most 24 hours, guarded by a window-hours ledger and a dead-man-switch Logic App. Zero new ARM outputs.
* **Lifecycle:** workspace and items created and hard-deleted by the azd hooks through the Fabric REST API; the soft-deleted workspace and the workspace-identity service principal are reported residue (deviation 14 extended).
* **Viewer model:** every Fabric surface is operator-only; the agent-tool Fabric ban is unchanged.
* **Cost:** planned overlay about USD 41 (F4) or 29 (F2) per calendar month; worst admissible about USD 130; against the USD 500 standing budget (D9) the worst case does not fit on one basis, so the envelope is open item E-1 until the lab measures it.

## 6. Identity and trust

![Identity, roles and trust](../schematics/05-identity-roles-trust.svg)

### 6.1 Auth chain

| Hop | Caller identity and token | Callee checks (edge) | Callee checks (code) |
|---|---|---|---|
| Human → workbench | user, auth code + PKCE, v2 access token with `aud` = `tf-workbench-demo` client ID, persona role; step-up `auth_time` for signing, stop, re-arm (`prompt=login` with `max_age=180`, never `max_age=0`; PR-09) | none (SPA host) | `tfdemo_common.auth`: signature, `iss`, `tid`, `aud` ∈ {client ID, App ID URI}, user token only, route role |
| Workbench → approval-service, docs-service, sim-* console, workflow | `id-workbench`, app token for `tf-platform-demo`, `Svc.Workbench`; plus the user token in `X-TF-User-Assertion` where a human acts | Easy Auth: audience and `allowedApplications` | app token only, route role; forwarded user token validated by the callee |
| Workflow → approval-service, docs-service, sim-*, Foundry, APIM named values, ACS | `id-workflow`; `Svc.Workflow` for apps; Azure RBAC: **Cognitive Services User** (Foundry account), `tf-killswitch-writer` (APIM), **custom ACS sender role**, DTS, storage, Key Vault public-key read | Easy Auth on apps; RBAC on Azure resources | route role; token verification of approvals |
| Agent → APIM | Foundry project system-assigned identity, resource `api://tf-agent-tools-demo`, role `Tools.<Agent>`; **v2 (`aud` = tools client ID, PR-04) or v1 (`aud` = App ID URI, an earlier skeleton run)** | `validate-azure-ad-token` (both audiences, tenant-pinned issuer), object-ID allow-list, `tf-ks-<agent>` | n/a |
| APIM → mcp-adapters (external FQDN) | `id-apim`, `Svc.Apim`; headers `x-tf-agent`, `x-tf-agent-oid` | Easy Auth: only `id-apim` | role, server ownership, step lease |
| mcp-adapters → docs-service, sim-* | `id-mcp-adapters`, `Svc.Adapters` | Easy Auth | route role |
| sim-payment-hub → sim-screening; sim-screening → workflow | `id-sim-*`, `Svc.BankSystems` | Easy Auth | route role |
| Every service → SQL, Storage, Key Vault | its own user-assigned identity, **through the private endpoints** | private network + Entra RBAC; SQL contained user (by SID) | schema grants; container and key scopes |
| Operator → `ops-runner` job | interactive MFA user or the deployment service principal (ADR-007), ARM `jobs/start` | ARM RBAC (deployment identity only) | job identity is the SQL admin; arguments non-secret |

### 6.2 Who may do what (summary)

| Capability | Only these identities |
|---|---|
| Sign an approval | `id-approval-service` (`Key Vault Crypto User` on the key) |
| Read the public key to verify | `id-workflow`, `id-sim-payment-hub`, `id-sim-core-banking`, `id-sim-trade-finance` (custom `tf-key-public-reader`) |
| Write the kill switch | `id-workflow` (custom `tf-killswitch-writer` on the six `tf-ks-*`) |
| Call `mcp-adapters` | `id-apim` |
| Call an MCP server | the agent's own project identity |
| Invoke agents | `id-workflow` (**Cognitive Services User** on the Foundry account, role ID `a97b65f3-24c7-4388-baec-2e87135dc908`) |
| Create agents and project connections | the deployment identity (operator or service principal; **Foundry User**, formerly "Azure AI User", role ID `53ca6127-db72-4b80-b1b0-d745d6d5456d`, assigned by ID) |
| Create and remove the demo's Entra objects | the deployment identity: the interactive operator, or the certificate service principal with Graph application permissions (ADR-007). No workload identity holds a Graph permission |
| Delete Foundry-created agent identities and blueprints left behind | a Global Administrator or Agent ID Administrator only (manual `adminSteps`; the scripts report them) |
| Send notice email | `id-workflow` (custom `tf-acs-email-sender`: `Microsoft.Communication/CommunicationServices/Read` and `/Write` on the ACS resource) |
| Get any token for `tf-agent-tools-demo` or `tf-platform-demo` | only identities that hold one of its app roles (`appRoleAssignmentRequired` = true; Entra refuses the token request of a role-less identity with `invalid_scope`) |
| Administer SQL (schema, users, seed) | `id-ops-runner` only, started only by the deployment identity (operator or deployment service principal) |
| Resume a manual-queue case **(new)** | `ExamTeamLead` or `HeadTradeOps` with step-up, through the workbench and `workflow`; bounded per presentation |
| Complete a case after a manual payment release **(new)** | `PaymentsOps` releases at the hub; the case completes only when `workflow` reads the release from the hub itself |
| Reach a data-store data plane from outside the VNet | nobody |
| Read secrets | nobody: no secret is stored (demo-user passwords are shown once; DPAPI file only with the smoke flag) |

Full matrix: [interfaces §12](interfaces.md) and the data-plane matrix in [interfaces §21](interfaces.md). Edge authentication per app: [interfaces §5](interfaces.md). Middleware and route registry: [interfaces §4](interfaces.md).

### 6.3 Segregation of duties

Server-side, compared by `oid`, with an independent second check in the acting system: editor of a finding ≠ its approver (team lead holds `Examiner` and is the checker); G3 only `Compliance.Officer`; the same person cannot sign G2 and G3; G4 approver not among earlier signers; single-use nonces per acting system; agents hold no approval. Detail: [interfaces §18](interfaces.md).

## 7. Data view

One SQL serverless database with one schema per owner (`tf`, `wf`, `doc`, `tfs`, `cbs`/`aml`, `scr`, `pay`, `apr`, `dir`); each service is a contained user (created by SID by the job) with grants on its own schema plus listed read-only grants. Every direct cross-schema read is a **demo shortcut** with a label ([interfaces §10.3](interfaces.md)); no cross-schema write exists (the approved case is written by `sim-trade-finance` through its own API). The workflow reads other schemas through eleven narrow dbo-owned views in `wf` (ownership chaining; no grant on the source schemas). **(changed)** The workbench, which holds `SELECT` on schema `wf`, is explicitly denied those views (§13 Q18 answered) and holds **no SQL write at all**: its `dir` defaults are inserted by the job's `schema` mode, and every change it makes goes through a service API. One storage account: containers `scenario-packs` (written by the job, read by `docs-service`), `docs`, `layout` (Layout cache by SHA-256), `evidence` (unlocked immutability), `exports`, and the three Functions host containers. Schema changes go through `Demo/data/schema/ext/<phase>/` with exactly one writer per folder ([interfaces §17](interfaces.md)) and are applied by the job's `schema` mode.

## 8. Non-functional design

| Concern | Design |
|---|---|
| Cost | APIM Developer about USD 48 per month and private endpoints plus zones about USD 39 per month dominate; idle about **USD 99 per month**; budget USD 300; tear down between sessions; the G0 probe estate cost about USD 2 to 4 for 3 h 45 min; the development runs of the deployment harness cost about USD 20 to 25 in total (Cost Management, read-only); the warm demo window adds about USD 0.10 to 0.30 per hour ([cost-and-teardown.md](cost-and-teardown.md)) |
| SQL pause | 0.5 vCore floor, auto-pause 60; `/healthz` never touches SQL; no polling; warm-up only through the job's `sql-ping` (K1) |
| Cold start within the 100 s MCP limit | `demoWarm`, warm-up script (health routes, `ops-runner` `sql-ping`, ClamAV load), ClamAV signatures baked into the image, 90 s tool budget with `pending`; measured from cold (C7): **76.3 s in an earlier skeleton run (pass, below 90 s), an earlier revision**. **(changed; project decisions)** The demo runs **warm**: `DEMO_WARM=true` keeps the six `warm: true` apps at one replica and `warm-up.ps1` resumes SQL and wakes `docs-service` last; GS-05 is gated on the warm estate (register to first tool 200 in 33.5 s, an earlier run); the fully cold figure (38.3 s) is information only, and the SQL-resume cold case is not tested (deviations O1). Warm reference from G0: one MCP round trip with an approval 4.3 s; Document Intelligence layout of 2 pages 4.6 s |
| Throughput | **(changed, DEV-006; GPT-6-sol trial rolled back 2026-11-28, DEV-095) `gpt-51-general` 500K TPM, `gpt-51-exam` 250K TPM by default; the `demo` environment sets `gpt-51-general` to 750K (DEV-007, whole regional quota)** (an earlier revision: 250K each after model 429s in an earlier skeleton run: the about 47K-prompt extraction call still got 429s on an idle 250K deployment because of short-window enforcement; quota limit 1,000K, 750K used); runner concurrency cap 2; agent steps in flight per model deployment capped at 2 with a slot wait of 180 s (`TF_AGENT_STEP_MAX_CONCURRENCY`, `TF_AGENT_STEP_SLOT_WAIT_S`: Bicep parameters and optional azd variables since 2026-11-28, DEV-116, defaults equal to the code defaults; the evaluation raises the cap to 4); 429 handled by backoff within a per-step budget of **600 s** (`TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`, which also counts the Foundry-internal 429 holds of 32 to 187 s) ([interfaces §6.2a](interfaces.md)) |
| Idempotence | second what-if limited to the known-noise list (policy-added diagnostic settings included; rules W01 to W28 after an earlier skeleton run); `tf-ks-*` create-if-absent; azd "exists or latest image"; job modes idempotent (C9c); ARM deployment names deterministic and unique per template (`<parent module>-<resource>`, ≤ 64 characters; an earlier run failed on a duplicate SQL deployment name) |
| Observability | Application Insights for apps and Foundry tracing (linked by script if needed); job output to Log Analytics; journal entries carry Foundry run IDs; content capture off or sampled; **APIM gateway logs (`azuremonitor` logger, service diagnostic and a diagnostic setting with the `GatewayLogs` category) are mandatory, because Foundry hides APIM 401 and 403 behind a 400 or 424** |
| Network | data stores private; egress by explicit default outbound access (**no NAT gateway**, proven by PR-11); private DNS by zone groups ([ADR-006](../adr/ADR-006-private-networking-under-mg-policy.md)) |
| Deployment identity | **(changed)** the certificate service principal `tf-demo-deployer-<env>` (`DEMO_AUTH_MODE=Spn`; subscription Owner and Graph application permissions; [ADR-007](../adr/ADR-007-deployment-identity.md)) or the interactive MFA user (default); the MFA policies apply to users only |
| Deployment client | `azd deploy` for all services; Function app fallback `az functionapp deployment source config-zip`; never `az functionapp deploy` (502 on Flex) |
| Teardown | **(changed)** `predown` (guard, snapshot, **delete every demo Foundry agent**), `azd down --force --purge`, `postdown` (with the delegated-subnet retry, window 45 minutes because the environment delete took 25.7 minutes in G0; Entra removal by recorded IDs, confirmed in `deletedItems`), `verify-teardown` (twelve items plus the **Agent ID residue report with `adminSteps`** for the administrator) |

## 9. Design decisions taken in this phase (beyond the details file)

| # | Decision | Rationale | Recorded in |
|---|---|---|---|
| 1 | Token version 2 on all three registrations; validators accept `{clientId, appIdUri}`; **`tf-tools-audience` = the tools client ID (confirmed)** | finding, confirmed by PR-04 for the tools and platform resources: v2 `aud` = client ID | interfaces §2, §13 |
| 2 | User-assigned identity per compute app, APIM and the job (11). **Required, not optional:** G0 showed that Container Apps Easy Auth refuses every app-only token unless `allowedApplications` lists the caller's client ID, so client IDs must exist before the callees deploy. Interfaces §12.1 is the authority over plan text that says "system-assigned" | Easy Auth caller lists need client IDs before deploy; avoids a `workflow` ↔ `sim-screening` cycle; roles exist before first start | interfaces §12.1 |
| 3 | New app role `Svc.BankSystems` | payment hub re-screens through `sim-screening`; screening notifies `workflow` of list changes without SQL polling | interfaces §3 |
| 4 | Kill-switch role assigned by the hook at named-value scope | the named values do not exist when Bicep runs | ADR-002 |
| 5 | **(confirmed)** One storage account for data and the Functions host; host Blob Data Owner scoped to the three host containers | five private endpoints instead of eight; keeps the rule that the host role must not cover documents and evidence; **G0 Q7 passed** (host start, keys, Durable start, redeploy), so the second-account fallback is dropped | resource-table rows 10 to 12; interfaces §19 row 10 |
| 6 | Container Apps logs via `azure-monitor` destination and diagnostic settings | avoids the Log Analytics shared key | resource-table row 7 |
| 7 | `/healthz` is the only anonymous route on every app and touches nothing | warm-up and probes without waking SQL or weakening auth | interfaces §1 |
| 8 | Narrow read-only views (`wf.v_case_state`, `apr.v_gate_status`) and new tables (`wf.used_nonce`, `tfs.used_nonce`, `wf.finding_decision`) | nonce per acting system; SoD source for G1 maker-checker; narrow cross-schema reads | interfaces §10, §19 |
| 9 | **(new)** Address plan `10.60.0.0/22` with three subnets and a reserved APIM range; NSG per subnet | platform minimums with headroom; follow-up without re-addressing | §5.1; resource-table §2.1 |
| 10 | **(new)** `ops-runner` job contract with batched modes, non-secret arguments, redacted JSON-lines output | single in-VNet data-plane path without a jump host (plan D19) | interfaces §20 |
| 11 | **(new)** `docs-service` reads `scenario-packs` (register-from-pack intake) | the operator machine can no longer download packs; intake is still a workbench action | interfaces §10.2, §19 row 16 |
| 12 | **(new)** Container Apps infrastructure group named `rg-cs22demo-<env>-sdc-cae` | a predictable name for teardown verification | resource-table row 7; cost-and-teardown item 12 |
| 13 | **(new)** `id-workflow` invokes agents with **Cognitive Services User** at the Foundry account | narrowest role PR-04 proved (first rung of the ladder); one assignment instead of six | interfaces §12.2; resource-table §4, §5 |
| 14 | **(new)** Built-in roles are assigned **by role definition ID**, never by display name | "Azure AI User" was renamed "Foundry User" (same ID `53ca6127-…`); a name lookup broke the probe (D10) | resource-table §5; interfaces §12.2 |
| 15 | **(new)** The operator holds **Foundry User** on the Foundry account | the agent and connection scripts run from the operator machine and need a Foundry data-plane role; Owner is not enough (D10) | interfaces §12.2, §21.2 |
| 16 | **(new)** ACS sender = custom role `tf-acs-email-sender` with `CommunicationServices/Read` and `/Write` on the ACS resource | first rung of the PR-07 ladder; no connection string | interfaces §12.2; resource-table row 29 |
| 17 | **(new)** Key Vault `networkAcls.bypass` = `AzureServices` | ARM's key `PUT` on a private vault is refused with `None` (D9); the operator stays refused | resource-table row 19; security-posture §4 |
| 18 | **(new)** APIM gateway logging in Bicep (`azuremonitor` logger, service-level diagnostic, diagnostic setting `GatewayLogs`) | Foundry masks APIM 401 and 403 (G0 finding 7); none of the three exists after an ARM create | resource-table rows 26, 32; §3.1 step 5 |
| 19 | **(new)** Foundry project connection names are unique per **account**: `conn-<agent>-<server>` | names collide across projects (D18) | interfaces §9 |
| 20 | **(new)** Kill-switch writes poll the named value until the read-back matches; stop writes layer 1 first, re-arm writes layer 2 first | named-value `PUT` is asynchronous (202, D22) | interfaces §8; ADR-002 |
| 21 | **(new)** `signingMethod` = `recorded-interactive`; no password flow, no unattended sign-in; step-up by `prompt=login` **(changed)** with a positive `max_age` (180 s; runner `TF_STEPUP_MAX_AGE`), formerly `max_age=0` | PR-09: MFA refuses the password flow (`AADSTS50079`); `prompt=login` yields a fresh `auth_time`: `max_age=0` looped with a multi-step TAP sign-in (probable cause) | interfaces §4.4; ADR-005 (amendment 1); deviation 12 |
| 22 | **(new; superseded an earlier revision)** ~~Model capacity default = granted 50K TPM per deployment~~ → **250K TPM per deployment** | PR-05 grant was 50K; an earlier skeleton run hit model 429s; quota limit 1,000K confirmed | resource-table row 23, §5 |
| 23 | **(new; changed an earlier revision)** No NAT gateway, no Foundry private endpoint, no second storage account; ~~no `predown` hook~~ → a `predown` hook exists, but only as a guard, snapshot and Foundry agent deletion (it does not touch immutability) | PR-11, PR-10, Q7 and PR-08 made the first three unnecessary; `postdown` needs names after the group is gone and stale agents broke re-deploys | §5; resource-table §5, §8; cost-and-teardown |
| 24 | **(new)** Function app deployment through `azd deploy` with the config-zip fallback; never `az functionapp deploy` | 502 on Flex (D24) | §3.5; resource-table §7 |
| 25 | **(new)** `ops-runner` start request: full ARM URL, body `{containers: [...]}` with the complete container (image, env, resources) | the ARM API rejects a `template` wrapper (D13) and an override drops the template env (D16) | interfaces §20.2 |
| 26 | **(new)** Two-step APIM policy arming: 503 bootstrap policy from Bicep, generated policies armed by `postprovision` after `tf-ks-*` exist; `predeploy` gate | APIM refuses policies that name absent named values; `tf-ks-*` stay out of Bicep | ADR-002 addendum; interfaces §8, §13 |
| 27 | **(new)** Certificate service principal as deployment identity | no MFA prompts on unattended runs; MFA policies are user-only | [ADR-007](../adr/ADR-007-deployment-identity.md); interfaces §12.2 |
| 28 | **(new)** APIM accepts v1 and v2 tool tokens (two audiences, tenant-pinned issuer) | intermittent 401 in an earlier run (A17, DEV-039) | ADR-004 note; interfaces §2, §13 |
| 29 | **(new)** Foundry agent lifecycle: identity check and re-create on deploy, deletion in `predown`, Agent ID residue reported for the administrator, not deleted by scripts | stale agents with disabled agent identities; no extra Graph permission | interfaces §9.1; cost-and-teardown §6 |
| 30 | **(new)** Container Apps on port 8000 from the first provision | an earlier run needed a second provision (DEV-036) | interfaces §1; resource-table §3 |
| 31 | **(new)** ACR Basic public with default action `Allow`; ARM deployment names `<parent module>-<resource>`; blocklist items written by `postprovision` | an earlier run provision failures (`NetworkRuleNotSupported`, `DeploymentActive`, `raiBlocklistItems` what-if errors) | resource-table rows 5, 24 |
| 32 | **(new)** Approved case written by `sim-trade-finance` (`POST /tf/approved-cases`, `Svc.Workflow`); G4 re-opened with a fresh fee quote when the quote expires (at most 3) | the hub needs a recorded case; a G4 token cannot outlive its quote | interfaces §6.2 |
| 33 | **(new)** Review lock (`fields_locked`) enforced by `docs-service`; RM projection exactly `{presentation_ref, status}` | examination input frozen after review; tipping-off control | interfaces §6.2, §6.4 |
| 34 | **(new)** Intake wait in `RECEIVED` until `intake_complete` ("Submit for examination" or `complete_intake`), bounded by the next escalation instant; no new state, no paused clock | the intake race; the clock must run from registration | interfaces §6.1, §6.2; §3.6 |
| 35 | **(new)** Manual-queue resume by `ExamTeamLead` or `HeadTradeOps` with step-up, bounded by `TF_MANUAL_RESUME_MAX`, only the failed step re-run; G4 re-open limit as setting `TF_G4_MAX_REOPENS` | decision | interfaces §6.2b, §14 |
| 36 | **(new)** The workbench produces `payment_manually_released`; the workflow accepts it only on the hub's word | — | interfaces §6.2 |
| 37 | **(changed)** Workbench read-only in SQL; `dir` written only by the job (and the workflow's daily counter) | decision | interfaces §10.1, §10.3 |
| 38 | **(changed)** Function app site as plain resources instead of the AVM site module, for template size (no property change); 3.8 MB budget test | — | resource-table row 14, §7 |
| 39 | **(new; design only)** Fabric RTI overlay as an opt-in with a master switch and per-goal sub-switches, all default off; build order Goal 2, Goal 3, then Goal 1 conditional | review condition; the three goals differ in cost, security and latency | [fabric-rti-design §0](fabric-rti-design.md), [ADR-008](../adr/ADR-008-fabric-rti-integration.md); resource-table §5 |
| 40 | **(new)** New F-SKU capacity in Bicep in swedencentral at `2026-09-01-preview` with overage `Disabled` set explicitly; F4 planning value, F2 measured | project decision, D8 | resource-table row 34; fabric-rti-design §8a.1 |
| 41 | **(new)** Goal 3 publishes after commit, best-effort, through a `contextvars` transaction scope; non-blocking sender; every journal entry published so `seq` gaps mean losses; `SYS-KILLSWITCH` excluded; allow-list at the publisher | review condition to A4, A6, S3, S6, S11, D11, K1 | interfaces §16a; fabric-rti-design §4 |
| 42 | **(new)** Goal 3 keyless in every branch: own namespace with local auth off, hub-scoped Data Sender and Data Receiver; "3a-SAS" rejected | review condition | resource-table rows 35, 36, §4; security-posture §2 |
| 43 | **(new)** Goal 1 restricted to "Costs to export: No" categories behind default-off switches; three branches (keyless, user-accepted SAS on a diagnostics-only namespace, not built); Azure Monitor alert rules as the default alert path | review condition; project decision D7 | fabric-rti-design §5; deviations proposed item 17 |
| 44 | **(new)** Fabric workspace and items created and hard-deleted by the azd hooks (REST), salted name, three-state workspace check, `fabric-capacity-absent` hard FAIL, operator script fallback outside the hook chain | Fabric items are not ARM resources; review condition to A12, S13, S18, C4 | fabric-rti-design §6; cost-and-teardown items 17 to 25 |
| 45 | **(new)** Every Fabric surface operator-only; workspace roles deployer and operator only; screening signals operator-only even as totals; Activator to the operator only | review condition; D10 | fabric-rti-design §7; security-posture §1, §3 |
| 46 | **(new)** Spend guards: declared window with state check, 24-hour maximum, window-hours ledger (40 F4 or 80 F2 hours a month), dead-man-switch Logic App; zero new ARM outputs with tag discovery; standing budget USD 500 (D9) | review condition; project decision D9 | fabric-rti-design §8a, §9; resource-table rows 41 to 47, §6 |

## 10. HLD deviations (labels)

The complete register with reasons is [deviations.md](deviations.md). The fifteen labels:

1. Foundry Basic setup instead of standard setup with bank-owned stores.
2. Flex Consumption with Durable Task Scheduler instead of zone-redundant Functions Premium.
3. Single region, no zone redundancy, no DR.
4. No Application Gateway, WAF, Firewall, ExpressRoute or PIM.
5. API Management Developer tier (no SLA), not injected; per-agent daily quota kept (`quota-by-key` proven at runtime in the G0 re-run; no rate-limit label).
6. One Foundry project managed identity per agent instead of Entra Agent ID.
7. One SQL database with schemas instead of separate systems of record; cross-schema reads labelled.
8. Kill switch layers 1 and 2 only; identity disable not implemented.
9. **Private endpoints for Storage, Key Vault and SQL (policy-driven, closer to the HLD); Foundry, APIM, ACS, DTS, ACR and the application ingress public behind Entra ID and managed identity (effective `publicNetworkAccess` confirmed by G0); no hub-spoke, Firewall, Application Gateway or VNet-injected APIM.**
10. Software-protected key; unlocked evidence immutability; Global Standard inference.
11. ClamAV signatures baked at image build time.
12. **(changed)** Dormant opt-in, off by default: a password-flow (ROPC) smoke client exists only when created with `-IncludeSmokeClient` and is used only with a Conditional Access exclusion; the default estate has none. By default every human decision, including in test runs, is signed in an interactive session (an earlier revision had marked this item closed; the review found the opt-in path).
13. **(new)** The refusal-intake acknowledgement is a SHA-256 digest bound to the signed G1 token, not a signature of the receiving system.
14. **(new)** Foundry-created agent identities left after a failed teardown are removed by a tenant administrator by hand (reported by `verify-teardown`), not by the teardown scripts.
15. **(new)** The deployment identity is a certificate service principal with subscription Owner and tenant-wide Graph application permissions (accepted, mitigated; ADR-007).

**(new; Fabric overlay, design only, not built) Proposed items 16 and 17** ([deviations.md](deviations.md#proposed-numbered-items-16-and-17-fabric-overlay-new)); they join the fifteen labels above, the workbench and the README only when the overlay is built:

* 16 (proposed). Fabric Real-Time Intelligence runs in swedencentral on synthetic data as an operator-only operational surface with per-case data, not the HLD's UAE North totals-only reporting (HLD D19; region as deviation 3; Copilot and cross-geo settings off).
* 17 (proposed, conditional on lab R1 and the policy check). One shared-access rule on a diagnostics-only Event Hubs namespace for platform-log export; no workload uses a key.

Item 14 is extended (an earlier revision of deviations.md) to the soft-deleted Fabric workspace and the workspace-identity service principal.

**(new; extended an earlier revision) Build and operations deviations O1 to O9** (no workbench label; [deviations.md](deviations.md#build-and-operations-deviations-new-o1-to-o9)): O1 warm demo window (GS-05 measured warm, SQL-resume cold case not tested); O2 ClamAV image imported into the estate ACR by pinned digest in `preprovision`; O3 salted Foundry account name; O4 tenant governance opt-out tags on resource groups only; O5 standing policy-probe API Management and the Gate A policy pre-check; O6 operator-side TLS key-exchange pin; O7 walking-skeleton reuse mode; O8 persona credentials e-mailed to the admin mailbox (opt-in `-MailCredentials`); O9 persona Temporary Access Passes and the tenant TAP-policy change (opt-in `-IssueTap`). **(withdrawn 2026-11-28, DEV-095)** O11 (the demo ran GPT-6-sol, `gpt-6-sol-general` / `gpt-6-sol-exam`, instead of GPT-5.1) is **withdrawn**: the GPT-6-sol trial was rolled back and the demo runs GPT-5.1 again (§12.5). **(new; design only)** O12: Fabric tenant settings (scoped to an SPN-only group) and the `Microsoft.Fabric` provider registration as prerequisites, the hook-driven Fabric lifecycle, the capacity window and 24-hour rule, and the overage fallback if only the GA API can be used.

## 11. Architecturally significant decisions (ADRs)

| ADR | Decision | Status | Residual | Human decision owner |
|---|---|---|---|---|
| [ADR-001](../adr/ADR-001-per-agent-foundry-projects.md) | per-agent Foundry project and identity; pass-through fallback not needed | **accepted** (PR-04: agent A 200, agent B 403 at APIM) | final-estate replay in the skeleton **[GS]** | user |
| [ADR-002](../adr/ADR-002-kill-switch-writer.md) | single kill-switch writer `workflow`, custom role, create-if-absent hook, write-then-poll; **addendum an earlier revision: two-step policy arming, `predown` guard** | **accepted** (kill switch 403 proven; custom role definitions creatable; addendum accepted an earlier revision) | "provision does not re-arm" proven in the skeleton **[GS]** | user |
| [ADR-003](../adr/ADR-003-app-boundary.md) | 8 Container Apps + 1 Function app, user-assigned identities | **accepted** | none | coordinator for the user |
| [ADR-004](../adr/ADR-004-apim-tier-and-quota.md) | APIM Developer, not injected; `quota-by-key` kept; gateway logs mandatory; **note an earlier revision: v1 and v2 tool audiences (A17)** | **accepted** (control plane an earlier revision, data plane an earlier revision) | v1 issuer path live **[GS]** | user |
| [ADR-005](../adr/ADR-005-approval-token-trust-model.md) | approval-token trust model; step-up from the v2 access token; `recorded-interactive` | **accepted** (PR-08 verify-only 403 through the private endpoint; PR-09 `auth_time`) | qualified security reviewer confirmation (plan requirement); MFA not observable (`amr` absent), labelled | user, with security reviewer |
| [ADR-006](../adr/ADR-006-private-networking-under-mg-policy.md) | private networking for the data stores under the MG policy; `ops-runner`; APIM trade-off | **accepted** (direction an earlier revision; shape proven by PR-10, PR-11 and Q7; earlier skeleton runs: Storage and Key Vault refused from outside with roles effective) | Container Apps infrastructure meters (Q8) **[GS]** | user |
| [ADR-007](../adr/ADR-007-deployment-identity.md) **(new)** | certificate service principal `tf-demo-deployer-<env>` as deployment identity; subscription Owner and Graph application permissions; interactive mode kept | **accepted** (project decision; used in earlier skeleton runs) | tenant-admin-level credential accepted with mitigations; removal at the end | user |
| [ADR-008](../adr/ADR-008-fabric-rti-integration.md) **(new)** | opt-in Fabric Real-Time Intelligence overlay: capacity in swedencentral with overage Disabled, Goal 3 keyless after-commit publishing, Goal 1 conditional with the user-accepted SAS branch, hook-driven lifecycle with reported residue, operator-only viewer model, window and dead-man-switch spend guards | **proposed** (user override of the review panel Stop verdict; design only) | review panel re-review; lab L-01 to L-21; overage read-back; envelope E-1; D19 to D22 Open | user |

## 12. Gate G0: results and how they changed the design

### 12.1 Verdict and fallbacks

**Re-run (run `202611201530`): GO-WITH-FALLBACKS** (re-run report). The probe estate had the private-network shape of ADR-006, and the production callers were used: the Flex Function app identity, a Container App identity and the `ops-runner` job. Gating probes PR-01 to PR-05, PR-07, PR-08, PR-10 and PR-11 pass; PR-03 (hard stop) passes with the Function identity. No probe stopped for user input, and no planned-public service was forced private. The probe estate and its Entra objects were removed and verified (`T04-CLEANUP.json` = pass). The first run was **NO-GO** because inherited management-group Modify policies forced `publicNetworkAccess` Disabled on Storage, Key Vault and SQL; [ADR-006](../adr/ADR-006-private-networking-under-mg-policy.md) answered that, and the re-run proved the answer.

| Fallback | Status | Where it lands |
|---|---|---|
| PR-09 `signingMethod` | **in use: `recorded-interactive`** (Details §12 PR-09 fallback, plan C9b). MFA refuses the password flow, so neither the password flow nor an unattended browser can sign in a demo user | §3.2a; [interfaces §4.4](interfaces.md); ADR-005; deviation 12 (dormant opt-in since an earlier revision) |
| Function app deployment client | **in use** (a tooling choice, not a plan fallback): `azd deploy`, fallback `az functionapp deployment source config-zip`; never `az functionapp deploy` | §3.5; resource-table §7 |
| NAT gateway | not needed (egress works with `defaultOutboundAccess` = `true`) | §5.1; parameter stays `false` |
| `rate-limit-by-key` instead of `quota-by-key` | not needed (`quota-by-key` works at runtime) | ADR-004; deviation 5 has no rate-limit label |
| APIM pass-through MCP (ADR-001 Option D) | not needed | ADR-001 |
| `gpt-5.4` | not needed (`gpt-5.1` passes) | resource-table row 23 |
| Second storage account for the Functions host | not needed (Q7 passes) | resource-table row 12 |
| Foundry private endpoint | not needed (account stayed `Enabled`) | §5.2; parameter stays `false` |
| `predown` hook for immutability | not needed (the resource group delete succeeded with the protected blob present) | cost-and-teardown item 4 |
| Hash chain instead of ledger tables | not needed (ledger append-only tables work on serverless) | interfaces §10 |
| "Only the guardrail Indirect Attack control runs" | not needed (Prompt Shields `shieldPrompt` answers the Function identity) | deviations, related labels |

Honesty note. The probe scripts' own summary reported `FAIL: PR-04`, because Foundry hides the APIM 403s (finding 7) and because of probe-script defects. The PR-04 verdict rests on the APIM gateway logs collected by the deployer with the unmodified policy. Several other passes needed deployer workarounds for defects D9 to D25 in the probe scripts. Those defects are in `Demo/scripts/probes/**` only; the platform behaviour behind each one is absorbed into the demo contracts in §12.4.

### 12.2 Probe results (re-run)

| Probe | Result | Value recorded | Absorbed in |
|---|---|---|---|
| PR-01 Context and rights | **pass** | the sandbox tenant and subscription; plain `api://tf-…-demo` App ID URIs accepted (no tenant-qualified fallback); operator is Global Administrator, Owner and User Access Administrator | interfaces §2 |
| PR-02 Registrations | **pass** | 12 providers Registered; feature `FormRecognizer.V03.SwedenCentral` still `Pending` (not needed) | §13 Q13 |
| PR-03 Document Intelligence (hard gate) | **pass**, Function identity with Cognitive Services User | `prebuilt-layout` `2024-11-30`: 2 pages, 31 lines (15 Arabic, 19 Latin), 163 words, average confidence 0.964, 2 tables, 4.6 s | interfaces §12.2 (`docs-service`) |
| PR-04 Foundry → APIM Developer → MCP | **pass** (APIM gateway logs) | agent A 200 with one approval round trip; agent B (holds `Tools.Extraction`, not on the allow-list) **403**; no token **401**; kill switch `stopped` **403**, restore succeeds; a role-less identity cannot obtain a token at all (`invalid_scope`); tokens are **v2 with `aud` = client ID** (tools and platform); narrowest `workflow` role **Cognitive Services User**; pack policy unmodified including `quota-by-key` | ADR-001, ADR-002, ADR-004; interfaces §2, §8, §12, §13 |
| PR-05 Structured output with an MCP tool | **pass** | `gpt-5.1` `2025-11-13`, GlobalStandard, **50K TPM granted** (historical G0 value; an earlier revision default is 250K, §12.5), `NoAutoUpgrade`; strict `json_schema` in the same run as an MCP tool call through APIM; round trip **4.3 s** (budget 90 s) | resource-table row 23, §5 |
| PR-06 Prompt Shields | **pass**, Function identity | `text:shieldPrompt` `2024-09-01` HTTP 200; `documentAttackDetected` = true on the test document | deviations (label "Prompt Shields checks document text") |
| PR-07 ACS Email | **pass** (mailbox receipt awaits the user, Q11) | managed-identity send 202, operation `Succeeded`, no connection string; **narrowest role: custom `Microsoft.Communication/CommunicationServices/Read` + `Write`** | interfaces §12.2; resource-table row 29 |
| PR-08 Identity runtime | **pass** | ES256 sign by the Function identity through the Key Vault private endpoint; verifier with custom `keys/read` verifies and gets **403 on sign**; SQL from Flex and from a Container App through the private endpoint, users created by SID; ledger tables on `GP_S_Gen5_2`; DTS **Consumption** ran a durable orchestration with two chained timers from the VNet-integrated Flex app; **immutability does not block the resource group delete** | ADR-005; interfaces §10; cost-and-teardown item 4 |
| PR-09 Step-up and smoke auth | **fallback decided: `recorded-interactive`** | password flow: `invalid_grant` `AADSTS50079` (MFA required); interactive `prompt=login`: v2 access token, `aud` = workbench client ID, **`auth_time` present (3 s old)**; `amr` absent | §3.2, §3.2a; interfaces §4.2, §4.4; ADR-005 |
| PR-10 Billing and policy | **pass** | internal subscription (`Internal_2014-09-01`), spending limit Off, `FDPOAzureBudget` USD 3,750 notify-only; 14 assignments, 71 enforcing items; matrix in §12.3; **no planned-public service forced private** | resource-table header, rows 5, 19, 21; cost-and-teardown item 3 |
| PR-11 Private network path | **pass** | five FQDNs resolve into the endpoint subnet and connect in 3 to 11 ms from the job, the Flex app and a Container App; operator data planes refused (Blob, Queue, Table 403; Key Vault 403) while ARM works; egress from all three vantages with `defaultOutboundAccess` = `true` (**no NAT**); non-injected APIM reaches a Container App on its external FQDN (anonymous 401, `Svc.Apim` 200); Flex deploy with private host storage through config-zip (149 s), host starts; `publicNetworkAccess` unchanged during the run; deletion order recorded | §5; ADR-006; interfaces §20, §21; cost-and-teardown items 10 to 12 |
| Q7 (architect) container-scoped host roles | **pass** | Blob Data Owner on the three host containers only, Queue and Table Data Contributor at account scope, storage private: host start, host keys, Durable start and a redeploy (121 s) all succeed after about 9.5 minutes of role propagation | resource-table rows 11, 12; interfaces §10.2 |

### 12.3 PR-10 effect matrix (re-run, enforcing effects)

| Resource type | Enforcing effects found | Design consequence |
|---|---|---|
| Storage | Modify: public access off, local auth off; rules that reference tags | private and shared-key-off by design, so the policy changes nothing; policy-set values in the known-noise list |
| Key Vault | Modify: public access off; rules that reference tags; a purge-protection rule is listed, but the probe vault was **purged without error** | private by design; `keyVaultPurgeProtection` = `false`; teardown item 3 keeps the purge check |
| SQL | Modify: public access off; Deny "safe secrets" (compatible with Entra-only) | private, Entra-only, no SQL password anywhere |
| Cosmos DB | Modify | not used |
| AIServices | DINE: tags and diagnostic settings; Modify: local auth off (`AzTB 17`), public access (`AzTB 16`, **did not act**); Deny: provisioned capacity | public, `disableLocalAuth` = true, Global Standard; policy-added diagnostic settings in the known-noise list |
| `Microsoft.Web` (Function app) | DINE: tags | none |
| ACR, Container Apps, APIM, ACS, DTS | none found | stay public as designed |
| Every write and delete | `sys.mfa-write`, `sys.mfa-delete` | interactive MFA operator (confirmed); **an earlier revision: the policies apply to user sign-ins only, so the certificate deployment service principal runs unattended (ADR-007)** |
| SKUs | APIM Developer, Flex FC1, SQL `GP_S_Gen5`, Container Apps Consumption profile and DTS Consumption all deployed | no SKU change |
| Tags | the matrix category "requiredTags" comes from Modify and DINE rules that reference tags; no deployment needed a tag beyond the demo tags | demo tags on every resource; **(changed)** the four tenant governance opt-out tags (`Ignore`) on the demo resource groups only, by project decision (deviations O4) |

### 12.4 Design findings and where each one changed a contract

| # | Finding (re-run report) | Contract change | Document |
|---|---|---|---|
| 1 | A Key Vault key created through ARM on a vault with `publicNetworkAccess` Disabled needs `networkAcls.bypass` = `AzureServices` (D9) | vault `bypass` = `AzureServices`, default action Deny | resource-table row 19; §5.2; security-posture §4 |
| 2 | Container Apps Easy Auth returns an empty-body 403 to every app-only token unless `defaultAuthorizationPolicy.allowedApplications` lists the caller client IDs (D21) | `allowedApplications` is **mandatory** on every Easy Auth app; user-assigned identities are **required** | interfaces §5, §12.1; resource-table rows 9, 16 |
| 3 | APIM `validate-azure-ad-token` audience must be the resource app's **client ID** (v2) | `tf-tools-audience` = `entraToolsClientId`; Easy Auth `allowedAudiences` include the client ID. **an earlier revision (A17):** v1 tokens also occur, so `tf-tools-audience-uri` (App ID URI) is accepted too, with a tenant-pinned issuer | interfaces §2, §13; resource-table §5; ADR-004 |
| 4 | Foundry project connection names are unique per **account** (D18) | connection name `conn-<agent>-<server>` | interfaces §9 |
| 5 | "Azure AI User" is now "Foundry User" (same ID) (D10) | assign every role **by ID**; the operator holds Foundry User for the agent scripts | interfaces §12.2; resource-table §4, §5 |
| 6 | `appRoleAssignmentRequired` = true means a role-less identity gets no token (D19) | the negative test "token without role" asserts a refused token request (`invalid_scope`), not an APIM 401 | interfaces §2 |
| 7 | Foundry reports APIM 401 and 403 as `400` (or 424) (D23) | gateway logs in Bicep; tool errors are step failures, causes read from `ApiManagementGatewayLogs` | §3.1 step 5; resource-table rows 26, 32 |
| 8 | APIM named-value `PUT` is asynchronous (202) (D22) | kill-switch writer and tooling poll until the read-back matches | interfaces §8; ADR-002 |
| 9 | `az functionapp deploy` returns 502 on Flex (D24) | `azd deploy`, config-zip fallback | §3.5; resource-table §7 |
| 10 | Container Apps job start: the body is `{containers: [...]}`, not wrapped in `template` (D13); a container override drops the template env, so a user-assigned token request without `client_id` fails (D16); the start URL must be the full ARM URL (D12) | `Invoke-OpsRunner` sends the full container (image, env, resources, args) to the full URL | interfaces §20.2 |
| 11 | Date parsing in PowerShell is culture-dependent (D15) | helpers parse and emit ISO 8601 with the invariant culture | interfaces §20.2 |
| 12 | `python-tds` needs `pyOpenSSL` (D20); `pyodbc` with ODBC Driver 18 works | SQL client = `pyodbc` + ODBC Driver 18 with an Entra access token, in every app and the job | interfaces §10.1 |
| 13 | `az acr build --file` resolves against the working directory (D11) | the hook passes an explicit build context and a context-relative Dockerfile | interfaces §20.1 |
| 14 | A private DNS zone cannot be deleted until its VNet link delete has finished (D25); the Container Apps environment delete took 25.7 minutes | teardown waits for link deletes; `postdown` retry window 45 minutes | cost-and-teardown items 10, 11 |

### 12.5 Final contract values (consumed: as built and exercised by earlier walking-skeleton runs)

| Contract | Final value | Authority |
|---|---|---|
| Token version and `aud` | v2 on all three registrations; `aud` = the resource app's **client ID**; validators accept `{clientId, appIdUri}`. Foundry project tokens for the tools resource may also be v1 (`aud` = App ID URI) | interfaces §2 |
| APIM tool audiences **(changed, A17)** | `tf-tools-audience` = `entraToolsClientId` (client ID, v2) **and** `tf-tools-audience-uri` = `api://tf-agent-tools-demo` (v1); issuer pinned to the tenant in v1 or v2 form; allow-list on `oid`; v1 path live proof **[GS]** | interfaces §2, §13; ADR-004 |
| Foundry MCP connection | auth `ProjectManagedIdentity`, audience `api://tf-agent-tools-demo` (App ID URI), name `conn-<agent>-<server>` | interfaces §9 |
| `id-workflow` Foundry role | **Cognitive Services User** `a97b65f3-24c7-4388-baec-2e87135dc908`, Foundry account scope | interfaces §12.2 |
| Operator Foundry role | **Foundry User** `53ca6127-db72-4b80-b1b0-d745d6d5456d`, Foundry account scope, by ID | interfaces §12.2 |
| ACS sender role | custom `tf-acs-email-sender (cs22demo-<env>)`: `Microsoft.Communication/CommunicationServices/Read`, `…/Write`; ACS resource scope | interfaces §12.2 |
| DTS SKU | `Consumption` | resource-table row 15 |
| APIM | Developer, capacity 1, not injected, generated pack policy with **`quota-by-key`** (an earlier revision: plus `client-id` = `{{tf-apim-client-id}}` and the two audiences); `azuremonitor` logger, service diagnostic, diagnostic setting `GatewayLogs` → Log Analytics; **two-step rollout: 503 bootstrap policy, armed by `postprovision`** | ADR-004; ADR-002 addendum; resource-table rows 25, 26, 32 |
| Kill-switch write | stop: `tf.agent_switch` → named value → poll; re-arm: named value → poll → `tf.agent_switch`; poll 5 s, timeout 90 s | interfaces §8 |
| Key Vault | `publicNetworkAccess` Disabled, default action Deny, **`bypass` `AzureServices`**, purge protection off | resource-table row 19 |
| Easy Auth | `allowedApplications` = caller client IDs (**mandatory**), `allowedAudiences` = {client ID, App ID URI}, `Return401`, `excludedPaths` `/healthz` | interfaces §5 |
| Egress | `defaultOutboundAccess` = `true`; `natGateway` = `false` | resource-table §2.1, §5 |
| Foundry network | public, no private endpoint; `foundryPrivateEndpoint` = `false` | §5.2 |
| Functions host storage | the one data account; Blob Data Owner on `azure-webjobs-hosts`, `azure-webjobs-secrets`, `app-package-workflow`; Queue and Table Data Contributor at account | interfaces §12.2 |
| Function app deployment | `azd deploy`; fallback config-zip; never `az functionapp deploy` | §3.5 |
| Evidence immutability | unlocked, 1 day; not touched by any hook (it does not block deletion) | cost-and-teardown item 4 |
| `predown` hook **(changed)** | exists: guard (principal, subscription, group), snapshot of names for `postdown`, deletion of every demo Foundry agent; changes no ARM resource | interfaces §8, §9.1; ADR-002 addendum |
| Teardown order | Foundry agents (`predown`), then job and apps, environment, Log Analytics, Function app, plan, private endpoints, VNet links (wait), zones, VNet; Entra objects by recorded IDs with `deletedItems` purge; Agent ID residue reported for the administrator | cost-and-teardown §6 |
| `signingMethod` | **`recorded-interactive`** | interfaces §4.4 |
| Step-up **(changed)** | `prompt=login` + `max_age=180` (positive; runner `TF_STEPUP_MAX_AGE`, `off` sends `prompt=login` alone; first sign-in has no `max_age`; never `max_age=0`); `auth_time` ≤ 300 s from the v2 access token (`aud` = workbench client ID), unchanged; no ID-token fallback; `amr` not used | interfaces §4.2, §4.4; ADR-005 amendment 1 |
| Model **(changed; GPT-6-sol trial rolled back 2026-11-28, DEV-095)** | `gpt-5.1` `2025-11-13`, GlobalStandard, `NoAutoUpgrade`; deployments `gpt-51-general` and `gpt-51-exam` (Bicep `modelGeneral` / `modelExam`: deployment name, model, version; azd output `FOUNDRY_MODEL_DEPLOYMENTS`; both kept from DEV-094); capacity default **500** (thousand TPM) for `gpt-51-general` (**changed an earlier revision, DEV-006**: large extraction calls, short-window enforcement; `MODEL_CAPACITY_GENERAL`, 1 to 1000, fallback 250 where quota is short; **750 in the `demo` environment, DEV-007**) and **250** for `gpt-51-exam` (`MODEL_CAPACITY_EXAM`); quota evidence: `OpenAI.GlobalStandard.gpt-5.1` limit 1,000, the two deployments use 750 (1,000 in `demo`); pay-per-token, no standing cost for capacity; 429 backoff with fresh-conversation retry. **(2026-11-28, DEV-095)** GPT-6-sol (`gpt-6-sol` `2026-09-22` on `gpt-6-sol-general` / `gpt-6-sol-exam`, DEV-094) was trialled in the demo on 2026-11-28 and **rolled back** by project decision (2026-11-28 23:10) to GPT-5.1 with its proven settings (model evaluation §4.7.md#47-gpt-6-sol-inside-the-agents)); deviation O11 is withdrawn, and the deployer deletes the two GPT-6-sol deployments after the GPT-5.1 smoke (incremental mode never deletes them) | resource-table row 23, §5; interfaces §6.2a |
| SQL client | `pyodbc` + ODBC Driver 18, Entra token | interfaces §10.1 |
| `ops-runner` start | full ARM URL; body `{containers: [{name, image, env, resources, args}]}` | interfaces §20.2 |
| Tags | `workload`, `data`, `teardown`, `azd-env-name` on resources; **(changed)** plus `SecurityControl`, `TrustControl`, `Automation`, `CostControl` = `Ignore` on resource groups only (`Demo/infra/mcaps-tags.json`) | resource-table header; deviations O4 |
| Foundry account name **(new)** | `aif-cs22demo-<env>-<salt>`, salt from `preprovision` (`FOUNDRY_NAME_SALT`), cleared by `postdown` | resource-table row 21; interfaces §14; deviations O3 |
| ClamAV image **(new)** | `Demo/infra/clamav-image.json` pin, imported into the estate ACR by `preprovision`; sidecar `<acr>/clamav/clamav@<digest>`; no Docker Hub pull at run time | resource-table row 6; security-posture §3a; deviations O2 |
| Policy pre-check **(new)** | `Test-ApimPolicies.ps1` saves every generated MCP policy on the standing Consumption probe `apim-tfdemo-pp-*` (`rg-tfdemo-policyprobe`) before Gate B; rate-limit and quota elements proven on Developer only | resource-table §9; deviations O5 |
| Demo window **(new)** | `DEMO_WARM=true` and `azd provision`, then `warm-up.ps1`; six warm apps; `postdown` resets it | interfaces §14; deviations O1 |
| Deployment identity **(new)** | certificate service principal `tf-demo-deployer-<env>` (`DEMO_AUTH_MODE=Spn`): RSA-3072, 30-day certificate, non-exportable store copy; Owner at subscription scope; Graph `Application.ReadWrite.OwnedBy`, `Application.Read.All`, `AppRoleAssignment.ReadWrite.All`, `User.ReadWrite.All`, `User.DeleteRestore.All` and, since then (ADR-007 amendment 1), `UserAuthenticationMethod.ReadWrite.All`, `Policy.ReadWrite.AuthenticationMethod`, `Group.ReadWrite.All`; the principal of this repository is `tf-demo-deployer-skel`, reused for env `demo`; interactive MFA user remains the default | ADR-007; interfaces §12.2 |
| Foundry agent lifecycle **(new)** | `postdeploy` creates `tf-<agent>`; deploy re-creates an agent whose agent identity is missing or disabled; `predown` deletes all demo agents; residue blueprints and agent identities reported with `adminSteps` (Global Administrator or Agent ID Administrator), never deleted by scripts | interfaces §9.1 |
| Container Apps ingress **(new)** | port **8000** from the first provision; placeholder `aspnetapp-10.0` with TCP probes, HTTP `/healthz` with the real image | interfaces §1; resource-table §3 |
| ACR **(new)** | Basic, public, network default action `Allow`, no network rule set; admin and anonymous pull off | resource-table row 5 |
| ARM deployment names **(new)** | deterministic, unique across the template, ≤ 64 characters, `<parent module>-<resource>` (for example `registry-cr`, `sql-server`, `sql-pe`) | resource-table §7 |
| Foundry blocklist items **(new)** | written and read back by `postprovision` step 0 from `bl-tipping-off.json` (API `2025-06-01`, retries on 409, 429, 5xx); Bicep keeps the blocklist and the RAI policies | resource-table row 24 |
| Workflow HTTP surface **(new)** | one anonymous catch-all trigger, in-code route registry, `/api/healthz` in code | interfaces §1, §4.3 |
| Workflow bounds **(new)** | `TF_G4_MAX_REOPENS` = 3 (0 to 10), `TF_MANUAL_RESUME_MAX` = 3 (1 to 10), **(new, DEV-006)** `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S` = 600 (30 to 900; code default 180), **(new, DEV-007)** `PYTHON_THREADPOOL_THREAD_COUNT` = 16 (1 to 32; azd `WORKFLOW_PYTHON_THREADS`); **(new, 2026-11-28, DEV-116)** `TF_AGENT_STEP_MAX_CONCURRENCY` = 2 (0 to 20, 0 = no cap; agent steps in flight per model deployment) and `TF_AGENT_STEP_SLOT_WAIT_S` = 180 (0 to 900), IaC defaults equal to the code defaults (the evaluation sets the cap to 4); Bicep parameters, optional azd variables; invalid value stops start-up | interfaces §14; resource-table §5 |
| Image inputs **(new)** | every `FROM` by digest; Microsoft key SHA-256 `2fa9c05d…e3c6` verified; `msodbcsql18=18.7.1.1-1`; `unixodbc` unpinned; `cryptography` 50.0.2, `Pillow` 13.0.0; `pip-audit` and `npm audit` 0 findings on 2026-11-22 | interfaces §10.1; security-posture §3a |
| Template size **(new)** | azd request 1,556,116 bytes (compact), indented 3,143,019; budget 3.8 MB on the indented file; 196 nested deployments | resource-table §7 |

## 13. Open questions (updated an earlier revision)

Resolved by G0: **Q2** (resource-group-scope custom role definitions can be created: the probe created and removed its verifier and ACS ladder roles; Bicep creates them, the hook fallback is no longer needed), **Q3** (APIM sends gateway logs through the `azuremonitor` logger and a diagnostic setting; an Application Insights logger is optional and, if used, takes the connection string), **Q7** (container-scoped host roles work; one storage account).

| # | Question | Owner | Default until answered |
|---|---|---|---|
| Q1 | Does the Container Apps "Environment Management Hour" meter bill a Consumption-only environment (about USD 73 per month)? | deployer (the final deployment preflight, the implementation Cost Management) | assume not billed; budget absorbs it if wrong |
| Q4 | Does the installed `azd` purge APIM and Cognitive Services on `--purge`? | deployer (rehearsal) | `postdown` purges explicitly (the G0 teardown purged both) |
| Q5 | Retention period of the unlocked immutability policy on `evidence` | **[user]** | 1 day (G0: no effect on teardown) |
| Q6 | Does the SC-8 list-change path (interfaces §4.3) match the demo script, or should SC-8 stay seed-driven? | developer | the routes in interfaces §4.3 |
| Q8 | Do the load balancer and public IP in the Container Apps infrastructure group bill to the subscription? (G0: no leftover group after teardown) | deployer **[GS]** (Cost Management) | **answered by the skeleton: yes**: Cost Management attributed USD 0.14 to `rg-cs22demo-skel-sdc-cae` on 22 Nov (Load Balancer 0.11, VNet 0.02; partial); priced in cost-and-teardown §1 |
| Q9 | Register-from-pack intake: does `docs-service` read `scenario-packs`, or does the runner upload files through the workbench API? | developer | `docs-service` read (interfaces §10.2) |
| Q10 | Is the job log stream reliable for `Invoke-OpsRunner`? (G0: execution 28 to 44 s; Log Analytics had the result 1 to 3 minutes later; the stream was not tested) | developer | stream first, Log Analytics fallback with a 5-minute ingestion wait |
| Q11 (new) | Did the `NOTIFY_EMAIL` mailbox receive the PR-07 message (check Junk)? | **[user]** | treated as sent (operation `Succeeded`); WF-7 proves delivery |
| Q12 (new) | Accept `recorded-interactive`, or ask the tenant owner for a Conditional Access exclusion for a demo-user group (a tenant-governance change outside the project)? | **[user]** | `recorded-interactive`; `tf-demo-smoke` is not created by default (an earlier revision: the `ropc-optin` path stays a dormant opt-in until such an exclusion exists, deviation 12) |
| Q13 (new) | Keep waiting for the `FormRecognizer.V03.SwedenCentral` feature (`Pending`)? | **[user]** | ignore; `prebuilt-layout` works without it |
| Q14 (new) | Should the developer fix probe-script defects D9 to D25? Only needed if the probes are re-run | **[user]** | no; the demo contracts already carry the findings (§12.4) |
| Q15 (new) | Does the regional GlobalStandard quota cover two `gpt-5.1` deployments of 50K TPM (100K in total), or was 50K the whole grant? | deployer (the final deployment preflight) | **answered:** quota limit 1,000K; both deployments now 250K |
| Q16 (new) | How do the 11 demo users register MFA before the recorded sessions? PR-09 showed `AADSTS50079` (MFA registration required) for a new user | deployer and developer (runbook) with the **[user]** | the operator registers one authenticator method per demo user at first interactive sign-in and records it in the runbook; methods go with the users at teardown. the user will ask the tenant owner for a Conditional Access MFA exclusion for a demo-user group; until it exists `recorded-interactive` stays. **Answered (project decision):** no registration and no exclusion; the tenant blocks security-info registration, so each persona signs in with a multi-use Temporary Access Pass (30 days, `New-EntraUsers.ps1 -IssueTap`, group `tf-demo-personas`, tenant TAP policy restored at removal; deviation O9) |
| Q17 (new) | Does the refusal-intake acknowledgement need a distinct signature (and which key), or does the SHA-256 digest bound to the signed G1 token suffice? (FR-012 as cited) | **[user]** with security reviewer | digest (`ack_sha256`), labelled deviation 13 |
| Q18 (new) | Narrow the workbench's `SELECT ON SCHEMA::wf`, which through ownership chaining also exposes the eleven dbo-owned `wf.v_*` bank views (screening, AML, extraction, approved case)? | developer (grants owner), security reviewer | **answered:** `DENY SELECT` on the eleven views and `wf.used_nonce` to `id-workbench`; the workbench also lost every write grant. Interfaces §10.3 |
| Q19 (new) | Delete the earlier-run Foundry agent-identity blueprint app and principal still in the tenant (the deployer got 403) | **[user]** (Global Administrator) | **answered:** the user deleted the blueprint principal `6ac5e58d-ac90-42d5-858a-cdee6f411d7b` and application `c6a14c1c-4f17-4420-bd7b-bdc868f82e48` and purged both from `deletedItems` in an earlier revision; every read now returns 404 |
| Q20 (new) | Is `validate-azure-ad-token` with the v1 issuer accepted live (A17)? | deployer (next skeleton attempt) | unit-tested only; check `ApiManagementGatewayLogs` for "token refused" |
| Q21 (new) | R1: does diagnostic export to Event Hubs work with `disableLocalAuth = true` (with and without firewall and trusted services), and does it deliver (not silently drop)? | **[user]** (lab L-01, L-02) | Goal 1 not enabled; Branch A if positive, Branch B (D7) if negative and policy allows local auth, else Branch C |
| Q22 (new) | R2: can Activator rules be created unattended by the service principal? | **[user]** (lab L-04) | Azure Monitor alert rules for Azure-side alerts; Activator only for Goal 3 if it works |
| Q23 (new) | R3: tenant workspace-retention minimum; REST versus portal purge; does `deprovisionIdentity` remove the workspace-identity service principal? | **[user]** (lab L-05, L-06) | 7-day retention; both residues reported with `adminSteps` |
| Q24 (new) | R4: does the certificate service principal get a Fabric API token, and what is the capacity `administration.members` format for it? | **[user]** (lab L-03) | operator script outside the azd hook chain (A8) |
| Q25 (new) | R5: Fabric capacity quota in swedencentral and the read API for `preprovision` | deployer (build) | `preprovision` registers the provider; quota check `[verify]` |
| Q26 (new) | F2 versus F4 for Eventstream plus Eventhouse; are Eventstream and Activator meters additive; does the Eventhouse 2-CU minimum reserve billed capacity? | **[user]** (lab L-16) | F4 planning value; worst admissible assumes additive meters |
| Q27 (new) | E-1: the calendar-month envelope (environment-meter state, bottom-up versus cost-document basis) against USD 500 | **[user]**, cost lens (lab L-19) | not claimed to fit; raise to USD 550 under D9 if the worst basis is confirmed |
| Q28 (new) | D19: dead-man-switch mechanism (Logic App Consumption versus Automation) and price; does suspending a paused capacity succeed harmlessly, and is a missed run detected? | cost lens (lab L-18) | Logic App every 30 minutes with failure and heartbeat alerts |
| Q29 (new) | D20: keep Goal 1 restricted to "Costs to export: No" categories, or price and measure the billable ones? | cost lens, **[user]** | restricted; billable add-on behind a second default-off switch |
| Q30 (new) | D21: does `2026-09-01-preview` resolve in Bicep with `overage.state = Disabled`, and does the stored value read back? | deployer (lab L-17) | pin that version; GA-only fallback is an accepted risk compensated by the guard |
| Q31 (new) | D22: keep the USD 60 overlay budget on `component=fabric-rti` and the 60 % (USD 300) alert on the USD 500 budget? | **[user]** | keep both; if dropped, ADR-008 records the standing budget as the only alert |
| Q32 (new) | Azure Monitor data source identity in a Real-Time dashboard (viewer or stored author), publisher latency under 16 threads, AMQP 443 versus 5671, paused-capacity behaviour and Eventstream resume, `azd provision` on a paused capacity, hard delete while paused, Basic fit, capacity-name uniqueness | **[user]** (lab L-07 to L-15, L-20) | operator-only workspace; 443 pinned; resume before delete; Basic |
| Q33 (new) | `privacy`: is `presentation_ref` with event timing acceptable for an operator who is a Fabric workspace member (observability plan OQ-10)? | `privacy` | operator-only; no wider audience |

## 14. Handoff candidates

| Downstream role | Payload |
|---|---|
| iac-author (first, then the implementation) | §12.5 final values; [resource-table.md](resource-table.md) incl. §2.1 and §5 defaults; interfaces §5, §12, §13, §14, §20.1; ADR-002, ADR-004, ADR-006; known-noise rule |
| developer (the implementation) | [interfaces.md](interfaces.md) as the contract authority; §19 rows 20 to 36 list the earlier revision changes; §4.4 (step-up and recorded signing), §8 (kill-switch polling), §9 (connection names), §20.2 (job start shape) |
| developer | interfaces §4.4: `recorded-interactive` runner contract and evidence record; gate scenarios never skipped |
| deployer | cost-and-teardown items 10 to 12 (proven order, 45-minute retry window); Q1, Q4, Q8, Q15, Q16; azd deploy re-proof **[GS]** |
| security reviewer | [security-posture.md](security-posture.md) §4 risk acceptances (new: Key Vault trusted-services bypass, ACS `Write` action, MFA not observable; **an earlier revision: deployment service principal with tenant-admin-level Graph permissions, v1 and v2 tool tokens, acknowledgement digest**; **an earlier revision: dormant opt-in password flow, `unixodbc` unpinned, RL-5 unit-test evidence; §3a supply-chain evidence; read-only workbench grants**); ADR-005, ADR-006, **ADR-007** |
| ADR creator | ADR-001 to ADR-006 accepted in an earlier revision; **an earlier revision: ADR-007 (deployment identity) and the ADR-002 addendum recorded in this pass**; no further ADR seed |
| developer | ~~§13 Q18 grants narrowing~~ (done); thread `ENTRA_TOOLS_APP_ID_URI` through `main.bicepparam` if a tenant-qualified URI is ever used (A17 follow-up) |
| deployer | an earlier walking-skeleton run: first `az acr build` with the pinned key hash and `msodbcsql18` version; one live manual release through the workbench (RL-3 path); `azd provision` what-if expects app-setting changes only (−`TF_DEMO_WARM`, +2 on the Function app) and no change to the Function app resource |
| iac-author **(new; only after ADR-008 is accepted)** | [resource-table](resource-table.md) §2.2 rows 34 to 47, §4, §5 switches (all default off), §6 (no new output), §10; [fabric-rti-design](fabric-rti-design.md) §8a (overage, guard), §9 (tag discovery); backlog B-I1 to B-I9 |
| developer **(new; only after acceptance)** | [interfaces §16a](interfaces.md#16a-fabric-live-event-envelope-and-allow-list-new), §14 `TF_LIVE_EVENTS_*`; fabric-rti-design §4 and §6; observability plan §3 to §11; backlog B-H1 to B-H9, B-W1 to B-W5, B-T1 to B-T9, B-F1 to B-F3 |
| deployer **(new)** | the lab session L-01 to L-21 (user-run, USD 5 cap, synthetic data, own teardown); Cost Management reconciliation at least 24 hours later; environment-meter read (E-1) |
| security reviewer **(new)** | [security-posture](security-posture.md) §1 to §5 (AR-F1 to AR-F9), deviations proposed items 16 and 17, the allow-list of interfaces §16a |
| ADR creator **(new)** | ADR-008 recorded as Proposed in this pass; acceptance conditions in the ADR; no further seed |

## 15. Requirement traceability

| Requirement | Where |
|---|---|
| FR-012 bank systems behind 21 tools on 8 MCP servers | §2; interfaces §9 |
| FR-014 six agents, one project each, per-agent allow-list and kill switch | §3.1; ADR-001; interfaces §8, §13 |
| FR-015 Durable workflow owns states, gates, timers | §4; interfaces §6 |
| FR-016 ES256 approvals verified by the acting system, single-use nonces | §3.2; ADR-005; interfaces §7 |
| FR-017 azd deploy and one teardown path | resource-table; cost-and-teardown §6 |
| FR-018 architecture, contracts, schematics in `Demo/docs/` | this document set |
| FR-019 phase-0 gate before the build; walking-skeleton gate in the final estate | §12 (G0 results absorbed); **[GS]** items in §3.5, §11, §13 |
| NFR-002 identity and secrets hygiene | security-posture §2; interfaces §14, §20 |
| NFR-004 cost and teardown explicit | cost-and-teardown |
| NFR-010 SoD server-side with independent second check | §6.3; interfaces §18 |
| NFR-011 fail-closed edge and application security | interfaces §4, §5; security-posture |
| NFR-012 cost guardrails | resource-table §5; cost-and-teardown §4 |
| **NFR-013 private data stores and a closed operator data-plane path** | §5.1 to §5.3, §3.5; ADR-006; interfaces §20, §21; security-posture §1 |
| **FR-WBN-09 Fabric reporting (as modified; design only)** | §5.4; fabric-rti-design §7.3, §7.5; proposed deviation item 16 (swedencentral, operator-only per-case surface instead of UAE North totals-only reporting) |
| **NFR-RES-11 residency, cross-region settings off (as modified)** | fabric-rti-design §7.5; deviation 3 (region) and proposed item 16; Copilot and cross-geo checked off in `preprovision` |
| **NFR-OBS-05 totals only (as modified)** | fabric-rti-design §7.3: met more strictly (operator-only); interfaces §16a visibility column |
| **DAT-01 data location (as modified)** | fabric-rti-design §7.5, §7.6; proposed item 16 (synthetic data only) |
| **AML-06 tipping-off** | interfaces §16a allow-list (hold-reason codes and free text never leave the application); fabric-rti-design §7.3 |
| **FR-017 one teardown path** | cost-and-teardown items 17 to 25; deviation 14 extended |
