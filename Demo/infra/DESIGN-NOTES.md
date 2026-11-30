# Demo/infra: origin and provenance

Authored by the iac-author for the implementation in an internal project record. the implementation (API Management, `Demo/azure.yaml`, `what-if-known-noise.md`) was added at an earlier revision from the build output.

## Authority

| Source | Used for |
|---|---|
| `Demo/docs/architecture/resource-table.md` (final, post-G0) | every resource row, SKU, AVM version, parameter (§5), output (§6), role (§4), network row (§2.1) |
| `Demo/docs/architecture/interfaces.md` | §1 services, §5 Easy Auth, §10.2 containers, §12 identities and roles, §14 environment keys, §20 `ops-runner` |
| `Demo/docs/architecture/architecture.md` §5, §12.4, §12.5 | address plan, private endpoints, final contract values |
| `Demo/docs/adr/ADR-001` to `ADR-006` | per-agent projects, kill-switch writer, app boundary, APIM tier, token trust, private networking |
| `Demo/docs/architecture/cost-and-teardown.md` | guardrails (budget, log cap, SQL, replicas, DTS, model capacity) |
| an internal project record | D9, D16, D21, D24, D25, Q7, PR-10, PR-11 lessons |

## Proven probe sources (shared by copy, architect follow-up on drift)

The probe Bicep that Gate G0 exercised is the template for the matching modules here. The probe files were read, not modified.

| Final module | Probe source (`Demo/scripts/probes/infra/`) | What was kept | What changed and why |
|---|---|---|---|
| `modules/network/network.bicep` | `probe-core.bicep` (`vnet`, `zBlob` to `zSql`, `link*`, `nat`, `natIp`) | delegation `Microsoft.App/environments` on both delegated subnets, explicit `defaultOutboundAccess` (`true`), `snet-pe` with `privateEndpointNetworkPolicies: Disabled` and `defaultOutboundAccess: false`, five zones with `registrationEnabled: false`, NAT behind a parameter | final address plan (`/22`, `/24`, `/26`, `/27`); three NSGs (row N2); one link name per zone; NAT idle timeout 4 min (row N5); Foundry zones behind `foundryPrivateEndpoint` (N12); AVM modules |
| `modules/network/private-endpoint.bicep` | `probe-core.bicep` (`pes`, `peDns`) | one endpoint per group ID, zone group `default` | reusable helper; AVM `private-endpoint` |
| `modules/data/storage.bicep` | `probe-core.bicep` (`stFunc`, `deployContainer`, `evidence`, `evidencePolicy`) | key access off, public access off, `defaultAction: Deny`, `bypass: AzureServices`, ARM containers, unlocked immutability | one account for data and host (row 10); eight containers (§10.2, row 11); deployment container renamed `app-package-workflow` |
| `modules/data/keyvault.bicep` | `probe-core.bicep` (`kv`, `signingKey`) | RBAC, soft delete 7 d, private, EC P-256 `sign`/`verify` key through ARM | **D9 fix: `networkAcls.bypass: AzureServices`** (the probe's `None` made the key PUT fail); purge protection parameter; AVM |
| `modules/data/sql.bicep` | `probe-core.bicep` (`sql`, `sqlDb`) | Entra-only admin = ops-runner identity (`principalType: Application`, SID = its principal ID, as proven), private, serverless 0.5 to 2 vCore, auto-pause 60, 10 GB, LRS | AVM; database diagnostics; server auditing off |
| `modules/ai/foundry.bicep` | `probe-core.bicep` (`ai`, `projA`, `projB`, `modelDeployment`) | AIServices S0, `allowProjectManagement`, `disableLocalAuth`, public, system-assigned project identities, serial project and deployment creation, GlobalStandard `NoAutoUpgrade` | six projects, two deployments, guardrails; AVM for the account; blocklist in `foundry-blocklist.bicep`, RAI policies and deployments in `foundry-rai.bicep` (DEV-049: the policies' module takes the blocklist name from the blocklist module output, so ARM preflight defers it) |
| `modules/messaging/communication.bicep` | `probe-core.bicep` (`emailSvc`, `emailDomain`, `acs`) | Europe, Azure-managed domain, linked domain | `disableLocalAuth: true`; AVM |
| `modules/compute/container-environment.bicep` | `probe-core.bicep` (`cae`) | workload profiles, Consumption only, VNet, external | logs: `azure-monitor` plus diagnostic setting (the probe's `log-analytics` destination needed `listKeys`); named infrastructure group; AVM |
| `modules/compute/container-app.bicep` | `probe-core.bicep` (`echoApp`, `echoAuth`) | Consumption profile, external ingress, placeholder image, Easy Auth `Return401` | **D21 fix: `defaultAuthorizationPolicy.allowedApplications`** (mandatory); user-assigned identity; `excludedPaths` `/healthz`; probes; scale rule; AVM. **DEV-036:** placeholder `mcr.microsoft.com/dotnet/samples:aspnetapp-10.0` on `ASPNETCORE_HTTP_PORTS` = 8000 instead of the probe's `k8se/quickstart` (port 80), `targetPort` 8000 and TCP probes from the first provision |
| `modules/compute/ops-runner-job.bicep` | `probe-core.bicep` (`opsJob`) | manual trigger, parallelism 1, completions 1, timeout 1800, retry 0, user-assigned identity, ACR pull by identity | **D16 lesson: `AZURE_CLIENT_ID` in the template env**; 1 vCPU / 2 GiB; `opsRunnerExists` pattern; final env names (interfaces §20.1) |
| `modules/compute/function-app.bicep` | `probe-core.bicep` (`plan`, `func`) | FC1, Python 3.12, 2048 MB, max 4, `virtualNetworkSubnetId` only, public, identity-based `AzureWebJobsStorage__accountName`, blob-container deployment storage | user-assigned identity only (interfaces §12.1); built-in auth with `allowedApplications`; final app settings; plan on AVM `web/serverfarm`, site + `authsettingsV2` + diagnostic setting as plain resources since then (review M8, template size; properties identical to AVM `web/site:0.24.0`) |
| `modules/compute/durable-task.bicep` | `probe-core.bicep` (`dts`, `taskHub`) | API `2025-11-01`, Consumption, `ipAllowlist: 0.0.0.0/0` | hub `th-presentations` |
| `modules/apim/apim.bicep` | `probe-apim.bicep` (`apim`) and `probes/Initialize-ProbeRuntime.ps1` `Initialize-ApimChain` (REST calls the G0 re-run made) | service `2024-05-01`, Developer, capacity 1, public, not injected; named values plain; REST API imported as `openapi+json` with `serviceUrl` = `<backend>/<server>`, `subscriptionRequired: false`; MCP API `type: mcp` on `2025-09-01-preview`; one MCP tool per REST operation with `operationId` = full operation resource ID, written ONLY through the server body `mcpTools` (DEV-114: the probe's separate `apis/tools` resources created a second entity of every new tool next to the one the server PUT creates under a generated resource name); tool name (= tool displayName) = operationId (G0 gateway logs show `OperationId=get_presentation_documents`) | user-assigned `id-apim` (probe: system-assigned) with named value `tf-apim-client-id`; TLS 1.0/1.1/SSL 3/3DES off; `azuremonitor` logger, service diagnostic and `GatewayLogs` diagnostic setting in Bicep (the G0 deployer added them by hand, D23); eight servers derived from the implementation OpenAPI; tool descriptions from the OpenAPI (probe: "Probe tool …"); **DEV-113**: each MCP server body also declares its complete tool set (`mcpTools`, the property the API contract carries; the probe shape omitted it, so every re-provision emptied the servers), and a `fail()` guard refuses tools over the APIM limits before any APIM write |
| `modules/apim/apim-mcp-policies.bicep` | `Initialize-ApimChain` policy PUT (`rawxml`, `2025-09-01-preview`, MCP API level) | generated policy bytes applied unmodified (`quota-by-key`) | `armed` switch: fail-closed bootstrap policy until the hook has created `tf-ks-*` (the probe created `tf-ks-extraction` before the policy) |

## build output consumed (`loadTextContent`, never copied)

`modules/apim/*.bicep` read `Demo/src/agents/build/out/openapi/mcp-tf-<server>.openapi.json` and `Demo/src/agents/build/out/policies/mcp-tf-<server>.policy.xml` (8 + 8 files) at compile time. The compiled template was checked byte-for-byte against the files and against `manifest.json` `outputs` SHA-256 (16 of 16 equal on 2026-11-21). Rebuild with `python -B Demo/src/agents/build/build.py` before `azd provision` whenever the agents change; `predeploy` runs `build.py --check`.

## Guardrail assets (copied unmodified)

| File in `modules/ai/guardrails/` | Source | SHA-256 |
|---|---|---|
| `rai-tf-strict.json` | the LLD agent deployment pack (not included in this repository) | `943B6485D3C35C68C4E0CEBCE09E70A1A3442D7798C050B8C12D58A4A5A94AD6` |
| `rai-tf-strict-outbound.json` | same folder | `ADE5B06B06CFDDB855D4804372DD1B6CC0FF1F8437E7FF3618F7D00021D7C200` |
| `bl-tipping-off.json` | same folder | `A1593007BE04600AF02A1699691AA2FE2FFDE477B2BA3D7D4054F1D3E20D99AA` |

`foundry-blocklist.bicep` and `foundry-rai.bicep` read only `properties` with `loadJsonContent` (the postprovision hook reads `items`); the pack's resource names (`aif-tf-prod-uaen/...`) and API version are ignored. The `PostToolCall` Indirect Attack filter is kept and can be dropped without editing the files (`raiPostToolCallFilter = false`) if the RP rejects it (resource-table row 24).

## AVM modules (pinned as resource-table)

`avm/res/network/virtual-network:0.10.2`, `network-security-group:0.5.4`, `nat-gateway:2.1.1`, `public-ip-address:0.13.0`, `private-endpoint:0.12.2`, `private-dns-zone:0.8.1`, `avm/res/managed-identity/user-assigned-identity:0.6.0`, `avm/res/insights/component:0.8.0`, `avm/res/container-registry/registry:0.13.2`, `avm/res/key-vault/vault:0.14.3`, `avm/res/sql/server:0.23.1`, `avm/res/communication/email-service:0.4.5`, `communication-service:0.6.0`, `avm/res/cognitive-services/account:0.19.2`, `avm/res/app/managed-environment:0.17.0`, `container-app:0.23.1`, `job:0.7.2`, `avm/res/web/serverfarm:0.7.1`, `site:0.24.0`, `avm/ptn/authorization/resource-role-assignment:0.1.2`. AVM telemetry is off (`enableTelemetry = false`).

Raw instead of the pinned AVM module (deviations in the change record): Log Analytics (row 2) and storage (row 10), whose AVM versions always call `listKeys()` in their outputs; budget (row 31), whose AVM version is subscription-scoped; custom role definitions (row 29), whose AVM version is management-group scoped; RAI and model deployments (rows 23, 24) for ordering; projects (row 22) and DTS (row 15), which have no AVM module; **API Management (row 25, DEV-117)**, raw `2024-05-01` as in the G0 probe instead of `avm/res/api-management/service:0.15.0`, to keep the compiled template small (row 26 is raw by the table).
