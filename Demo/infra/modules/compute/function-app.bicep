// workflow Function app on Flex Consumption (resource-table rows 13, 14, 16; interfaces §5, §14).
// * Flex FC1, Linux, Python 3.12, 2048 MB, always-ready 0, maximumInstanceCount 4.
// * VNet integration: virtualNetworkSubnetId = snet-func and no other routing setting (as the PR-11 probe).
// * publicNetworkAccess Enabled (the workbench and sim-screening call its API) behind built-in authentication with
//   allowedApplications (mandatory) and in-code validation; HTTP triggers are anonymous; no function, system or master
//   key is a credential.
// * Host storage: identity-based (`AzureWebJobsStorage__*`, user-assigned id-workflow) against the one private account;
//   deployment storage = container app-package-workflow with the same identity. The containers and their
//   container-scoped roles exist before this module runs (G0 Q7).
// * Code: `azd deploy`, fallback `az functionapp deployment source config-zip`; never `az functionapp deploy` (D24).
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (plan, func), see ../../DESIGN-NOTES.md. Changes against the probe:
// user-assigned identity only, built-in auth, final app settings.
// * Template size (review M8): the site, its authsettingsV2 config and its diagnostic setting are plain
//   resources, no longer the AVM module br/public:avm/res/web/site:0.24.0 (about 678 KB of compiled template for one
//   site, which left 18 KB under the 4 MiB ARM template limit). Every property the AVM module sent for our inputs,
//   including its defaults (clientAffinityProxyEnabled true, clientCertMode Optional, redundancyMode None, ...), is
//   written out below with the same API versions (sites and config 2025-03-01, diagnosticSettings 2021-05-01-preview),
//   so the deployed resource is unchanged. The plan stays on AVM (serverfarm, about 30 KB). Portfolio note: AVM module
//   replaced by a local resource for size only, not for a missing feature.
targetScope = 'resourceGroup'

@description('Function app name func-cs22demo-wf-<env>-<tok> (computed in resources.bicep, which also derives TF_URL_WORKFLOW from it).')
param name string

param environmentName string
param location string
param tags object
param subnetFuncId string
param workspaceResourceId string
param identityResourceId string
param identityClientId string
param storageAccountName string
param storageBlobEndpoint string

@description('Flex maximum instance count (K2).')
param maximumInstanceCount int

@description('Flex always-ready instances for the http group (K2: 0).')
param alwaysReady int

@description('App settings (name/value, no secrets) besides the host-storage and runtime settings set here.')
param appSettings array

@description('Built-in authentication: { tenantId, clientId, allowedAudiences, allowedApplications }.')
param auth object

param enableTelemetry bool = false

module plan 'br/public:avm/res/web/serverfarm:0.7.1' = {
  name: 'function-app-asp'
  params: {
    name: 'asp-cs22demo-flex-${environmentName}'
    location: location
    tags: tags
    skuName: 'FC1'
    kind: 'functionapp'
    reserved: true
    zoneRedundant: false
    enableTelemetry: enableTelemetry
  }
}

var hostSettings = [
  {
    name: 'AzureWebJobsStorage__accountName'
    value: storageAccountName
  }
  {
    name: 'AzureWebJobsStorage__credential'
    value: 'managedidentity'
  }
  {
    name: 'AzureWebJobsStorage__clientId'
    value: identityClientId
  }
  {
    name: 'AZURE_CLIENT_ID'
    value: identityClientId
  }
]

// Same API version as the AVM module 0.24.0 used (no property drift on the next provision).
resource site 'Microsoft.Web/sites@2025-03-01' = {
  name: name
  location: location
  tags: tags
  kind: 'functionapp,linux'
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityResourceId}': {}
    }
  }
  properties: {
    serverFarmId: plan.outputs.resourceId
    httpsOnly: true
    clientAffinityEnabled: false
    // AVM 0.24.0 defaults, kept explicit so the PUT body is the one the module sent.
    clientAffinityProxyEnabled: true
    clientAffinityPartitioningEnabled: false
    storageAccountRequired: false
    clientCertEnabled: false
    clientCertMode: 'Optional'
    enabled: true
    hyperV: false
    redundancyMode: 'None'
    scmSiteAlsoStopped: false
    publicNetworkAccess: 'Enabled'
    // VNet integration: the subnet only, no other routing setting (PR-11 probe).
    virtualNetworkSubnetId: subnetFuncId
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${storageBlobEndpoint}app-package-workflow'
          authentication: {
            type: 'UserAssignedIdentity'
            userAssignedIdentityResourceId: identityResourceId
          }
        }
      }
      scaleAndConcurrency: {
        alwaysReady: alwaysReady > 0
          ? [
              {
                name: 'http'
                instanceCount: alwaysReady
              }
            ]
          : []
        maximumInstanceCount: maximumInstanceCount
        instanceMemoryMB: 2048
      }
      runtime: {
        name: 'python'
        version: '3.12'
      }
    }
    siteConfig: {
      minTlsVersion: '1.2'
      ftpsState: 'Disabled'
      http20Enabled: true
      appSettings: concat(hostSettings, appSettings)
    }
  }
}

// Built-in authentication (Easy Auth v2). Same body as the AVM `configs` entry (the module's config child merged nothing
// else into authsettingsV2).
resource authSettings 'Microsoft.Web/sites/config@2025-03-01' = {
  parent: site
  name: 'authsettingsV2'
  properties: {
    platform: {
      enabled: true
    }
    globalValidation: {
      requireAuthentication: true
      unauthenticatedClientAction: 'Return401'
      excludedPaths: [
        '/api/healthz'
      ]
    }
    httpSettings: {
      requireHttps: true
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          openIdIssuer: '${environment().authentication.loginEndpoint}${auth.tenantId}/v2.0'
          clientId: auth.clientId
        }
        validation: {
          allowedAudiences: auth.allowedAudiences
          defaultAuthorizationPolicy: {
            allowedApplications: auth.allowedApplications
          }
        }
      }
    }
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'diag-to-log'
  scope: site
  properties: {
    workspaceId: workspaceResourceId
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
    metrics: [
      {
        category: 'AllMetrics'
        enabled: true
      }
    ]
  }
}

output name string = site.name
output resourceId string = site.id
output defaultHostname string = site.properties.defaultHostName
output uri string = 'https://${site.properties.defaultHostName}'
output planName string = plan.outputs.name
