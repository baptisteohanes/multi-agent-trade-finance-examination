// ops-runner Container Apps Job (resource-table row 33; interfaces §20.1; ADR-006).
// Manual trigger only, parallelism 1, completions 1, replica timeout 1800 s, no retry, 1 vCPU / 2 GiB, no ingress,
// user-assigned id-ops-runner-<env> (SQL Entra administrator; Blob Data Contributor on scenario-packs and layout; AcrPull).
// The image is a placeholder until the postprovision hook builds `ops-runner` with `az acr build` and updates the job
// to the digest; OPS_RUNNER_EXISTS = true then keeps that image on every later provision.
// Console output reaches Log Analytics through the environment's diagnostic setting (table ContainerAppConsoleLogs).
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (opsJob) with the D16 lesson (AZURE_CLIENT_ID in the
// template env, which Invoke-OpsRunner repeats in every execution override), see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

param environmentName string
param location string
param tags object
param environmentResourceId string
param identityResourceId string
param identityClientId string
param acrLoginServer string

@description('Static, non-secret environment of interfaces §20.1.')
param sqlServerFqdn string
param sqlDatabaseName string
param storageAccountName string
param appInsightsConnectionString string

@description('Set by the postprovision hook once the ops-runner image exists in ACR.')
param exists bool

param enableTelemetry bool = false

var jobName = 'job-ops-runner-${environmentName}'
var placeholderImage = 'mcr.microsoft.com/k8se/quickstart-jobs:latest'

resource existingJob 'Microsoft.App/jobs@2025-07-01' existing = if (exists) {
  name: jobName
}

var image = exists ? existingJob!.properties.template.containers[0].image : placeholderImage

module job 'br/public:avm/res/app/job:0.7.2' = {
  name: 'ops-runner-job'
  params: {
    name: jobName
    location: location
    tags: tags
    environmentResourceId: environmentResourceId
    workloadProfileName: 'Consumption'
    triggerType: 'Manual'
    manualTriggerConfig: {
      parallelism: 1
      replicaCompletionCount: 1
    }
    replicaTimeout: 1800
    replicaRetryLimit: 0
    managedIdentities: {
      userAssignedResourceIds: [
        identityResourceId
      ]
    }
    registries: [
      {
        server: acrLoginServer
        identity: identityResourceId
      }
    ]
    containers: [
      {
        name: 'ops-runner'
        image: image
        resources: {
          cpu: '1'
          memory: '2Gi'
        }
        env: [
          {
            name: 'AZURE_CLIENT_ID'
            value: identityClientId
          }
          {
            name: 'TF_SQL_SERVER'
            value: sqlServerFqdn
          }
          {
            name: 'TF_SQL_DATABASE'
            value: sqlDatabaseName
          }
          {
            name: 'TF_STORAGE_ACCOUNT'
            value: storageAccountName
          }
          {
            name: 'APPLICATIONINSIGHTS_CONNECTION_STRING'
            value: appInsightsConnectionString
          }
        ]
      }
    ]
    enableTelemetry: enableTelemetry
  }
}

output name string = job.outputs.name
output resourceId string = job.outputs.resourceId
