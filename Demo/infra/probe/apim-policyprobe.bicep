// Policy-syntax probe (unit gs6-fix-iac; an earlier run defects DEV-003 and DEV-004).
//
// A small, long-lived API Management service on the Consumption tier, used ONLY by Demo/infra/tests/Test-ApimPolicies.ps1
// to prove that API Management accepts the generated MCP policies (PUT on a throwaway API, then delete) BEFORE Gate B, so a
// policy-expression error no longer costs a ~28 min Developer-tier create plus a full teardown.
//
// Deliberately minimal: no VNet, no Application Insights, no managed identity, no named value, no API. The test script
// creates the placeholder named values, backends and throwaway APIs it needs. Consumption bills per call (the probe
// receives none: only management-plane writes), so idle cost is effectively zero.
//
// Not part of the azd estate: Demo/infra/main.bicep does not reference this file, and the resource group
// rg-tfdemo-policyprobe does not match `cs22demo*`, so the skeleton teardown (azd down) leaves it alone.
// Remove it with Test-ApimPolicies.ps1 -RemoveProbe (the final deployment teardown or final cleanup). See README.md in this folder.
targetScope = 'resourceGroup'

@description('Azure region of the probe. Consumption must be offered in the region.')
param location string = 'swedencentral'

@description('Publisher e-mail (required by API Management; no mail is sent for a Consumption probe). Not a secret.')
param publisherEmail string = 'noreply@example.com'

@description('Publisher name shown in the (unused) developer portal metadata.')
param publisherName string = 'tfdemo policy probe'

// Deterministic per subscription, so a re-create keeps the name (the test script discovers the service by prefix and tag).
var probeName = 'apim-tfdemo-pp-${uniqueString(subscription().id)}'

var tags = {
  purpose: 'policy-probe'
  'azd-env': 'none'
}

resource probe 'Microsoft.ApiManagement/service@2024-05-01' = {
  name: probeName
  location: location
  tags: tags
  sku: {
    name: 'Consumption'
    capacity: 0
  }
  properties: {
    publisherEmail: publisherEmail
    publisherName: publisherName
  }
}

@description('Name of the probe API Management service.')
output apimName string = probe.name

@description('Resource ID of the probe API Management service.')
output apimId string = probe.id
