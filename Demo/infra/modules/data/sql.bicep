// Azure SQL (resource-table rows 17, 18, N10; NFR-013).
// Entra-only; the only administrator is the ops-runner user-assigned identity (application principal, no human admin);
// publicNetworkAccess Disabled, no firewall rule, no AllowAllWindowsAzureIps; private endpoint N10.
// Serverless GP_S_Gen5, 0.5 to 2 vCore, auto-pause 60 minutes, 10 GB, LRS backups (ledger tables proven, PR-08).
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (sql, sqlDb), see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param token string
param tenantId string
param subnetPeId string
param privateDnsZoneIds object
param workspaceResourceId string

@description('Display name of the ops-runner identity (SQL login name of the Entra administrator).')
param opsRunnerIdentityName string

@description('Principal (object) ID of the ops-runner identity. G0 proved this value as the administrator SID with the job connecting as admin.')
param opsRunnerPrincipalId string

@description('Serverless minimum vCore, as a string because Bicep has no decimal type (K1).')
param sqlMinVcore string

@description('Serverless maximum vCore (K1).')
param sqlMaxVcore int

@description('Auto-pause delay in minutes (K1).')
param sqlAutoPauseMinutes int

@description('Maximum database size in GB (K1).')
param sqlMaxSizeGb int

param databaseName string = 'sqldb-tfdemo'

param enableTelemetry bool = false

import { sqlServerName } from '../naming.bicep'

var serverName = sqlServerName(environmentName, token)

module server 'br/public:avm/res/sql/server:0.23.1' = {
  name: 'sql-server'
  params: {
    name: serverName
    location: location
    tags: tags
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Disabled'
    firewallRules: []
    virtualNetworkRules: []
    administrators: {
      administratorType: 'ActiveDirectory'
      azureADOnlyAuthentication: true
      login: opsRunnerIdentityName
      principalType: 'Application'
      sid: opsRunnerPrincipalId
      tenantId: tenantId
    }
    // Server auditing off: the default (state Enabled, no target) is not part of the contract and BATCH_COMPLETED
    // auditing would exceed the 1 GB/day log cap. Database diagnostics below go to Log Analytics (row 32).
    auditSettings: {}
    databases: [
      {
        name: databaseName
        sku: {
          name: 'GP_S_Gen5'
          tier: 'GeneralPurpose'
          family: 'Gen5'
          capacity: sqlMaxVcore
        }
        minCapacity: sqlMinVcore
        autoPauseDelay: sqlAutoPauseMinutes
        maxSizeBytes: sqlMaxSizeGb * 1073741824
        requestedBackupStorageRedundancy: 'Local'
        zoneRedundant: false
        availabilityZone: -1
        diagnosticSettings: [
          {
            name: 'diag-to-log'
            workspaceResourceId: workspaceResourceId
            logCategoriesAndGroups: [
              {
                category: 'Errors'
              }
              {
                category: 'Timeouts'
              }
              {
                category: 'Blocks'
              }
              {
                category: 'Deadlocks'
              }
            ]
            metricCategories: [
              {
                category: 'Basic'
              }
            ]
          }
        ]
      }
    ]
    enableTelemetry: enableTelemetry
  }
}

module pe '../network/private-endpoint.bicep' = {
  name: 'sql-pe'
  params: {
    name: 'pe-sql-${environmentName}'
    location: location
    tags: tags
    subnetResourceId: subnetPeId
    privateLinkServiceId: resourceId('Microsoft.Sql/servers', serverName)
    groupId: 'sqlServer'
    privateDnsZoneResourceIds: [privateDnsZoneIds.sql]
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    server
  ]
}

output name string = server.outputs.name
output resourceId string = server.outputs.resourceId
@description('<server>.database.windows.net, computed (not fullyQualifiedDomainName) so what-if can evaluate TF_SQL_SERVER (known-noise W03).')
output fqdn string = '${serverName}${environment().suffixes.sqlServerHostname}'
output databaseName string = databaseName
output privateEndpointId string = pe.outputs.resourceId
