#requires -Version 7.0
<#
.SYNOPSIS  the implementation-T01/T05: validates, what-ifs and (with -Apply) deploys the temporary probe infrastructure (private-network shape) into rg-cs22probe-sdc.
.DESCRIPTION
    Without -Apply: `bicep build` of both templates and `az deployment sub what-if` (read-only), plus the expected cost. Nothing is created.
    With -Apply:    starts the APIM Developer deployment (no-wait; tens of minutes), deploys the core resources (VNet, five private endpoints with private DNS, Container Apps environment,
                    ops-runner job, Flex, DTS, SQL, Key Vault, storage ...) and waits for them, then rebuilds out/state.json FROM RESOURCE READS (also after a partial failure, D5)
                    and records the effective publicNetworkAccess of every service (PR-11 "after create").
    APIM is waited for later (Wait-ProbeApim in Initialize-ProbeRuntime.ps1 -Phase Apim).
    -NatGateway          fallback variant: attaches a NAT gateway (about USD 36 per month) to the two delegated subnets (use only when PR-11 shows egress needs it).
    -DefaultOutboundAccess:$false   sets the explicit default-outbound-access of the delegated subnets to false (stricter; PR-11 proves what works).
    The Impactful-Action Gate belongs to the deployer: show the plan output and cost, get explicit approval, then run with -Apply.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$NotifyEmail,
    [switch]$Apply,
    [int]$ModelCapacity = 50,
    [string]$TenantId,
    [switch]$NatGateway,
    [bool]$DefaultOutboundAccess = $true
)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$acct = Connect-ProbeContext -TenantId $TenantId
$names = Initialize-ProbeRun -NotifyEmail $NotifyEmail
$infra = Join-Path $script:ProbeRoot 'infra'
$buildDir = Join-Path $script:OutDir 'build'
$loc = $script:Const.Location
$rg = $script:Const.ResourceGroup

# ---- tooling and template validation (local only)
$bv = Invoke-Az -ArgList @('bicep', 'version') -Text -AllowFail
if (Test-AzFailed $bv) { Write-Step 'Installing the Bicep CLI through az (local tool, no Azure change).'; $null = Invoke-Az -ArgList @('bicep', 'install') -Text }
foreach ($t in 'main-core.bicep', 'main-apim.bicep') {
    $r = Invoke-Az -ArgList @('bicep', 'build', '--file', (Join-Path $infra $t), '--stdout') -Text -AllowFail
    if (Test-AzFailed $r) { throw "bicep build failed for ${t}: $($r.Error)" }
}
Write-Step 'bicep build: both templates compile.'

# ---- parameters (non-secret)
$platformClientId = Get-StateValue 'entra.platformAppId'
$platformAudiences = @()
if ($platformClientId) { $platformAudiences = @($platformClientId, (Get-StateValue 'entra.platformAudience')) | Where-Object { $_ } }
else { $platformClientId = '00000000-0000-0000-0000-000000000000'; $platformAudiences = @($platformClientId, $script:Const.PlatformAudience); Write-Warn 'Entra apps do not exist yet: what-if uses a placeholder client ID.' }

function New-ParamsFile {
    param([string]$Path, [hashtable]$Params)
    $p = @{}
    foreach ($k in $Params.Keys) { $p[$k] = @{ value = $Params[$k] } }
    $doc = @{ '$schema' = 'https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#'; contentVersion = '1.0.0.0'; parameters = $p }
    Set-Content -Path $Path -Value ($doc | ConvertTo-Json -Depth 20) -Encoding utf8
}
$coreParams = Join-Path $buildDir 'core.parameters.json'
$apimParams = Join-Path $buildDir 'apim.parameters.json'
New-ParamsFile -Path $coreParams -Params @{
    location = $loc; resourceGroupName = $rg; names = $names; tenantId = $acct.tenantId; platformClientId = $platformClientId
    platformAudiences = @($platformAudiences); modelCapacity = $ModelCapacity; defaultOutboundAccess = $DefaultOutboundAccess; natGateway = [bool]$NatGateway
}
New-ParamsFile -Path $apimParams -Params @{ location = $loc; resourceGroupName = $rg; apimName = $names.apim; publisherEmail = $NotifyEmail }

$hourly = $script:Const.ApimHourlyUsd
$peHourly = 5 * $script:Const.PrivateEndpointHourlyUsd
$natHourly = if ($NatGateway) { $script:Const.NatGatewayHourlyUsd } else { 0 }
$total = [math]::Round($hourly + $peHourly + $natHourly, 3)
Write-Host ''
Write-Host "COST: APIM Developer about USD $hourly per hour + five private endpoints about USD $([math]::Round($peHourly,3)) per hour$(if ($NatGateway) { " + NAT gateway about USD $natHourly per hour" }) = about USD $total per hour (about USD $([math]::Round($total*24,2)) per day); private DNS zones, VNet, the Container Apps environment (Consumption) and other probe resources are small consumption items." -ForegroundColor Yellow
Write-Host "      Delete the probe group in the SAME session: ./Remove-ProbeResources.ps1 -Confirm:`$false (APIM create and delete each take tens of minutes; the ordered network teardown adds time)." -ForegroundColor Yellow
Write-Host ''

# ---- what-if (read-only, subscription scope so it works before the RG exists)
$whatIfSummary = @{}
foreach ($pair in @(@('core', 'main-core.bicep', $coreParams), @('apim', 'main-apim.bicep', $apimParams))) {
    $w = Invoke-Az -ArgList @('deployment', 'sub', 'what-if', '--location', $loc, '--name', "cs22probe-$($pair[0])-whatif", '--template-file', (Join-Path $infra $pair[1]), '--parameters', "@$($pair[2])", '--no-pretty-print', '-o', 'json') -AllowFail
    if (Test-AzFailed $w) { Write-Warn "what-if $($pair[0]) failed: $($w.Error)"; $whatIfSummary[$pair[0]] = @{ error = $w.Error }; continue }
    $changes = @($w.changes)
    $whatIfSummary[$pair[0]] = @{
        byChangeType = ($changes | Group-Object changeType | ForEach-Object { @{ $_.Name = $_.Count } })
        resources = @($changes | ForEach-Object { "{0} {1}" -f $_.changeType, ($_.resourceId -replace '^/subscriptions/[^/]+', '') })
    }
    Write-Step "what-if $($pair[0]): $($changes.Count) resource change(s)."
}
Set-Content -Path (Join-Path $script:OutDir 'whatif-summary.json') -Value (ConvertTo-SafeJson $whatIfSummary) -Encoding utf8

if (-not $Apply) {
    $null = Write-ProbeResult -Id 'T01-INFRA-PLAN' -Status info -Verdict 'Plan only: templates compile and what-if is recorded in out/whatif-summary.json. Nothing was created. Re-run with -Apply after the gate.' -Evidence @{ whatIf = $whatIfSummary; apimHourlyUsd = $hourly; privateEndpointsHourlyUsd = $peHourly; natGatewayHourlyUsd = $natHourly; expectedHourlyUsd = $total; natGateway = [bool]$NatGateway; defaultOutboundAccess = $DefaultOutboundAccess }
    return
}

# ---- apply
foreach ($need in 'entra.platformAppId', 'entra.toolsAppId') { if (-not (Get-StateValue $need)) { throw "Missing state ${need}: create the Entra apps first (Run-Probes.ps1 -Stage Provision does this)." } }
Write-Step 'Starting the APIM Developer deployment (no-wait).'
$null = Invoke-Az -ArgList @('deployment', 'sub', 'create', '--location', $loc, '--name', 'cs22probe-apim', '--template-file', (Join-Path $infra 'main-apim.bicep'), '--parameters', "@$apimParams", '--no-wait') -AllowFail:$false -Text
Write-Step 'Deploying the core probe resources (VNet, private endpoints and DNS, Container Apps environment and ops-runner job, Foundry, SQL, Key Vault, ACS, Flex, DTS, storage). This waits for completion.'
$null = Invoke-Az -ArgList @('deployment', 'sub', 'create', '--location', $loc, '--name', 'cs22probe-core', '--template-file', (Join-Path $infra 'main-core.bicep'), '--parameters', "@$coreParams", '--no-wait') -Text
$state = Wait-Until -What 'core deployment' -TimeoutSeconds 3600 -IntervalSeconds 30 -Condition {
    $d = Invoke-Az -ArgList @('deployment', 'sub', 'show', '--name', 'cs22probe-core', '-o', 'json') -AllowFail
    if (Test-AzFailed $d) { return $null }
    if ($d.properties.provisioningState -in @('Succeeded')) { return 'Succeeded' }
    if ($d.properties.provisioningState -in @('Failed', 'Canceled')) { return 'Failed' }
    return $null
}

# D5 (G0 report): state is rebuilt from resource READS, never from deployment outputs, so one failed child operation (G0: the SQL firewall rule rejected by policy) cannot leave
# state.json empty while 29 resources exist. Runs for success and failure alike; `-Stage Probes` can rebuild it again later (Test-ProbeInfraReady).
$sync = Sync-ProbeState
Set-StateValue -Path 'azure.infraDeploymentState' -Value ([string]$state)
Set-StateValue -Path 'azure.natGateway' -Value ([bool]$NatGateway)
Set-StateValue -Path 'azure.defaultOutboundAccess' -Value $DefaultOutboundAccess
$snap = Get-PnaSnapshot -Label 'afterCreate'
Write-Step "State rebuilt from resource reads: $($sync.found) value(s) found, $($sync.missing.Count) missing$(if ($sync.missing.Count) { ' (' + ($sync.missing -join ', ') + ')' })."

if ($state -ne 'Succeeded') {
    $ops = Invoke-Az -ArgList @('deployment', 'operation', 'sub', 'list', '--name', 'cs22probe-core', '--query', "[?properties.provisioningState=='Failed'].{r:properties.targetResource.resourceName,t:properties.targetResource.resourceType,m:properties.statusMessage.error.message}", '-o', 'json') -AllowFail
    $nested = Invoke-Az -ArgList @('deployment', 'operation', 'group', 'list', '--resource-group', $rg, '--name', 'cs22probe-core', '--query', "[?properties.provisioningState=='Failed'].{r:properties.targetResource.resourceName,t:properties.targetResource.resourceType,m:properties.statusMessage.error.message}", '-o', 'json') -AllowFail
    $null = Write-ProbeResult -Id 'T01-INFRA' -Status fail -Verdict "Core probe deployment did not fully succeed. State WAS rebuilt from resource reads (coreReady=$($sync.coreReady)); read the failed operations, fix them, and re-run New-ProbeInfra.ps1 -Apply (incremental) or continue with -Stage Probes if coreReady." `
        -Evidence @{ failedOperations = $(if (Test-AzFailed $ops) { $ops.Error } else { $ops }); failedNestedOperations = $(if (Test-AzFailed $nested) { $nested.Error } else { $nested }); stateRebuilt = $sync; publicNetworkAccessAfterCreate = $snap } `
        -OnFailure 'Fix the named resource (quota, policy, region) and re-run New-ProbeInfra.ps1 -Apply; the deployment is incremental.'
    throw "Core deployment did not fully succeed (state rebuilt: coreReady=$($sync.coreReady)); see out/results/T01-INFRA.json."
}
$null = Write-ProbeResult -Id 'T01-INFRA' -Status pass -Verdict 'Core probe resources deployed (VNet, five private endpoints and DNS zones, Container Apps environment, ops-runner job, Flex, DTS, SQL, Key Vault, storage); APIM Developer still provisioning (waited for in the runtime stage).' `
    -Evidence @{ resourceGroup = $rg; names = $names; stateRebuilt = $sync; publicNetworkAccessAfterCreate = $snap; natGateway = [bool]$NatGateway; defaultOutboundAccess = $DefaultOutboundAccess }
