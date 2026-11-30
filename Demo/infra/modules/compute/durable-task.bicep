// Durable Task Scheduler and task hub (resource-table row 15).
// Raw (no AVM module; API 2025-11-01 as the probe). Consumption SKU only, never Dedicated. Public with Entra:
// the resource has no publicNetworkAccess property; the IP allow-list is 0.0.0.0/0 (G0 runtime proven from the
// VNet-integrated Flex app). Data roles (workflow, operator dashboard) are in role-assignments.bicep at task-hub scope.
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (dts, taskHub), see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param token string

@description('Durable Task Scheduler SKU (Consumption only).')
@allowed([
  'Consumption'
])
param sku string

param taskHubName string = 'th-presentations'

resource scheduler 'Microsoft.DurableTask/schedulers@2025-11-01' = {
  name: 'dts-cs22demo-${environmentName}-${token}'
  location: location
  tags: tags
  properties: {
    ipAllowlist: [
      '0.0.0.0/0'
    ]
    sku: {
      name: sku
    }
  }
}

resource taskHub 'Microsoft.DurableTask/schedulers/taskHubs@2025-11-01' = {
  parent: scheduler
  name: taskHubName
  properties: {}
}

output name string = scheduler.name
output resourceId string = scheduler.id
output endpoint string = scheduler.properties.endpoint
output taskHubName string = taskHub.name
output taskHubResourceId string = taskHub.id
