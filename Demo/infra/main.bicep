// CS22 demo: azd entry point (subscription scope). Creates rg-cs22demo-<env>-sdc and deploys resources.bicep into it.
// Authority: Demo/docs/architecture/resource-table.md (rows, §5 parameters, §6 outputs). Authoring only: the deployer
// runs what-if and every apply behind the Impactful-Action Gate (interactive MFA operator, plan D17).
// Status: the implementation, T01, T02, T03 and T04 (API Management rows 25, 26; azure.yaml; what-if-known-noise.md) authored
//.
targetScope = 'subscription'

// ================================================================ azd and operator
@description('azd environment name (lower case, at most 8 characters; resource-table §1).')
@minLength(1)
@maxLength(8)
param environmentName string

@description('Azure region (resource-table scope: swedencentral).')
param location string = 'swedencentral'

@description('Object ID of the interactive operator (azd AZURE_PRINCIPAL_ID). Empty: the operator role assignments are skipped.')
param principalId string = ''

@description('Principal type of principalId.')
@allowed([
  'User'
  'Group'
  'ServicePrincipal'
])
param principalType string = 'User'

@description('Budget alert recipient (decision D8). Required: no default.')
@minLength(6)
param notifyEmail string

// ================================================================ network (ADR-006, resource-table §2.1)
param vnetAddressPrefix string = '10.60.0.0/22'
param subnetCaePrefix string = '10.60.0.0/24'
param subnetFuncPrefix string = '10.60.1.0/26'
param subnetPePrefix string = '10.60.1.64/27'

@description('Explicit default outbound access on snet-cae and snet-func (PR-11 proven).')
param defaultOutboundAccess bool = true

@description('Contingency NAT gateway (PR-11: not needed).')
param natGateway bool = false

@description('Contingency Foundry private endpoint (G0: Foundry stayed public; true only after a project decision).')
param foundryPrivateEndpoint bool = false

// ================================================================ compute guardrails
@description('Demo window: minReplicas 1 for mcp-adapters, docs-service and sim-*.')
param demoWarm bool = false

@minValue(0)
param containerAppsMinReplicas int = 0

@minValue(1)
@maxValue(3)
param containerAppsMaxReplicas int = 3

@description('Port every Container App image listens on (workbench 8000 per resource-table §3; applied to all eight apps).')
param containerAppPort int = 8000

@minValue(1)
@maxValue(4)
param functionMaximumInstanceCount int = 4

@minValue(0)
param functionAlwaysReady int = 0

// Workflow bounds (polish; tf_workflow/config.py bounded_int fails start-up outside these ranges, so they are checked here too).
@description('TF_G4_MAX_REOPENS: automatic G4 re-opens after a fee quote expires, then the manual queue (0 to 10; code default 3).')
@minValue(0)
@maxValue(10)
param workflowG4MaxReopens int = 3

@description('TF_MANUAL_RESUME_MAX: manual_resume requests accepted per presentation (1 to 10; code default 3).')
@minValue(1)
@maxValue(10)
param workflowManualResumeMax int = 3

// DEV-006: the Foundry Agent Service holds a 429 for 32 to 187 s before it returns it, and that hold
// counts against this budget, so the code default 180 s allowed only 1 to 3 retries. 600 s leaves room for 3 to 6.
@description('TF_AGENT_STEP_RATE_LIMIT_BUDGET_S: wall time in seconds from an agent step\'s first model 429 to giving up (30 to 900; code default 180; IaC default 600, DEV-006).')
@minValue(30)
@maxValue(900)
param workflowAgentStepRateLimitBudgetS int = 600

// DEV-116 (project decision 2026-11-28): the concurrency cap and the slot wait of the workflow step runner become IaC
// parameters so an azd environment can raise the cap (the CS22 evaluation runs at 4 agent steps per model deployment). The IaC
// defaults equal the code defaults of tf_workflow/config.py (2 and 180 s), so an environment that sets neither keeps the
// previous behaviour; only the app settings appear once (what-if-known-noise.md).
@description('TF_AGENT_STEP_MAX_CONCURRENCY: agent steps in flight per model deployment across all Function instances (0 = no cap, 1 to 20; code default 2; IaC default 2, DEV-116).')
@minValue(0)
@maxValue(20)
param workflowAgentStepMaxConcurrency int = 2

@description('TF_AGENT_STEP_SLOT_WAIT_S: longest an agent step waits for a concurrency slot in seconds before MODEL_CAPACITY_BUSY (0 to 900; code default 180; IaC default 180, DEV-116).')
@minValue(0)
@maxValue(900)
param workflowAgentStepSlotWaitS int = 180

// DEV-094: TF_AGENT_SEND_MAX_OUTPUT_TOKENS of the workflow Function app. The repo default is true, the
// code default of tf_workflow/config.py and the SC-10 control (Foundry applies the cap sent per request, not the one in the
// agent definition). DEV-095 (project decision 2026-11-28 23:10, GPT-5.1 fallback): the demo runs on GPT-5.1 again, whose
// caps were measured (A25 sends them per request), so the value MUST be true; the CS22 `demo` environment, which held
// false for the GPT-6-sol trial, sets `azd env set TF_AGENT_SEND_MAX_OUTPUT_TOKENS true`. false only measures a new model.
// The stream deadline and the runaway stop stay active either way (they are not this flag).
@description('TF_AGENT_SEND_MAX_OUTPUT_TOKENS: send each agent\'s max_output_tokens with every Responses call (default true, SC-10, required on GPT-5.1, DEV-095; false = no per-request cap, only to measure a new model, DEV-094).')
param workflowSendMaxOutputTokens bool = true

// DEV-007: the activities are synchronous Python functions, and an agent step blocks its worker thread
// for minutes (model calls, 429 waits, slot waits). The Python worker's default pool is min(32, CPUs + 4), about 5 threads
// on a 2048 MB Flex instance, so a few blocked steps delay every other activity of that instance. 16 threads keep short
// activities flowing with runner concurrency up to 4. No cost (Flex bills instance memory-time, not threads).
@description('PYTHON_THREADPOOL_THREAD_COUNT of the workflow Function app (1 to 32; worker default min(32, CPUs + 4); IaC default 16, DEV-007).')
@minValue(1)
@maxValue(32)
param workflowPythonThreadCount int = 16

@allowed([
  'Consumption'
])
param dtsSku string = 'Consumption'

// ================================================================ data guardrails
@allowed([
  '0.5'
  '0.75'
  '1'
])
param sqlMinVcore string = '0.5'

@allowed([
  1
  2
])
param sqlMaxVcore int = 2

@minValue(15)
param sqlAutoPauseMinutes int = 60

@maxValue(32)
param sqlMaxSizeGb int = 10

@minValue(1)
@maxValue(1)
param logDailyQuotaGb int = 1

param logRetentionDays int = 30

param budgetAmountUsd int = 300

@description('Budget start: first day of the current month at deployment time (changes monthly; listed for the known-noise file).')
param budgetStartDate string = '${utcNow('yyyy-MM')}-01'

@description('Retention of the unlocked immutability policy on `evidence`, in days (architecture Q5 default).')
param evidenceRetentionDays int = 1

// ================================================================ Foundry (D7; PR-04, PR-05)
// D7: GPT-5.1 (gpt-5.1 2025-11-13), Global Standard, two deployments gpt-51-general and gpt-51-exam.
// DEV-095 (project decision 2026-11-28 23:10, GPT-5.1 fallback): GPT-6-sol (gpt-6-sol-general / gpt-6-sol-exam, DEV-094,
// ) was trialled on 2026-11-28 and rolled back (the separate model evaluation section 4.7); these defaults are the
// GPT-5.1 deployments exactly as they were before DEV-094. The DEV-094 mechanism stays: each deployment is a parameter
// (deployment name, model, version) and FOUNDRY_MODEL_DEPLOYMENTS names them. A new model takes NEW deployment names;
// incremental mode never deletes a deployment the template no longer declares, so the deployer deletes the old ones
// explicitly after the agents use the new names (for DEV-095: gpt-6-sol-general / gpt-6-sol-exam, after the GPT-5.1 smoke).
// Demo-profile choice only: the HLD production design is unchanged.
import { modelDeploymentSpec } from 'modules/ai/foundry-rai.bicep'

@description('General deployment (extraction, Sharia, screening, release, supervisor agents): name, model, version (D7; DEV-095).')
param modelGeneral modelDeploymentSpec = {
  deploymentName: 'gpt-51-general'
  name: 'gpt-5.1'
  version: '2025-11-13'
}

@description('Examination deployment (examination agent, policy rai-tf-strict-outbound): name, model, version (D7; DEV-095).')
param modelExam modelDeploymentSpec = {
  deploymentName: 'gpt-51-exam'
  name: 'gpt-5.1'
  version: '2025-11-13'
}

// DEV-037 (project decision): both GlobalStandard deployments defaulted to 250K TPM (review condition range
// 200 to 250K). GlobalStandard is pay per token, so capacity is a rate limit, not a standing cost.
// DEV-006 (project decision): gpt-51-general defaults to 500K TPM. The extraction call (about 47K prompt
// plus up to 8K output tokens in one request) got 429s on an idle 250K deployment because the deployment also enforces
// a short-window allowance (capacity / 60 per second); doubling the capacity doubles that allowance
//. Quota read 2026-11-26
// (OpenAI.GlobalStandard.gpt-5.1, swedencentral): limit 1000, used 500 (2 x 250), so 500 + 250 = 750 leaves 250.
// A fresh estate needs 750 unused. With less quota, set MODEL_CAPACITY_GENERAL (main.bicepparam) to what is free
// (250 was the previous default; extraction then sees more 429s). The ceiling 1000 is the regional quota limit.
// DEV-007 (throttling review): the repo default stays 500 so that the template stays portable (500 + 250
// fits most subscriptions). The CS22 `demo` environment sets MODEL_CAPACITY_GENERAL=750 (deployer, azd env), which uses
// the whole regional limit (750 + 250 = 1000) and gives room for two extraction calls (about 55 to 62K estimated tokens
// each) inside one short window. Global Standard has no charge for capacity. DEV-095 restores these values unchanged.
@description('GlobalStandard capacity of gpt-51-general, thousands of TPM (MODEL_CAPACITY_GENERAL; default 500, DEV-006; 750 in the CS22 demo environment, DEV-007; 1 to 1000, bounded by the subscription quota).')
@minValue(1)
@maxValue(1000)
param modelCapacityGeneral int = 500

@description('GlobalStandard capacity of gpt-51-exam, thousands of TPM (MODEL_CAPACITY_EXAM; default 250, DEV-037).')
@minValue(1)
@maxValue(250)
param modelCapacityExam int = 250

@description('Keep the pack\'s PostToolCall Indirect Attack filter (row 24; set false only if the RP rejects it).')
param raiPostToolCallFilter bool = true

@description('Cognitive Services User (PR-04 narrowest role for workflow, account scope).')
param workflowFoundryRoleId string = 'a97b65f3-24c7-4388-baec-2e87135dc908'

@description('Foundry User (formerly Azure AI User) for the operator (D10).')
param operatorFoundryRoleId string = '53ca6127-db72-4b80-b1b0-d745d6d5456d'

// ================================================================ Key Vault (PR-10, G0 D9)
param keyVaultPurgeProtection bool = false

@allowed([
  'AzureServices'
  'None'
])
param keyVaultNetworkBypass string = 'AzureServices'

// ================================================================ Entra (written to the azd environment by the preprovision hook)
@description('Client ID of tf-workbench-demo.')
@minLength(36)
param entraWorkbenchClientId string

@description('App ID URI of tf-workbench-demo (optional; added to TF_WORKBENCH_AUDIENCES when set).')
param entraWorkbenchAppIdUri string = ''

@description('Client ID of tf-platform-demo (Easy Auth registration and audience).')
@minLength(36)
param entraPlatformClientId string

@description('App ID URI of tf-platform-demo (Easy Auth audience, TF_PLATFORM_SCOPE).')
@minLength(6)
param entraPlatformAppIdUri string

@description('Client ID of tf-agent-tools-demo (written by the preprovision hook).')
@minLength(36)
param entraToolsClientId string

@description('APIM named value tf-tools-audience. Must be the tools CLIENT ID (v2 tokens carry aud = client ID; G0 re-run). Keep the default.')
@minLength(36)
param toolsTokenAudience string = entraToolsClientId

// DEV-039: the App ID URI comes from the azd env (ENTRA_TOOLS_APP_ID_URI, written by the preprovision
// hook from the created app), no longer from a Bicep default. Required, like entraToolsClientId: never the client ID.
@description('App ID URI of tf-agent-tools-demo: APIM named value tf-tools-audience-uri (v1 token aud; DEV-039).')
@minLength(7)
param entraToolsAppIdUri string

// ================================================================ API Management (rows 25, 26; ADR-004, ADR-006)
@description('Project decision D11 / ADR-004: Developer (about USD 48 per month, no SLA, create and delete take tens of minutes).')
@allowed([
  'Developer'
])
param apimSku string = 'Developer'

@minValue(1)
@maxValue(1)
param apimCapacity int = 1

@description('APIM publisher e-mail (system notifications). Defaults to the budget recipient.')
param apimPublisherEmail string = notifyEmail

@description('All six tf-ks-* named values exist (azd env APIM_KILLSWITCH_READY, computed by the preprovision hook). false: fail-closed bootstrap policies; the postprovision hook then arms them.')
param apimKillSwitchReady bool = false

// ================================================================ azd "exists or latest image" (resource-table §3, §5)
param workbenchExists bool = false
param approvalServiceExists bool = false
param docsServiceExists bool = false
param mcpAdaptersExists bool = false
param simTradeFinanceExists bool = false
param simCoreBankingExists bool = false
param simScreeningExists bool = false
param simPaymentHubExists bool = false
param opsRunnerExists bool = false

// DEV-065 (project decision "ACR-first"): the clamavImageDigest and clamavBootstrapImage parameters are
// gone. The sidecar always runs the estate ACR copy by the reviewed digest of clamav-image.json, imported by the
// preprovision hook before this template runs (resources.bicep, Demo/scripts/hooks/acr/AcrClamAv.ps1). No Docker Hub
// reference is left in the template; CLAMAV_IMAGE_DIGEST is no longer a Bicep input.

// ================================================================ Foundry account name salt (DEV-062)
@description('Per-estate salt of the Foundry account name and custom subdomain aif-cs22demo-<env>-<salt> (DEV-062, project decision): 6 lower-case letters or digits. Written to the azd environment (FOUNDRY_NAME_SALT) by the preprovision hook when absent (crypto-random); cleared by postdown after a full teardown, so the next estate gets a new subdomain. No default. DEV-067: main.bicepparam reads it with an empty default so `azd down` can compile the parameter file when the salt is absent; a provision with an empty or malformed salt is stopped at ARM preflight by foundryNameSaltChecked below (no @minLength here: Bicep folds the empty default at parameter-file compile time and BCP333 would break `azd down` again).')
@maxLength(6)
param foundryNameSalt string

// DEV-067 guard: an empty (or not 6 lower-case characters) salt never reaches the Foundry module. ARM evaluates this
// in the `resources` module parameters at preflight (az deployment sub validate / azd provision), so the deployment
// fails before anything is created, with this message, instead of creating an unsalted aif-cs22demo-<env>- account.
var foundryNameSaltChecked = length(foundryNameSalt) == 6 && toLower(foundryNameSalt) == foundryNameSalt
  ? foundryNameSalt
  : fail('DEV-067 guard: FOUNDRY_NAME_SALT (main.bicep foundryNameSalt) is empty or is not 6 lower-case letters or digits. Run the preprovision hook (azd provision runs it; it generates the per-estate salt) or set it with: azd env set FOUNDRY_NAME_SALT <6 lower-case letters or digits>. Nothing was deployed')

@description('AVM usage telemetry (off: keeps what-if free of telemetry deployments).')
param enableTelemetry bool = false

// ================================================================ resource group (row 1)
// Name, demo tags and tenant governance opt-out tags come from modules/naming.bicep, shared with bootstrap/acr-bootstrap.bicep (the
// preprovision hook may create this group first, DEV-065): both declare the same group, so Bicep adopts it without drift.
// tenant governance opt-out tags (user): resource-group level ONLY (last in union(), so nothing overrides them); resources keep
// `tags` and inherit the tenant governance opt-out tags through the tenant policy (known-noise N02). Test-ResourceGroupTags.ps1 checks it.
import { resourceGroupName, estateTags, mcapsResourceGroupTags } from 'modules/naming.bicep'

var tags = estateTags(environmentName)
var resourceGroupTags = union(tags, mcapsResourceGroupTags)

resource rg 'Microsoft.Resources/resourceGroups@2024-11-01' = {
  name: resourceGroupName(environmentName)
  location: location
  tags: resourceGroupTags
}

module resources 'resources.bicep' = {
  name: 'cs22demo-resources'
  scope: rg
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    principalId: principalId
    principalType: principalType
    notifyEmail: notifyEmail
    vnetAddressPrefix: vnetAddressPrefix
    subnetCaePrefix: subnetCaePrefix
    subnetFuncPrefix: subnetFuncPrefix
    subnetPePrefix: subnetPePrefix
    defaultOutboundAccess: defaultOutboundAccess
    natGateway: natGateway
    foundryPrivateEndpoint: foundryPrivateEndpoint
    demoWarm: demoWarm
    containerAppsMinReplicas: containerAppsMinReplicas
    containerAppsMaxReplicas: containerAppsMaxReplicas
    containerAppPort: containerAppPort
    functionMaximumInstanceCount: functionMaximumInstanceCount
    functionAlwaysReady: functionAlwaysReady
    workflowG4MaxReopens: workflowG4MaxReopens
    workflowManualResumeMax: workflowManualResumeMax
    workflowAgentStepRateLimitBudgetS: workflowAgentStepRateLimitBudgetS
    workflowAgentStepMaxConcurrency: workflowAgentStepMaxConcurrency
    workflowAgentStepSlotWaitS: workflowAgentStepSlotWaitS
    workflowSendMaxOutputTokens: workflowSendMaxOutputTokens
    workflowPythonThreadCount: workflowPythonThreadCount
    dtsSku: dtsSku
    sqlMinVcore: sqlMinVcore
    sqlMaxVcore: sqlMaxVcore
    sqlAutoPauseMinutes: sqlAutoPauseMinutes
    sqlMaxSizeGb: sqlMaxSizeGb
    logDailyQuotaGb: logDailyQuotaGb
    logRetentionDays: logRetentionDays
    budgetAmountUsd: budgetAmountUsd
    budgetStartDate: budgetStartDate
    modelGeneral: modelGeneral
    modelExam: modelExam
    modelCapacityGeneral: modelCapacityGeneral
    modelCapacityExam: modelCapacityExam
    raiPostToolCallFilter: raiPostToolCallFilter
    workflowFoundryRoleId: workflowFoundryRoleId
    operatorFoundryRoleId: operatorFoundryRoleId
    keyVaultPurgeProtection: keyVaultPurgeProtection
    keyVaultNetworkBypass: keyVaultNetworkBypass
    evidenceRetentionDays: evidenceRetentionDays
    entraWorkbenchClientId: entraWorkbenchClientId
    entraWorkbenchAppIdUri: entraWorkbenchAppIdUri
    entraPlatformClientId: entraPlatformClientId
    entraPlatformAppIdUri: entraPlatformAppIdUri
    serviceExists: {
      workbench: workbenchExists
      'approval-service': approvalServiceExists
      'docs-service': docsServiceExists
      'mcp-adapters': mcpAdaptersExists
      'sim-trade-finance': simTradeFinanceExists
      'sim-core-banking': simCoreBankingExists
      'sim-screening': simScreeningExists
      'sim-payment-hub': simPaymentHubExists
    }
    opsRunnerExists: opsRunnerExists
    foundryNameSalt: foundryNameSaltChecked
    enableTelemetry: enableTelemetry
    apimSku: apimSku
    apimCapacity: apimCapacity
    apimPublisherEmail: apimPublisherEmail
    toolsTokenAudience: toolsTokenAudience
    entraToolsAppIdUri: entraToolsAppIdUri
    apimKillSwitchReady: apimKillSwitchReady
  }
}

// ================================================================ outputs (resource-table §6; azd writes each into the environment)
// ARM allows at most 64 outputs. §6 lists 67 values, so the 12 PROJECT_<AGENT>_ENDPOINT / _PRINCIPAL_ID values are one
// JSON map FOUNDRY_PROJECTS (deviation DEV-102). adds APIM_MCP_ENDPOINTS and APIM_POLICY_MODE: 62 of 64.
// DEV-094 adds FOUNDRY_MODEL_DEPLOYMENTS: 64 of 64 (Test-DeploymentNames.ps1 fails above 64). A new value must be folded
// into an existing map output.
var ids = toObject(resources.outputs.identities, e => e.key)
var apps = toObject(resources.outputs.appUris, e => e.key)

output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = resources.outputs.acrLoginServer
output AZURE_CONTAINER_REGISTRY_NAME string = resources.outputs.acrName

// services (9): URI; plus the Function app name (token-suffixed) for azure.yaml `resourceName`.
// Container App names are deterministic: ca-<service>-<env>.
output SERVICE_WORKBENCH_URI string = apps.workbench.uri
output SERVICE_APPROVAL_SERVICE_URI string = apps['approval-service'].uri
output SERVICE_DOCS_SERVICE_URI string = apps['docs-service'].uri
output SERVICE_MCP_ADAPTERS_URI string = apps['mcp-adapters'].uri
output SERVICE_SIM_TRADE_FINANCE_URI string = apps['sim-trade-finance'].uri
output SERVICE_SIM_CORE_BANKING_URI string = apps['sim-core-banking'].uri
output SERVICE_SIM_SCREENING_URI string = apps['sim-screening'].uri
output SERVICE_SIM_PAYMENT_HUB_URI string = apps['sim-payment-hub'].uri
output SERVICE_WORKFLOW_URI string = resources.outputs.workflowUri
output SERVICE_WORKFLOW_NAME string = resources.outputs.workflowName

// identities (11): client and principal IDs
output ID_WORKBENCH_CLIENT_ID string = ids.workbench.clientId
output ID_WORKBENCH_PRINCIPAL_ID string = ids.workbench.principalId
output ID_APPROVAL_SERVICE_CLIENT_ID string = ids['approval-service'].clientId
output ID_APPROVAL_SERVICE_PRINCIPAL_ID string = ids['approval-service'].principalId
output ID_DOCS_SERVICE_CLIENT_ID string = ids['docs-service'].clientId
output ID_DOCS_SERVICE_PRINCIPAL_ID string = ids['docs-service'].principalId
output ID_MCP_ADAPTERS_CLIENT_ID string = ids['mcp-adapters'].clientId
output ID_MCP_ADAPTERS_PRINCIPAL_ID string = ids['mcp-adapters'].principalId
output ID_SIM_TRADE_FINANCE_CLIENT_ID string = ids['sim-trade-finance'].clientId
output ID_SIM_TRADE_FINANCE_PRINCIPAL_ID string = ids['sim-trade-finance'].principalId
output ID_SIM_CORE_BANKING_CLIENT_ID string = ids['sim-core-banking'].clientId
output ID_SIM_CORE_BANKING_PRINCIPAL_ID string = ids['sim-core-banking'].principalId
output ID_SIM_SCREENING_CLIENT_ID string = ids['sim-screening'].clientId
output ID_SIM_SCREENING_PRINCIPAL_ID string = ids['sim-screening'].principalId
output ID_SIM_PAYMENT_HUB_CLIENT_ID string = ids['sim-payment-hub'].clientId
output ID_SIM_PAYMENT_HUB_PRINCIPAL_ID string = ids['sim-payment-hub'].principalId
output ID_WORKFLOW_CLIENT_ID string = ids.workflow.clientId
output ID_WORKFLOW_PRINCIPAL_ID string = ids.workflow.principalId
output ID_APIM_CLIENT_ID string = ids.apim.clientId
output ID_APIM_PRINCIPAL_ID string = ids.apim.principalId
output ID_OPS_RUNNER_CLIENT_ID string = ids['ops-runner'].clientId
output ID_OPS_RUNNER_PRINCIPAL_ID string = ids['ops-runner'].principalId

// Foundry. DEV-062: the account name is aif-cs22demo-<env>-<FOUNDRY_NAME_SALT>; scripts read it from FOUNDRY_ACCOUNT_NAME
// (and the endpoints from FOUNDRY_ENDPOINT / FOUNDRY_PROJECTS), never by rebuilding the name.
output FOUNDRY_ENDPOINT string = resources.outputs.foundryEndpoint
output FOUNDRY_ACCOUNT_NAME string = resources.outputs.foundryName
@description('Map agent -> { name, endpoint, principalId } for the six projects (replaces PROJECT_<AGENT>_ENDPOINT / _PRINCIPAL_ID).')
output FOUNDRY_PROJECTS object = toObject(resources.outputs.projects, p => p.agent)
// DEV-094: the 64th and last output. Role (general, exam) -> { deploymentName, model, version, sku, capacity, raiPolicyName }
// of the two model deployments, the single azd key from which scripts and checks read the deployment names (no literal).
// DEV-095 (GPT-5.1 fallback): kept, so the next provision overwrites the GPT-6-sol value azd holds with gpt-51-general /
// gpt-51-exam (azd never drops a key whose output is removed, so removing the output would leave the stale value).
@description('Map role (general, exam) -> { deploymentName, model, version, sku, capacity, raiPolicyName } of the model deployments (DEV-094).')
output FOUNDRY_MODEL_DEPLOYMENTS object = resources.outputs.foundryModelDeployments

// API Management (rows 25, 26)
output APIM_NAME string = resources.outputs.apimName
output APIM_GATEWAY_URL string = resources.outputs.apimGatewayUrl
@description('Map server -> MCP endpoint (<gateway>/<server>/mcp) for the Foundry project connections.')
output APIM_MCP_ENDPOINTS object = resources.outputs.apimMcpEndpoints
@description('bootstrap: MCP servers answer 503 until postprovision creates tf-ks-* and deploys modules/apim/apim-mcp-policies.bicep with armed=true; generated: policies live.')
output APIM_POLICY_MODE string = resources.outputs.apimPolicyMode

// data, messaging, orchestration
output SQL_SERVER_FQDN string = resources.outputs.sqlServerFqdn
output SQL_DATABASE string = resources.outputs.sqlDatabase
output KEY_VAULT_URI string = resources.outputs.keyVaultUri
output SIGNING_KEY_ID string = resources.outputs.signingKeyUri
output STORAGE_DATA_ACCOUNT string = resources.outputs.storageAccountName
output DTS_ENDPOINT string = resources.outputs.dtsEndpoint
output TASK_HUB_NAME string = resources.outputs.taskHubName
output ACS_ENDPOINT string = resources.outputs.acsEndpoint
output ACS_SENDER_ADDRESS string = resources.outputs.acsSenderAddress

// monitoring
output APPLICATIONINSIGHTS_CONNECTION_STRING string = resources.outputs.appInsightsConnectionString
@description('Workspace (customer) ID for `az monitor log-analytics query`.')
output LOG_ANALYTICS_WORKSPACE_ID string = resources.outputs.workspaceCustomerId

// network
output VNET_ID string = resources.outputs.vnetId
output SUBNET_CAE_ID string = resources.outputs.subnetCaeId
output SUBNET_FUNC_ID string = resources.outputs.subnetFuncId
output SUBNET_PE_ID string = resources.outputs.subnetPeId
output PRIVATE_DNS_ZONE_IDS object = resources.outputs.privateDnsZoneIds
output CAE_INFRASTRUCTURE_RG string = resources.outputs.caeInfrastructureResourceGroup
output NAT_GATEWAY_ENABLED bool = resources.outputs.natGatewayEnabled

// ops-runner (interfaces §20; resource group = AZURE_RESOURCE_GROUP)
output OPS_RUNNER_JOB_NAME string = resources.outputs.opsRunnerJobName

// docs-service ClamAV sidecar image this provision deployed (DEV-001, DEV-065; not a secret): always the ACR copy by
// the pinned digest (<AZURE_CONTAINER_REGISTRY_ENDPOINT>/clamav/clamav@sha256:...).
output CLAMAV_SIDECAR_IMAGE string = resources.outputs.clamavSidecarImage

// RBAC: custom role the postprovision hook assigns at tf-ks-* named-value scope (ADR-002)
output KILLSWITCH_WRITER_ROLE_ID string = resources.outputs.killSwitchWriterRoleId
