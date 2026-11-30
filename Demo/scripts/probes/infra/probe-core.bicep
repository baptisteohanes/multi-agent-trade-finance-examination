// CS22 phase-0 probe infrastructure (revised for the private-network shape decided at an earlier revision). TEMPORARY: lives only in rg-cs22probe-sdc.
// It proves the links in their FINAL shape under inherited management-group policy that forces public network access off on Storage, Key Vault and SQL:
//   one VNet with three subnets (Container Apps environment, Flex Function integration: both delegated to Microsoft.App/environments; private endpoints),
//   five private endpoints with five linked private DNS zones (Storage blob, queue, table = Functions host storage; Key Vault; SQL),
//   a workload-profiles (Consumption) Container Apps environment in the VNet with an echo app (external ingress, Easy Auth) and the `ops-runner` Container Apps Job
//   (the only data-plane path to SQL, Key Vault and Blob: the operator machine cannot reach private data planes),
//   a Flex Consumption Function app integrated with the VNet, a Durable Task Scheduler on the Consumption SKU, Foundry AIServices (public, Entra only), ACR, ACS Email,
//   Azure SQL serverless (Entra-only, administrator = the ops-runner identity), Key Vault with an EC P-256 signing key and a storage container with an UNLOCKED immutability policy.
// Key Vault keys and storage containers are created through ARM (control plane), not through data-plane calls.
// APIM Developer is a separate template (main-apim.bicep) so the slow instance deploys in parallel; it stays NON-injected and calls the echo app on its public ingress.
// Role assignments are NOT made here (the provisioning script assigns them by name and records each ID), with ONE exception: AcrPull for the ops-runner identity.
targetScope = 'resourceGroup'

param location string
@description('All resource names (computed by the scripts from the deterministic suffix).')
param names object
param tenantId string
@description('Client ID of the tf-platform-demo probe app: Easy Auth on the echo Container App.')
param platformClientId string
@description('Audiences accepted by Easy Auth on the echo Container App (client ID and identifier URI).')
param platformAudiences array
param modelName string = 'gpt-5.1'
param modelVersion string = '2025-11-13'
@description('Global Standard capacity in thousands of tokens per minute (probe size; final estate is sized by plan condition C8).')
param modelCapacity int = 50
@description('Explicit default-outbound-access setting of the two delegated subnets (PR-11 proves whether egress works with it).')
param defaultOutboundAccess bool = true
@description('Attach a NAT gateway (about USD 36 per month) to the delegated subnets: the fallback variant when PR-11 shows that egress needs it.')
param natGateway bool = false
param tags object = {}

// ---------------------------------------------------------------- identities
resource verifier 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.verifierUami
  location: location
  tags: tags
}

// The ops-runner job identity: Entra administrator of the SQL server and the data-plane caller for Key Vault and Blob checks run from inside the VNet.
resource opsIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: names.opsUami
  location: location
  tags: tags
}

// ---------------------------------------------------------------- network
resource natIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = if (natGateway) {
  name: names.natPip
  location: location
  tags: tags
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}

resource nat 'Microsoft.Network/natGateways@2024-05-01' = if (natGateway) {
  name: names.nat
  location: location
  tags: tags
  sku: { name: 'Standard' }
  properties: { idleTimeoutInMinutes: 10, publicIpAddresses: [ { id: natIp.id } ] }
}

var delegation = [ { name: 'Microsoft.App.environments', properties: { serviceName: 'Microsoft.App/environments' } } ]
var natRef = natGateway ? { natGateway: { id: resourceId('Microsoft.Network/natGateways', names.nat) } } : {}

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: names.vnet
  location: location
  tags: tags
  dependsOn: [ nat ]
  properties: {
    addressSpace: { addressPrefixes: [ '10.60.0.0/24' ] }
    subnets: [
      {
        name: names.snetCae
        properties: union({ addressPrefix: '10.60.0.0/27', delegations: delegation, defaultOutboundAccess: defaultOutboundAccess }, natRef)
      }
      {
        name: names.snetFlex
        properties: union({ addressPrefix: '10.60.0.32/27', delegations: delegation, defaultOutboundAccess: defaultOutboundAccess }, natRef)
      }
      {
        name: names.snetPe
        properties: { addressPrefix: '10.60.0.64/27', privateEndpointNetworkPolicies: 'Disabled', defaultOutboundAccess: false }
      }
    ]
  }
}

var snetCaeId = '${vnet.id}/subnets/${names.snetCae}'
var snetFlexId = '${vnet.id}/subnets/${names.snetFlex}'
var snetPeId = '${vnet.id}/subnets/${names.snetPe}'

resource zBlob 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: 'privatelink.blob.${environment().suffixes.storage}'
  location: 'global'
  tags: tags
}
resource zQueue 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: 'privatelink.queue.${environment().suffixes.storage}'
  location: 'global'
  tags: tags
}
resource zTable 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: 'privatelink.table.${environment().suffixes.storage}'
  location: 'global'
  tags: tags
}
#disable-next-line no-hardcoded-env-urls
resource zVault 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: 'privatelink.vaultcore.azure.net'
  location: 'global'
  tags: tags
}
resource zSql 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: 'privatelink${environment().suffixes.sqlServerHostname}'
  location: 'global'
  tags: tags
}

resource linkBlob 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: zBlob
  name: 'link-blob'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}
resource linkQueue 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: zQueue
  name: 'link-queue'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}
resource linkTable 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: zTable
  name: 'link-table'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}
resource linkVault 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: zVault
  name: 'link-vault'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}
resource linkSql 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: zSql
  name: 'link-sql'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}

// ---------------------------------------------------------------- storage (Functions host storage + deployment container + the evidence container with the unlocked retention policy)
resource stFunc 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: names.stFunc
  location: location
  tags: tags
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    allowSharedKeyAccess: false
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    defaultToOAuthAuthentication: true
    publicNetworkAccess: 'Disabled'
    networkAcls: { defaultAction: 'Deny', bypass: 'AzureServices' }
  }
}

resource stFuncBlob 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: stFunc
  name: 'default'
}

resource deployContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: stFuncBlob
  name: 'deploy'
}

resource evidence 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: stFuncBlob
  name: 'evidence'
}

// Time-based retention, deliberately left UNLOCKED (state stays "Unlocked"): PR-08 proves whether deleting the resource group still works.
// The blob is uploaded by the ops-runner job through the private endpoint (the operator machine cannot reach Blob).
resource evidencePolicy 'Microsoft.Storage/storageAccounts/blobServices/containers/immutabilityPolicies@2023-05-01' = {
  parent: evidence
  name: 'default'
  properties: {
    immutabilityPeriodSinceCreationInDays: 1
    allowProtectedAppendWrites: false
  }
}

// ---------------------------------------------------------------- Key Vault and the approval-signing key (EC P-256, software-protected), private only
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: names.kv
  location: location
  tags: tags
  properties: {
    tenantId: tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Disabled'
    networkAcls: { defaultAction: 'Deny', bypass: 'None' }
  }
}

// Created through ARM (control plane): works while the vault data plane is private.
resource signingKey 'Microsoft.KeyVault/vaults/keys@2023-07-01' = {
  parent: kv
  name: names.keyName
  properties: {
    kty: 'EC'
    curveName: 'P-256'
    keyOps: [ 'sign', 'verify' ]
    attributes: { enabled: true }
  }
}

// ---------------------------------------------------------------- Azure SQL serverless, Entra-only, private only. The ops-runner identity is the Entra administrator;
// users for the other identities are created by the job with CREATE USER ... WITH SID = ..., TYPE = E (no Graph lookup, no Directory Readers role).
resource sql 'Microsoft.Sql/servers@2023-08-01' = {
  name: names.sql
  location: location
  tags: tags
  properties: {
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Disabled'
    administrators: {
      administratorType: 'ActiveDirectory'
      principalType: 'Application'
      login: names.opsUami
      sid: opsIdentity.properties.principalId
      tenantId: tenantId
      azureADOnlyAuthentication: true
    }
  }
}

resource sqlDb 'Microsoft.Sql/servers/databases@2023-08-01' = {
  parent: sql
  name: names.db
  location: location
  tags: tags
  sku: { name: 'GP_S_Gen5', tier: 'GeneralPurpose', family: 'Gen5', capacity: 2 }
  properties: {
    autoPauseDelay: 60
    minCapacity: json('0.5')
    maxSizeBytes: 10737418240
    requestedBackupStorageRedundancy: 'Local'
    zoneRedundant: false
  }
}

// ---------------------------------------------------------------- private endpoints (five) with DNS zone groups
var peDefs = [
  { key: 'blob', target: stFunc.id, group: 'blob', zoneId: zBlob.id }
  { key: 'queue', target: stFunc.id, group: 'queue', zoneId: zQueue.id }
  { key: 'table', target: stFunc.id, group: 'table', zoneId: zTable.id }
  { key: 'kv', target: kv.id, group: 'vault', zoneId: zVault.id }
  { key: 'sql', target: sql.id, group: 'sqlServer', zoneId: zSql.id }
]

resource pes 'Microsoft.Network/privateEndpoints@2024-05-01' = [for d in peDefs: {
  name: 'pe-${d.key}-${names.suffix}'
  location: location
  tags: tags
  properties: {
    subnet: { id: snetPeId }
    privateLinkServiceConnections: [ { name: 'plsc-${d.key}', properties: { privateLinkServiceId: d.target, groupIds: [ d.group ] } } ]
  }
}]

resource peDns 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = [for (d, i) in peDefs: {
  parent: pes[i]
  name: 'default'
  properties: { privateDnsZoneConfigs: [ { name: d.group, properties: { privateDnsZoneId: d.zoneId } } ] }
}]

// ---------------------------------------------------------------- Foundry (AIServices account, two projects, one Global Standard deployment). Stays public with Entra only;
// PR-11 records the effective publicNetworkAccess (policy AzTB 16 may force it private: that is a stop for user input).
resource ai 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: names.ai
  location: location
  tags: tags
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: names.ai
    publicNetworkAccess: 'Enabled'
    disableLocalAuth: true
    allowProjectManagement: true
  }
}

resource projA 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: ai
  name: names.projA
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: 'Probe project A (agent allowed)'
    description: 'CS22 phase-0 probe: project whose managed identity is on the APIM allow-list.'
  }
}

resource projB 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: ai
  name: names.projB
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: 'Probe project B (agent not allow-listed)'
    description: 'CS22 phase-0 probe: project whose identity holds the Tools role but is NOT on the APIM allow-list.'
  }
  dependsOn: [ projA ]
}

resource modelDeployment 'Microsoft.CognitiveServices/accounts/deployments@2025-06-01' = {
  parent: ai
  name: names.deployment
  sku: { name: 'GlobalStandard', capacity: modelCapacity }
  properties: {
    model: { format: 'OpenAI', name: modelName, version: modelVersion }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  dependsOn: [ projB ]
}

// ---------------------------------------------------------------- ACR, Log Analytics, Container Apps environment (workload profiles, Consumption, in the VNet)
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: names.acr
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false, publicNetworkAccess: 'Enabled' }
}

// AcrPull for the ops-runner identity (the only role assignment made in Bicep; it disappears with the resource group).
resource opsAcrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: acr
  name: guid(acr.id, opsIdentity.id, '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
    principalId: opsIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// Console output of the ops-runner job is read back from here (the operator cannot reach the VNet). Capped at 1 GB per day.
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: names.law
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: 1 }
  }
}

resource cae 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: names.cae
  location: location
  tags: tags
  properties: {
    vnetConfiguration: { infrastructureSubnetId: snetCaeId, internal: false }
    workloadProfiles: [ { name: 'Consumption', workloadProfileType: 'Consumption' } ]
    appLogsConfiguration: {
      destination: 'azure-monitor'          // no shared key: the console logs reach the workspace through the diagnostic setting below, as in the demo estate
    }
  }
}

resource caeDiag 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'diag-to-law'
  scope: cae
  properties: {
    workspaceId: law.id
    logAnalyticsDestinationType: 'Dedicated'        // the ContainerAppConsoleLogs table (the probe reader accepts it and the older _CL name)
    logs: [ { categoryGroup: 'allLogs', enabled: true } ]
  }
}

// Placeholder image first (azd "exists or latest" pattern); the script builds the real image into ACR, grants AcrPull to the app identity and updates it.
resource echoApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: names.ca
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {
    managedEnvironmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 80, transport: 'auto', allowInsecure: false }
    }
    template: {
      containers: [
        {
          name: 'echo'
          image: 'mcr.microsoft.com/k8se/quickstart:latest'
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'SQL_SERVER_FQDN', value: '${names.sql}${environment().suffixes.sqlServerHostname}' }
            { name: 'SQL_DATABASE', value: names.db }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

// Easy Auth (review condition pattern): unauthenticated requests are refused at the platform edge; role checks happen in code.
resource echoAuth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = {
  parent: echoApp
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: { unauthenticatedClientAction: 'Return401' }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          openIdIssuer: '${environment().authentication.loginEndpoint}${tenantId}/v2.0'
          clientId: platformClientId
        }
        validation: { allowedAudiences: platformAudiences }
      }
    }
  }
}

// The in-VNet ops-runner (manual trigger, no inbound path). The container image and mode are set per execution by the scripts (Invoke-OpsRunner); the placeholder never runs probes.
resource opsJob 'Microsoft.App/jobs@2024-03-01' = {
  name: names.job
  location: location
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${opsIdentity.id}': {} } }
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 1800
      replicaRetryLimit: 0
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: [ { server: acr.properties.loginServer, identity: opsIdentity.id } ]
    }
    template: {
      containers: [
        {
          name: 'ops'
          image: 'mcr.microsoft.com/k8se/quickstart-jobs:latest'
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'OPS_CLIENT_ID', value: opsIdentity.properties.clientId }
            { name: 'SQL_SERVER_FQDN', value: '${names.sql}${environment().suffixes.sqlServerHostname}' }
            { name: 'SQL_DATABASE', value: names.db }
            { name: 'KV_URI', value: kv.properties.vaultUri }
            { name: 'KEY_NAME', value: names.keyName }
            { name: 'BLOB_ACCOUNT', value: names.stFunc }
          ]
        }
      ]
    }
  }
  dependsOn: [ opsAcrPull ]
}

// ---------------------------------------------------------------- ACS Email (Azure-managed domain)
resource emailSvc 'Microsoft.Communication/emailServices@2023-04-01' = {
  name: names.email
  location: 'global'
  tags: tags
  properties: { dataLocation: 'Europe' }
}

resource emailDomain 'Microsoft.Communication/emailServices/domains@2023-04-01' = {
  parent: emailSvc
  name: 'AzureManagedDomain'
  location: 'global'
  properties: { domainManagement: 'AzureManaged', userEngagementTracking: 'Disabled' }
}

resource acs 'Microsoft.Communication/communicationServices@2023-04-01' = {
  name: names.acs
  location: 'global'
  tags: tags
  properties: { dataLocation: 'Europe', linkedDomains: [ emailDomain.id ] }
}

// ---------------------------------------------------------------- Durable Task Scheduler (Consumption SKU) and the VNet-integrated Flex Consumption Function app
resource dts 'Microsoft.DurableTask/schedulers@2025-11-01' = {
  name: names.dts
  location: location
  tags: tags
  properties: {
    ipAllowlist: [ '0.0.0.0/0' ]
    sku: { name: 'Consumption' }
  }
}

resource taskHub 'Microsoft.DurableTask/schedulers/taskHubs@2025-11-01' = {
  parent: dts
  name: names.hub
  properties: {}
}

resource plan 'Microsoft.Web/serverfarms@2024-04-01' = {
  name: names.plan
  location: location
  tags: tags
  kind: 'functionapp'
  sku: { name: 'FC1', tier: 'FlexConsumption' }
  properties: { reserved: true }
}

resource func 'Microsoft.Web/sites@2024-04-01' = {
  name: names.func
  location: location
  tags: tags
  kind: 'functionapp,linux'
  identity: {
    type: 'SystemAssigned, UserAssigned'
    userAssignedIdentities: { '${verifier.id}': {} }
  }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    virtualNetworkSubnetId: snetFlexId
    // Easy Auth plus in-code validation in the final estate; the probe keeps the function key. Public so the operator can deploy (One Deploy) and call the probe routes.
    publicNetworkAccess: 'Enabled'
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${stFunc.properties.primaryEndpoints.blob}deploy'
          authentication: { type: 'SystemAssignedIdentity' }
        }
      }
      scaleAndConcurrency: { alwaysReady: [], maximumInstanceCount: 4, instanceMemoryMB: 2048 }
      runtime: { name: 'python', version: '3.12' }
    }
    siteConfig: {
      appSettings: [
        { name: 'AzureWebJobsStorage__accountName', value: stFunc.name }
        { name: 'DURABLE_TASK_SCHEDULER_CONNECTION_STRING', value: 'Endpoint=${dts.properties.endpoint};Authentication=ManagedIdentity' }
        { name: 'TASKHUB_NAME', value: names.hub }
        { name: 'PROBE_AI_ENDPOINT', value: 'https://${names.ai}.cognitiveservices.azure.com' }
        { name: 'PROBE_PROJECT_A_ENDPOINT', value: 'https://${names.ai}.services.ai.azure.com/api/projects/${names.projA}' }
        { name: 'PROBE_PROJECT_B_ENDPOINT', value: 'https://${names.ai}.services.ai.azure.com/api/projects/${names.projB}' }
        { name: 'PROBE_KV_URI', value: kv.properties.vaultUri }
        { name: 'PROBE_KEY_NAME', value: names.keyName }
        { name: 'PROBE_VERIFIER_CLIENT_ID', value: verifier.properties.clientId }
        { name: 'PROBE_ACS_ENDPOINT', value: 'https://${acs.properties.hostName}' }
        { name: 'PROBE_ACS_SENDER', value: 'DoNotReply@${emailDomain.properties.mailFromSenderDomain}' }
        { name: 'PROBE_APIM_GATEWAY', value: 'https://${names.apim}.azure-api.net' }
        { name: 'PROBE_ECHO_URL', value: 'https://${echoApp.properties.configuration.ingress.fqdn}' }
        { name: 'PROBE_SQL_FQDN', value: '${names.sql}${environment().suffixes.sqlServerHostname}' }
        { name: 'PROBE_SQL_DATABASE', value: names.db }
      ]
    }
  }
  // The host starts as soon as roles propagate; its storage and DNS must already resolve privately.
  dependsOn: [ pes, peDns, linkBlob, linkQueue, linkTable, linkVault, linkSql, evidencePolicy, deployContainer ]
}

// ---------------------------------------------------------------- outputs (no secrets). The scripts rebuild state from resource reads (Sync-ProbeState), so a failed child operation never empties it.
output vnetId string = vnet.id
output opsJobName string = opsJob.name
output opsClientId string = opsIdentity.properties.clientId
output caeDefaultDomain string = cae.properties.defaultDomain
output echoFqdn string = echoApp.properties.configuration.ingress.fqdn
output funcHost string = func.properties.defaultHostName
output funcPrincipalId string = func.identity.principalId
output kvUri string = kv.properties.vaultUri
