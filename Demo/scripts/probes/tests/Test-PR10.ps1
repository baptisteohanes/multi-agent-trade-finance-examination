#requires -Version 7.0
<#
.SYNOPSIS  Local test of Probe-PR10-BillingPolicy.ps1 against a synthetic tenant (defects D3 and D4). No Azure call: Invoke-AzRest and Invoke-Az are mocked.
.DESCRIPTION
    Synthetic tenant: the subscription-level `atScope()` listing returns ONE assignment, two more exist only at management-group ancestors (the G0 situation in which the legacy
    `az policy assignment list --disable-scope-strict-match` missed 11 of 14). The initiative has NO `parameters` property (D3: this used to throw under StrictMode).
    Checks: the explicit management-group walk finds the missing assignments (D4); the effect matrix names Storage (Modify, public access) and AIServices (Modify, public access);
    Phase Check is `info` with a WATCH on the planned-public Foundry account; Phase Final with an observed `Disabled` Foundry account is a STOP FOR USER INPUT failure.
    Run:  pwsh -NoProfile -File ./tests/Test-PR10.ps1
#>
Set-StrictMode -Version Latest
$probeRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $probeRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $probeRoot 'lib/ProbeCommon.ps1')
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22pr10-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$script:OutDir = $tmp; $script:ResultsDir = Join-Path $tmp 'results'; $script:StatePath = Join-Path $tmp 'state.json'; $script:ManifestPath = Join-Path $tmp 'manifest.json'
Initialize-ProbeOut
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'   # an exception while evaluating an assertion is a test failure, not a skipped check
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }

$sub = $script:Const.SubscriptionId
$mgSet = '/providers/Microsoft.Management/managementGroups/tenant-root/providers/Microsoft.Authorization/policySetDefinitions/sfi-secure-paas'
$defStorage = '/providers/Microsoft.Authorization/policyDefinitions/def-storage-public-modify'
$defAudit = '/providers/Microsoft.Authorization/policyDefinitions/def-audit-only'
$defFoundry = '/providers/Microsoft.Management/managementGroups/tenant-root/providers/Microsoft.Authorization/policyDefinitions/azTB16-foundry-public'
$objs = @{
    $mgSet = @{ properties = @{ displayName = 'SFI Secure PaaS'; policyDefinitions = @(@{ policyDefinitionId = $defStorage }, @{ policyDefinitionId = $defAudit }) } }   # NO parameters (D3), refs have no parameters (D3)
    $defStorage = @{ name = 'def-storage-public-modify'; properties = @{ displayName = 'Storage public access disabled'; policyRule = @{ if = @{ allOf = @(@{ field = 'type'; equals = 'Microsoft.Storage/storageAccounts' }, @{ field = 'Microsoft.Storage/storageAccounts/publicNetworkAccess'; notEquals = 'Disabled' }) }; then = @{ effect = 'modify'; details = @{ operations = @(@{ operation = 'addOrReplace'; field = 'Microsoft.Storage/storageAccounts/publicNetworkAccess'; value = 'Disabled' }) } } } } }
    $defAudit = @{ name = 'def-audit-only'; properties = @{ displayName = 'Audit only'; parameters = @{ effect = @{ defaultValue = 'Audit' } }; policyRule = @{ if = @{ field = 'type'; equals = 'Microsoft.Storage/storageAccounts' }; then = @{ effect = "[parameters('effect')]" } } } }
    $defFoundry = @{ name = 'azTB16-foundry-public'; properties = @{ displayName = 'AzTB 16 Public network access on Azure AI Foundry must be disabled or restricted'; parameters = @{ effect = @{ defaultValue = 'Audit' } }; policyRule = @{ if = @{ allOf = @(@{ field = 'type'; equals = 'Microsoft.CognitiveServices/accounts' }, @{ field = 'Microsoft.CognitiveServices/accounts/publicNetworkAccess'; notEquals = 'Disabled' }) }; then = @{ effect = "[parameters('effect')]" } } } }
}
$assignSub = @{ id = "/subscriptions/$sub/providers/Microsoft.Authorization/policyAssignments/a-sub"; name = 'a-sub'; properties = @{ displayName = 'TenantGovernanceInitiative'; scope = "/subscriptions/$sub"; policyDefinitionId = $mgSet; enforcementMode = 'Default' } }
$assignMgFoundry = @{ id = '/providers/Microsoft.Management/managementGroups/tenant-root/providers/Microsoft.Authorization/policyAssignments/a-mg-foundry'; name = 'a-mg-foundry'; properties = @{ displayName = 'AzTB 16'; scope = '/providers/Microsoft.Management/managementGroups/tenant-root'; policyDefinitionId = $defFoundry; enforcementMode = 'Default'; parameters = @{ effect = @{ value = 'Modify' } } } }
$assignMgOff = @{ id = '/providers/Microsoft.Management/managementGroups/mg-leaf/providers/Microsoft.Authorization/policyAssignments/a-mg-off'; name = 'a-mg-off'; properties = @{ displayName = 'Not enforced'; scope = '/providers/Microsoft.Management/managementGroups/mg-leaf'; policyDefinitionId = $defAudit; enforcementMode = 'DoNotEnforce' } }

function Connect-ProbeContext { param($TenantId) return @{ tenantId = $script:Const.PlanTenantId; id = $script:Const.SubscriptionId } }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin) return [pscustomobject]@{ AzFailed = $true; ExitCode = 1; Error = 'mock: not readable' } }
function Invoke-AzRest { param($Method, $Url, $Body, $Headers, $Resource, [switch]$AllowFail)
    $path = ($Url -split '\?')[0] -replace '^https://management.azure.com', ''
    if ($path -eq "/subscriptions/$sub") { return [pscustomobject]@{ state = 'Enabled'; displayName = 'Sandbox'; subscriptionPolicies = [pscustomobject]@{ quotaId = 'Internal_2014-09-01'; spendingLimit = 'Off' } } }
    if ($path -eq "/subscriptions/$sub/providers/Microsoft.Authorization/policyAssignments") {
        if ($Url -like '*atExactScope*') { return ([pscustomobject]@{ value = @($assignSub) } | ConvertTo-Json -Depth 12 | ConvertFrom-Json) }
        return ([pscustomobject]@{ value = @($assignSub) } | ConvertTo-Json -Depth 12 | ConvertFrom-Json)   # atScope() "forgets" the management-group assignments in this synthetic tenant
    }
    if ($path -like '/providers/Microsoft.ResourceGraph/*') { return ([pscustomobject]@{ data = @(@{ chain = @(@{ name = 'mg-leaf' }, @{ name = 'tenant-root' }) }) } | ConvertTo-Json -Depth 8 | ConvertFrom-Json) }
    if ($path -eq '/providers/Microsoft.Management/managementGroups/mg-leaf/providers/Microsoft.Authorization/policyAssignments') { return ([pscustomobject]@{ value = @($assignMgOff) } | ConvertTo-Json -Depth 12 | ConvertFrom-Json) }
    if ($path -eq '/providers/Microsoft.Management/managementGroups/tenant-root/providers/Microsoft.Authorization/policyAssignments') { return ([pscustomobject]@{ value = @($assignMgFoundry) } | ConvertTo-Json -Depth 12 | ConvertFrom-Json) }
    if ($objs.ContainsKey($path)) { return ($objs[$path] | ConvertTo-Json -Depth 14 | ConvertFrom-Json) }
    return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = "mock: no route for $path" }
}

$text = Get-Content (Join-Path $probeRoot 'probes/Probe-PR10-BillingPolicy.ps1') -Raw
$text = $text -replace '(?m)^\. \(Join-Path \$PSScriptRoot ''\.\./lib/ProbeCommon\.ps1''\)\s*$', ''
Assert 'harness removed the dot-source line so the mocks stay in force' (-not $text.Contains("ProbeCommon.ps1'"))
$sb = [scriptblock]::Create($text)

# ---- Phase Check
& $sb -Phase Check 6>$null
$check = Read-ProbeResult -Id 'PR-10'
Assert 'D3 no StrictMode error: a result was written for a set without parameters' ($null -ne $check) 'no PR-10.json'
$ev = $check.evidence
Assert 'D4 explicit walk found assignments atScope() missed' ($ev.enumeration.foundOnlyByExplicitWalk -ge 2) "found $($ev.enumeration.foundOnlyByExplicitWalk)"
Assert 'D4 merged count covers subscription plus management groups' ($ev.enumeration.mergedCount -eq 3) "merged $($ev.enumeration.mergedCount)"
Assert 'D4 ancestors listed' (($ev.enumeration.managementGroupAncestors -contains 'tenant-root') -and ($ev.enumeration.managementGroupAncestors -contains 'mg-leaf'))
$st = @($ev.effectMatrix | Where-Object { $_.label -eq 'Storage' -and $_.enforcing -eq 'yes' })
Assert 'Matrix: Storage has a Modify row with the public-access category from the inherited initiative' ($st.Count -ge 1 -and $st[0].effect -eq 'modify' -and $st[0].category -match 'publicAccessDeny') ($st | ConvertTo-Json -Compress)
$ai = @($ev.effectMatrix | Where-Object { $_.label -like 'AIServices*' -and $_.enforcing -eq 'yes' })
Assert 'Matrix: AIServices Modify resolved from the ASSIGNMENT parameter (MG-scoped definition)' ($ai.Count -ge 1 -and $ai[0].effect -eq 'Modify') ($ai | ConvertTo-Json -Compress)
Assert 'Matrix: a type without a policy says none found' (@($ev.effectMatrix | Where-Object { $_.label -eq 'Cosmos' -and $_.effect -eq 'none found' }).Count -eq 1)
Assert 'DoNotEnforce assignment is listed, not counted' (@($ev.assignmentsDoNotEnforce) -contains 'Not enforced')
Assert 'Storage public-access policy is accommodated by private networking' (@($ev.accommodatedByPrivateNetworking).Count -ge 1)
Assert 'Phase Check: WATCH on the planned-public Foundry account, status info' (($check.status -eq 'info') -and (@($ev.watchPublicServicesTargetedByPolicy).Count -ge 1)) "status $($check.status)"

# ---- Phase Final with a Foundry account observed Disabled
Set-StateValue -Path 'azure.pna' -Value @{ afterCreate = @{ services = @{ aiServices = @{ publicNetworkAccess = 'Disabled' }; storage = @{ publicNetworkAccess = 'Disabled' } } } }
& $sb -Phase Final 6>$null
$final = Read-ProbeResult -Id 'PR-10'
Assert 'Phase Final: forced-private Foundry is a STOP FOR USER INPUT failure' (($final.status -eq 'fail') -and $final.evidence.stopForUser -and ($final.verdict -match 'STOP FOR USER INPUT')) "status $($final.status): $($final.verdict)"
Set-StateValue -Path 'azure.pna' -Value @{ afterCreate = @{ services = @{ aiServices = @{ publicNetworkAccess = 'Enabled' } } } }
& $sb -Phase Final 6>$null
$final2 = Read-ProbeResult -Id 'PR-10'
Assert 'Phase Final: Foundry observed Enabled passes' ($final2.status -eq 'pass') "status $($final2.status): $($final2.verdict)"

Write-Host "`nSelf-test: $pass passed, $fail failed" -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
exit $(if ($fail) { 1 } else { 0 })
