// MCP server policies (resource-table row 26; interfaces §8, §13; ADR-002, ADR-004).
// One policy per MCP server, loaded unmodified from the build output (Demo/src/agents/build/out/policies/), with
// quota-by-key kept (proven on Developer in the G0 re-run).
//
// Why a separate module with an `armed` switch (deviation DEV-118): every generated policy references the kill-switch
// named value {{tf-ks-<agent>}}. API Management refuses to save a policy that references a named value that does not
// exist, and the contract forbids declaring tf-ks-* in Bicep (they are created create-if-absent by the postprovision
// hook so that a provision never re-arms a stopped agent). So:
//   * armed = false (first provision of an environment, or while any tf-ks-* is missing): each MCP server gets a
//     fail-closed bootstrap policy (503, no backend call, no named-value reference).
//   * armed = true: each MCP server gets its generated policy.
// The postprovision hook creates the six tf-ks-* values, then deploys THIS file with armed=true (the same template azd
// deploys) and sets APIM_KILLSWITCH_READY=true, so later provisions keep the generated policies (no what-if change).
// DEV-039: the generated policies also reference tf-tools-audience-uri (App ID URI, v1 tokens). apim.bicep creates it with the
// other plain named values before this module runs, so arming this file alone needs one `azd provision` with apim.bicep first.
// review L2: the policy comment "Gap: API Management acceptance of agent tokens is unproven; phase-0 test (HLD 10.3)"
// is closed text now: Gate GS-02 proved API Management accepts the agent tokens (A18), and the generated policies carry the
// closed wording. The XML is loaded unmodified here on purpose (no replace(): the policy text must equal the build output
// that `build.py --check` pins).
targetScope = 'resourceGroup'

@description('Name of the existing API Management service.')
param apimName string

@description('true: apply the generated policies (all six tf-ks-* named values must exist). false: fail-closed bootstrap policy.')
param armed bool

// The eight MCP servers (interfaces §9). Order matters only for the index pairing below.
var servers = [
  'mcp-tf-extraction'
  'mcp-tf-examination'
  'mcp-tf-sharia'
  'mcp-tf-screening'
  'mcp-tf-screening-actions'
  'mcp-tf-release'
  'mcp-tf-release-actions'
  'mcp-tf-supervisor'
]

// Paths are relative to this file: Demo/infra/modules/apim -> Demo/src/agents/build/out (output contract).
var generatedPolicies = {
  'mcp-tf-extraction': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-extraction.policy.xml')
  'mcp-tf-examination': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-examination.policy.xml')
  'mcp-tf-sharia': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-sharia.policy.xml')
  'mcp-tf-screening': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-screening.policy.xml')
  'mcp-tf-screening-actions': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-screening-actions.policy.xml')
  'mcp-tf-release': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-release.policy.xml')
  'mcp-tf-release-actions': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-release-actions.policy.xml')
  'mcp-tf-supervisor': loadTextContent('../../../src/agents/build/out/policies/mcp-tf-supervisor.policy.xml')
}

// Fail closed: nothing is forwarded, so no token check is needed; references no named value.
var bootstrapPolicy = '<policies><inbound><base /><return-response><set-status code="503" reason="MCP server not armed" /></return-response></inbound><backend><base /></backend><outbound><base /></outbound><on-error><base /></on-error></policies>'

resource apim 'Microsoft.ApiManagement/service@2024-05-01' existing = {
  name: apimName
}

resource mcpApis 'Microsoft.ApiManagement/service/apis@2025-09-01-preview' existing = [
  for s in servers: {
    parent: apim
    name: s
  }
]

// Serial: parallel child writes on one APIM service can collide (409/412).
@batchSize(1)
resource policies 'Microsoft.ApiManagement/service/apis/policies@2025-09-01-preview' = [
  for (s, i) in servers: {
    parent: mcpApis[i]
    name: 'policy'
    properties: {
      format: 'rawxml'
      value: armed ? generatedPolicies[s] : bootstrapPolicy
    }
  }
]

@description('bootstrap (fail-closed 503) or generated (policies).')
output mode string = armed ? 'generated' : 'bootstrap'
