// container registry (resource-table row 5).
// Basic, public (private endpoints need Premium; PR-10 re-run: no policy on ACR), admin user and anonymous pull
// disabled, identity pull only (AcrPull assignments are in role-assignments.bicep).
// Row 6 (ClamAV import) is not here: the AVM deployment-script import module needs a key-enabled storage account,
// which the inherited Modify policy forbids, so the import is an `az acr import` hook step (see change record).
// DEV-010: AVM 0.13.2 defaults networkRuleSetDefaultAction to 'Deny' and then sends a networkRuleSet
// whenever publicNetworkAccess is 'Enabled' (variable shouldConfigureNetworkRuleSet); Basic rejects any network rule set
// (`NetworkRuleNotSupported`). Firewall rules, private endpoints and publicNetworkAccess 'Disabled' are all Premium-only,
// so on Basic the registry is public with default action Allow and NO network rule set; access control is Entra only
// (admin user off, anonymous pull off, AcrPull to the user-assigned identities). G0 re-run: ACR stayed Enabled (no policy).
// Nested deployment names follow `<module>-<resource>` (resources.bicep header, DEV-011).
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param token string
param enableTelemetry bool = false

import { registryName } from '../naming.bicep'

var name = registryName(environmentName, token)

module registry 'br/public:avm/res/container-registry/registry:0.13.2' = {
  name: 'registry-cr'
  params: {
    name: name
    location: location
    tags: tags
    acrSku: 'Basic'
    acrAdminUserEnabled: false
    anonymousPullEnabled: false
    // Basic: 'Disabled' is Premium-only; keep Enabled (G0 re-run policy list).
    publicNetworkAccess: 'Enabled'
    // Basic: no network rule set may be sent. 'Allow' with no networkRuleSetIpRules makes the module omit networkRuleSet.
    networkRuleSetDefaultAction: 'Allow'
    zoneRedundancy: 'Disabled'
    enableTelemetry: enableTelemetry
  }
}

output name string = registry.outputs.name
output resourceId string = registry.outputs.resourceId
@description('<name>.azurecr.io, computed (not the runtime loginServer property) so what-if can evaluate the app and job registries (known-noise W04).')
output loginServer string = '${name}${environment().suffixes.acrLoginServer}'
