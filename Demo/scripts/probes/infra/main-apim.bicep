// Subscription-scope entry point for the APIM Developer probe instance (starts first; takes tens of minutes).
targetScope = 'subscription'

param location string = 'swedencentral'
param resourceGroupName string = 'rg-cs22probe-sdc'
param apimName string
param publisherEmail string
param tags object = { purpose: 'cs22-phase0-probe', lifetime: 'delete-at-end-of-P01' }

// tenant governance tags (resource-group level ONLY, last in union() so nothing overrides them): single source Demo/infra/mcaps-tags.json;
// the resources keep `tags` and inherit them through the tenant policy. Checked by Demo/infra/tests/Test-ResourceGroupTags.ps1.
var mcapsResourceGroupTags = loadJsonContent('../../../infra/mcaps-tags.json')

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resourceGroupName
  location: location
  tags: union(tags, mcapsResourceGroupTags)
}

module apim 'probe-apim.bicep' = {
  scope: rg
  name: 'cs22probe-apim'
  params: {
    location: location
    apimName: apimName
    publisherEmail: publisherEmail
    tags: tags
  }
}

output apimOutputs object = {
  apimName: apim.outputs.apimName
  apimGateway: apim.outputs.apimGateway
  apimPrincipalId: apim.outputs.apimPrincipalId
}
