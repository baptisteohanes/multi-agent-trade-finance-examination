// storage: one account for data and the Functions host (resource-table rows 10 and 11; N7 to N9; NFR-013).
// Raw resource, not avm/res/storage/storage-account:0.33.2: that module version always emits listKeys() in its
// primaryAccessKey/primaryConnectionString outputs, and this estate allows no key retrieval (deviation DEV-096).
// Every container (and the evidence immutability policy) is an ARM resource because the operator machine cannot make
// data-plane calls; the Functions host containers exist before the Function app starts (G0 Q7).
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (stFunc, containers, evidencePolicy, pes), see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param token string

@description('Resource ID of snet-pe.')
param subnetPeId string

@description('Private DNS zone IDs by key (network.bicep output).')
param privateDnsZoneIds object

@description('Retention of the unlocked time-based immutability policy on `evidence`, in days (architecture Q5).')
param evidenceRetentionDays int

param enableTelemetry bool = false

import { storageAccountName } from '../naming.bicep'

var accountName = storageAccountName(environmentName, token)

@description('Data containers (interfaces §10.2) and Functions host containers (rows 11, 14).')
var containerNames = [
  'scenario-packs'
  'docs'
  'layout'
  'evidence'
  'exports'
  'azure-webjobs-hosts'
  'azure-webjobs-secrets'
  'app-package-workflow'
]

resource account 'Microsoft.Storage/storageAccounts@2025-06-01' = {
  name: accountName
  location: location
  tags: tags
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    accessTier: 'Hot'
    isHnsEnabled: false
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    allowCrossTenantReplication: false
    defaultToOAuthAuthentication: true
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'Disabled'
    networkAcls: {
      defaultAction: 'Deny'
      bypass: 'AzureServices'
      ipRules: []
      virtualNetworkRules: []
    }
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2025-06-01' = {
  parent: account
  name: 'default'
}

// defaultEncryptionScope and denyEncryptionScopeOverride are the RP defaults, stated so the second what-if no longer
// lists them as removed (known-noise W20).
resource containers 'Microsoft.Storage/storageAccounts/blobServices/containers@2025-06-01' = [
  for c in containerNames: {
    parent: blobService
    name: c
    properties: {
      publicAccess: 'None'
      defaultEncryptionScope: '$account-encryption-key'
      denyEncryptionScopeOverride: false
    }
  }
]

// Time-based retention, deliberately UNLOCKED (PR-08: does not block the resource-group delete; no predown hook).
resource evidencePolicy 'Microsoft.Storage/storageAccounts/blobServices/containers/immutabilityPolicies@2025-06-01' = {
  parent: containers[indexOf(containerNames, 'evidence')]
  name: 'default'
  properties: {
    immutabilityPeriodSinceCreationInDays: evidenceRetentionDays
    allowProtectedAppendWrites: false
  }
}

// Private endpoints N7 (blob), N8 (queue), N9 (table) with managed DNS zone groups.
var endpoints = [
  {
    key: 'blob'
    zone: privateDnsZoneIds.blob
  }
  {
    key: 'queue'
    zone: privateDnsZoneIds.queue
  }
  {
    key: 'table'
    zone: privateDnsZoneIds.table
  }
]

@batchSize(1)
module pe '../network/private-endpoint.bicep' = [
  for e in endpoints: {
    name: 'storage-pe-${e.key}'
    params: {
      name: 'pe-st-${e.key}-${environmentName}'
      location: location
      tags: tags
      subnetResourceId: subnetPeId
      privateLinkServiceId: account.id
      groupId: e.key
      privateDnsZoneResourceIds: [e.zone]
      enableTelemetry: enableTelemetry
    }
  }
]

output name string = account.name
output resourceId string = account.id
@description('https://<account>.blob.<suffix>/, computed (not primaryEndpoints.blob) so what-if can evaluate the Function deployment storage (known-noise W25).')
output blobEndpoint string = 'https://${account.name}.blob.${environment().suffixes.storage}/'
@description('Container resource IDs by name (role-assignment scopes).')
output containerIds object = toObject(containerNames, c => c, c => '${account.id}/blobServices/default/containers/${c}')
@description('Private endpoint resource IDs (dependency anchor for the Function app and the apps).')
output privateEndpointIds string[] = [for (e, i) in endpoints: pe[i].outputs.resourceId]
