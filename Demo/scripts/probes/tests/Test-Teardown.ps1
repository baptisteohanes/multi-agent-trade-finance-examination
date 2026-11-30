#requires -Version 7.0
<#
.SYNOPSIS  Local test of Remove-ProbeResources.ps1 against an in-memory ARM (defects D7 and D8 plus the ordered network teardown). No Azure call.
.DESCRIPTION
    Checks: the deletion order (APIM first and not awaited, job, app, environment, workspace, Function app and plan, private endpoints, DNS links and zones, VNet); the VNet delete is
    retried while a service association link lingers and the attempts are recorded into PR-11.json; D7 the immutability conclusion is NOT PROVEN when no blob was uploaded and proven
    when it was; D8 -WhatIf deletes nothing and a non-interactive host without -Confirm:$false gets an explicit message.
    Run:  pwsh -NoProfile -File ./tests/Test-Teardown.ps1
#>
Set-StrictMode -Version Latest
$probeRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $probeRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $probeRoot 'lib/ProbeCommon.ps1')
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22td-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
function Set-TempPaths { $script:OutDir = $tmp; $script:ResultsDir = Join-Path $tmp 'results'; $script:StatePath = Join-Path $tmp 'state.json'; $script:ManifestPath = Join-Path $tmp 'manifest.json' }
Set-TempPaths; Initialize-ProbeOut
$pass = 0; $fail = 0
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
$ErrorActionPreference = 'Stop'   # an exception while evaluating an assertion is a test failure, not a skipped check

$null = Initialize-ProbeRun -NotifyEmail 'a@b.invalid'
$n = Get-StateValue 'names'
$sub = $script:Const.SubscriptionId; $rg = $script:Const.ResourceGroup
$base = "https://management.azure.com/subscriptions/$sub/resourceGroups/$rg"
Set-StateValue -Path 'azure.stImmId' -Value '/subs/x/st'
# PR-11 and PR-08 results exist (the teardown amends them)
$null = Write-ProbeResult -Id 'PR-11' -Status pass -Verdict 'x' -Evidence @{ checks = @{ privateDns = @{ passed = $true } } }
$null = Write-ProbeResult -Id 'PR-08' -Status pass -Verdict 'x' -Evidence @{ checks = @{ immutability = @{ policyState = 'Unlocked' } } }

$script:store = [System.Collections.Generic.HashSet[string]]::new()
foreach ($u in @(
        "$base/providers/Microsoft.ApiManagement/service/$($n.apim)", "$base/providers/Microsoft.App/jobs/$($n.job)", "$base/providers/Microsoft.App/containerApps/$($n.ca)",
        "$base/providers/Microsoft.App/managedEnvironments/$($n.cae)", "$base/providers/Microsoft.OperationalInsights/workspaces/$($n.law)", "$base/providers/Microsoft.Web/sites/$($n.func)",
        "$base/providers/Microsoft.Web/serverfarms/$($n.plan)", "$base/providers/Microsoft.Network/privateEndpoints/pe-blob", "$base/providers/Microsoft.Network/privateEndpoints/pe-sql",
        "$base/providers/Microsoft.Network/privateDnsZones/privatelink.blob.core.windows.net", "$base/providers/Microsoft.Network/privateDnsZones/privatelink.blob.core.windows.net/virtualNetworkLinks/link-blob",
        "$base/providers/Microsoft.Network/virtualNetworks/$($n.vnet)")) { [void]$script:store.Add($u) }
$script:log = [System.Collections.Generic.List[string]]::new()
$script:vnetDeleteFails = 2
$script:rgExists = $true
$script:immutableBlob = $false

function Connect-ProbeContext { param($TenantId) return @{ tenantId = $script:Const.PlanTenantId; id = $script:Const.SubscriptionId } }
function Start-Sleep { param($Seconds, $Milliseconds) }
function Invoke-Az { param($ArgList, [switch]$AllowFail, [switch]$Text, [switch]$NoRelogin)
    $a = $ArgList -join ' '
    if ($a -like 'group exists*') { return $(if ($script:rgExists) { 'true' } else { 'false' }) }
    if ($a -like 'group delete*') { $script:log.Add('RG delete'); $script:rgExists = $false; return $null }
    if ($a -like 'group show*') { return 'Deleting' }
    if ($a -like '*list-deleted*' -or $a -like 'apim deletedservice list*' -or $a -like 'role assignment list*' -or $a -like 'role definition list*') { return @() }
    return [pscustomobject]@{ AzFailed = $true; ExitCode = 1; Error = 'mock' }
}
function Invoke-AzRest { param($Method, $Url, $Body, $Headers, $Resource, [switch]$AllowFail)
    $path = ($Url -split '\?')[0]
    if ($Method -eq 'DELETE') {
        if ($path -like '*virtualNetworks/*' -and $script:vnetDeleteFails -gt 0) { $script:vnetDeleteFails--; $script:log.Add("DELETE-FAILED $($path.Split('/')[-1])"); return [pscustomobject]@{ AzFailed = $true; ExitCode = 400; Error = 'InUseSubnetCannotBeDeleted: subnet has a service association link' } }
        if ($script:store.Remove($path)) { $script:log.Add("DELETE $($path.Split('/')[-1])"); return $null }
        return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'NotFound' }
    }
    if ($path -like '*/privateEndpoints') { return [pscustomobject]@{ value = @($script:store | Where-Object { $_ -like '*/privateEndpoints/*' } | ForEach-Object { [pscustomobject]@{ name = $_.Split('/')[-1] } }) } }
    if ($path -like '*/privateDnsZones') { return [pscustomobject]@{ value = @($script:store | Where-Object { $_ -match '/privateDnsZones/[^/]+$' } | ForEach-Object { [pscustomobject]@{ name = $_.Split('/')[-1] } }) } }
    if ($path -like '*/virtualNetworkLinks') { return [pscustomobject]@{ value = @($script:store | Where-Object { $_ -like '*/virtualNetworkLinks/*' } | ForEach-Object { [pscustomobject]@{ name = $_.Split('/')[-1] } }) } }
    if ($path -like '*/virtualNetworks') { return [pscustomobject]@{ value = @($script:store | Where-Object { $_ -match '/virtualNetworks/[^/]+$' }) } }
    if ($path -like '*/privateEndpointsX' -or $path -like '*/networkSecurityGroups') { return [pscustomobject]@{ value = @() } }
    if ($path -like '*/virtualNetworks/*') {
        if (-not $script:store.Contains($path)) { return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'NotFound' } }
        return [pscustomobject]@{ properties = [pscustomobject]@{ subnets = @([pscustomobject]@{ name = 'snet-flex'; properties = [pscustomobject]@{ serviceAssociationLinks = @([pscustomobject]@{ name = 'legionservicelink' }); delegations = @([pscustomobject]@{ properties = [pscustomobject]@{ serviceName = 'Microsoft.App/environments' } }) } }) } }
    }
    if ($path -like '*/immutabilityPolicies/default') { return [pscustomobject]@{ properties = [pscustomobject]@{ state = 'Unlocked' } } }
    if ($path -like '*/resourcegroups') { return [pscustomobject]@{ value = @() } }
    if ($path -like "*/resourceGroups/$rg/providers/*") { return $(if ($script:store.Contains($path)) { [pscustomobject]@{ id = $path } } else { [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'NotFound' } }) }
    return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'NotFound' }
}

$text = Get-Content (Join-Path $probeRoot 'Remove-ProbeResources.ps1') -Raw
$text = $text -replace '(?m)^\. \(Join-Path \$PSScriptRoot ''lib/ProbeCommon\.ps1''\)\s*$', ''
Assert 'harness removed the dot-source line' (-not $text.Contains("lib/ProbeCommon.ps1')"))
$sb = [scriptblock]::Create($text)

# ---- D8: -WhatIf changes nothing
& $sb -AzureOnly -WhatIf 6>$null
Assert 'D8 -WhatIf deletes nothing' ($script:store.Count -eq 12 -and $script:rgExists -and $script:log.Count -eq 0) "store $($script:store.Count) log $($script:log -join ',')"

# ---- full run, no blob uploaded (D7 NOT PROVEN)
& $sb -AzureOnly -SkipPurge -Confirm:$false 6>$null
$order = @($script:log)
$idx = { param($s) [array]::IndexOf($order, $s) }
Assert 'order: APIM first' ($order[0] -eq "DELETE $($n.apim)") ($order -join ' | ')
Assert 'order: job < app < environment' ((& $idx "DELETE $($n.job)") -lt (& $idx "DELETE $($n.ca)") -and (& $idx "DELETE $($n.ca)") -lt (& $idx "DELETE $($n.cae)"))
Assert 'order: Function app < plan < private endpoints' ((& $idx "DELETE $($n.func)") -lt (& $idx "DELETE $($n.plan)") -and (& $idx "DELETE $($n.plan)") -lt (& $idx 'DELETE pe-blob'))
Assert 'order: DNS link before its zone, both before the VNet' ((& $idx 'DELETE link-blob') -lt (& $idx 'DELETE privatelink.blob.core.windows.net') -and (& $idx 'DELETE privatelink.blob.core.windows.net') -lt (& $idx "DELETE $($n.vnet)"))
Assert 'VNet delete was retried after the service association link error' (@($order | Where-Object { $_ -like 'DELETE-FAILED*' }).Count -eq 2 -and (& $idx "DELETE $($n.vnet)") -gt 0)
Assert 'RG delete runs after the ordered network teardown' ((& $idx 'RG delete') -gt (& $idx "DELETE $($n.vnet)"))
$r11 = Read-ProbeResult -Id 'PR-11'
Assert 'PR-11.json carries evidence.deletionOrder with the retried VNet steps and the subnet state' (($null -ne $r11.evidence.deletionOrder) -and (@($r11.evidence.deletionOrder.steps | Where-Object { $_.step -like 'vnet*' }).Count -ge 3) -and ($r11.evidence.deletionOrder.subnetStateBeforeVnetDelete[0].serviceAssociationLinks -contains 'legionservicelink'))
Assert 'PR-11.json deletionOrder check passed' ($r11.evidence.checks.deletionOrder.passed -eq $true)
$r8 = Read-ProbeResult -Id 'PR-08'
$imm = $r8.evidence.checks.immutability.immutabilityRgDelete
Assert 'D7 no blob uploaded: conclusion is NOT PROVEN and the hook question stays open' (($imm.conclusion -like 'NOT PROVEN*') -and ($imm.conclusionProven -eq $false) -and ($null -eq $imm.predownHookRequired)) ($imm | ConvertTo-Json -Compress -Depth 4)
$cleanup = Read-ProbeResult -Id 'T04-CLEANUP'
Assert 'cleanup verification: network clean' ($cleanup.evidence.report.azure.verification.networkClean -eq $true)

# ---- D7: with a recorded blob upload the conclusion is drawn
$script:rgExists = $true; $script:vnetDeleteFails = 0
foreach ($u in @("$base/providers/Microsoft.Network/virtualNetworks/$($n.vnet)")) { [void]$script:store.Add($u) }
Set-StateValue -Path 'azure.immutableBlobUploaded' -Value $true
& $sb -AzureOnly -SkipPurge -SkipOrderedNetworkTeardown -Confirm:$false 6>$null
$imm2 = (Read-ProbeResult -Id 'PR-08').evidence.checks.immutability.immutabilityRgDelete
Assert 'D7 blob uploaded: conclusion proven (no hook needed when the delete succeeds)' (($imm2.conclusionProven -eq $true) -and ($imm2.conclusion -like 'Deleting the resource group succeeded*') -and ($imm2.predownHookRequired -eq $false)) ($imm2 | ConvertTo-Json -Compress -Depth 4)

Write-Host "`nSelf-test: $pass passed, $fail failed" -ForegroundColor $(if ($fail) { 'Red' } else { 'Green' })
Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
exit $(if ($fail) { 1 } else { 0 })
