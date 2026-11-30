// CS22 demo estate, resource-group scope. Called by main.bicep.
// Order (resource-table §7): network first (T05), then platform (T01), Foundry (T02), compute and RBAC (T03), then
// API Management (T04: rows 25, 26 and 32 for APIM) from the output in Demo/src/agents/build/out/.
// Authority: Demo/docs/architecture/resource-table.md, interfaces.md (§1, §5, §10.2, §12, §14, §20), architecture.md §12.5.
//
// Nested deployment names (DEV-011, an earlier run: outer `sql` and inner `sql` in the same group -> DeploymentActive).
// Every module deploys into this one resource group, so every `Microsoft.Resources/deployments` name below must be unique
// across the WHOLE template, deterministic (no utcNow) and at most 64 characters:
//   * a module called here is named `<module>` (its symbolic name in kebab case, for example `sql`, `foundry`, `app-<service>`);
//   * a module called inside a module is named `<parent module name>-<resource>` (for example `sql-server`, `sql-pe`,
//     `foundry-aif`, `app-<service>-ca`, `role-assignments-<uniqueString>`), so a child can never equal a top-level name;
//   * the private-endpoint helper names its AVM call `pe-<uniqueString(endpoint name)>`; AVM modules derive their own
//     children from deployment().name (or from the resource name), which is unique by the two rules above;
//   * hooks use names outside the template (`apim-mcp-policies-arm`).
// Check: Demo/infra/tests/Test-DeploymentNames.ps1 (compiles main.bicep and fails on any duplicate literal name).
targetScope = 'resourceGroup'

// ================================================================ parameters (resource-table §5; all passed by main.bicep)
param environmentName string
param location string
param tags object
param principalId string
param principalType string
param notifyEmail string
param vnetAddressPrefix string
param subnetCaePrefix string
param subnetFuncPrefix string
param subnetPePrefix string
param defaultOutboundAccess bool
param natGateway bool
param foundryPrivateEndpoint bool
param demoWarm bool
param containerAppsMinReplicas int
param containerAppsMaxReplicas int
param containerAppPort int
param functionMaximumInstanceCount int
param functionAlwaysReady int
@minValue(0)
@maxValue(10)
param workflowG4MaxReopens int
@minValue(1)
@maxValue(10)
param workflowManualResumeMax int
@minValue(30)
@maxValue(900)
param workflowAgentStepRateLimitBudgetS int
@minValue(0)
@maxValue(20)
param workflowAgentStepMaxConcurrency int
@minValue(0)
@maxValue(900)
param workflowAgentStepSlotWaitS int
param workflowSendMaxOutputTokens bool
@minValue(1)
@maxValue(32)
param workflowPythonThreadCount int
param dtsSku string
param sqlMinVcore string
param sqlMaxVcore int
param sqlAutoPauseMinutes int
param sqlMaxSizeGb int
param logDailyQuotaGb int
param logRetentionDays int
param budgetAmountUsd int
param budgetStartDate string
import { modelDeploymentSpec } from 'modules/ai/foundry-rai.bicep'
param modelGeneral modelDeploymentSpec
param modelExam modelDeploymentSpec
param modelCapacityGeneral int
param modelCapacityExam int
param raiPostToolCallFilter bool
param workflowFoundryRoleId string
param operatorFoundryRoleId string
param keyVaultPurgeProtection bool
param keyVaultNetworkBypass string
param evidenceRetentionDays int
param entraWorkbenchClientId string
param entraWorkbenchAppIdUri string
param entraPlatformClientId string
param entraPlatformAppIdUri string
param serviceExists object
param opsRunnerExists bool
@description('Foundry account name salt (DEV-062), passed to modules/ai/foundry.bicep.')
param foundryNameSalt string
param enableTelemetry bool
// API Management (rows 25, 26)
param apimSku string
param apimCapacity int
param apimPublisherEmail string
param toolsTokenAudience string
param entraToolsAppIdUri string
param apimKillSwitchReady bool

// ================================================================ naming (resource-table §1)
// estateToken (modules/naming.bicep) is also called by bootstrap/acr-rg.bicep with the same arguments, so the ACR the
// preprovision hook creates (DEV-065) has exactly the name the registry module below declares.
import { estateToken } from 'modules/naming.bicep'
var token = estateToken(subscription().id, resourceGroup().id, environmentName)
var tenantId = tenant().tenantId
var functionAppName = 'func-cs22demo-wf-${environmentName}-${token}'
// API Management name (row 25); also given to the workflow app for the kill-switch writer (TF_APIM_NAME).
var apimName = 'apim-cs22demo-${environmentName}-${token}'
var caeInfrastructureResourceGroup = '${resourceGroup().name}-cae'

// Deterministic IDs (an earlier run what-if): a module parameter that reads another module's output
// is a reference() and makes what-if skip the consuming module on the first run (NestedDeploymentShortCircuited). The
// subnet, private DNS zone and workspace IDs depend only on names, so they are computed here from modules/naming.bicep
// (the same functions the network and monitoring modules use) and each consumer keeps its order with dependsOn.
import { vnetName, subnetNames, privateDnsZones, workspaceName } from 'modules/naming.bicep'

var subnetId = {
  cae: resourceId('Microsoft.Network/virtualNetworks/subnets', vnetName(environmentName), subnetNames.cae)
  func: resourceId('Microsoft.Network/virtualNetworks/subnets', vnetName(environmentName), subnetNames.func)
  pe: resourceId('Microsoft.Network/virtualNetworks/subnets', vnetName(environmentName), subnetNames.pe)
}
var privateDnsZoneIds = toObject(
  privateDnsZones(environment().suffixes.storage, environment().suffixes.sqlServerHostname, foundryPrivateEndpoint),
  z => z.key,
  z => resourceId('Microsoft.Network/privateDnsZones', z.zone)
)
var workspaceResourceId = resourceId('Microsoft.OperationalInsights/workspaces', workspaceName(environmentName, token))

// Built-in role definition IDs (verified by ID against the tenant on 2026-11-21; never referenced by display name).
var role = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  keyVaultCryptoUser: '12338af0-0e69-4776-bea7-57ae8d297424'
  cognitiveServicesUser: 'a97b65f3-24c7-4388-baec-2e87135dc908'
  durableTaskDataContributor: '0ad04412-c4d5-4796-b79c-f76d14c8d402'
  storageBlobDataOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  storageBlobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  storageBlobDataReader: '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
  storageQueueDataContributor: '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
  storageTableDataContributor: '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
}

// ================================================================ network (rows N1 to N12)
module network 'modules/network/network.bicep' = {
  name: 'network'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    vnetAddressPrefix: vnetAddressPrefix
    subnetCaePrefix: subnetCaePrefix
    subnetFuncPrefix: subnetFuncPrefix
    subnetPePrefix: subnetPePrefix
    defaultOutboundAccess: defaultOutboundAccess
    natGateway: natGateway
    foundryPrivateEndpoint: foundryPrivateEndpoint
    enableTelemetry: enableTelemetry
  }
}

// ================================================================ identities (row 4: 11 user-assigned identities, interfaces §12.1)
var identityServices = [
  'workbench'
  'approval-service'
  'docs-service'
  'mcp-adapters'
  'sim-trade-finance'
  'sim-core-banking'
  'sim-screening'
  'sim-payment-hub'
  'workflow'
  'apim'
  'ops-runner'
]

module identities 'modules/identity/identities.bicep' = {
  name: 'identities'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    services: identityServices
    enableTelemetry: enableTelemetry
  }
}

var identityList = identities.outputs.list
var id = toObject(identityList, e => e.key)

// ================================================================ platform (rows 2, 3, 5, 10, 11, 17 to 20, 27 to 29, 31)
module monitoring 'modules/monitoring/monitoring.bicep' = {
  name: 'monitoring'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    token: token
    logDailyQuotaGb: logDailyQuotaGb
    logRetentionDays: logRetentionDays
    enableTelemetry: enableTelemetry
  }
}

module registry 'modules/registry/registry.bicep' = {
  name: 'registry'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    token: token
    enableTelemetry: enableTelemetry
  }
}

module storage 'modules/data/storage.bicep' = {
  name: 'storage'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    token: token
    subnetPeId: subnetId.pe
    privateDnsZoneIds: privateDnsZoneIds
    evidenceRetentionDays: evidenceRetentionDays
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    network
  ]
}

module keyVault 'modules/data/keyvault.bicep' = {
  name: 'keyvault'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    token: token
    subnetPeId: subnetId.pe
    privateDnsZoneIds: privateDnsZoneIds
    workspaceResourceId: workspaceResourceId
    purgeProtection: keyVaultPurgeProtection
    networkBypass: keyVaultNetworkBypass
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    network
    monitoring
  ]
}

module sql 'modules/data/sql.bicep' = {
  name: 'sql'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    token: token
    tenantId: tenantId
    subnetPeId: subnetId.pe
    privateDnsZoneIds: privateDnsZoneIds
    workspaceResourceId: workspaceResourceId
    opsRunnerIdentityName: id['ops-runner'].name
    opsRunnerPrincipalId: id['ops-runner'].principalId
    sqlMinVcore: sqlMinVcore
    sqlMaxVcore: sqlMaxVcore
    sqlAutoPauseMinutes: sqlAutoPauseMinutes
    sqlMaxSizeGb: sqlMaxSizeGb
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    network
    monitoring
  ]
}

module communication 'modules/messaging/communication.bicep' = {
  name: 'communication'
  params: {
    environmentName: environmentName
    tags: tags
    token: token
    enableTelemetry: enableTelemetry
  }
}

module roleDefinitions 'modules/security/role-definitions.bicep' = {
  name: 'role-definitions'
  params: {
    environmentName: environmentName
  }
}

module budget 'modules/governance/budget.bicep' = {
  name: 'budget'
  params: {
    environmentName: environmentName
    amount: budgetAmountUsd
    notifyEmail: notifyEmail
    startDate: budgetStartDate
  }
}

// ================================================================ Foundry (rows 21 to 24, N12)
module foundry 'modules/ai/foundry.bicep' = {
  name: 'foundry'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    nameSalt: foundryNameSalt
    workspaceResourceId: workspaceResourceId
    subnetPeId: subnetId.pe
    privateDnsZoneIds: privateDnsZoneIds
    modelGeneral: modelGeneral
    modelExam: modelExam
    modelCapacityGeneral: modelCapacityGeneral
    modelCapacityExam: modelCapacityExam
    raiPostToolCallFilter: raiPostToolCallFilter
    foundryPrivateEndpoint: foundryPrivateEndpoint
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    network
    monitoring
  ]
}

// ================================================================ Durable Task Scheduler (row 15) and Container Apps environment (row 7)
module durableTask 'modules/compute/durable-task.bicep' = {
  name: 'durable-task'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    token: token
    sku: dtsSku
  }
}

module containerEnvironment 'modules/compute/container-environment.bicep' = {
  name: 'container-environment'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    subnetCaeId: subnetId.cae
    workspaceResourceId: workspaceResourceId
    infrastructureResourceGroupName: caeInfrastructureResourceGroup
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    network
    monitoring
  ]
}

// ================================================================ RBAC (row 30, §4; interfaces §12.2)
var containerIds = storage.outputs.containerIds
var operatorAssignments = empty(principalId)
  ? []
  : [
      {
        key: 'operator-dts-dashboard'
        scope: durableTask.outputs.taskHubResourceId
        roleDefinitionId: role.durableTaskDataContributor
        principalId: principalId
        principalType: principalType
        description: 'CS22 demo: operator DTS dashboard (review panel S F6).'
      }
      {
        key: 'operator-foundry-user'
        scope: foundry.outputs.resourceId
        roleDefinitionId: operatorFoundryRoleId
        principalId: principalId
        principalType: principalType
        description: 'CS22 demo: operator Foundry User for the agent and connection scripts (G0 D10).'
      }
    ]

var acrPullPrincipals = [
  'workbench'
  'approval-service'
  'docs-service'
  'mcp-adapters'
  'sim-trade-finance'
  'sim-core-banking'
  'sim-screening'
  'sim-payment-hub'
  'ops-runner'
]
var keyVerifiers = [
  'workflow'
  'sim-payment-hub'
  'sim-core-banking'
  'sim-trade-finance'
]

var workloadAssignments = concat(
  map(acrPullPrincipals, p => {
    key: '${p}-acrpull'
    scope: registry.outputs.resourceId
    roleDefinitionId: role.acrPull
    principalId: id[p].principalId
    principalType: 'ServicePrincipal'
    description: 'CS22 demo: image pull by identity (${p}).'
  }),
  [
    {
      key: 'approval-service-key-crypto-user'
      scope: keyVault.outputs.signingKeyResourceId
      roleDefinitionId: role.keyVaultCryptoUser
      principalId: id['approval-service'].principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: ES256 signing with tf-approval-signing (ADR-005).'
    }
  ],
  map(keyVerifiers, p => {
    key: '${p}-key-public-reader'
    scope: keyVault.outputs.signingKeyResourceId
    roleDefinitionId: roleDefinitions.outputs.keyPublicReaderRoleId
    principalId: id[p].principalId
    principalType: 'ServicePrincipal'
    description: 'CS22 demo: verify-only access to the signing key (${p}).'
  }),
  [
    {
      key: 'workflow-foundry'
      scope: foundry.outputs.resourceId
      roleDefinitionId: workflowFoundryRoleId
      principalId: id.workflow.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: workflow invokes agents (PR-04 narrowest role, account scope).'
    }
    {
      key: 'workflow-dts'
      scope: durableTask.outputs.taskHubResourceId
      roleDefinitionId: role.durableTaskDataContributor
      principalId: id.workflow.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: Durable Task Scheduler task hub data access.'
    }
  ],
  map(
    [
      'azure-webjobs-hosts'
      'azure-webjobs-secrets'
      'app-package-workflow'
    ],
    c => {
      key: 'workflow-host-${c}'
      scope: containerIds[c]
      roleDefinitionId: role.storageBlobDataOwner
      principalId: id.workflow.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: Functions host and One Deploy container (G0 Q7, container scope).'
    }
  ),
  [
    {
      key: 'workflow-queue'
      scope: storage.outputs.resourceId
      roleDefinitionId: role.storageQueueDataContributor
      principalId: id.workflow.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: Functions host queues (host data only).'
    }
    {
      key: 'workflow-table'
      scope: storage.outputs.resourceId
      roleDefinitionId: role.storageTableDataContributor
      principalId: id.workflow.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: Functions host tables (host data only).'
    }
  ],
  map(
    [
      'evidence'
      'exports'
    ],
    c => {
      key: 'workflow-blob-${c}'
      scope: containerIds[c]
      roleDefinitionId: role.storageBlobDataContributor
      principalId: id.workflow.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: workflow writes ${c}.'
    }
  ),
  [
    {
      key: 'workflow-acs-sender'
      scope: communication.outputs.resourceId
      roleDefinitionId: roleDefinitions.outputs.acsEmailSenderRoleId
      principalId: id.workflow.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: notices through ACS Email (PR-07 narrowest custom role).'
    }
    {
      key: 'docs-service-foundry'
      scope: foundry.outputs.resourceId
      roleDefinitionId: role.cognitiveServicesUser
      principalId: id['docs-service'].principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: Document Intelligence and Content Safety (PR-03, PR-06).'
    }
  ],
  map(
    [
      'docs'
      'layout'
    ],
    c => {
      key: 'docs-service-blob-${c}'
      scope: containerIds[c]
      roleDefinitionId: role.storageBlobDataContributor
      principalId: id['docs-service'].principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: docs-service writes ${c}.'
    }
  ),
  [
    {
      key: 'docs-service-read-scenario-packs'
      scope: containerIds['scenario-packs']
      roleDefinitionId: role.storageBlobDataReader
      principalId: id['docs-service'].principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: register-from-pack intake (interfaces §10.2).'
    }
  ],
  map(
    [
      'evidence'
      'exports'
    ],
    c => {
      key: 'workbench-read-${c}'
      scope: containerIds[c]
      roleDefinitionId: role.storageBlobDataReader
      principalId: id.workbench.principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: workbench reads ${c}.'
    }
  ),
  map(
    [
      'scenario-packs'
      'layout'
    ],
    c => {
      key: 'ops-runner-blob-${c}'
      scope: containerIds[c]
      roleDefinitionId: role.storageBlobDataContributor
      principalId: id['ops-runner'].principalId
      principalType: 'ServicePrincipal'
      description: 'CS22 demo: ops-runner blob-put and seed (interfaces §20).'
    }
  )
)

module roleAssignments 'modules/security/role-assignments.bicep' = {
  name: 'role-assignments'
  params: {
    assignments: concat(workloadAssignments, operatorAssignments)
    enableTelemetry: enableTelemetry
  }
}

// ================================================================ apps (row 8, 9, §3; interfaces §1, §5, §14)
// `callers` = Easy Auth allowedApplications (identity client IDs). Re-checked against the built routes:
// approval-service <- workflow (gates, status), workbench (sign, status); docs-service <- workflow (analyse,
// review-status, post-check reads), workbench, mcp-adapters; sim-trade-finance <- workflow (approved-cases, fee-quotes,
// refusal intake), mcp-adapters, workbench (console); sim-core-banking <- workflow (holds, hold release), mcp-adapters,
// workbench; sim-screening <- sim-payment-hub (final rescreen), workflow, mcp-adapters, workbench; sim-payment-hub <-
// workflow (intent, status), mcp-adapters, workbench; mcp-adapters <- apim. No sim calls approval-service (verifiers read
// the public key from Key Vault), so Svc.BankSystems on /approvals/jwks stays unreachable by design.
var appServices = [
  {
    key: 'workbench'
    cpu: '0.5'
    memory: '1Gi'
    warm: false
    callers: []
    keyAccess: false
    foundryAccess: false
  }
  {
    key: 'approval-service'
    cpu: '0.25'
    memory: '0.5Gi'
    warm: false
    callers: [
      'workbench'
      'workflow'
    ]
    keyAccess: true
    foundryAccess: false
  }
  {
    key: 'docs-service'
    cpu: '0.5'
    memory: '1Gi'
    warm: true
    callers: [
      'workbench'
      'workflow'
      'mcp-adapters'
    ]
    keyAccess: false
    foundryAccess: true
  }
  {
    key: 'mcp-adapters'
    cpu: '0.5'
    memory: '1Gi'
    warm: true
    callers: [
      'apim'
    ]
    keyAccess: false
    foundryAccess: false
  }
  {
    key: 'sim-trade-finance'
    cpu: '0.25'
    memory: '0.5Gi'
    warm: true
    callers: [
      'mcp-adapters'
      'workflow'
      'workbench'
    ]
    keyAccess: true
    foundryAccess: false
  }
  {
    key: 'sim-core-banking'
    cpu: '0.25'
    memory: '0.5Gi'
    warm: true
    callers: [
      'mcp-adapters'
      'workflow'
      'workbench'
    ]
    keyAccess: true
    foundryAccess: false
  }
  {
    key: 'sim-screening'
    cpu: '0.25'
    memory: '0.5Gi'
    warm: true
    callers: [
      'mcp-adapters'
      'workflow'
      'workbench'
      'sim-payment-hub'
    ]
    keyAccess: false
    foundryAccess: false
  }
  {
    key: 'sim-payment-hub'
    cpu: '0.25'
    memory: '0.5Gi'
    warm: true
    callers: [
      'mcp-adapters'
      'workflow'
      'workbench'
    ]
    keyAccess: true
    foundryAccess: false
  }
]

var appUrl = toObject(
  appServices,
  a => a.key,
  a => 'https://ca-${a.key}-${environmentName}.${containerEnvironment.outputs.defaultDomain}'
)
var workflowUrl = 'https://${functionAppName}.azurewebsites.net'
var platformAudiences = [
  entraPlatformClientId
  entraPlatformAppIdUri
]
var openIdIssuer = '${environment().authentication.loginEndpoint}${tenantId}/v2.0'
var projectList = foundry.outputs.projects

// interfaces §14: endpoints and audiences only, never secrets.
var commonEnv = [
  {
    name: 'TF_TENANT_ID'
    value: tenantId
  }
  {
    name: 'TF_PLATFORM_AUDIENCES'
    value: join(platformAudiences, ',')
  }
  {
    name: 'TF_WORKBENCH_AUDIENCES'
    value: join(filter([entraWorkbenchClientId, entraWorkbenchAppIdUri], v => !empty(v)), ',')
  }
  {
    name: 'TF_PLATFORM_SCOPE'
    value: '${entraPlatformAppIdUri}/.default'
  }
  {
    name: 'TF_SQL_SERVER'
    value: sql.outputs.fqdn
  }
  {
    name: 'TF_SQL_DATABASE'
    value: sql.outputs.databaseName
  }
  {
    name: 'TF_STORAGE_ACCOUNT'
    value: storage.outputs.name
  }
  {
    name: 'TF_URL_APPROVAL'
    value: appUrl['approval-service']
  }
  {
    name: 'TF_URL_DOCS'
    value: appUrl['docs-service']
  }
  {
    name: 'TF_URL_TF'
    value: appUrl['sim-trade-finance']
  }
  {
    name: 'TF_URL_CBS'
    value: appUrl['sim-core-banking']
  }
  {
    name: 'TF_URL_SCR'
    value: appUrl['sim-screening']
  }
  {
    name: 'TF_URL_PAY'
    value: appUrl['sim-payment-hub']
  }
  {
    name: 'TF_URL_WORKFLOW'
    value: workflowUrl
  }
  // TF_DEMO_WARM removed (review L3): no service read it; the warm-up script reads the azd variable DEMO_WARM and
  // demoWarm drives minReplicas below.
  {
    name: 'APPLICATIONINSIGHTS_CONNECTION_STRING'
    value: monitoring.outputs.appInsightsConnectionString
  }
]
var keyEnv = [
  {
    name: 'TF_KV_URI'
    value: keyVault.outputs.uri
  }
  {
    name: 'TF_SIGNING_KEY_NAME'
    value: keyVault.outputs.signingKeyName
  }
]
var foundryEnv = concat(
  [
    {
      name: 'TF_FOUNDRY_ENDPOINT'
      value: foundry.outputs.endpoint
    }
  ],
  map(projectList, p => {
    name: 'TF_PROJECT_ENDPOINT_${toUpper(p.agent)}'
    value: p.endpoint
  })
)

// settings wiring: service-specific keys beyond interfaces §14, stated explicitly so the deployed
// value is visible in the template rather than implied by a code default. Matrix: the p07-settings-iac change record.
// * TF_CONSOLE_USER_SCOPE stays false: the workbench console proxy (workbench_api/backends.py sim_console) sends its app
//   token only, so true would refuse every console read; the workbench enforces the persona matrix (interfaces §4.3).
// * TF_APPROVAL_TOKEN_TTL_SECONDS = the approval-service default (1800 s; 60 to 3600 accepted).
var consoleScopeEnv = [
  {
    name: 'TF_CONSOLE_USER_SCOPE'
    value: 'false'
  }
]
var appExtraEnv = {
  'approval-service': [
    {
      name: 'TF_APPROVAL_TOKEN_TTL_SECONDS'
      value: '1800'
    }
  ]
  'sim-trade-finance': consoleScopeEnv
  'sim-core-banking': consoleScopeEnv
  'sim-screening': consoleScopeEnv
  'sim-payment-hub': consoleScopeEnv
}

// DEV-001: the sidecar is on docs-service from the FIRST provision, also while the app still runs the
// azd placeholder image (a fresh estate otherwise had no scanner before HP-1 and docs-service failed closed).
// DEV-065 (project decision "ACR-first"): ONE image path, the estate ACR copy by the reviewed digest of
// clamav-image.json, from the first provision on. The preprovision hook (Demo/scripts/hooks/acr/AcrClamAv.ps1) creates the
// resource group and this ACR (bootstrap/acr-bootstrap.bicep: same naming function, same registry module) and runs
// `az acr import` of <sourceRegistry>/<repository>@<digest> BEFORE `azd provision`, then verifies the digest in ACR, so the
// reference below exists before docs-service is created. Docker Hub is never pulled at run time, and the sidecar never
// switches image or engine (known-noise W29 retired). Pull is by the docs-service identity (AcrPull, `registries` of
// container-app.bicep). Signatures stay baked into the image (deviation 11): CLAMAV_NO_FRESHCLAMD, so the sidecar never
// downloads signatures and needs no network rule for freshclam. The scan endpoint is the code default 127.0.0.1:3310
// (interfaces §14), the startup probe allows the daemon load. Re-pin = edit clamav-image.json (digest and tag) after review.
var clamavPin = loadJsonContent('clamav-image.json')
var clamavImage = '${registry.outputs.loginServer}/${clamavPin.repository}@${clamavPin.digest}'

var clamavSidecar = {
  name: 'clamav'
  image: clamavImage
  cpu: '1.0'
  memory: '2Gi'
  env: [
    {
      name: 'CLAMAV_NO_FRESHCLAMD'
      value: 'true'
    }
    {
      name: 'CLAMAV_NO_MILTERD'
      value: 'true'
    }
  ]
  probes: [
    {
      type: 'Startup'
      tcpSocket: {
        port: 3310
      }
      initialDelaySeconds: 10
      periodSeconds: 10
      failureThreshold: 30
    }
  ]
}

module apps 'modules/compute/container-app.bicep' = [
  for a in appServices: {
    name: 'app-${a.key}'
    params: {
      name: 'ca-${a.key}-${environmentName}'
      serviceName: a.key
      location: location
      tags: tags
      environmentResourceId: containerEnvironment.outputs.resourceId
      identityResourceId: id[a.key].resourceId
      acrLoginServer: registry.outputs.loginServer
      exists: serviceExists[a.key]
      cpu: a.cpu
      memory: a.memory
      minReplicas: demoWarm && a.warm ? max(1, containerAppsMinReplicas) : containerAppsMinReplicas
      maxReplicas: containerAppsMaxReplicas
      port: containerAppPort
      env: concat(
        [
          {
            name: 'AZURE_CLIENT_ID'
            value: id[a.key].clientId
          }
        ],
        commonEnv,
        a.keyAccess ? keyEnv : [],
        a.foundryAccess ? foundryEnv : [],
        appExtraEnv[?a.key] ?? []
      )
      authConfig: empty(a.callers)
        ? null
        : {
            platform: {
              enabled: true
            }
            globalValidation: {
              unauthenticatedClientAction: 'Return401'
              excludedPaths: [
                '/healthz'
              ]
            }
            httpSettings: {
              requireHttps: true
            }
            identityProviders: {
              azureActiveDirectory: {
                enabled: true
                registration: {
                  openIdIssuer: openIdIssuer
                  clientId: entraPlatformClientId
                }
                validation: {
                  allowedAudiences: platformAudiences
                  defaultAuthorizationPolicy: {
                    allowedApplications: map(a.callers, c => id[c].clientId)
                  }
                }
              }
            }
          }
      // DEV-001 / DEV-065: on every provision, independent of SERVICE_DOCS_SERVICE_RESOURCE_EXISTS (ACR copy by digest).
      sidecar: a.key == 'docs-service' ? clamavSidecar : null
      enableTelemetry: enableTelemetry
    }
    dependsOn: [
      roleAssignments
    ]
  }
]

// ================================================================ ops-runner job (row 33; interfaces §20)
module opsRunner 'modules/compute/ops-runner-job.bicep' = {
  name: 'ops-runner'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    environmentResourceId: containerEnvironment.outputs.resourceId
    identityResourceId: id['ops-runner'].resourceId
    identityClientId: id['ops-runner'].clientId
    acrLoginServer: registry.outputs.loginServer
    sqlServerFqdn: sql.outputs.fqdn
    sqlDatabaseName: sql.outputs.databaseName
    storageAccountName: storage.outputs.name
    appInsightsConnectionString: monitoring.outputs.appInsightsConnectionString
    exists: opsRunnerExists
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    roleAssignments
  ]
}

// ================================================================ workflow Function app (rows 13, 14, 16)
module functionApp 'modules/compute/function-app.bicep' = {
  name: 'function-app'
  params: {
    name: functionAppName
    environmentName: environmentName
    location: location
    tags: tags
    subnetFuncId: subnetId.func
    workspaceResourceId: workspaceResourceId
    identityResourceId: id.workflow.resourceId
    identityClientId: id.workflow.clientId
    storageAccountName: storage.outputs.name
    storageBlobEndpoint: storage.outputs.blobEndpoint
    maximumInstanceCount: functionMaximumInstanceCount
    alwaysReady: functionAlwaysReady
    appSettings: concat(
      commonEnv,
      keyEnv,
      foundryEnv,
      [
        {
          name: 'TF_APIM_NAME'
          value: apimName
        }
        {
          name: 'TF_APIM_RG'
          value: resourceGroup().name
        }
        {
          name: 'TF_SUBSCRIPTION_ID'
          value: subscription().subscriptionId
        }
        {
          name: 'TF_ACS_ENDPOINT'
          value: communication.outputs.endpoint
        }
        {
          name: 'TF_ACS_SENDER'
          value: communication.outputs.senderAddress
        }
        {
          name: 'DURABLE_TASK_SCHEDULER_CONNECTION_STRING'
          value: 'Endpoint=${durableTask.outputs.endpoint};Authentication=ManagedIdentity;ClientID=${id.workflow.clientId}'
        }
        {
          name: 'TASKHUB_NAME'
          value: durableTask.outputs.taskHubName
        }
        {
          // notices: https origin of the workbench for deep links (tf_workflow/config.py link_base; unset = relative).
          name: 'TF_WORKBENCH_URL'
          value: appUrl.workbench
        }
        {
          // polish: automatic G4 re-opens before the manual queue (tf_workflow/config.py; default 3, 0 to 10).
          name: 'TF_G4_MAX_REOPENS'
          value: string(workflowG4MaxReopens)
        }
        {
          // polish: manual_resume requests per presentation (tf_workflow/config.py; default 3, 1 to 10).
          name: 'TF_MANUAL_RESUME_MAX'
          value: string(workflowManualResumeMax)
        }
        {
          // DEV-006: 429 budget of an agent step, Foundry-internal holds included (tf_workflow/config.py;
          // code default 180, 30 to 900; IaC default 600).
          name: 'TF_AGENT_STEP_RATE_LIMIT_BUDGET_S'
          value: string(workflowAgentStepRateLimitBudgetS)
        }
        {
          // DEV-116 (project decision 2026-11-28): agent steps in flight per model deployment, across all instances
          // (tf_workflow/config.py; code default 2, 0 = no cap, 1 to 20; IaC default 2). The CS22 evaluation sets 4.
          name: 'TF_AGENT_STEP_MAX_CONCURRENCY'
          value: string(workflowAgentStepMaxConcurrency)
        }
        {
          // DEV-116: longest a step waits for a concurrency slot before MODEL_CAPACITY_BUSY (tf_workflow/config.py;
          // code default 180, 0 to 900; IaC default 180).
          name: 'TF_AGENT_STEP_SLOT_WAIT_S'
          value: string(workflowAgentStepSlotWaitS)
        }
        {
          // DEV-094: send the agent's max_output_tokens with every Responses call (SC-10; code default
          // true, tf_workflow/config.py; IaC default true). DEV-095 (GPT-5.1 fallback, 2026-11-28): must be true on GPT-5.1
          // (A25: the measured caps are sent per request); false only measures a new model (as in the GPT-6-sol trial).
          name: 'TF_AGENT_SEND_MAX_OUTPUT_TOKENS'
          value: workflowSendMaxOutputTokens ? 'true' : 'false'
        }
        {
          // DEV-007: worker threads for the synchronous activities (agent steps block a thread for minutes).
          name: 'PYTHON_THREADPOOL_THREAD_COUNT'
          value: string(workflowPythonThreadCount)
        }
      ]
    )
    auth: {
      tenantId: tenantId
      clientId: entraPlatformClientId
      allowedAudiences: platformAudiences
      // Callers re-checked: workbench (start, events, finding decisions, stop/re-arm) and sim-screening
      // (list-change notice, Svc.BankSystems). No other app calls the workflow.
      allowedApplications: [
        id.workbench.clientId
        id['sim-screening'].clientId
      ]
    }
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    roleAssignments
    network
  ]
}

// ================================================================ API Management (rows 25, 26, 32; interfaces §8, §9, §13)
// Backend = external FQDN of ca-mcp-adapters (APIM is not VNet-injected, ADR-006). The app itself need not exist yet:
// the URL is derived from the environment's default domain.
module apim 'modules/apim/apim.bicep' = {
  name: 'apim'
  params: {
    name: apimName
    location: location
    tags: tags
    sku: apimSku
    capacity: apimCapacity
    publisherEmail: apimPublisherEmail
    identityResourceId: id.apim.resourceId
    identityClientId: id.apim.clientId
    tenantId: tenantId
    toolsAudience: toolsTokenAudience
    toolsAudienceUri: entraToolsAppIdUri
    adaptersAudience: entraPlatformAppIdUri
    agentPrincipalIds: toObject(projectList, p => p.agent, p => p.principalId)
    adaptersUrl: appUrl['mcp-adapters']
    workspaceResourceId: workspaceResourceId
    killSwitchReady: apimKillSwitchReady
  }
  dependsOn: [
    monitoring
  ]
}

// ================================================================ outputs (resource-table §6; re-exported by main.bicep)
output token string = token
output identities array = identityList
output acrLoginServer string = registry.outputs.loginServer
output acrName string = registry.outputs.name
output appUris array = [
  for (a, i) in appServices: {
    key: a.key
    name: apps[i].outputs.name
    uri: apps[i].outputs.uri
  }
]
output workflowName string = functionApp.outputs.name
output workflowUri string = functionApp.outputs.uri
output foundryName string = foundry.outputs.name
output foundryResourceId string = foundry.outputs.resourceId
output foundryEndpoint string = foundry.outputs.endpoint
output foundryAiServicesEndpoint string = foundry.outputs.aiServicesEndpoint
output foundryModelDeployments object = foundry.outputs.modelDeployments
output projects array = foundry.outputs.projects
output apimName string = apim.outputs.name
output apimGatewayUrl string = apim.outputs.gatewayUrl
output apimMcpEndpoints object = apim.outputs.mcpEndpoints
output apimPolicyMode string = apim.outputs.policyMode
output apimToolCount int = apim.outputs.toolCount
output sqlServerName string = sql.outputs.name
output sqlServerFqdn string = sql.outputs.fqdn
output sqlDatabase string = sql.outputs.databaseName
output keyVaultName string = keyVault.outputs.name
output keyVaultUri string = keyVault.outputs.uri
output signingKeyName string = keyVault.outputs.signingKeyName
output signingKeyUri string = keyVault.outputs.signingKeyUri
output storageAccountName string = storage.outputs.name
output dtsName string = durableTask.outputs.name
output dtsEndpoint string = durableTask.outputs.endpoint
output taskHubName string = durableTask.outputs.taskHubName
output acsName string = communication.outputs.name
output acsEndpoint string = communication.outputs.endpoint
output acsSenderAddress string = communication.outputs.senderAddress
output appInsightsConnectionString string = monitoring.outputs.appInsightsConnectionString
output workspaceCustomerId string = monitoring.outputs.workspaceCustomerId
output workspaceResourceId string = monitoring.outputs.workspaceResourceId
output vnetId string = network.outputs.vnetId
output subnetCaeId string = network.outputs.subnetCaeId
output subnetFuncId string = network.outputs.subnetFuncId
output subnetPeId string = network.outputs.subnetPeId
output privateDnsZoneIds object = network.outputs.privateDnsZoneIds
output natGatewayEnabled bool = network.outputs.natGatewayEnabled
output containerAppsEnvironmentName string = containerEnvironment.outputs.name
output caeInfrastructureResourceGroup string = containerEnvironment.outputs.infrastructureResourceGroupName
output opsRunnerJobName string = opsRunner.outputs.name
@description('Image of the docs-service ClamAV sidecar (DEV-065): always <acr login server>/clamav/clamav@<pinned digest of clamav-image.json>.')
output clamavSidecarImage string = clamavImage
output killSwitchWriterRoleId string = roleDefinitions.outputs.killSwitchWriterRoleId
output keyPublicReaderRoleId string = roleDefinitions.outputs.keyPublicReaderRoleId
output acsEmailSenderRoleId string = roleDefinitions.outputs.acsEmailSenderRoleId
output budgetName string = budget.outputs.name
output roleAssignmentListing array = roleAssignments.outputs.listing
