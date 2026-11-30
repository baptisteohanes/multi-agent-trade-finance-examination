// resource-group budget (resource-table row 31; cost-and-teardown §4).
// Raw RG-scope resource, not avm/res/consumption/budget:0.3.8: that module is subscription-scoped, so the budget would
// survive `azd down` of the resource group (deviation DEV-098). Notify only: no action group, no automation.
targetScope = 'resourceGroup'

param environmentName string

@description('Monthly amount in USD (K4).')
param amount int

@description('Recipient of every alert (decision D8). Required.')
param notifyEmail string

@description('First day of the budget period (must be the first of a month). Defaults to the current month at deployment time.')
param startDate string

var contact = [
  notifyEmail
]

resource budget 'Microsoft.Consumption/budgets@2024-08-01' = {
  name: 'budget-cs22demo-${environmentName}'
  properties: {
    category: 'Cost'
    amount: amount
    timeGrain: 'Monthly'
    timePeriod: {
      startDate: startDate
    }
    filter: {
      tags: {
        name: 'workload'
        operator: 'In'
        values: [
          'cs22-demo'
        ]
      }
    }
    notifications: {
      actual50: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 50
        thresholdType: 'Actual'
        contactEmails: contact
      }
      actual80: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 80
        thresholdType: 'Actual'
        contactEmails: contact
      }
      actual100: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        thresholdType: 'Actual'
        contactEmails: contact
      }
      forecast100: {
        enabled: true
        operator: 'GreaterThanOrEqualTo'
        threshold: 100
        thresholdType: 'Forecasted'
        contactEmails: contact
      }
    }
  }
}

output name string = budget.name
