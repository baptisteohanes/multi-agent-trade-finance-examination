// Key Vault and the approval-signing key (resource-table rows 19, 20, N11; ADR-005; G0 D9).
// Private vault (publicNetworkAccess Disabled, default action Deny) with networkAcls.bypass = AzureServices: with
// `None`, the RP's key PUT through ARM fails ForbiddenByConnection (D9); the operator machine stays refused.
// The key is an ARM resource (EC P-256, sign and verify). No secrets. Roles are in role-assignments.bicep.
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (kv, signingKey) with the D9 fix, see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param token string
param subnetPeId string
param privateDnsZoneIds object
param workspaceResourceId string

@description('Purge protection (PR-10: not forced in effect; the probe vault was purged).')
param purgeProtection bool

@description('networkAcls.bypass; must stay AzureServices for the ARM key create (G0 D9).')
@allowed([
  'AzureServices'
  'None'
])
param networkBypass string

param signingKeyName string = 'tf-approval-signing'

param enableTelemetry bool = false

// Key Vault names are at most 24 characters: the hyphenated pattern of row 19 fits for environment names of up to
// 6 characters; longer names fall back to the compact form (deviation DEV-101). Formula in ../naming.bicep.
import { keyVaultName } from '../naming.bicep'

var kvName = keyVaultName(environmentName, token)

module vault 'br/public:avm/res/key-vault/vault:0.14.3' = {
  name: 'keyvault-kv'
  params: {
    name: kvName
    location: location
    tags: tags
    sku: 'standard'
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    enablePurgeProtection: purgeProtection
    enableVaultForDeployment: false
    enableVaultForTemplateDeployment: false
    enableVaultForDiskEncryption: false
    publicNetworkAccess: 'Disabled'
    networkAcls: {
      bypass: networkBypass
      defaultAction: 'Deny'
      ipRules: []
      virtualNetworkRules: []
    }
    keys: [
      {
        name: signingKeyName
        kty: 'EC'
        curveName: 'P-256'
        keyOps: [
          'sign'
          'verify'
        ]
        attributes: {
          enabled: true
        }
      }
    ]
    diagnosticSettings: [
      {
        name: 'diag-to-log'
        workspaceResourceId: workspaceResourceId
        logCategoriesAndGroups: [
          {
            categoryGroup: 'audit'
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

module pe '../network/private-endpoint.bicep' = {
  name: 'keyvault-pe'
  params: {
    name: 'pe-kv-${environmentName}'
    location: location
    tags: tags
    subnetResourceId: subnetPeId
    privateLinkServiceId: resourceId('Microsoft.KeyVault/vaults', kvName)
    groupId: 'vault'
    privateDnsZoneResourceIds: [privateDnsZoneIds.vault]
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    vault
  ]
}

output name string = vault.outputs.name
output resourceId string = vault.outputs.resourceId
@description('https://<vault>.vault.azure.net/ (trailing slash, as vaultUri), computed so what-if can evaluate TF_KV_URI (known-noise W03).')
output uri string = 'https://${kvName}${environment().suffixes.keyvaultDns}/'
output signingKeyName string = signingKeyName
@description('Key resource ID (role-assignment scope).')
output signingKeyResourceId string = resourceId('Microsoft.KeyVault/vaults/keys', kvName, signingKeyName)
@description('Key identifier without version (the apps resolve the current version; `kid` carries the version).')
output signingKeyUri string = vault.outputs.keys[0].uri
output privateEndpointId string = pe.outputs.resourceId
