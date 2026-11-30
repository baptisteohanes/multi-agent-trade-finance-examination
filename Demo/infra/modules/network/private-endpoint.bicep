// private-endpoint helper (resource-table rows N7 to N12).
// Any module attaches a private endpoint and its DNS zone group by passing the target resource ID, the
// sub-resource (group ID) and the private DNS zone IDs from network.bicep. DNS records are managed by the
// zone group (name `default`), never by scripts.
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (`pes`, `peDns`), see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

@description('Private endpoint name, for example pe-st-blob-<env>.')
param name string

param location string

param tags object

@description('Resource ID of the endpoint subnet (snet-pe, row N6).')
param subnetResourceId string

@description('Resource ID of the target resource (storage account, vault, SQL server, Foundry account).')
param privateLinkServiceId string

@description('Sub-resource (group ID): blob, queue, table, vault, sqlServer or account.')
param groupId string

@description('Private DNS zone resource IDs for the zone group (one per zone).')
param privateDnsZoneResourceIds string[]

param enableTelemetry bool = false

module pe 'br/public:avm/res/network/private-endpoint:0.12.2' = {
  name: 'pe-${uniqueString(name)}'
  params: {
    name: name
    location: location
    tags: tags
    subnetResourceId: subnetResourceId
    privateLinkServiceConnections: [
      {
        name: name
        properties: {
          privateLinkServiceId: privateLinkServiceId
          groupIds: [groupId]
        }
      }
    ]
    privateDnsZoneGroup: {
      name: 'default'
      privateDnsZoneGroupConfigs: [
        for zoneId in privateDnsZoneResourceIds: {
          name: replace(last(split(zoneId, '/')), '.', '-')
          privateDnsZoneResourceId: zoneId
        }
      ]
    }
    enableTelemetry: enableTelemetry
  }
}

output resourceId string = pe.outputs.resourceId
output name string = pe.outputs.name
