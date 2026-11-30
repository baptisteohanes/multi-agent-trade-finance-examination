#requires -Version 7.0
<#
.SYNOPSIS  PR-02 provider and feature registration (Details section 12).
.DESCRIPTION
    Without -Apply: reads and reports the registration state and states what would be requested (no change).
    With -Apply:    requests missing provider registrations and the Document Intelligence feature
                    Microsoft.CognitiveServices / FormRecognizer.V03.SwedenCentral (`az feature register`), then polls with a cap and reports.
                    A pending feature is reported as pending; it is never worked around (no fallback, project decision).
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [int]$WaitSeconds = 600,
    [string]$TenantId
)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../lib/ProbeCommon.ps1')

Initialize-ProbeOut
$null = Connect-ProbeContext -TenantId $TenantId
$providers = 'Microsoft.DurableTask', 'Microsoft.App', 'Microsoft.ApiManagement', 'Microsoft.CognitiveServices', 'Microsoft.Communication',
'Microsoft.Sql', 'Microsoft.KeyVault', 'Microsoft.ContainerRegistry', 'Microsoft.OperationalInsights', 'Microsoft.Web', 'Microsoft.Storage', 'Microsoft.ManagedIdentity'
$featureNs = 'Microsoft.CognitiveServices'
$featureName = 'FormRecognizer.V03.SwedenCentral'

function Get-ProviderStates {
    $all = Invoke-Az -ArgList @('provider', 'list', '--query', '[].{n:namespace,s:registrationState}', '-o', 'json')
    $map = @{}
    foreach ($p in $all) { $map[$p.n] = $p.s }
    return $map
}

$states = Get-ProviderStates
$requested = @()
foreach ($p in $providers) {
    $s = if ($states.ContainsKey($p)) { $states[$p] } else { 'Unknown' }
    if ($s -ne 'Registered' -and $Apply) { $null = Invoke-Az -ArgList @('provider', 'register', '--namespace', $p) -AllowFail; $requested += $p }
}

$feature = Invoke-Az -ArgList @('feature', 'show', '--namespace', $featureNs, '--name', $featureName, '--query', 'properties.state', '-o', 'tsv') -Text -AllowFail
$featureState = if (Test-AzFailed $feature) { 'NotFound' } else { $feature }
$featureRequested = $false
if ($Apply -and $featureState -in @('NotRegistered', 'Unregistered', 'Unregistering')) {
    $r = Invoke-Az -ArgList @('feature', 'register', '--namespace', $featureNs, '--name', $featureName) -AllowFail
    $featureRequested = -not (Test-AzFailed $r)
    $featureState = 'Registering'
}

if ($Apply) {
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    do {
        $states = Get-ProviderStates
        $feat = Invoke-Az -ArgList @('feature', 'show', '--namespace', $featureNs, '--name', $featureName, '--query', 'properties.state', '-o', 'tsv') -Text -AllowFail
        if (-not (Test-AzFailed $feat)) { $featureState = $feat }
        $pending = @($providers | Where-Object { $states[$_] -ne 'Registered' })
        $featureOk = $featureState -in @('Registered', 'NotFound')
        if ($pending.Count -eq 0 -and $featureOk) { break }
        Start-Sleep -Seconds 20
    } while ((Get-Date) -lt $deadline)
    if ($featureState -eq 'Registered') { $null = Invoke-Az -ArgList @('provider', 'register', '--namespace', $featureNs) -AllowFail }  # propagate the feature to the provider
}

$providerStates = [ordered]@{}
foreach ($p in $providers) { $providerStates[$p] = $(if ($states.ContainsKey($p)) { $states[$p] } else { 'Unknown' }) }
$notRegistered = @($providerStates.Keys | Where-Object { $providerStates[$_] -ne 'Registered' })
$ev = @{
    providers = $providerStates; providersNotRegistered = $notRegistered; providersRegistrationRequested = $requested
    documentIntelligenceFeature = @{ namespace = $featureNs; name = $featureName; state = $featureState; registrationRequested = $featureRequested }
    mode = $(if ($Apply) { 'apply' } else { 'plan (read-only; nothing requested)' })
    note = 'NotFound means the feature flag does not exist (the region may already be generally available); PR-03 is the real test.'
}

if (-not $Apply) {
    $null = Write-ProbeResult -Id 'PR-02' -Status info -Verdict "Plan only. Would register: $($notRegistered -join ', '); feature $featureName is $featureState$(if ($featureState -in 'NotRegistered','Unregistered') { ' and WOULD be requested' })." -Evidence $ev
    return
}
if ($notRegistered.Count -eq 0 -and $featureState -in @('Registered', 'NotFound')) {
    $null = Write-ProbeResult -Id 'PR-02' -Status pass -Verdict "All $($providers.Count) providers Registered; Document Intelligence feature state: $featureState." -Evidence $ev
}
else {
    $null = Write-ProbeResult -Id 'PR-02' -Status pending -Verdict "Registration still pending after $WaitSeconds s (providers: $($notRegistered -join ', '); feature $featureState). Wait and re-run this probe; do not work around it." -Evidence $ev `
        -OnFailure 'Registration pending: wait (poll with cap, then report); no workaround.'
}
