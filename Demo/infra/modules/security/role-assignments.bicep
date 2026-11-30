// Resource-scoped role assignments (resource-table row 30 and §4; interfaces §12.2).
// One AVM pattern module per assignment, all from a single list built in resources.bicep, so the full matrix is
// reviewable in one place (listing). Built-in roles by role definition ID, custom roles by the ID that
// role-definitions.bicep outputs; never by display name. No subscription or resource-group scope assignment.
// Not here: tf-killswitch-writer (postprovision hook after the create-if-absent of each tf-ks-* named value),
// Entra app-role assignments (hooks) and SQL contained users (ops-runner job).
targetScope = 'resourceGroup'

@description('Assignments: { key, scope (resource ID), roleDefinitionId (GUID or full ID), principalId, principalType, description }.')
param assignments array

param enableTelemetry bool = false

module assignment 'br/public:avm/ptn/authorization/resource-role-assignment:0.1.2' = [
  for a in assignments: {
    name: 'role-assignments-${uniqueString(a.scope, a.principalId, a.roleDefinitionId)}'
    params: {
      resourceId: a.scope
      roleDefinitionId: a.roleDefinitionId
      principalId: a.principalId
      principalType: a.principalType
      description: a.description
      enableTelemetry: enableTelemetry
    }
  }
]

@description('Listing: key, scope and role of each assignment.')
output listing array = [
  for (a, i) in assignments: {
    key: a.key
    scope: a.scope
    roleDefinitionId: a.roleDefinitionId
    principalId: a.principalId
    assignment: assignment[i].outputs.name
  }
]
