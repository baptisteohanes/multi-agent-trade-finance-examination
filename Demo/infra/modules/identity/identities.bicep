// user-assigned identities (resource-table row 4; interfaces §12.1).
// One identity per compute app, API Management and the ops-runner job (11), created before every app so that Easy Auth
// allowedApplications, ACR pull, SQL users by SID and Key Vault roles can reference them on the first deployment.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object

@description('Service keys; each becomes id-<service>-<env>.')
param services string[]

param enableTelemetry bool = false

module identity 'br/public:avm/res/managed-identity/user-assigned-identity:0.6.0' = [
  for s in services: {
    name: 'identities-id-${s}'
    params: {
      name: 'id-${s}-${environmentName}'
      location: location
      tags: tags
      enableTelemetry: enableTelemetry
    }
  }
]

@description('One entry per service: key, name, resourceId, clientId, principalId.')
output list array = [
  for (s, i) in services: {
    key: s
    name: identity[i].outputs.name
    resourceId: identity[i].outputs.resourceId
    clientId: identity[i].outputs.clientId
    principalId: identity[i].outputs.principalId
  }
]
