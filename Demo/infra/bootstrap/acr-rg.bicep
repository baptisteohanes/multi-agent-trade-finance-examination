// CS22 demo: ACR bootstrap, resource-group part (DEV-065). Called by acr-bootstrap.bicep only.
// Computes the token exactly as resources.bicep does (estateToken with this group's resourceGroup().id) and deploys the
// same registry module with the same parameters, so the registry is the one main.bicep declares (row 5).
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param enableTelemetry bool = false

import { estateToken } from '../modules/naming.bicep'

var token = estateToken(subscription().id, resourceGroup().id, environmentName)

module registry '../modules/registry/registry.bicep' = {
  name: 'acr-bootstrap-registry'
  params: {
    environmentName: environmentName
    location: location
    tags: tags
    token: token
    enableTelemetry: enableTelemetry
  }
}

output name string = registry.outputs.name
output loginServer string = registry.outputs.loginServer
