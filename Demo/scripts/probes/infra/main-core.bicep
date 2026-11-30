// Subscription-scope entry point: creates the temporary probe resource group and the core probe resources.
// Subscription scope lets `az deployment sub what-if` run BEFORE anything exists (Impactful-Action Gate).
targetScope = 'subscription'

param location string = 'swedencentral'
param resourceGroupName string = 'rg-cs22probe-sdc'
param names object
param tenantId string
param platformClientId string
param platformAudiences array
param modelName string = 'gpt-5.1'
param modelVersion string = '2025-11-13'
param modelCapacity int = 50
param defaultOutboundAccess bool = true
param natGateway bool = false
param tags object = { purpose: 'cs22-phase0-probe', lifetime: 'delete-at-end-of-P01' }

// tenant governance tags (resource-group level ONLY, last in union() so nothing overrides them): single source Demo/infra/mcaps-tags.json;
// the resources keep `tags` and inherit them through the tenant policy. Checked by Demo/infra/tests/Test-ResourceGroupTags.ps1.
var mcapsResourceGroupTags = loadJsonContent('../../../infra/mcaps-tags.json')

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resourceGroupName
  location: location
  tags: union(tags, mcapsResourceGroupTags)
}

module core 'probe-core.bicep' = {
  scope: rg
  name: 'cs22probe-core'
  params: {
    location: location
    names: names
    tenantId: tenantId
    platformClientId: platformClientId
    platformAudiences: platformAudiences
    modelName: modelName
    modelVersion: modelVersion
    modelCapacity: modelCapacity
    defaultOutboundAccess: defaultOutboundAccess
    natGateway: natGateway
    tags: tags
  }
}

// Small set of outputs only: the scripts rebuild all state from resource reads (Sync-ProbeState), so a partially failed deployment never leaves state empty (D5).
output coreOutputs object = {
  vnetId: core.outputs.vnetId
  opsJobName: core.outputs.opsJobName
  opsClientId: core.outputs.opsClientId
  caeDefaultDomain: core.outputs.caeDefaultDomain
  echoFqdn: core.outputs.echoFqdn
  funcHost: core.outputs.funcHost
  funcPrincipalId: core.outputs.funcPrincipalId
  kvUri: core.outputs.kvUri
}
