// Parameters of the policy-syntax probe (README.md in this folder). Deploy into rg-tfdemo-policyprobe only, for example:
//   az group create --subscription <sub> -n rg-tfdemo-policyprobe -l swedencentral --tags purpose=policy-probe azd-env=none Automation=Ignore CostControl=Ignore SecurityControl=Ignore TrustControl=Ignore
//   az deployment group create --subscription <sub> -g rg-tfdemo-policyprobe -n apim-policyprobe --parameters Demo/infra/probe/apim-policyprobe.bicepparam
// Test-ApimPolicies.ps1 -EnsureProbe does the same (and is idempotent).
using './apim-policyprobe.bicep'

param location = 'swedencentral'
param publisherEmail = 'noreply@example.com'
param publisherName = 'tfdemo policy probe'
