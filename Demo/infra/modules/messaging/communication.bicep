// Azure Communication Services Email (resource-table rows 27, 28; PR-07).
// Azure-managed domain, data location Europe, local auth disabled; the sender `id-workflow` holds the custom role
// tf-acs-email-sender (role-definitions.bicep, role-assignments.bicep). No connection string anywhere.
// Proven shape: Demo/scripts/probes/infra/probe-core.bicep (emailSvc, emailDomain, acs), see ../../DESIGN-NOTES.md.
targetScope = 'resourceGroup'

param environmentName string
param tags object
param token string
param enableTelemetry bool = false

import { emailServiceName } from '../naming.bicep'

var emailName = emailServiceName(environmentName, token)

module email 'br/public:avm/res/communication/email-service:0.4.5' = {
  name: 'communication-acse'
  params: {
    name: emailName
    location: 'global'
    tags: tags
    dataLocation: 'Europe'
    domains: [
      {
        name: 'AzureManagedDomain'
        location: 'global'
        tags: tags
        domainManagement: 'AzureManaged'
        userEngagementTracking: 'Disabled'
      }
    ]
    enableTelemetry: enableTelemetry
  }
}

module acs 'br/public:avm/res/communication/communication-service:0.6.0' = {
  name: 'communication-acs'
  params: {
    name: 'acs-cs22demo-${environmentName}-${token}'
    location: 'global'
    tags: tags
    dataLocation: 'Europe'
    // Computed domain ID (not email.outputs.domainResourceIds[0]) so what-if evaluates communication-acs on the first run.
    linkedDomains: [
      resourceId('Microsoft.Communication/emailServices/domains', emailName, 'AzureManagedDomain')
    ]
    disableLocalAuth: true
    enableTelemetry: enableTelemetry
  }
  dependsOn: [
    email
  ]
}

output name string = acs.outputs.name
output resourceId string = acs.outputs.resourceId
output endpoint string = 'https://${acs.outputs.endpoint}'
output senderAddress string = 'DoNotReply@${email.outputs.domainMailFromSenderDomains[0]}'
output emailServiceName string = email.outputs.name
