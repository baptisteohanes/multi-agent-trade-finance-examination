// Container Apps environment (resource-table row 7; ADR-006).
// Workload-profiles environment, Consumption profile only (no Dedicated), VNet-integrated on snet-cae with external
// ingress; platform infrastructure group rg-cs22demo-<env>-sdc-cae. Logs: destination azure-monitor plus a diagnostic
// setting to Log Analytics (resource-specific tables ContainerAppConsoleLogs / ContainerAppSystemLogs). The probe's
// `log-analytics` destination needed the workspace shared key (listKeys), which this estate does not use.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param subnetCaeId string
param workspaceResourceId string

@description('Platform-created infrastructure resource group (teardown item 12).')
param infrastructureResourceGroupName string

param enableTelemetry bool = false

module environment 'br/public:avm/res/app/managed-environment:0.17.0' = {
  name: 'container-environment-cae'
  params: {
    name: 'cae-cs22demo-${environmentName}'
    location: location
    tags: tags
    infrastructureSubnetResourceId: subnetCaeId
    internal: false
    publicNetworkAccess: 'Enabled'
    zoneRedundant: false
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    infrastructureResourceGroupName: infrastructureResourceGroupName
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    diagnosticSettings: [
      {
        name: 'diag-to-log'
        workspaceResourceId: workspaceResourceId
        logAnalyticsDestinationType: 'Dedicated'
        logCategoriesAndGroups: [
          {
            categoryGroup: 'allLogs'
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

output name string = environment.outputs.name
output resourceId string = environment.outputs.resourceId
output defaultDomain string = environment.outputs.defaultDomain
output infrastructureResourceGroupName string = infrastructureResourceGroupName
