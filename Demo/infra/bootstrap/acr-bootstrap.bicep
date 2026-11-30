// CS22 demo: ACR bootstrap (DEV-065, project decision "ACR-first"). Subscription scope.
// Deployed ONLY by the preprovision hook (Demo/scripts/hooks/acr/AcrClamAv.ps1), as the deploying identity, BEFORE
// `azd provision`, so the ClamAV image is in the estate ACR (by its pinned digest, ../clamav-image.json) before the
// docs-service Container App is created on a fresh estate. It declares a strict SUBSET of main.bicep, with the same
// names, tags and properties, so the full provision adopts both resources without drift:
//   * the resource group: resourceGroupName(), estateTags() + mcapsResourceGroupTags (modules/naming.bicep), as main.bicep;
//   * the container registry: ../modules/registry/registry.bicep with the token from estateToken() (acr-rg.bicep), as
//     resources.bicep (same module, same parameters: Basic, public, network default Allow, admin and anonymous pull off).
// Idempotent (incremental mode). Never run by azd itself; main.bicep does not reference this file.
// Nested deployment names: `acr-bootstrap` (here) and `acr-bootstrap-registry` -> `registry-cr` (in the group). The
// full provision later writes its own `registry` -> `registry-cr`; deployments run one after the other, never in parallel.
targetScope = 'subscription'

@description('azd environment name (the same value as main.bicep environmentName).')
@minLength(1)
@maxLength(8)
param environmentName string

@description('Azure region (the same value as main.bicep location).')
param location string = 'swedencentral'

@description('AVM usage telemetry (off, as main.bicep).')
param enableTelemetry bool = false

import { resourceGroupName, estateTags, mcapsResourceGroupTags } from '../modules/naming.bicep'

var tags = estateTags(environmentName)
// Same expression as main.bicep (tenant governance opt-out tags last: Test-ResourceGroupTags.ps1).
var resourceGroupTags = union(tags, mcapsResourceGroupTags)

resource rg 'Microsoft.Resources/resourceGroups@2024-11-01' = {
  name: resourceGroupName(environmentName)
  location: location
  tags: resourceGroupTags
}

module acr 'acr-rg.bicep' = {
  name: 'acr-bootstrap'
  scope: rg
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    enableTelemetry: enableTelemetry
  }
}

output resourceGroupName string = rg.name
output acrName string = acr.outputs.name
output acrLoginServer string = acr.outputs.loginServer
