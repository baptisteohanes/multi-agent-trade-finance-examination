// API Management (resource-table rows 25, 26 and row 32 for APIM; interfaces §8, §9, §13; architecture §12.5;
// ADR-002, ADR-004, ADR-006). Developer tier, not VNet-injected, user-assigned id-apim, eight REST APIs imported from the
// OpenAPI output and exposed as eight MCP servers (API type `mcp`, preview API version 2025-09-01-preview, the
// shape the G0 re-run proved on Developer: REST API -> MCP API -> one tool per REST operation -> policy on the MCP API).
//
// Row 25 is a raw resource, not avm/res/api-management/service:0.15.0 (deviation DEV-117): the compiled AVM module adds
// about 677 KB (indented) to a template that is already 3.85 MB indented, and the raw resource is the shape the G0 probe
// deployed (probe-apim.bicep). Row 26 is raw in the resource table anyway (preview API version).
//
// Not here, by contract: tf-ks-* named values (postprovision hook, create-if-absent), the Svc.Apim app-role grant to
// id-apim (hook), the tf-killswitch-writer role assignments at named-value scope (hook).
targetScope = 'resourceGroup'

param name string
param location string
param tags object

@allowed([
  'Developer'
])
@description('Project decision D11 / ADR-004: Developer (no SLA, slow create and delete, cannot be paused).')
param sku string

@minValue(1)
@maxValue(1)
param capacity int

@description('Publisher e-mail (APIM system notifications).')
param publisherEmail string

param publisherName string = 'CS22 demo (synthetic data only)'

@description('Resource ID of the user-assigned identity id-apim-<env>.')
param identityResourceId string

@description('Client ID of id-apim (named value tf-apim-client-id; selects the identity in authentication-managed-identity).')
param identityClientId string

param tenantId string

@description('Named value tf-tools-audience: the CLIENT ID of tf-agent-tools-demo (v2 token aud; G0 re-run, interfaces §2).')
param toolsAudience string

// DEV-039 (gate an earlier run): Entra sometimes mints the tools token in v1 form, whose aud is the App ID URI, so the generated
// MCP policies (the implementation DESIGN-NOTES.md A17) accept this second audience too. Required: main.bicepparam reads it from the
// azd env ENTRA_TOOLS_APP_ID_URI, which the preprovision hook writes from the created app (Demo/scripts/entra/lib/EntraApps.ps1
// Get-DemoEntraEnvValues), through main.bicep entraToolsAppIdUri. Never the client ID: that is toolsAudience.
@description('Named value tf-tools-audience-uri: the App ID URI of tf-agent-tools-demo (v1 token aud; DEV-039).')
@minLength(7)
param toolsAudienceUri string

@description('Named value tf-adapters-audience: App ID URI of tf-platform-demo (resource for authentication-managed-identity).')
param adaptersAudience string

@description('Map agent -> principal ID of project proj-tf-<agent> (named values tf-agent-oid-<agent>).')
param agentPrincipalIds object

@description('External base URL of ca-mcp-adapters (https://<fqdn>, no trailing slash). Replaces the build placeholder.')
param adaptersUrl string

@description('Log Analytics workspace for the GatewayLogs diagnostic setting.')
param workspaceResourceId string

@description('Kill-switch named values exist (azd env APIM_KILLSWITCH_READY, computed by the preprovision hook). See apim-mcp-policies.bicep.')
param killSwitchReady bool

// ================================================================ MCP servers (interfaces §9; output contract)
var agents = [
  'extraction'
  'examination'
  'sharia'
  'screening'
  'release'
  'supervisor'
]
var servers = [
  {
    name: 'mcp-tf-extraction'
    agent: 'extraction'
  }
  {
    name: 'mcp-tf-examination'
    agent: 'examination'
  }
  {
    name: 'mcp-tf-sharia'
    agent: 'sharia'
  }
  {
    name: 'mcp-tf-screening'
    agent: 'screening'
  }
  {
    name: 'mcp-tf-screening-actions'
    agent: 'screening'
  }
  {
    name: 'mcp-tf-release'
    agent: 'release'
  }
  {
    name: 'mcp-tf-release-actions'
    agent: 'release'
  }
  {
    name: 'mcp-tf-supervisor'
    agent: 'supervisor'
  }
]

// Generated OpenAPI (servers[0].url = https://mcp-adapters.invalid/<server>); the placeholder is replaced at deploy time.
var openApiPlaceholder = 'https://mcp-adapters.invalid'
var openApiText = {
  'mcp-tf-extraction': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-extraction.openapi.json')
  'mcp-tf-examination': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-examination.openapi.json')
  'mcp-tf-sharia': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-sharia.openapi.json')
  'mcp-tf-screening': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-screening.openapi.json')
  'mcp-tf-screening-actions': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-screening-actions.openapi.json')
  'mcp-tf-release': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-release.openapi.json')
  'mcp-tf-release-actions': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-release-actions.openapi.json')
  'mcp-tf-supervisor': loadTextContent('../../../src/agents/build/out/openapi/mcp-tf-supervisor.openapi.json')
}

// One MCP tool per REST operation, derived from the generated OpenAPI (single source; 21 tools, interfaces §9). Every
// operation is POST (adapter rule). APIM keeps the operationId as the operation name (G0 gateway logs:
// OperationId=get_presentation_documents), and the tool name is what the agent allow-lists (`allowed_tools`).
var toolList = flatten(map(range(0, length(servers)), i => map(items(json(openApiText[servers[i].name]).paths), p => {
  serverIndex: i
  server: servers[i].name
  name: p.value.post.operationId
  description: p.value.post.description
})))

// DEV-113 guard: the limits APIM enforces on an MCP tool (Microsoft.ApiManagement/service/apis/tools
// 2025-09-01-preview: description <= 1000 characters, name 1-80 characters; Learn ARM reference of apis/tools). A tool over a
// limit is refused by the RP only when it is written, i.e. in the middle of the APIM module, after other tools were already
// rewritten (the final deployment RC redeploy: `save_extraction_result` 1196 characters). This guard refuses the whole module at template
// evaluation instead, BEFORE any APIM write: no server is touched and the live tool sets stay as they are. what-if (Template
// level) evaluates it too, so Test-ArmValidate.ps1 -WhatIf fails on it. The static pre-check of the same limits (and the
// name pattern, which Bicep cannot test) is Demo/infra/tests/Test-ArmValidate.ps1 (static guard DEV-113).
var toolLimitViolations = filter(toolList, t => length(t.description) > 1000 || empty(t.description) || empty(t.name) || length(t.name) > 80)
var toolListChecked = empty(toolLimitViolations)
  ? toolList
  : fail('DEV-113 guard: APIM refuses an MCP tool whose description is empty or longer than 1000 characters, or whose name is empty or longer than 80 characters: ${join(map(toolLimitViolations, t => '${t.server}/${t.name} (description ${length(t.description)} characters)'), ', ')}. Fix Demo/src/agents/build (build.py --check) and regenerate out/. Nothing was written to API Management')

// DEV-113: the tool set of each MCP server, in the form the API contract itself carries (`properties.mcpTools`, sorted by
// name as the RP returns it on GET). See the mcpApis comment.
var mcpToolsByServer = map(range(0, length(servers)), i => sort(map(filter(toolListChecked, t => t.serverIndex == i), t => {
  name: t.name
  description: t.description
  operationId: resourceId('Microsoft.ApiManagement/service/apis/operations', name, '${t.server}-rest', t.name)
}), (a, b) => a.name < b.name))

// Non-kill-switch named values only (interfaces §13). tf-ks-<agent> is NEVER declared here (ADR-002).
var namedValueNames = concat(
  [
    'tf-tenant-id'
    'tf-tools-audience'
    'tf-tools-audience-uri'
    'tf-adapters-audience'
    'tf-apim-client-id'
  ],
  map(agents, a => 'tf-agent-oid-${a}')
)
var namedValueValues = union(
  {
    'tf-tenant-id': tenantId
    'tf-tools-audience': toolsAudience
    'tf-tools-audience-uri': toolsAudienceUri
    'tf-adapters-audience': adaptersAudience
    'tf-apim-client-id': identityClientId
  },
  toObject(agents, a => 'tf-agent-oid-${a}', a => agentPrincipalIds[a])
)

// ================================================================ row 25: service
resource apim 'Microsoft.ApiManagement/service@2024-05-01' = {
  name: name
  location: location
  tags: tags
  sku: {
    name: sku
    capacity: capacity
  }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityResourceId}': {}
    }
  }
  properties: {
    publisherEmail: publisherEmail
    publisherName: publisherName
    publicNetworkAccess: 'Enabled'
    virtualNetworkType: 'None'
    // Gateway and backend: TLS 1.2 only, no 3DES (Defender baseline; set at create so no later long update is needed).
    customProperties: {
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Tls10': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Tls11': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Ssl30': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Tls10': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Tls11': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Ssl30': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Ciphers.TripleDes168': 'False'
    }
  }
}

// ================================================================ row 26: named values (plain, non-secret)
resource namedValues 'Microsoft.ApiManagement/service/namedValues@2024-05-01' = [
  for n in namedValueNames: {
    parent: apim
    name: n
    properties: {
      displayName: n
      value: namedValueValues[n]
      secret: false
    }
  }
]

// ================================================================ row 26: gateway logging (G0 D23; interfaces §13)
// Logger name and diagnostic name must both be `azuremonitor` for the resource-specific ApiManagementGatewayLogs table.
resource logger 'Microsoft.ApiManagement/service/loggers@2024-05-01' = {
  parent: apim
  name: 'azuremonitor'
  properties: {
    loggerType: 'azureMonitor'
    isBuffered: true
  }
}

// Service level (all APIs). No request or response bodies; only the non-credential header x-tf-agent on the backend
// request (set by the policy). Authorization is never logged (security-posture log hygiene).
resource diagnostic 'Microsoft.ApiManagement/service/diagnostics@2024-05-01' = {
  parent: apim
  name: 'azuremonitor'
  properties: {
    loggerId: logger.id
    alwaysLog: 'allErrors'
    logClientIp: true
    verbosity: 'information'
    sampling: {
      samplingType: 'fixed'
      percentage: 100
    }
    frontend: {
      request: {
        headers: []
        body: {
          bytes: 0
        }
      }
      response: {
        headers: []
        body: {
          bytes: 0
        }
      }
    }
    backend: {
      request: {
        headers: [
          'x-tf-agent'
        ]
        body: {
          bytes: 0
        }
      }
      response: {
        headers: []
        body: {
          bytes: 0
        }
      }
    }
  }
}

// Row 32 on APIM: GatewayLogs to the workspace, resource-specific table (mandatory; without it a refused tool call is invisible).
resource diagnosticSetting 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: apim
  name: 'diag-to-log'
  properties: {
    workspaceId: workspaceResourceId
    logAnalyticsDestinationType: 'Dedicated'
    logs: [
      {
        category: 'GatewayLogs'
        enabled: true
      }
    ]
  }
}

// ================================================================ row 26: REST APIs behind the MCP servers
// Imported from the generated OpenAPI with the adapters origin substituted; serviceUrl = <adapters>/<server>.
// Re-import on every provision is idempotent (format/value are write-only: listed in what-if-known-noise.md).
@batchSize(1)
resource restApis 'Microsoft.ApiManagement/service/apis@2024-05-01' = [
  for s in servers: {
    parent: apim
    name: '${s.name}-rest'
    properties: {
      displayName: '${s.name} REST (tools of the MCP server ${s.name})'
      path: '${s.name}-rest'
      protocols: [
        'https'
      ]
      subscriptionRequired: false
      serviceUrl: '${adaptersUrl}/${s.name}'
      format: 'openapi+json'
      value: replace(openApiText[s.name], openApiPlaceholder, adaptersUrl)
    }
  }
]

// ================================================================ row 26: MCP servers (API type mcp, preview API version)
// DEV-113 (the final deployment RC redeploy: 19 of 21 tools lost): the MCP server API contract CARRIES its tool set. A GET of
// `apis/<server>` (2024-06-01-preview, 2025-03-01-preview and 2025-09-01-preview alike, read live on `demo` at an earlier revision) returns
// `properties.mcpTools` = [{name, description, operationId}], the same list as the `apis/<server>/tools` child collection, which
// is a view of it. The API PUT replaces the whole contract, so the former body (no `mcpTools`) EMPTIED the tool set of every
// server on every provision, and the former child `tools` loop then re-created the tools one at a time: a window with tools
// missing on every provision, and a stranded estate when one tool write failed. The body now declares the complete tool set, so
// each server PUT is ONE request that sets the server and all its tools: it either succeeds with the full set or is refused
// and leaves the live server (with its previous tool set) as it was. `mcpTools` is not in the published ARM reference of
// apis@2025-09-01-preview (Learn lists `mcpProperties` only; the Azure-Samples AI-Gateway Bicep patterns use `mcpTools` on
// apis@2024-06-01-preview), hence the BCP037 suppression (deviation DEV-113, to be recorded by the architect: ADR handoff).
@batchSize(1)
resource mcpApis 'Microsoft.ApiManagement/service/apis@2025-09-01-preview' = [
  for (s, i) in servers: {
    parent: apim
    name: s.name
    properties: {
      type: 'mcp'
      path: s.name
      displayName: s.name
      description: 'MCP server ${s.name} of agent tf-${s.agent}; tools are the operations of ${s.name}-rest. Kill switch tf-ks-${s.agent}.'
      protocols: [
        'https'
      ]
      subscriptionRequired: false
      #disable-next-line BCP037
      mcpTools: mcpToolsByServer[i]
    }
    dependsOn: [
      restApis
    ]
  }
]

// DEV-114: `mcpTools` above is the ONLY writer of the tools. There is deliberately NO
// `Microsoft.ApiManagement/service/apis/tools` resource in this template. Live evidence (`demo`, deployment
// demo-1795596006): the server PUT creates every tool it does not have under a resource name the RP GENERATES
// (e.g. `6b06a0fc463461109c573e80`, displayName = tool name) and leaves an existing tool whose name = displayName = the
// mcpTools name untouched (extraction's get_layout_result / get_presentation_documents: kept, PUT 200, not regenerated).
// The former `tools` child loop then PUT `tools/<tool name>`, found no entity of that resource name and created a SECOND
// one (201 Created x19): two entities per new tool. A tools-only design is not possible either: a server PUT without
// `mcpTools` empties the tool set (DEV-113). One writer = one request per server that sets the complete set.
// Consequences: a tool's resource name may be generated, so every reader keys on `properties.displayName` (the MCP tool
// name) and `operationId`: postprovision step 0b (scripts/hooks/lib/ApimMcpTools.ps1, duplicates fail) and the one-time
// clean-up of the earlier-revision twins (scripts/hooks/lib/Remove-DemoMcpDuplicateTools.ps1). The what-if shows the tools only
// as `mcpTools` elements of the 8 MCP APIs (Create / Delete / Modify = a real tool change; what-if-known-noise.md).

// ================================================================ row 26: policies (bootstrap or generated; see the module)
module mcpPolicies 'apim-mcp-policies.bicep' = {
  name: 'apim-mcp-policies'
  params: {
    apimName: apim.name
    armed: killSwitchReady
  }
  dependsOn: [
    namedValues
    mcpApis
  ]
}

// ================================================================ outputs
output name string = apim.name
output resourceId string = apim.id
output gatewayUrl string = apim.properties.gatewayUrl
@description('Map server -> MCP endpoint (<gateway>/<server>/mcp), target of the Foundry project connections.')
output mcpEndpoints object = toObject(servers, s => s.name, s => '${apim.properties.gatewayUrl}/${s.name}/mcp')
@description('bootstrap (fail-closed) or generated; the postprovision hook arms the policies when bootstrap.')
output policyMode string = mcpPolicies.outputs.mode
output toolCount int = length(toolListChecked)
