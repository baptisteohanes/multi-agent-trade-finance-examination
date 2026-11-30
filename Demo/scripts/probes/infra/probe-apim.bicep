// APIM Developer instance for the phase-0 probes (final tier, project decision). Deploys in parallel with the core template.
// Developer: about USD 0.0658 per hour (roughly USD 48 per month), no SLA, create and delete take tens of minutes, cannot be paused.
targetScope = 'resourceGroup'

param location string
param apimName string
param publisherEmail string
param publisherName string = 'CS22 phase-0 probe'
param tags object = {}

resource apim 'Microsoft.ApiManagement/service@2024-05-01' = {
  name: apimName
  location: location
  tags: tags
  sku: { name: 'Developer', capacity: 1 }
  identity: { type: 'SystemAssigned' }
  properties: {
    publisherEmail: publisherEmail
    publisherName: publisherName
    publicNetworkAccess: 'Enabled'
  }
}

output apimName string = apim.name
output apimGateway string = apim.properties.gatewayUrl
output apimPrincipalId string = apim.identity.principalId
