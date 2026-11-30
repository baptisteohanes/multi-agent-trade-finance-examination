// Custom role definitions (resource-table row 29; ADR-002; ADR-005; PR-07). Assignable at this resource group only.
// Raw resources, not avm/ptn/authorization/role-definition:0.1.1: that module version is management-group scoped
// only (deviation DEV-099). G0 (Q2) proved RG-scope custom role definitions can be created in this subscription.
// Role names are tenant-unique, so they carry the environment name.
targetScope = 'resourceGroup'

param environmentName string

var roles = [
  {
    key: 'keyPublicReader'
    roleName: 'tf-key-public-reader (cs22demo-${environmentName})'
    description: 'CS22 demo: read the public part of the approval-signing key (verify only). Interfaces §7.3, §12.2.'
    actions: []
    dataActions: [
      'Microsoft.KeyVault/vaults/keys/read'
    ]
  }
  {
    key: 'killSwitchWriter'
    roleName: 'tf-killswitch-writer (cs22demo-${environmentName})'
    description: 'CS22 demo: read and write the tf-ks-* APIM named values only (assigned by the postprovision hook at named-value scope). ADR-002.'
    actions: [
      'Microsoft.ApiManagement/service/namedValues/read'
      'Microsoft.ApiManagement/service/namedValues/write'
    ]
    dataActions: []
  }
  {
    key: 'acsEmailSender'
    roleName: 'tf-acs-email-sender (cs22demo-${environmentName})'
    description: 'CS22 demo: send email through ACS with a managed identity (PR-07 narrowest role). Interfaces §12.2.'
    actions: [
      'Microsoft.Communication/CommunicationServices/Read'
      'Microsoft.Communication/CommunicationServices/Write'
    ]
    dataActions: []
  }
]

resource roleDefinitions 'Microsoft.Authorization/roleDefinitions@2022-04-01' = [
  for r in roles: {
    name: guid(resourceGroup().id, r.key)
    properties: {
      roleName: r.roleName
      description: r.description
      type: 'CustomRole'
      permissions: [
        {
          actions: r.actions
          notActions: []
          dataActions: r.dataActions
          notDataActions: []
        }
      ]
      assignableScopes: [
        resourceGroup().id
      ]
    }
  }
]

@description('Custom role definition IDs (subscription-level form, as role assignments expect).')
output keyPublicReaderRoleId string = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions[0].name)
output killSwitchWriterRoleId string = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions[1].name)
output acsEmailSenderRoleId string = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roleDefinitions[2].name)
