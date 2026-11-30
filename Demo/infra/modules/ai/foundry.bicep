// Foundry: AIServices account, six projects, two model deployments, guardrails (resource-table rows 21 to 24, N12; ADR-001).
// Account: AVM (row 21). Projects, RAI blocklist and policies, and deployments: raw (rows 22 and 24 are portfolio gaps;
// row 23 is raw too because a deployment's raiPolicyName must exist before the deployment, and the RAI policies need
// the account first, so the module's `deployments` parameter cannot express the order; deviation DEV-100).
// The blocklist is in foundry-blocklist.bicep, the RAI policies and model deployments in foundry-rai.bicep (DEV-049).
// Public with Entra only (G0 re-run: publicNetworkAccess stayed Enabled; no private endpoint unless foundryPrivateEndpoint).
// Project connections, agents and tracing links are NOT here (scripts; interfaces §9).
// Guardrail JSON is copied unmodified from the agent deployment pack (guardrails/, hashes in ../../DESIGN-NOTES.md);
// only `properties` and `items` are read, the pack's names and API version are ignored. The blocklist items are
// written by the postprovision hook from the same file (DEV-012, see below).
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (ai, projA, projB, modelDeployment), see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object

@description('Per-estate salt of the account name and custom subdomain (DEV-062; azd FOUNDRY_NAME_SALT via main.bicep foundryNameSalt). Replaces the deterministic token here only.')
@minLength(6)
@maxLength(6)
param nameSalt string
param workspaceResourceId string
param subnetPeId string
param privateDnsZoneIds object

import { modelDeploymentSpec } from 'foundry-rai.bicep'

@description('General model deployment: name, model, version (D7, DEV-094).')
param modelGeneral modelDeploymentSpec

@description('Examination model deployment: name, model, version (D7, DEV-094).')
param modelExam modelDeploymentSpec

@description('GlobalStandard capacity of the general deployment in thousands of TPM (MODEL_CAPACITY_GENERAL, 1 to 1000; repo default 500, CS22 demo environment 750).')
@minValue(1)
@maxValue(1000)
param modelCapacityGeneral int

@description('GlobalStandard capacity of the examination deployment in thousands of TPM (MODEL_CAPACITY_EXAM, 1 to 250; default 250).')
@minValue(1)
@maxValue(250)
param modelCapacityExam int

@description('Keep the pack\'s Indirect Attack filter with source PostToolCall (row 24: remove only if the RP rejects it).')
param raiPostToolCallFilter bool

@description('Contingency (row N12): private endpoint for the account. Default false (ADR-006: a forced-private Foundry is a stop for user input).')
param foundryPrivateEndpoint bool

param enableTelemetry bool = false

import { foundryAccountName } from '../naming.bicep'

// DEV-062: aif-cs22demo-<env>-<salt>. The account carries `tags` (incl. azd-env-name), like every resource of the estate.
var accountName = foundryAccountName(environmentName, nameSalt)

var agents = [
  'extraction'
  'examination'
  'sharia'
  'screening'
  'release'
  'supervisor'
]

module account 'br/public:avm/res/cognitive-services/account:0.19.2' = {
  name: 'foundry-aif'
  params: {
    name: accountName
    location: location
    tags: tags
    kind: 'AIServices'
    sku: 'S0'
    customSubDomainName: accountName
    publicNetworkAccess: 'Enabled'
    disableLocalAuth: true
    allowProjectManagement: true
    restrictOutboundNetworkAccess: false
    managedIdentities: {
      systemAssigned: true
    }
    diagnosticSettings: [
      {
        name: 'diag-to-log'
        workspaceResourceId: workspaceResourceId
        logCategoriesAndGroups: [
          {
            categoryGroup: 'allLogs'
          }
        ]
        metricCategories: [
          {
            category: 'AllMetrics'
          }
        ]
      }
    ]
    enableTelemetry: enableTelemetry
  }
}

resource ai 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: accountName
}

// ---------------------------------------------------------------- projects (row 22): Basic setup, system-assigned identity each
@batchSize(1)
resource projects 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = [
  for a in agents: {
    parent: ai
    name: 'proj-tf-${a}'
    location: location
    tags: tags
    identity: {
      type: 'SystemAssigned'
    }
    properties: {
      displayName: 'tf-${a}'
      description: 'CS22 demo: project of the ${a} agent (one agent per project, ADR-001).'
    }
    dependsOn: [
      account
    ]
  }
]

// ---------------------------------------------------------------- guardrails (row 24) and model deployments (row 23)
// DEV-049 (an earlier revision shape (a)): two nested modules instead of inline resources.
//   * foundry-blocklist declares the custom blocklist `bl-tipping-off` (deterministic inputs: validated at preflight).
//   * foundry-rai declares the RAI policies and the model deployments. It receives the blocklist name from the
//     foundry-blocklist OUTPUT, a runtime value, so ARM validate (Provider level, as azd provision) defers its
//     preflight validation to deployment time (the RP refuses a policy whose blocklist does not exist yet, which is
//     always the case on an empty estate) and orders it after the blocklist. what-if predicts that output and
//     evaluates the module, so it fails at the Provider level on an empty estate and runs with
//     `--validation-level Template` (DEV-053/DEV-054; header of foundry-rai.bicep). Keep that input a module output
//     (check both engines: ../../tests/Test-ArmValidate.ps1, and the same script with -WhatIf).
// Names, API versions and properties of the four resource kinds are unchanged; deployment names follow the
// `<parent module name>-<resource>` convention of resources.bicep (Test-DeploymentNames.ps1).
//
// DEV-012: the blocklist ITEMS are not declared here. what-if reads every declared child with a
// single-item GET, and the Cognitive Services RP answers HTTP 400 (empty body) to GET .../raiBlocklistItems/<name>
// (api 2025-06-01 and 2024-10-01; the list GET works), so any what-if of an existing estate failed with 38 errors.
// The items come from the same source (guardrails/bl-tipping-off.json `items`) and are written by the postprovision
// hook (Set-FoundryBlocklistItems, one idempotent ARM PUT per item, then a read-back of the list), which runs before
// the agents are deployed (postdeploy). ARM incremental mode never deletes the items on a re-provision.
//
// DEV-060: every write to a child of the account is SERIAL. The Cognitive Services RP accepts one
// operation on the account at a time and answers `RequestConflict: Another operation is being performed on the parent
// resource` otherwise; the second provision of an earlier run failed so (correlation 7a448985-94dd-4818-95ad-f1db2db401e5)
// because the blocklist depended on the account only and its PUT ran while the project PUTs ran. One chain, the same on
// a fresh and on an existing account: account (AVM module, with its diagnostic setting) -> projects (@batchSize(1)) ->
// blocklist -> RAI policies (@batchSize(1)) -> model deployments (@batchSize(1)) -> optional private endpoint.
// Connections, capability hosts and agents are not declared in Bicep (scripts, after the deployment); the blocklist
// items are written by postprovision after it. Role assignments on the account use `foundry.outputs`, so they start
// after this whole module (Microsoft.Authorization, not a child write). The blocklist->RAI order (DEV-049) is kept:
// `foundry-rai` still takes the blocklist name from the `foundry-blocklist` output.
module blocklist 'foundry-blocklist.bicep' = {
  name: 'foundry-blocklist'
  params: {
    accountName: accountName
  }
  dependsOn: [
    account
    projects
  ]
}

module rai 'foundry-rai.bicep' = {
  name: 'foundry-rai'
  params: {
    accountName: accountName
    blocklistName: blocklist.outputs.name
    modelGeneral: modelGeneral
    modelExam: modelExam
    modelCapacityGeneral: modelCapacityGeneral
    modelCapacityExam: modelCapacityExam
    raiPostToolCallFilter: raiPostToolCallFilter
  }
  dependsOn: [
    projects
  ]
}

// ---------------------------------------------------------------- contingency private endpoint (row N12), default off
module pe '../network/private-endpoint.bicep' = if (foundryPrivateEndpoint) {
  name: 'foundry-pe'
  params: {
    name: 'pe-aif-${environmentName}'
    location: location
    tags: tags
    subnetResourceId: subnetPeId
    privateLinkServiceId: account.outputs.resourceId
    groupId: 'account'
    privateDnsZoneResourceIds: [
      privateDnsZoneIds.cognitiveservices
      privateDnsZoneIds.openai
      privateDnsZoneIds.aiservices
    ]
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    rai
  ]
}

output name string = account.outputs.name
output resourceId string = account.outputs.resourceId
@description('Cognitive Services endpoint (Document Intelligence, Content Safety): https://<name>.cognitiveservices.azure.com/.')
output endpoint string = account.outputs.endpoint
@description('Foundry (AI Services) endpoint used for projects and agents.')
output aiServicesEndpoint string = 'https://${accountName}.services.ai.azure.com'
@description('Project endpoints and principal IDs by agent key.')
output projects array = [
  for (a, i) in agents: {
    agent: a
    name: projects[i].name
    endpoint: 'https://${accountName}.services.ai.azure.com/api/projects/${projects[i].name}'
    principalId: projects[i].identity.principalId
  }
]
output deploymentNames string[] = rai.outputs.deploymentNames
@description('Role (general, exam) -> deployment name, model, version, sku, capacity, RAI policy (DEV-094).')
output modelDeployments object = rai.outputs.modelDeployments
