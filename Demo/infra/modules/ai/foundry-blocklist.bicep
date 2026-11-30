// Foundry guardrails, part 1 of 2 (resource-table row 24): the custom blocklist `bl-tipping-off` (raw: portfolio gap).
// Called by foundry.bicep as `foundry-blocklist`. Its OUTPUT `name` is the input of `foundry-rai` (foundry-rai.bicep) so
// that the RAI policies that reference the blocklist are created after it AND are not validated by ARM preflight before
// it exists (DEV-049, an earlier revision shape (a)). The blocklist items stay in the postprovision hook (DEV-012).
// Resource name, API version and properties are unchanged from the former inline declaration in foundry.bicep.
targetScope = 'resourceGroup'

@description('Foundry (AIServices) account name; the account is created by the caller (foundry-aif) before this module.')
param accountName string

// Guardrail JSON from the agent deployment pack (hash in ../../DESIGN-NOTES.md): only `properties.description` is read here.
var blocklistSource = loadJsonContent('guardrails/bl-tipping-off.json')

resource ai 'Microsoft.CognitiveServices/accounts@2025-06-01' existing = {
  name: accountName
}

resource blocklist 'Microsoft.CognitiveServices/accounts/raiBlocklists@2025-06-01' = {
  parent: ai
  name: 'bl-tipping-off'
  properties: {
    description: blocklistSource.properties.description
  }
}

@description('Blocklist name, read by the caller as a deployment OUTPUT (runtime value) and passed to foundry-rai.')
output name string = blocklist.name
