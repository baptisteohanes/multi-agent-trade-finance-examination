---
title: Demo resource table
description: Every Azure resource of the agentic trade finance demo, with names, SKUs, dependencies, Bicep modules, role assignments, parameters, outputs and deployment order
ms.topic: reference
---

This table lists every Azure resource of the demo estate and how the Bicep templates in `Demo/infra/` declare it. It serves whoever writes or reviews the templates and whoever deploys them. The design behind these resources is in the [architecture](architecture.md); the exact contracts between components are in [interfaces](interfaces.md).

| Aspect | Value |
| --- | --- |
| Scope | Subscription `<SUBSCRIPTION_ID>` (`AZURE_SUBSCRIPTION_ID`), tenant `<TENANT_ID>` (`AZURE_TENANT_ID`), region `swedencentral`, one resource group `rg-cs22demo-<env>-sdc`, plus the infrastructure group the Container Apps platform creates (row 7) |
| Landing zone | None: a standalone sandbox resource group with one virtual network, no hub, spoke or platform subscription, because the demo must be removable in one step |
| Tags on resources | `workload=cs22-demo`, `data=synthetic-only`, `teardown=azd-down`, `azd-env-name=<env>`. No policy requires another tag |
| Tags on resource groups | The same tags plus four tenant governance opt-out tags, `SecurityControl`, `TrustControl`, `Automation` and `CostControl` = `Ignore`, from `Demo/infra/mcaps-tags.json`, applied last so nothing overrides them. Resources never carry them (`Demo/infra/tests/Test-ResourceGroupTags.ps1`) |
| Authentication | Entra ID and managed identities only: no access key, shared key or secret-bearing connection string |
| Network exposure | Storage, Key Vault and SQL: `publicNetworkAccess` `Disabled`, private endpoint, no firewall rule (this matches the inherited policy, so what-if shows no drift). Foundry, API Management, Communication Services, Durable Task Scheduler, the container registry, the Container Apps ingress and the Function app are public and protected by Entra ID |
| General rules | No Dedicated workload profile; images by digest; built-in roles assigned by role definition ID, never by name; every SKU, address range and cost guardrail is a parameter, with the value shown here as its default |
| Deployment identity | The interactive MFA user (default), or the certificate service principal `tf-demo-deployer-<env>` with `DEMO_AUTH_MODE=Spn` (subscription Owner plus Microsoft Graph application permissions). No CI pipeline identity. `principalId` and `principalType` follow the active identity (`AZURE_PRINCIPAL_ID`, `AZURE_PRINCIPAL_TYPE`) |

The "Bicep module" column names how each resource is declared:

* An `avm/...` reference is an Azure Verified Module, pinned to the version shown. Bump a version only together with a what-if review
* "raw" means the template declares the resource directly, either because no Azure Verified Module covers it or because the module does not fit, with the reason given in the notes under the table
* "inside N" means the resource is a parameter or child of the module of row N

## 1. Naming

`<env>` is the azd environment name (lower case, at most 8 characters). `<tok>` is `take(uniqueString(subscription().id, resourceGroup().id, '<env>'), 5)`. The token appears in names that must be globally unique, or whose soft-deleted copies would otherwise block a redeployment (teardown items 1 to 3).

The Foundry account name carries a separate salt (row 21): six random `[a-z0-9]` characters that `preprovision` writes to `FOUNDRY_NAME_SALT` and `postdown` clears, so each new estate gets a fresh account name.

Fabric overlay names (design only, not built):

* Capacity `fab<envalnum><tok>`, where `<envalnum>` is `<env>` without non-alphanumeric characters, because a capacity name must match `^[a-z][a-z0-9]*$` (3 to 63 characters, no hyphen). Global uniqueness is to be confirmed
* Workspace `ws-cs22demo-<env>-<fsalt>`, where `<fsalt>` is six `[a-z0-9]` characters in azd `FABRIC_NAME_SALT`, written by `preprovision` and cleared by `postdown`, so a soft-deleted workspace never blocks re-creation
* Event Hubs namespaces `evhns-cs22demo-<env>-<tok>` (events) and `evhns-cs22demo-diag-<env>-<tok>` (diagnostics, only with a shared-access rule)
* Guard Logic App `logic-cs22demo-fabricguard-<env>`

The naming functions live in Bicep only. Hooks find overlay resources by their tags `component=fabric-rti` and `fabric-role` (`capacity`, `events`, `diag`, `guard`), never by re-deriving a name.

## 2. Resource table

Row numbers are stable because scripts and other documents cite them. Row 12 is not used.

| # | Resource type | Name pattern | SKU and settings | Region | Depends on | Bicep module | azd service |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `Microsoft.Resources/resourceGroups` | `rg-cs22demo-<env>-sdc` | Demo tags plus the four governance opt-out tags | swedencentral | none | Created first by `preprovision` through `Demo/infra/bootstrap/acr-bootstrap.bicep`, then adopted unchanged by `main.bicep` (azd subscription scope) | |
| 2 | `Microsoft.OperationalInsights/workspaces` | `log-cs22demo-<env>-<tok>` | PerGB2018, retention 30 days, `dailyQuotaGb` 1; public ingestion and query | swedencentral | 1 | raw (note a) | |
| 3 | `Microsoft.Insights/components` | `appi-cs22demo-<env>` | Workspace-based; public ingestion | swedencentral | 2 | `avm/res/insights/component:0.8.0` | |
| 4 | `Microsoft.ManagedIdentity/userAssignedIdentities` (×11) | `id-<service>-<env>` for `workbench`, `approval-service`, `docs-service`, `mcp-adapters`, `sim-trade-finance`, `sim-core-banking`, `sim-screening`, `sim-payment-hub`, `workflow`, `apim`, `ops-runner` | n/a | swedencentral | 1 | `avm/res/managed-identity/user-assigned-identity:0.6.0` | |
| 5 | `Microsoft.ContainerRegistry/registries` | `crcs22demo<env><tok>` | Basic; `adminUserEnabled` false; `anonymousPullEnabled` false; public (`publicNetworkAccess` `Enabled`, `networkRuleSetDefaultAction` `Allow`, no `networkRuleSet`, because Basic rejects any rule set and private endpoints need Premium); module deployment name `registry-cr` | swedencentral | 4 | `avm/res/container-registry/registry:0.13.2` (note b) | |
| 6 | ClamAV image import into 5 | Repository `clamav/clamav`, by digest, pinned in `Demo/infra/clamav-image.json` (source `docker.io/clamav/clamav@sha256:12177441…6dd8`, tag `pinned-12177441d1b4`) | n/a | | 5 | Not Bicep: `az acr import` in `preprovision` (note c) | |
| 7 | `Microsoft.App/managedEnvironments` | `cae-cs22demo-<env>` | Workload-profiles environment, Consumption profile only (`workloadProfiles: [{name: 'Consumption', workloadProfileType: 'Consumption'}]`); `vnetConfiguration.infrastructureSubnetId` = N3, `internal` false (external ingress); `infrastructureResourceGroup` = `rg-cs22demo-<env>-sdc-cae` (platform-created, holds a load balancer and a public IP; teardown item 12); logs destination `azure-monitor` plus a diagnostic setting to 2 | swedencentral | 2, N3 | `avm/res/app/managed-environment:0.17.0` | |
| 8 | `Microsoft.App/containerApps` (×8) | `ca-<service>-<env>` | Consumption profile; `minReplicas` 0, `maxReplicas` 3; `demoWarm` raises the minimum to 1 for `mcp-adapters`, `docs-service` and the four `sim-*`; external ingress on target port 8000 (`containerAppPort`); detail in §3 | swedencentral | 4, 5, 7, 3 | `avm/res/app/container-app:0.23.1` | One each: `workbench`, `approval-service`, `docs-service`, `mcp-adapters`, `sim-trade-finance`, `sim-core-banking`, `sim-screening`, `sim-payment-hub` |
| 9 | `Microsoft.App/containerApps/authConfigs` (×7) | `current` on every app except `workbench` | Entra provider, `Return401`, `allowedAudiences` = {platform client ID, App ID URI}, `defaultAuthorizationPolicy.allowedApplications` = the caller client IDs (mandatory: without it every app-only token gets an empty 403); see [interfaces §5](interfaces.md#5-edge-authentication-layer-1) | | 8, 4, Entra apps | Inside 8 (`authConfig` parameter) | |
| 10 | `Microsoft.Storage/storageAccounts` | `stcs22demo<env><tok>` | One account for data and the Functions host. Standard_LRS, StorageV2, flat namespace, `allowSharedKeyAccess` false, `allowBlobPublicAccess` false, TLS 1.2, `publicNetworkAccess` `Disabled`, `networkAcls.defaultAction` `Deny`; private endpoints N7 (blob), N8 (queue), N9 (table) | swedencentral | 1, N7 to N9 | raw (note a) | |
| 11 | `…/blobServices/containers` | Data: `scenario-packs`, `docs`, `layout`, `evidence`, `exports`. Functions host: `azure-webjobs-hosts`, `azure-webjobs-secrets`, `app-package-workflow` | `evidence` has an unlocked time-based immutability policy of 1 day, which does not block deletion. Every container is an ARM resource, because the operator machine cannot make data-plane calls; the host containers must exist before the Function app starts, because its roles are scoped to them | | 10 | raw, with 10 | |
| 13 | `Microsoft.Web/serverfarms` | `asp-cs22demo-flex-<env>` | FC1 (Flex Consumption), Linux | swedencentral | 1 | `avm/res/web/serverfarm:0.7.1` | |
| 14 | `Microsoft.Web/sites` (Function app) | `func-cs22demo-wf-<env>-<tok>` | See note d | swedencentral | 4, 10, 11, 13, 15, 3, N4, N7 to N9 | raw (note e) | `workflow` |
| 15 | `Microsoft.DurableTask/schedulers` and `…/taskHubs` | `dts-cs22demo-<env>-<tok>`, hub `th-presentations` | Consumption only (never Dedicated); public with Entra ID (no `publicNetworkAccess` property; IP allow-list `0.0.0.0/0`) | swedencentral | 1 | raw (API `2025-11-01`) | |
| 16 | `Microsoft.Web/sites/config` `authsettingsV2` | On 14 | Entra provider, `Return401`, `excludedPaths` `/api/healthz`, `allowedApplications` = the `id-workbench` and `id-sim-screening` client IDs (mandatory) | | 14 | raw, with 14 | |
| 17 | `Microsoft.Sql/servers` | `sql-cs22demo-<env>-<tok>` | Entra-only authentication (`azureADOnlyAuthentication` true); Entra administrator = `id-ops-runner-<env>` (an application principal; no human administrator); `publicNetworkAccess` `Disabled`, no firewall rule, no `AllowAllWindowsAzureIps`; private endpoint N10 | swedencentral | 1, 4, N10 | `avm/res/sql/server:0.23.1` | |
| 18 | `Microsoft.Sql/servers/databases` | `sqldb-tfdemo` | GP_S_Gen5 serverless, `minCapacity` 0.5, maximum 2 vCores, `autoPauseDelay` 60, `maxSizeBytes` 10 GB, backup LRS; ledger append-only tables work on this SKU | swedencentral | 17 | Inside 17 | |
| 19 | `Microsoft.KeyVault/vaults` | `kv-cs22demo-<env>-<tok>` | Standard, RBAC authorization, soft delete 7 days, purge protection off; `publicNetworkAccess` `Disabled`, `networkAcls.defaultAction` `Deny`, `networkAcls.bypass` `AzureServices` (required: with `None`, ARM's key `PUT` fails with `ForbiddenByConnection`; the operator machine is still refused); private endpoint N11; no secrets | swedencentral | 1, N11 | `avm/res/key-vault/vault:0.14.3` | |
| 20 | `Microsoft.KeyVault/vaults/keys` | `tf-approval-signing` | EC `P-256`, operations `sign` and `verify`; created once through ARM (a redeployment creates no new version) | | 19 | Inside 19 (`keys` parameter) | |
| 21 | `Microsoft.CognitiveServices/accounts` | `aif-cs22demo-<env>-<salt>` (custom subdomain the same; salt as in §1) | Kind `AIServices`, S0, `allowProjectManagement` true, `disableLocalAuth` true, `publicNetworkAccess` `Enabled`; no private endpoint (N12 off) | swedencentral | 1 | `avm/res/cognitive-services/account:0.19.2` | |
| 22 | `…/accounts/projects` (×6) | `proj-tf-extraction`, `-examination`, `-sharia`, `-screening`, `-release`, `-supervisor` | Basic setup (no capability host, no bring-your-own stores); system-assigned identity. Project connections are created by scripts, not Bicep; their names are unique per account: `conn-<agent>-<server>` ([interfaces §9](interfaces.md#9-tools-21-tools-on-8-mcp-servers)) | swedencentral | 21 | raw (no module covers projects) | |
| 23 | `…/accounts/deployments` (×2) | `gpt-51-general`, `gpt-51-exam` | Model `gpt-5.1` version `2025-11-13`, GlobalStandard, `versionUpgradeOption` `NoAutoUpgrade`, `raiPolicyName` from 24; capacity 500 (general) and 250 (exam) thousand tokens per minute by default; see note f | swedencentral | 21, 24 | raw (`modules/ai/foundry-rai.bicep`) | |
| 24 | `…/accounts/raiPolicies`, `…/raiBlocklists` | `rai-tf-strict`, `rai-tf-strict-outbound`, `bl-tipping-off` | The 38 blocklist items are not ARM resources: `postprovision` writes them from `infra/modules/ai/guardrails/bl-tipping-off.json` (API `2025-06-01`, list read-back, retries on 409, 429 and 5xx; foreign items are kept and reported), because what-if cannot read blocklist items | | 21 | raw | |
| 25 | `Microsoft.ApiManagement/service` | `apim-cs22demo-<env>-<tok>` | Developer, capacity 1, `virtualNetworkType` `None` (not inside the virtual network); user-assigned `id-apim` | swedencentral | 4, 3 | raw (note g) | |
| 26 | `…/service/apis` (×8), `…/apis/policies`, `…/namedValues`, `…/loggers`, `…/diagnostics`, MCP servers | Per server, a REST API `mcp-tf-<server>-rest` and an MCP API `mcp-tf-<server>` | See note h | | 25, 8, 2, build output | raw (preview API version) | |
| 27 | `Microsoft.Communication/emailServices` and `…/domains` | `acse-cs22demo-<env>-<tok>`, domain `AzureManagedDomain` | Data location Europe | global | 1 | `avm/res/communication/email-service:0.4.5` | |
| 28 | `Microsoft.Communication/communicationServices` | `acs-cs22demo-<env>-<tok>` | Data location Europe; linked domain from 27; `disableLocalAuth` true; public with Entra ID; sender `id-workflow` with the custom role of row 29 | global | 27 | `avm/res/communication/communication-service:0.6.0` | |
| 29 | `Microsoft.Authorization/roleDefinitions` (×3) | `tf-key-public-reader (cs22demo-<env>)`, `tf-killswitch-writer (cs22demo-<env>)`, `tf-acs-email-sender (cs22demo-<env>)` | Actions: `Microsoft.KeyVault/vaults/keys/read` (data action); `Microsoft.ApiManagement/service/namedValues/read` and `/write`; `Microsoft.Communication/CommunicationServices/Read` and `/Write`. Assignable scope: this resource group. Names carry the environment because role names are unique per tenant | | 1 | raw (note i) | |
| 30 | `Microsoft.Authorization/roleAssignments` | See §4 | n/a | | 4, target resources | `avm/ptn/authorization/resource-role-assignment:0.1.2` for resource-scoped assignments | |
| 31 | `Microsoft.Consumption/budgets` | `budget-cs22demo-<env>` | USD 300 per month at resource-group scope; actual-cost alerts at 50, 80 and 100 %, forecast alert at 100 %, to `notifyEmail`; notify only | n/a | 1 | raw (note j) | |
| 32 | `Microsoft.Insights/diagnosticSettings` | `diag-to-log` on 7, 14, 17 and 18, 19, 21, 25, 33 | To 2. On 25 (API Management): category `GatewayLogs`, `logAnalyticsDestinationType` `Dedicated` (resource-specific table `ApiManagementGatewayLogs`); mandatory, together with the logger and diagnostic of row 26. A tenant policy may add its own `setByPolicy-TenantGovernance` settings: leave them alone; they are listed in the known-noise file | | 2 | Inside each module | |
| 33 | `Microsoft.App/jobs` | `job-ops-runner-<env>` | Manual trigger, Consumption profile in 7, parallelism 1, completions 1, `replicaTimeout` 1800 s, `replicaRetryLimit` 0, 1 vCPU and 2 GiB, no ingress, user-assigned `id-ops-runner-<env>`, registry pull by that identity. The image in Bicep is a placeholder that `postprovision` replaces with its build (`opsRunnerExists` pattern). Contract: [interfaces §20](interfaces.md#20-ops-runner-job-contract) | swedencentral | 4, 5, 7 | `avm/res/app/job:0.7.2` | None (the hook builds the image) |

Notes:

* a. Rows 2 and 10 are raw because the pinned module versions always emit `listKeys()` values in their outputs, and the estate allows no key retrieval.
* b. `preprovision` creates the registry before the main provision, through `acr-bootstrap.bicep` and `acr-rg.bicep`, using the same module, parameters and `<tok>`. The main provision therefore adopts it without drift.
* c. `preprovision` imports the image only if the digest is absent, with up to three attempts, then reads it back by digest and tag; `postprovision` only verifies it (`Demo/scripts/hooks/acr/AcrClamAv.ps1`). The `docs-service` sidecar uses `<acr>/clamav/clamav@<digest>` from the first provision. `Test-ArmValidate.ps1` refuses any Docker Hub image in the template.
* d. Row 14 settings: Flex Consumption, Python 3.12, `instanceMemoryMB` 2048, always-ready 0, `maximumInstanceCount` 4; `virtualNetworkSubnetId` = N4 with no other routing setting; `publicNetworkAccess` `Enabled` (protected by built-in authentication, row 16). Host storage is identity-based (`AzureWebJobsStorage__accountName`, `__credential=managedidentity`, `__clientId` of `id-workflow`) against row 10 through the private endpoints; deployment storage is the container `app-package-workflow` with the user-assigned identity. Code is deployed with `azd deploy`, or with `az functionapp deployment source config-zip` as a fallback, never with `az functionapp deploy`, which fails with 502 on Flex Consumption. App settings set from §5 include `TF_G4_MAX_REOPENS`, `TF_MANUAL_RESUME_MAX`, `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`, `TF_AGENT_STEP_MAX_CONCURRENCY`, `TF_AGENT_STEP_SLOT_WAIT_S`, `TF_AGENT_SEND_MAX_OUTPUT_TOKENS` and `PYTHON_THREADPOOL_THREAD_COUNT`.
* e. Row 14 is declared directly in `modules/compute/function-app.bicep` (`Microsoft.Web/sites@2025-03-01`, `sites/config` `authsettingsV2` and the diagnostic setting `diag-to-log`), with every property the Azure Verified Module would send. The module (`avm/res/web/site`) would add about 678 KB to the compiled template, which is close to the ARM size limit (§7). The plan (row 13) stays on its module.
* f. Row 23 models are set by the `modelGeneral` and `modelExam` parameters (§5). Global Standard bills per token, so capacity adds no standing cost. The regional quota `OpenAI.GlobalStandard.gpt-5.1` is 1,000 thousand tokens per minute in swedencentral: the defaults use 750, and the `demo` environment uses all 1,000 (`MODEL_CAPACITY_GENERAL=750`). Override with `MODEL_CAPACITY_GENERAL` (1 to 1000; 250 where quota is short) and `MODEL_CAPACITY_EXAM` (1 to 250).
* g. Row 25 is raw because the `avm/res/api-management/service` module would add about 677 KB to the compiled template (§7).
* h. Row 26: each REST API is imported from `Demo/src/agents/build/out/openapi/`, with the placeholder origin `https://mcp-adapters.invalid` replaced by the `ca-mcp-adapters` URL, and exposed as an MCP API (API version `2025-09-01-preview`). Policies are generated in `Demo/src/agents/build/out/` and loaded with `loadTextContent`; they use `quota-by-key`, `client-id` = `{{tf-apim-client-id}}` and both tool audiences. Policies roll out in two steps: a 503 bootstrap policy while `apimKillSwitchReady` is `false`, then the generated policies, armed by `postprovision` once the kill-switch values exist. Named values: `tf-tenant-id`, `tf-tools-audience` = `toolsTokenAudience` (the tools client ID, v2 tokens), `tf-tools-audience-uri` = `toolsAudienceUri` (`api://tf-agent-tools-demo`, v1 tokens), `tf-adapters-audience`, `tf-apim-client-id` and `tf-agent-oid-<agent>` ×6. The kill-switch values `tf-ks-*` are never in Bicep. Child resources deploy with `@batchSize(1)`. The backend URL is the external address of `ca-mcp-adapters`. The `azuremonitor` logger and service-level diagnostic make `ApiManagementGatewayLogs` available, which is the only place an API Management 401 or 403 is visible, because Foundry reports them as a generic error; the diagnostic logs no request or response bodies.
* i. Row 29 is raw because `avm/ptn/authorization/role-definition` is scoped to management groups only.
* j. Row 31 is raw because `avm/res/consumption/budget` is scoped to the subscription, and the budget must be scoped to the resource group. A resource-group budget still survives the group delete, so `postdown` deletes it by ID (teardown item 15). The Fabric overlay design proposes raising the amount to USD 500, with an extra alert at USD 300; that is not built.

### 2.1 Network rows (deployed first)

| # | Resource type | Name pattern | Settings | Depends on | Bicep module |
| --- | --- | --- | --- | --- | --- |
| N1 | `Microsoft.Network/virtualNetworks` | `vnet-cs22demo-<env>` | Address space `10.60.0.0/22` (`vnetAddressPrefix`); Azure-provided DNS; no peering; `10.60.2.0/24` left free for a future API Management inside the network | 1 | `avm/res/network/virtual-network:0.10.2` |
| N2 | `Microsoft.Network/networkSecurityGroups` (×3) | `nsg-cae-<env>`, `nsg-func-<env>`, `nsg-pe-<env>` | `nsg-cae` allows inbound TCP 443 and 80 from `Internet` to `10.60.0.0/24` (external ingress) plus the default rules; `nsg-func` and `nsg-pe` keep the default rules only. No rule opens inbound internet access elsewhere | 1 | `avm/res/network/network-security-group:0.5.4` |
| N3 | Subnet `snet-cae` | Inside N1 | `10.60.0.0/24`, delegation `Microsoft.App/environments`, NSG `nsg-cae`, `defaultOutboundAccess` `true`, set explicitly | N1, N2 | Inside N1 |
| N4 | Subnet `snet-func` | Inside N1 | `10.60.1.0/26`, delegation `Microsoft.App/environments` (Flex Consumption; not shared with N3), NSG `nsg-func`, `defaultOutboundAccess` `true`, set explicitly | N1, N2 | Inside N1 |
| N5 | `Microsoft.Network/natGateways` and `Microsoft.Network/publicIPAddresses` | `ng-cs22demo-<env>`, `pip-ng-cs22demo-<env>` | Conditional on `natGateway`, default `false`: not deployed, because default outbound access reaches every service the demo needs. If enabled: Standard NAT gateway, Standard static IPv4, idle timeout 4 minutes, attached to N3 and N4, with `defaultOutboundAccess` `false` on both | 1 | `avm/res/network/nat-gateway:2.1.1`, `avm/res/network/public-ip-address:0.13.0` |
| N6 | Subnet `snet-pe` | Inside N1 | `10.60.1.64/27` (27 usable addresses: five endpoints plus room for a Foundry endpoint), no delegation, NSG `nsg-pe`, `privateEndpointNetworkPolicies` `Disabled` (platform default), `defaultOutboundAccess` `false` | N1, N2 | Inside N1 |
| N7 to N11 | `Microsoft.Network/privateEndpoints` (×5) | `pe-st-blob-<env>`, `pe-st-queue-<env>`, `pe-st-table-<env>`, `pe-kv-<env>`, `pe-sql-<env>` | Subnet N6; group IDs `blob`, `queue`, `table` (on 10), `vault` (on 19), `sqlServer` (on 17); `privateDnsZoneGroups` `default` pointing at the matching zone, so the platform manages the DNS records | N6, 10, 17, 19, zones | `avm/res/network/private-endpoint:0.12.2` |
| N7z to N11z | `Microsoft.Network/privateDnsZones` (×5) and `…/virtualNetworkLinks` | `privatelink.blob.core.windows.net`, `privatelink.queue.core.windows.net`, `privatelink.table.core.windows.net`, `privatelink.vaultcore.azure.net`, `privatelink.database.windows.net`; link `link-vnet-cs22demo-<env>`, `registrationEnabled` false | Location `global`. A zone can be deleted only after its link delete has completed | N1 | `avm/res/network/private-dns-zone:0.8.1` |
| N12 | Private endpoint and three DNS zones for Foundry | `pe-aif-<env>`, group ID `account`; zones `privatelink.cognitiveservices.azure.com`, `privatelink.openai.azure.com`, `privatelink.services.ai.azure.com` | Conditional on `foundryPrivateEndpoint`, default `false`: not deployed, because no policy forces the Foundry account private. Turning it on is a design decision, not a routine setting | N6, 21 | As N7 and N7z |

The subnet sizes follow the platform minimums with headroom. A Container Apps workload-profiles environment needs at least a `/27`; a `/24` leaves room for 8 apps × 3 replicas, job executions and platform-reserved addresses. Flex Consumption guidance is a `/27` for one app and a `/26` with headroom. The endpoint subnet needs one address per endpoint plus the five addresses Azure reserves.

### 2.2 Fabric overlay rows (design only, not built)

These rows describe the optional Fabric Real-Time Intelligence overlay ([architecture §12](architecture.md#12-optional-extension-fabric-real-time-intelligence)). They are not in the templates today. When built, each row deploys only when the master switch `fabricRti` and its named sub-switch are `true` (§5). Every switch defaults to `false`, so the default estate and its what-if do not change. Every row carries the demo tags plus `component=fabric-rti` and `fabric-role=<capacity|events|diag|guard>`, which `postprovision` checks read-only. Values marked "to be confirmed" need a lab test before the build.

| # | Resource type | Name pattern | SKU and settings | Region | Depends on | Bicep module | Switch |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 34 | `Microsoft.Fabric/capacities` at API `2026-09-01-preview` | `fab<envalnum><tok>` (§1) | F4 by default (`fabricCapacitySku`, allowed `F2` and `F4`); `sku.tier` `Fabric`; `properties.administration.members` = the deployer's object ID and the operator's UPN (format for a service principal to be confirmed); `properties.overage.state` `Disabled`, set explicitly, because this API version requires it; tag `fabric-window-end` from azd `FABRIC_WINDOW_END`. Created active; `postprovision` suspends it unless a window is declared | swedencentral | 1 | `avm/res/fabric/capacity:0.1.2` if it exposes the overage setting (to be confirmed), otherwise raw | `fabricRti` and any goal |
| 35 | `Microsoft.EventHub/namespaces` (events) | `evhns-cs22demo-<env>-<tok>` | Basic, 1 throughput unit (`eventHubsSku`; Standard only if Basic is refused, about USD 10.80 more per month); `disableLocalAuth` `true`; `minimumTlsVersion` `1.2`; `publicNetworkAccess` `Enabled` with Entra-only authentication; Capture off. Effective values are read back after creation. Basic with `disableLocalAuth` is to be confirmed | swedencentral | 1 | `avm/res/event-hub/namespace:0.15.3` | `fabricGoal3`, or the keyless log export |
| 36 | `…/namespaces/eventhubs` | `evh-workflow-events` | 2 partitions, retention 1 day (the Basic maximum), consumer group `$Default` only; `partition_key` = `presentation_ref` | | 35 | Inside 35 | `fabricGoal3` |
| 37 | `Microsoft.EventHub/namespaces` (diagnostics, only with a shared-access rule) | `evhns-cs22demo-diag-<env>-<tok>` | Basic (Standard if Basic is refused); local authentication on, because the rule of row 39 needs it; holds only diagnostic hubs; Capture off | swedencentral | 1 | `avm/res/event-hub/namespace:0.15.3` | A log-export switch with `fabricDiagExportAuth` = `SasRule` |
| 38 | `…/namespaces/eventhubs` | `evh-diag` | In 35 (keyless) or 37 (shared-access rule); 2 partitions, 1 day | | 35 or 37 | Inside the namespace module | Log-export switches |
| 39 | `…/namespaces/authorizationRules` (only with a shared-access rule) | `diag-export` | The narrowest rights the diagnostic setting accepts (to be confirmed); referenced by resource ID only: no `listKeys`, and no key in any output, setting, log or document | | 37 | Inside 37 | As 37 |
| 40 | `Microsoft.Insights/diagnosticSettings` | `diag-to-fabric` on 25 (`GatewayLogs`) and, optionally, on 14 (`FunctionAppLogs`) | Event Hubs destination hub 38; only log categories that are free to export; keyless if the platform allows it (to be confirmed), otherwise `eventHubAuthorizationRuleId` = row 39. Container Apps log categories, which cost money to export, only with `fabricGoal1BillableAddOn` after pricing | | 25, 14, 38 (39) | Inside each module | `fabricGoal1Apim`, `fabricGoal1FunctionLogs` |
| 41 | `Microsoft.Authorization/roleDefinitions` | `tf-fabric-suspender (cs22demo-<env>)` | Actions `Microsoft.Fabric/capacities/read` and `Microsoft.Fabric/capacities/suspend/action` (names to be confirmed); assignable scope this resource group. Survives the group delete: `postdown` deletes it by ID (teardown item 23) | | 1 | raw (as row 29) | `fabricRti` |
| 42 | `Microsoft.Logic/workflows` (Consumption; the guard that suspends a forgotten capacity) | `logic-cs22demo-fabricguard-<env>` | System-assigned identity; runs every 30 minutes (`fabricGuardIntervalMinutes`); reads capacity 34 and suspends it when it is active and has no window tag, is past `fabric-window-end` plus 15 minutes, or has run more than 24 hours since the window started; built-in HTTP actions only, no connector; diagnostic setting `diag-to-log` | swedencentral | 34, 41 | `avm/res/logic/workflow:0.6.0` | `fabricRti` |
| 43 | `Microsoft.Authorization/roleAssignments` (overlay) | `id-workflow` gets Azure Event Hubs Data Sender on hub 36; the identity of 42 gets role 41 on capacity 34 (see §4) | By role definition ID; hub or resource scope only, never namespace, resource group or subscription | | 36, 41, 42 | `avm/ptn/authorization/resource-role-assignment:0.1.2` | With the row it grants on |
| 44 | `Microsoft.Insights/metricAlerts` | `alert-fabricguard-failed-<env>` | `RunsFailed > 0` on 42, 5-minute window, to 46 | global | 42, 46 | `avm/res/insights/metric-alert` (version to be confirmed) | `fabricRti` |
| 45 | `Microsoft.Insights/scheduledQueryRules` (×3) | `alert-apim-refusals-<env>`, `alert-opsrunner-failed-<env>`, `alert-fabricguard-heartbeat-<env>` (no successful guard run in 2 hours) | On 2, evaluated every 5 to 15 minutes; messages carry counts and names only; price to be confirmed | swedencentral | 2, 46 | `avm/res/insights/scheduled-query-rule` (version to be confirmed) | `fabricRti` |
| 46 | `Microsoft.Insights/actionGroups` | `ag-cs22demo-<env>` | One email receiver, `notifyEmail` (the operator only) | global | 1 | `avm/res/insights/action-group` (version to be confirmed) | `fabricRti` |
| 47 | `Microsoft.Consumption/budgets` (overlay) | `budget-cs22demo-fabric-<env>` | USD 60 per month (`fabricOverlayBudgetUsd`) at resource-group scope, filtered on `component=fabric-rti`; actual-cost alerts at 50, 80 and 100 %, forecast at 100 %, to `notifyEmail`. Survives the group delete like row 31: `postdown` deletes it by ID (teardown item 23) | n/a | 1 | raw (as row 31) | `fabricRti` |

Fabric workspaces and items are not ARM resources; see §10.

## 3. Container Apps detail (row 8)

| Service | CPU and memory | Ingress | Health probe | Notes |
| --- | --- | --- | --- | --- |
| `workbench` | 0.5 vCPU, 1 GiB | External, port 8000 | `/healthz` | Serves the single-page app; sets a content security policy header |
| `approval-service` | 0.25 vCPU, 0.5 GiB | External, port 8000 | `/healthz` | |
| `docs-service` | App 0.5 vCPU, 1 GiB, plus a ClamAV sidecar of 1 vCPU, 2 GiB (at least 2 GiB) | External | `/healthz` (does not wait for SQL) | Sidecar image from row 6 by digest, with signatures built in; the startup probe allows for the daemon to load |
| `mcp-adapters` | 0.5 vCPU, 1 GiB | External; only `id-apim` may call it (built-in authentication), because API Management sits outside the network | `/healthz` | |
| `sim-trade-finance`, `sim-core-banking`, `sim-screening`, `sim-payment-hub` | 0.25 vCPU, 0.5 GiB each | External | `/healthz` | |

All apps share these settings:

* Target port 8000 (`containerAppPort`, `PORT`) from the first provision. Before the first `azd deploy`, the placeholder image is `mcr.microsoft.com/dotnet/samples:aspnetapp-10.0` with `ASPNETCORE_HTTP_PORTS` = 8000 and TCP startup, liveness and readiness probes. With the real image, the probes are HTTP `/healthz`
* `minReplicas` 0 (1 with `demoWarm` for `mcp-adapters`, `docs-service` and the four `sim-*`), `maxReplicas` 3, HTTP scale rule at 20 concurrent requests
* Images by digest, using the azd "exists or latest image" pattern (`<service>Exists` parameter), so a new provision never reverts an app to the placeholder
* The user-assigned identity from row 4 for registry pull and every outbound call, with `AZURE_CLIENT_ID` set (see [interfaces §14](interfaces.md#14-configuration-keys-environment-variables))
* SQL, Blob and Key Vault names resolve through the linked private DNS zones; no app setting carries a private IP address
* The warm window is driven by the azd variable `DEMO_WARM`, which sets `demoWarm`; no app reads a warm setting itself
* Every service image and the `ops-runner` image start `FROM` a digest, verify the Microsoft package key by SHA-256 before `gpg --dearmor`, and install `msodbcsql18=18.7.1.1-1` ([interfaces §10.1](interfaces.md#101-schemas))

## 4. Role assignments (Bicep unless marked hook)

The full matrix is [interfaces §12.2](interfaces.md#122-matrix). Summary:

| Principal | Role | Scope | Created by |
| --- | --- | --- | --- |
| The 8 Container App identities and `id-ops-runner` | AcrPull | 5 | Bicep |
| `id-approval-service` | Key Vault Crypto User | 20 | Bicep |
| `id-workflow`, `id-sim-payment-hub`, `id-sim-core-banking`, `id-sim-trade-finance` | `tf-key-public-reader` | 20 | Bicep |
| `id-workflow` | `tf-killswitch-writer` | Each `tf-ks-*` named value | `postprovision` hook, after creating the values if absent |
| `id-workflow` | Cognitive Services User (`a97b65f3-24c7-4388-baec-2e87135dc908`), the narrowest role that can call agents | 21 (account) | Bicep, role ID from parameter `workflowFoundryRoleId` |
| `id-workflow` | Durable Task Data Contributor | 15 task hub | Bicep |
| `id-workflow` | Storage Blob Data Owner | Containers `azure-webjobs-hosts`, `azure-webjobs-secrets`, `app-package-workflow` of 10 | Bicep |
| `id-workflow` | Storage Queue Data Contributor, Storage Table Data Contributor | Account 10 (queues and tables hold Functions host data only) | Bicep |
| `id-workflow` | Storage Blob Data Contributor | Containers `evidence`, `exports` | Bicep |
| `id-workflow` | Custom `tf-acs-email-sender`, the narrowest role that can send email | 28 | Bicep, role ID from row 29's output |
| `id-docs-service` | Cognitive Services User (`a97b65f3-…`) | 21 | Bicep |
| `id-docs-service` | Storage Blob Data Contributor | Containers `docs`, `layout` | Bicep |
| `id-workbench` | Storage Blob Data Reader | Containers `evidence`, `exports` | Bicep |
| `id-ops-runner` | Storage Blob Data Contributor | Containers `scenario-packs`, `layout` | Bicep |
| `id-ops-runner` | SQL Entra administrator (a server property, not a role assignment) | 17 | Bicep |
| The deployment identity (`principalId`, `principalType` parameters) | Durable Task Data Contributor on 15 (for the dashboard); Foundry User (`53ca6127-db72-4b80-b1b0-d745d6d5456d`) on 21, for the agent and connection scripts | As stated | Bicep, by role ID (`operatorFoundryRoleId`) |
| App roles (`Svc.*`, `Tools.*`) and SQL contained users | Entra app-role assignments; SQL users `CREATE USER … WITH SID = …, TYPE = E`, run by the job | Entra; database | Hooks and the job |
| `id-workflow` (Fabric overlay, `fabricGoal3`) | Azure Event Hubs Data Sender (`2b629674-e913-4c01-ae53-ef4638d8f975`, to be confirmed by the build's role-ID check) | Hub `evh-workflow-events` (row 36) only, never the namespace | Bicep, by role ID |
| Fabric workspace identity (overlay; not a principal of this template) | Azure Event Hubs Data Receiver (`a638d3c7-ab3a-418d-83e6-5f17a39d4fde`, to be confirmed) | Hubs `evh-workflow-events` and, with log export, `evh-diag` (row 38) only | `postprovision` hook, after the workspace identity exists; removed with the hub; `verify-teardown` checks none is left |
| Guard Logic App identity (overlay, row 42) | Custom `tf-fabric-suspender (cs22demo-<env>)` (row 41: read and suspend) | Capacity 34 only | Bicep, role ID from row 41 inside the module |
| Deployment identity and operator (overlay) | Fabric capacity administrator through `properties.administration.members` (row 34); Fabric workspace Admin (deployer, as creator) and Contributor (operator) | Fabric, not Azure RBAC | Capacity members in Bicep; workspace roles by hook |

The deployment identity holds no Storage, Key Vault or SQL data role: those data planes are unreachable from its machine and it does not need them. It starts the job through its existing Owner or Contributor rights (`Microsoft.App/jobs/start/action`).

No workload identity has an assignment at subscription or resource-group scope, except through the budget. No workload holds `Contributor`, `Owner` or `API Management Service Contributor`, and no workload identity can start or change the job. The deployment service principal's subscription Owner role is granted once by its bootstrap script, not by Bicep. In the Fabric overlay, no workload or Fabric identity holds Owner, Contributor or Azure Event Hubs Data Owner on a namespace, and no persona or persona group gets any Fabric or Event Hubs role.

## 5. Parameters (`main.bicepparam` defaults)

| Parameter | Default | Purpose |
| --- | --- | --- |
| `environmentName` | From azd | Names and tags |
| `location` | `swedencentral` | Region of every regional resource |
| `principalId` | The deployment identity's object ID | Its role assignments (§4) |
| `principalType` | azd `AZURE_PRINCIPAL_TYPE`, default `User` (`ServicePrincipal` with `DEMO_AUTH_MODE=Spn`) | Its role assignments |
| `notifyEmail` | Required, no default | Budget alerts; also the default API Management publisher email |
| `apimPublisherEmail` | Defaults to `notifyEmail` | API Management system notifications |
| `vnetAddressPrefix` / `subnetCaePrefix` / `subnetFuncPrefix` / `subnetPePrefix` | `10.60.0.0/22` / `10.60.0.0/24` / `10.60.1.0/26` / `10.60.1.64/27` | Address plan (§2.1) |
| `defaultOutboundAccess` | `true` (set explicitly on N3 and N4) | Outbound internet access without a NAT gateway |
| `natGateway` | `false` | Contingency only, if default outbound access is ever removed (N5) |
| `foundryPrivateEndpoint` | `false` | Contingency only, if a policy forces Foundry private (N12) |
| `demoWarm` | `false` | Warm demo window (§3) |
| `containerAppsMinReplicas` / `containerAppsMaxReplicas` | `0` / `3` | Cost guardrail |
| `functionMaximumInstanceCount` / `functionAlwaysReady` | `4` / `0` | Cost guardrail |
| `workflowG4MaxReopens` / `workflowManualResumeMax` | `3` / `3` (ranges 0 to 10 and 1 to 10; optional azd `TF_G4_MAX_REOPENS`, `TF_MANUAL_RESUME_MAX`) | Row 14 app settings of the same names ([interfaces §6.2](interfaces.md#62-external-events), §6.2b) |
| `workflowAgentStepRateLimitBudgetS` | `600` seconds (range 30 to 900; code default 180; optional azd `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`) | Row 14 app setting `TF_AGENT_STEP_RATE_LIMIT_BUDGET_S`: how long an agent step may wait out model rate limits ([interfaces §6.2a](interfaces.md#62a-agent-step-retries)) |
| `workflowAgentStepMaxConcurrency` | `2` (range 0 to 20, 0 = no cap; equals the code default; optional azd `TF_AGENT_STEP_MAX_CONCURRENCY`) | Row 14 app setting `TF_AGENT_STEP_MAX_CONCURRENCY`: agent steps in flight per model deployment across all Function instances |
| `workflowAgentStepSlotWaitS` | `180` seconds (range 0 to 900; equals the code default; optional azd `TF_AGENT_STEP_SLOT_WAIT_S`) | Row 14 app setting `TF_AGENT_STEP_SLOT_WAIT_S`: the longest wait for a slot before `MODEL_CAPACITY_BUSY` |
| `workflowSendMaxOutputTokens` | `true` (code default `true`; optional azd `TF_AGENT_SEND_MAX_OUTPUT_TOKENS`) | Row 14 app setting `TF_AGENT_SEND_MAX_OUTPUT_TOKENS`: sends the per-agent output-token caps with each request. Must be `true` on GPT-5.1 |
| `workflowPythonThreadCount` | `16` (range 1 to 32; optional azd `WORKFLOW_PYTHON_THREADS`) | Row 14 app setting `PYTHON_THREADPOOL_THREAD_COUNT`. The worker default, min(32, CPUs + 4), is about 5 on a 2048 MB Flex instance, and an agent step blocks a thread for minutes, so activities would queue behind each other |
| `dtsSku` | `Consumption` (the only allowed value) | Cost guardrail |
| `sqlMinVcore` / `sqlMaxVcore` / `sqlAutoPauseMinutes` / `sqlMaxSizeGb` | `0.5` / `2` / `60` / `10` | Cost guardrail |
| `logDailyQuotaGb` / `logRetentionDays` | `1` / `30` | Cost guardrail |
| `budgetAmountUsd` | `300` | Monthly budget (row 31) |
| `budgetStartDate` | First day of the current month at deployment time | Budget period |
| `modelGeneral` / `modelExam` | `{ deploymentName: 'gpt-51-general', name: 'gpt-5.1', version: '2025-11-13' }` / `{ deploymentName: 'gpt-51-exam', name: 'gpt-5.1', version: '2025-11-13' }` | Model deployments (row 23). Type `modelDeploymentSpec` in `modules/ai/foundry-rai.bicep`; the two deployment names must differ (`fail()` guard). Not azd keys: changing the model is a reviewed change of these defaults, with new deployment names and matching agent definitions |
| `modelCapacityGeneral` / `modelCapacityExam` | `500` / `250` thousand tokens per minute (azd `MODEL_CAPACITY_GENERAL` 1 to 1000, `MODEL_CAPACITY_EXAM` 1 to 250; `demo` sets 750 for general) | Throughput limit (row 23, note f). A fresh estate needs 750 unused in the regional quota; an azd environment that holds an explicit value keeps it until changed |
| `apimSku` / `apimCapacity` | `Developer` / `1` | API Management tier |
| `apimKillSwitchReady` | `false`; azd `APIM_KILLSWITCH_READY`, computed by `preprovision` | Two-step policy rollout (row 26, note h) |
| `toolsAudienceUri` | `api://tf-agent-tools-demo` (module default) | Second accepted tool-token audience (v1 tokens) |
| `containerAppPort` | `8000` | Ingress target port of every Container App |
| `workflowFoundryRoleId` | `a97b65f3-24c7-4388-baec-2e87135dc908` (Cognitive Services User) | `id-workflow` role on the Foundry account |
| `operatorFoundryRoleId` | `53ca6127-db72-4b80-b1b0-d745d6d5456d` (Foundry User) | Deployment identity role on the Foundry account |
| `keyVaultPurgeProtection` | `false` | Lets the teardown purge the vault |
| `keyVaultNetworkBypass` | `AzureServices` | Required for ARM to create the signing key on a private vault |
| `entraWorkbenchClientId`, `entraToolsClientId`, `entraPlatformClientId`, `entraPlatformAppIdUri`, `toolsTokenAudience` (= `entraToolsClientId`) | From `preprovision` (azd environment) | Audiences and caller lists |
| `<service>Exists` (×8), `opsRunnerExists` | From azd and the hooks | "Exists or latest image" pattern |
| `foundryNameSalt` | Required, no default, exactly 6 characters; azd `FOUNDRY_NAME_SALT`, written by `preprovision` | Foundry account name (row 21) |
| `raiPostToolCallFilter`, `evidenceRetentionDays`, `enableTelemetry` | As in `main.bicepparam` | Content filter option, evidence immutability period, module telemetry |
| `fabricRti` | `false`; azd `FABRIC_RTI` | Fabric overlay master switch (design only): with `false`, no row of §2.2 is deployed, what-if shows no change and the event publisher is not created |
| `fabricGoal2` / `fabricGoal3` | `false` / `false`; azd `FABRIC_GOAL2`, `FABRIC_GOAL3` | Overlay dashboard / live event stream. `fabricGoal3` also sets the Function app setting `TF_LIVE_EVENTS_ENABLED` ([interfaces §14](interfaces.md#14-configuration-keys-environment-variables)) |
| `fabricGoal1Apim` / `fabricGoal1FunctionLogs` / `fabricGoal1BillableAddOn` | `false` / `false` / `false` | Overlay log export. By default only free log categories; the add-on only after pricing and a measured daily volume ceiling |
| `fabricDiagExportAuth` | `Keyless` | `SasRule` only if keyless export proves impossible and policy allows local authentication |
| `fabricCapacitySku` | `F4` (allowed `F2`, `F4`) | Capacity size |
| `fabricCapacityAdmins` | Required when `fabricRti` is `true`: the deployer's object ID and the operator's UPN (format to be confirmed) | Capacity administrators |
| `fabricWindowEnd` | `''`; azd `FABRIC_WINDOW_END`, written by `Start-FabricWindow` | Copied to the capacity tag `fabric-window-end` |
| `fabricGuardIntervalMinutes` / `fabricWindowGraceMinutes` | `30` / `15` | The guard suspends a capacity at most 45 minutes after its window ends |
| `eventHubsSku` | `Basic` (allowed `Basic`, `Standard`) | Event Hubs tier; Capture is never enabled |
| `fabricOverlayBudgetUsd` | `60`; `0` removes the overlay budget | Overlay budget (row 47) |

## 6. Outputs (consumed by hooks, services and scripts)

The template has 64 outputs, the maximum ARM allows; `Test-DeploymentNames.ps1` fails above 64, so a new value must be folded into an existing JSON map output.

| Group | Outputs |
| --- | --- |
| Resource group and registry | `AZURE_RESOURCE_GROUP`, `AZURE_CONTAINER_REGISTRY_ENDPOINT`, `AZURE_CONTAINER_REGISTRY_NAME` |
| Services and identities | Each `SERVICE_<NAME>_URI`, `SERVICE_WORKFLOW_NAME`; each `ID_<SERVICE>_CLIENT_ID` and `_PRINCIPAL_ID` (including `ID_OPS_RUNNER_*`, `ID_APIM_*`, `ID_WORKFLOW_PRINCIPAL_ID`) |
| Foundry | `FOUNDRY_ENDPOINT`, `FOUNDRY_ACCOUNT_NAME`, `FOUNDRY_PROJECTS` (JSON map agent → `{name, endpoint, principalId}`), `FOUNDRY_MODEL_DEPLOYMENTS` (JSON map `general`/`exam` → `{deploymentName, model, version, sku, capacity, raiPolicyName}`) |
| API Management | `APIM_NAME`, `APIM_GATEWAY_URL`, `APIM_MCP_ENDPOINTS` (server → `<gateway>/<server>/mcp`), `APIM_POLICY_MODE` (`bootstrap` or `generated`), `KILLSWITCH_WRITER_ROLE_ID` |
| Data and keys | `SQL_SERVER_FQDN`, `SQL_DATABASE`, `KEY_VAULT_URI`, `SIGNING_KEY_ID`, `STORAGE_DATA_ACCOUNT` |
| Workflow and email | `DTS_ENDPOINT`, `TASK_HUB_NAME`, `ACS_ENDPOINT`, `ACS_SENDER_ADDRESS` |
| Monitoring | `APPLICATIONINSIGHTS_CONNECTION_STRING`, `LOG_ANALYTICS_WORKSPACE_ID` |
| Network and job | `VNET_ID`, `SUBNET_CAE_ID`, `SUBNET_FUNC_ID`, `SUBNET_PE_ID`, `PRIVATE_DNS_ZONE_IDS` (JSON map), `CAE_INFRASTRUCTURE_RG`, `OPS_RUNNER_JOB_NAME`, `NAT_GATEWAY_ENABLED` |

The Fabric overlay adds no output. Hooks find rows 34 to 47 with `az resource list -g <rg> --tag component=fabric-rti` and the `fabric-role` tag, and read their properties with `az resource show`. A build test asserts one resource per role and both tags on every overlay row.

## 7. Ordering notes and the hooks

1. `preprovision` checks the tenant and the deployment identity (the interactive MFA user, or the certificate service principal with `DEMO_AUTH_MODE=Spn`; `Sync-DemoPrincipalEnv` sets `AZURE_PRINCIPAL_ID` and `AZURE_PRINCIPAL_TYPE`). It creates the Entra apps, roles and users, writes client IDs and audiences into the azd environment, computes `APIM_KILLSWITCH_READY` and resets stale `*_EXISTS` values when the group is absent. It then writes the Foundry name salt (`FOUNDRY_NAME_SALT`: generated if absent, refused if it would change under a live account), creates the resource group and registry through `Demo/infra/bootstrap/acr-bootstrap.bicep` (subscription deployment `cs22demo-acr-<env>`) and imports the pinned ClamAV image by digest (row 6).
2. Bicep deploys the network rows N1 to N12 first, then rows 1 to 33. API Management (rows 25 and 26) needs the agent build output (`Demo/src/agents/build/out/**`) at compile time. Private endpoints and their zone groups deploy with or right after their target resources.
3. `postprovision` runs in this order: (0) writes the Foundry blocklist items (row 24); (1) checks, read-only, that the pinned ClamAV digest is in the registry; (2) builds the `ops-runner` image with `az acr build` (explicit context, `--file` relative to it), points row 33 at its digest and sets `OPS_RUNNER_EXISTS=true`; (3) assigns the `Svc.*` and `Tools.*` app roles and the workbench redirect URI; (4) runs `Invoke-OpsRunner -Mode schema,sql-users,sql-ping` ([interfaces §20](interfaces.md#20-ops-runner-job-contract)); (5) creates each `tf-ks-*` value if absent and polls it until it reads `running`; (6) assigns `tf-killswitch-writer` on each value; (7) arms the generated MCP policies (`apim-mcp-policies.bicep`, `armed=true`) and verifies them; (8) sets `APIM_KILLSWITCH_READY=true` and `APIM_POLICY_MODE=generated`. It also links Foundry project tracing to row 3 if Bicep cannot. Role assignments take time to propagate, so the hooks retry; allow up to 10 minutes before the first Function app start check.
4. `predeploy` refuses to continue unless `APIM_POLICY_MODE` is `generated` and `OPS_RUNNER_EXISTS` is `true`; it also copies the common code into the workflow package and checks synced assets. `azd deploy` then deploys the 9 services: the Container Apps through a registry build, and the Function app through its private deployment container, with `az functionapp deployment source config-zip` as the fallback (never `az functionapp deploy`). `postdeploy` creates the agents and their connections (`conn-<agent>-<server>`; an agent whose Entra identity is missing or disabled is re-created, [interfaces §9.1](interfaces.md#91-agent-lifecycle-and-the-foundry-agent-identity)), then seeds the scenarios through the job on request.
5. A second what-if after deployment may show only the entries listed in `Demo/infra/what-if-known-noise.md` (rules W01 to W28). Policy-added diagnostic settings and policy-set `publicNetworkAccess` values must not show as drift.
6. Teardown: `predown` (guard, snapshot, delete the Foundry agents), `azd down --force --purge`, `postdown`, `verify-teardown` ([cost-and-teardown §6](cost-and-teardown.md#6-teardown)).
7. Fabric overlay (design only). Every step runs only with `FABRIC_RTI=true`, and a failure is a warning, never a stop for the base estate:
   * `preprovision` registers `Microsoft.Fabric`, checks quota read-only, writes `FABRIC_NAME_SALT`, checks the Fabric tenant settings read-only (and skips every Fabric step if a setting is organisation-wide or Copilot or cross-geo processing is on) and records the capacity state
   * Bicep deploys rows 34 to 47 with the base rows
   * `postprovision`, after its base steps: finds the overlay resources by tag, reads the effective namespace settings, suspends again a capacity that was paused, gets a Fabric token as the deployer (or leaves the setup to an operator script, `Invoke-FabricSetup.ps1`), creates or adopts the workspace, assigns roles, sets up the workspace identity and its hub-scope Data Receiver role, creates the items for each enabled switch, records their IDs and suspends the capacity unless a window is declared
   * `predown` resumes a paused capacity, removes the workspace identity (to be confirmed), hard-deletes the items and the workspace, records their IDs and suspends the capacity, all before the group delete
   * `postdown` deletes the overlay budget (row 47) and the custom role definition (row 41) by ID

ARM deployment names: every module deployment shares the resource group's deployment namespace, so names are deterministic, unique across the template and at most 64 characters, following `<parent module>-<resource>` (for example `registry-cr`, `sql-server`, `sql-pe`). A naming test audits the 196 nested deployments.

Template size: ARM limits the request template to 4 MiB (4,194,304 bytes). azd sends the compiled template as compact, HTML-escaped JSON (`<`, `>` and `&` as `\u003c`, `\u003e` and `\u0026`), not as the indented `main.json`. Sizes today: indented 3,143,019 bytes, compact 1,545,831 bytes, as sent by azd 1,556,116 bytes. `infra/tests/Test-DeploymentNames.ps1` checks the size azd sends and keeps the indented file under a 3.8 MB budget, the worst case for any client.

## 8. Not deployed (by decision)

* AI Search, Cosmos DB, Static Web Apps
* A hub-and-spoke network, Azure Firewall, Application Gateway, a jump VM or Bastion
* API Management inside the network (address range reserved, N1)
* The NAT gateway (N5) and the Foundry private endpoint (N12): not needed
* A second storage account
* Private endpoints for the registry, Communication Services, Durable Task Scheduler and API Management; private ingress for the Container Apps
* Provisioned throughput units, Foundry Standard agent setup, Dedicated workload profiles, Durable Task Scheduler Dedicated
* Bicep for the Foundry blocklist items (`postprovision` writes them), the `tf-ks-*` named values (the hook creates them) or any Entra object (scripts create them)
* The `tf-demo-smoke` password-flow client (created only on request)
* Any Key Vault secret
* For the Fabric overlay: SQL mirroring and SQL change event streaming, Copilot in Fabric (the tenant setting is checked off), a private Event Hubs path ([security posture §5](security-posture.md#5-deferred-hardening-follow-up-items-not-in-scope)), Event Hubs Capture, a transactional outbox, any Fabric item in Bicep (not possible; hooks create them, §10), the Real-Time hub "Azure Diagnostics" wizard, and export of log categories that cost money, by default

The `predown` hook exists, but it deploys and deletes no ARM resource: it checks the target, saves names for `postdown` and deletes the Foundry agents.

## 9. Standing resources outside the estate

These are not declared by `Demo/infra/main.bicep`, not in `rg-cs22demo-<env>-sdc`, and left alone by `azd down`. They are kept across estates and removed only in the final cleanup of the demo ([cost-and-teardown §6](cost-and-teardown.md#6-teardown), items 13 to 16).

| Resource | Name | SKU and cost | Created and removed by | Purpose |
| --- | --- | --- | --- | --- |
| Resource group | `rg-tfdemo-policyprobe` | n/a; tags `purpose=policy-probe`, `azd-env=none` and the four governance opt-out tags | `Demo/infra/tests/Test-ApimPolicies.ps1 -EnsureProbe` (template `Demo/infra/probe/apim-policyprobe.bicep`); `-RemoveProbe`, which deletes only a group with the right tag | Holds the policy-check API Management only |
| `Microsoft.ApiManagement/service` | `apim-tfdemo-pp-<uniqueString(subscription().id)>` | Consumption, capacity 0, `swedencentral`; about USD 0 while idle, because it never receives a gateway call | The same script; `-EnsureProbe` first purges a soft-deleted service of that name, `-RemoveProbe` purges after deleting | Checks that every generated MCP policy saves before a provision ([probe README](../../infra/probe/README.md)). No network, identity, logger or real backend; its named values are non-secret placeholders |
| Deployment service principal | `tf-demo-deployer-<env>` | Free | `New-DeploymentPrincipal.ps1` / `Remove-DeploymentPrincipal.ps1` | Unattended deployment and teardown |
| Subscription deployment records | `cs22demo-acr-<env>`, azd `<env>-<n>` | Free metadata | ARM and azd; not deleted by the teardown | Deployment history |

## 10. Resources created by hooks outside ARM (Fabric overlay, design only)

Fabric workspaces and items are not ARM resources and are not in `main.bicep`. When the overlay is built, they exist only with `FABRIC_RTI=true` and the matching sub-switch. `postprovision` creates them through the Fabric REST API as the deployment identity (or the operator runs `Invoke-FabricSetup.ps1` when the service principal cannot get a Fabric token). Before creating anything, it looks each object up by its recorded ID (`.azure/<env>/fabric-items.json`, `FABRIC_WORKSPACE_ID`) or salted name, so a rerun creates no duplicate. `predown` removes them with `hardDelete=true` while the capacity still exists.

| Object | Name | Created by | Removed by | Residue and check |
| --- | --- | --- | --- | --- |
| Fabric workspace, assigned to capacity 34 | `ws-cs22demo-<env>-<fsalt>` | `postprovision` | `predown` (a soft delete, kept 7 days by default) | A soft-deleted workspace is a warning with administrator steps; a workspace still active fails the `fabric-workspace-absent` check |
| Workspace roles | Deployer Admin (as creator), operator Contributor; nobody else | `postprovision` | With the workspace | None |
| Workspace identity (an Entra service principal and app registration managed by Fabric) | One per workspace | `postprovision` | `predown` removes it if possible (to be confirmed), otherwise it goes when the workspace is purged | Warning with administrator steps (`fabric-ws-identity-residue`); no Azure role assignment may remain (`fabric-ws-identity-no-role`) |
| Data Receiver assignments of the workspace identity | Hub scope (§4) | `postprovision` (ARM) | With the hub, when the group is deleted | Checked as above |
| Eventhouse and KQL database | `eh-cs22demo`, `kqldb-cs22demo` (`parentEventhouseItemId`) | `postprovision` (live events or log export) | `predown` | None (soft delete not expected, to be confirmed) |
| KQL tables, mappings, functions and policies | `WorkflowEvents`, `DiagRaw`, `ApimGatewayLogs`, `FunctionAppLogs_x`; retention 30, 14 and 1 days; cache 7, 3 and 1 days; OneLake availability off | `postprovision` (management commands) | With the database | None |
| Eventstreams | `es-workflow-events` (live events), `es-diag` (log export) | `postprovision` | `predown` | None |
| Real-Time dashboard and KQL queryset | `rtd-cs22demo` (pages "Platform", "Live", "Diagnostics"), `qs-cs22demo` | `postprovision` (dashboard switch; pages per enabled switch) | `predown` | An item soft delete of 3 days unless hard-deleted (to be confirmed) |
| Activator (Reflex) | `act-cs22demo` (rules ACT-01 to ACT-04) | `postprovision`, only if the service principal can create rules unattended | `predown` | None |
