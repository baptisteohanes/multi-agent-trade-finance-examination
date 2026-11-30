// Shared, deterministic resource names (resource-table §1), imported by resources.bicep and by the modules that create
// the resources (an earlier run: what-if coverage).
//
// Why: a module parameter that holds another module's OUTPUT is a `reference()` at deployment time. On the first
// what-if (nothing deployed yet) ARM cannot evaluate it and skips the whole module (`NestedDeploymentShortCircuited`,
// aka.ms/WhatIfEvalStopped); on later what-ifs an output built from a runtime property (vaultUri, loginServer,
// fullyQualifiedDomainName, primaryEndpoints) is shown as a change of every property that uses it. Names, resource IDs
// and host names that only depend on the environment name and the token are computed here instead, by the caller and
// the module alike, so both always agree. Runtime values (identity client and principal IDs, the Container Apps
// environment default domain, the Application Insights connection string) cannot be computed and stay outputs.
//
// Pure functions only: no environment(), no reference(); callers pass the cloud suffixes they need.

@export()
@description('Resource group name rg-cs22demo-<env>-sdc (row 1). Shared by main.bicep and the ACR bootstrap (bootstrap/acr-bootstrap.bicep, DEV-065).')
func resourceGroupName(environmentName string) string => 'rg-cs22demo-${environmentName}-sdc'

@export()
@description('Per-estate token of the token-suffixed names. Call it with resourceGroup().id from a resource-group-scope file only, so resources.bicep and bootstrap/acr-rg.bicep compute the same registry name.')
func estateToken(subscriptionId string, resourceGroupId string, environmentName string) string =>
  take(uniqueString(subscriptionId, resourceGroupId, environmentName), 5)

@export()
@description('Demo tags of every resource and of the resource group (row 1). `azd-env-name` lets azd find the group.')
func estateTags(environmentName string) object => {
  workload: 'cs22-demo'
  data: 'synthetic-only'
  teardown: 'azd-down'
  'azd-env-name': environmentName
}

@export()
@description('tenant governance tags (project decision): resource-group level ONLY, the tenant policy makes the resources inherit them. Single source: ../mcaps-tags.json (also read by the probe script). Put them LAST in union() so no other tag can override them (Demo/infra/tests/Test-ResourceGroupTags.ps1).')
var mcapsResourceGroupTags = loadJsonContent('../mcaps-tags.json')

@export()
@description('Subnet names of vnet-cs22demo-<env> (rows N3, N4, N6).')
var subnetNames = {
  cae: 'snet-cae'
  func: 'snet-func'
  pe: 'snet-pe'
}

@export()
@description('VNet name (row N1).')
func vnetName(environmentName string) string => 'vnet-cs22demo-${environmentName}'

@export()
@description('NSG name for a subnet key cae, func or pe (row N2).')
func nsgName(environmentName string, key string) string => 'nsg-${key}-${environmentName}'

@export()
@description('Contingency NAT gateway name (row N5).')
func natGatewayName(environmentName string) string => 'ng-cs22demo-${environmentName}'

@export()
@description('Private DNS zones by key (rows N7z to N11z; N12 zones only with the Foundry private endpoint). Suffixes: environment().suffixes.storage and .sqlServerHostname.')
func privateDnsZones(storageSuffix string, sqlServerHostnameSuffix string, foundryPrivateEndpoint bool) object[] =>
  concat(
    [
      {
        key: 'blob'
        zone: 'privatelink.blob.${storageSuffix}'
      }
      {
        key: 'queue'
        zone: 'privatelink.queue.${storageSuffix}'
      }
      {
        key: 'table'
        zone: 'privatelink.table.${storageSuffix}'
      }
      {
        key: 'vault'
        #disable-next-line no-hardcoded-env-urls // the private-link zone of Key Vault is vaultcore, not the vault DNS suffix
        zone: 'privatelink.vaultcore.azure.net'
      }
      {
        key: 'sql'
        zone: 'privatelink${sqlServerHostnameSuffix}'
      }
    ],
    foundryPrivateEndpoint
      ? [
          {
            key: 'cognitiveservices'
            #disable-next-line no-hardcoded-env-urls // no environment() suffix exists for these private-link zones
            zone: 'privatelink.cognitiveservices.azure.com'
          }
          {
            key: 'openai'
            #disable-next-line no-hardcoded-env-urls
            zone: 'privatelink.openai.azure.com'
          }
          {
            key: 'aiservices'
            #disable-next-line no-hardcoded-env-urls
            zone: 'privatelink.services.ai.azure.com'
          }
        ]
      : []
  )

@export()
@description('Log Analytics workspace name (row 2).')
func workspaceName(environmentName string, token string) string => 'log-cs22demo-${environmentName}-${token}'

@export()
@description('Container registry name (row 5): alphanumeric, lower case.')
func registryName(environmentName string, token string) string => toLower('crcs22demo${replace(environmentName, '-', '')}${token}')

@export()
@description('Storage account name (row 10).')
func storageAccountName(environmentName string, token string) string => 'stcs22demo${replace(environmentName, '-', '')}${token}'

@export()
@description('Key Vault name (row 19): hyphenated when it fits in 24 characters, else the compact form (deviation DEV-101).')
func keyVaultName(environmentName string, token string) string =>
  length('kv-cs22demo-${environmentName}-${token}') <= 24
    ? 'kv-cs22demo-${environmentName}-${token}'
    : take('kvcs22demo${replace(environmentName, '-', '')}${token}', 24)

@export()
@description('SQL logical server name (row 17).')
func sqlServerName(environmentName string, token string) string => 'sql-cs22demo-${environmentName}-${token}'

@export()
@description('Foundry (AIServices) account name and custom subdomain (row 21): aif-cs22demo-<env>-<salt>. DEV-062 (project decision "salt"): the per-estate salt (azd FOUNDRY_NAME_SALT, 6 lower-case letters or digits, generated by the preprovision hook, cleared by postdown after a full teardown) makes every estate a NEW custom subdomain, so a purge-and-recreate never reuses the platform state of a purged account (DEV-002 stale tool token, DEV-062 flapping data plane). Length 13 + env (<= 8) + 1 + 6 <= 28 of the 2 to 64 the custom subdomain allows; charset a-z, 0-9 and inner hyphens.')
func foundryAccountName(environmentName string, salt string) string => 'aif-cs22demo-${environmentName}-${salt}'

@export()
@description('Email Communication Service name (row 27).')
func emailServiceName(environmentName string, token string) string => 'acse-cs22demo-${environmentName}-${token}'
