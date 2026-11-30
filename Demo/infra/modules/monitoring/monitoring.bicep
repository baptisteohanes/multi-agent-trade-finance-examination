// monitoring (resource-table rows 2 and 3).
// Row 2 is a raw resource, not avm/res/operational-insights/workspace:0.16.2: that module version always emits
// listKeys() in its primarySharedKey/secondarySharedKey outputs, and this estate allows no key retrieval
// (deviation DEV-097 in the change record). Row 3 uses AVM.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object

@description('Deterministic 5-character token (resource-table §1).')
param token string

@description('Log Analytics daily cap in GB.')
param logDailyQuotaGb int

@description('Log Analytics retention in days.')
param logRetentionDays int

param enableTelemetry bool = false

import { workspaceName } from '../naming.bicep'

resource workspace 'Microsoft.OperationalInsights/workspaces@2025-07-01' = {
  name: workspaceName(environmentName, token)
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: logRetentionDays
    workspaceCapping: {
      dailyQuotaGb: logDailyQuotaGb
    }
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
    features: {
      enableLogAccessUsingOnlyResourcePermissions: true
    }
  }
}

module appInsights 'br/public:avm/res/insights/component:0.8.0' = {
  name: 'monitoring-appi'
  params: {
    name: 'appi-cs22demo-${environmentName}'
    location: location
    tags: tags
    workspaceResourceId: workspace.id
    applicationType: 'web'
    kind: 'web'
    retentionInDays: 30
    disableIpMasking: false
    publicNetworkAccessForIngestion: 'Enabled'
    publicNetworkAccessForQuery: 'Enabled'
    enableTelemetry: enableTelemetry
  }
}

output workspaceResourceId string = workspace.id
output workspaceName string = workspace.name
@description('Workspace (customer) ID used by `az monitor log-analytics query` in the hooks.')
output workspaceCustomerId string = workspace.properties.customerId
output appInsightsResourceId string = appInsights.outputs.resourceId
@description('Application Insights connection string: an identifier, not a secret (interfaces §14).')
output appInsightsConnectionString string = appInsights.outputs.connectionString
