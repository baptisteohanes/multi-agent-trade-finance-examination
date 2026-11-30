// network module (resource-table §2.1, rows N1 to N6, N7z to N11z, N5 and N12 zones conditional; ADR-006).
// Deployed first: the implementation consume its outputs (subnet IDs, private DNS zone IDs).
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (vnet, zones, links, NAT variant), see ../../DESIGN-NOTES.md.
// Changes against the probe: final address plan (/22 with /24, /26, /27 subnets), three NSGs (row N2),
// one link name per zone (`link-vnet-cs22demo-<env>`), NAT idle timeout 4 minutes, optional Foundry zones (N12).
targetScope = 'resourceGroup'

@description('azd environment name (lower case, at most 8 characters).')
param environmentName string

param location string

param tags object

@description('VNet address space (row N1).')
param vnetAddressPrefix string

@description('Container Apps environment subnet snet-cae (row N3).')
param subnetCaePrefix string

@description('Flex Consumption integration subnet snet-func (row N4).')
param subnetFuncPrefix string

@description('Private endpoint subnet snet-pe (row N6).')
param subnetPePrefix string

@description('Explicit default outbound access on snet-cae and snet-func (PR-11: true is sufficient). Ignored (false) when natGateway is true.')
param defaultOutboundAccess bool

@description('Contingency only (row N5): attach a NAT gateway to snet-cae and snet-func. PR-11 proved it unnecessary.')
param natGateway bool

@description('Contingency only (row N12): create the three Foundry private DNS zones. Enabled only after a project decision (ADR-006).')
param foundryPrivateEndpoint bool

param enableTelemetry bool = false

import { vnetName as vnetNameOf, nsgName, natGatewayName, subnetNames, privateDnsZones } from '../naming.bicep'

// ---------------------------------------------------------------- names
// the VNet, NSG and NAT IDs below are computed from these names, not read from module
// outputs, so what-if evaluates network-vnet and the zone links on the first run (dependsOn keeps the order).
var vnetName = vnetNameOf(environmentName)
var natName = natGatewayName(environmentName)
var natPipName = 'pip-ng-cs22demo-${environmentName}'
var linkName = 'link-vnet-cs22demo-${environmentName}'

// ---------------------------------------------------------------- NSGs (row N2). No rule opens inbound internet access to snet-func or snet-pe.
var nsgs = [
  {
    key: 'cae'
    rules: [
      {
        name: 'Allow-Internet-HTTPS-Inbound'
        properties: {
          description: 'External ingress of the Container Apps environment (browsers, non-injected APIM).'
          access: 'Allow'
          direction: 'Inbound'
          priority: 100
          protocol: 'Tcp'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: subnetCaePrefix
          destinationPortRange: '443'
        }
      }
      {
        name: 'Allow-Internet-HTTP-Inbound'
        properties: {
          description: 'External ingress HTTP (redirected to HTTPS by the platform; allowInsecure is false on every app).'
          access: 'Allow'
          direction: 'Inbound'
          priority: 110
          protocol: 'Tcp'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: subnetCaePrefix
          destinationPortRange: '80'
        }
      }
    ]
  }
  {
    key: 'func'
    rules: []
  }
  {
    key: 'pe'
    rules: []
  }
]

module nsg 'br/public:avm/res/network/network-security-group:0.5.4' = [
  for n in nsgs: {
    name: 'network-nsg-${n.key}'
    params: {
      name: nsgName(environmentName, n.key)
      location: location
      tags: tags
      securityRules: n.rules
      enableTelemetry: enableTelemetry
    }
  }
]

// ---------------------------------------------------------------- NAT gateway (row N5, contingency; default off)
module natPip 'br/public:avm/res/network/public-ip-address:0.13.0' = if (natGateway) {
  name: 'network-pip-ng'
  params: {
    name: natPipName
    location: location
    tags: tags
    skuName: 'Standard'
    publicIPAllocationMethod: 'Static'
    availabilityZones: []
    enableTelemetry: enableTelemetry
  }
}

module nat 'br/public:avm/res/network/nat-gateway:2.1.1' = if (natGateway) {
  name: 'network-ng'
  params: {
    name: natName
    location: location
    tags: tags
    availabilityZone: -1
    idleTimeoutInMinutes: 4
    publicIpResourceIds: [natPip!.outputs.resourceId]
    enableTelemetry: enableTelemetry
  }
}

var natGatewayResourceId = natGateway ? resourceId('Microsoft.Network/natGateways', natName) : null
var delegatedOutbound = natGateway ? false : defaultOutboundAccess

// ---------------------------------------------------------------- VNet and subnets (rows N1, N3, N4, N6)
// privateEndpointNetworkPolicies 'Disabled' on snet-cae and snet-func is the RP default, stated so the second what-if
// no longer lists it as removed (known-noise W22).
module vnet 'br/public:avm/res/network/virtual-network:0.10.2' = {
  name: 'network-vnet'
  params: {
    name: vnetName
    location: location
    tags: tags
    addressPrefixes: [vnetAddressPrefix]
    subnets: [
      {
        name: subnetNames.cae
        addressPrefix: subnetCaePrefix
        delegation: 'Microsoft.App/environments'
        networkSecurityGroupResourceId: resourceId('Microsoft.Network/networkSecurityGroups', nsgName(environmentName, 'cae'))
        natGatewayResourceId: natGatewayResourceId
        defaultOutboundAccess: delegatedOutbound
        privateEndpointNetworkPolicies: 'Disabled'
      }
      {
        name: subnetNames.func
        addressPrefix: subnetFuncPrefix
        delegation: 'Microsoft.App/environments'
        networkSecurityGroupResourceId: resourceId('Microsoft.Network/networkSecurityGroups', nsgName(environmentName, 'func'))
        natGatewayResourceId: natGatewayResourceId
        defaultOutboundAccess: delegatedOutbound
        privateEndpointNetworkPolicies: 'Disabled'
      }
      {
        name: subnetNames.pe
        addressPrefix: subnetPePrefix
        networkSecurityGroupResourceId: resourceId('Microsoft.Network/networkSecurityGroups', nsgName(environmentName, 'pe'))
        privateEndpointNetworkPolicies: 'Disabled'
        defaultOutboundAccess: false
      }
    ]
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    nsg
    nat
  ]
}

// ---------------------------------------------------------------- private DNS zones and VNet links (rows N7z to N11z; N12 zones conditional)
// Deletion order (D25): a zone is deleted only after its link delete has completed (teardown hook).
// The zone list lives in ../naming.bicep (resources.bicep computes the same zone IDs for the private endpoints).
var zones = privateDnsZones(environment().suffixes.storage, environment().suffixes.sqlServerHostname, foundryPrivateEndpoint)

// resolutionPolicy 'Default' is the RP default, stated so the second what-if no longer lists it (known-noise W23).
module dnsZone 'br/public:avm/res/network/private-dns-zone:0.8.1' = [
  for z in zones: {
    name: 'network-pdz-${z.key}'
    params: {
      name: z.zone
      location: 'global'
      tags: tags
      virtualNetworkLinks: [
        {
          name: linkName
          virtualNetworkResourceId: resourceId('Microsoft.Network/virtualNetworks', vnetName)
          registrationEnabled: false
          resolutionPolicy: 'Default'
          location: 'global'
          tags: tags
        }
      ]
      enableTelemetry: enableTelemetry
    }
    dependsOn: [
      vnet
    ]
  }
]

// ---------------------------------------------------------------- outputs (consumed, and by the hooks)
output vnetId string = vnet.outputs.resourceId
output vnetName string = vnet.outputs.name
output subnetCaeId string = vnet.outputs.subnetResourceIds[0]
output subnetFuncId string = vnet.outputs.subnetResourceIds[1]
output subnetPeId string = vnet.outputs.subnetResourceIds[2]
@description('Map of private DNS zone resource IDs by key: blob, queue, table, vault, sql (+ cognitiveservices, openai, aiservices when foundryPrivateEndpoint).')
output privateDnsZoneIds object = toObject(
  map(range(0, length(zones)), i => {
    key: zones[i].key
    id: resourceId('Microsoft.Network/privateDnsZones', zones[i].zone)
  }),
  e => e.key,
  e => e.id
)
output natGatewayEnabled bool = natGateway
