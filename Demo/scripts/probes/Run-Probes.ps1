#requires -Version 7.0
<#
.SYNOPSIS  Orchestrates the CS22 phase-0 probes and writes the Gate G0 evidence summary.
.DESCRIPTION
    Private-network probe estate (an earlier revision decision): VNet, five private endpoints with private DNS, Container Apps environment and the in-VNet `ops-runner` job, VNet-integrated Flex.
    The operator is an interactive MFA user: sign in once (az login); an expired token triggers one interactive re-login; every REST call fetches a fresh token when the cached one is near expiry.
    Stages
      Plan       (default, READ-ONLY toward Azure/Entra) tenant guard, PR-01 check, PR-02 plan, PR-10 billing/policy (all scopes), bicep build and what-if, cost statement.
      Provision  (needs -Apply) PR-02 registrations, Entra throwaway objects, probe infrastructure (APIM Developer + core), runtime configuration (in-VNet SQL users and blob through the
                 ops-runner, Function One Deploy), Foundry connections and agents.
      Probes     runs PR-03 .. PR-09 and PR-11 against the provisioned probe estate, then PR-10 again (Phase Final: effect matrix versus observed publicNetworkAccess) and writes out/g0-summary.json.
      All        Provision then Probes.
    The deployer owns the Impactful-Action Gate: run -Stage Plan, show the output and the expected cost (APIM Developer about USD 0.0658 per hour + five private endpoints about USD 0.05 per hour)
    and the registration requests, obtain explicit approval, then run with -Apply. Delete the probe group in the same session with ./Remove-ProbeResources.ps1 -Confirm:$false.
    -NatGateway attaches a NAT gateway (egress fallback, about USD 36 per month); -DefaultOutboundAccess:$false sets the stricter explicit subnet setting.
    Outputs: out/results/PR-xx.json (status, evidence, timestamp, verdict), out/state.json (non-secret), out/manifest.json (Entra object IDs), out/g0-summary.json.
    No secret is written anywhere; the probe user password is generated at run time into a DPAPI-protected local file under %LOCALAPPDATA%\cs22-probe only.
.EXAMPLE
    ./Run-Probes.ps1 -NotifyEmail you@example.com                         # plan only
    ./Run-Probes.ps1 -NotifyEmail you@example.com -Stage All -Apply       # after approval
    ./Run-Probes.ps1 -NotifyEmail you@example.com -Stage Probes -Only PR-04,PR-08
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$NotifyEmail,
    [ValidateSet('Plan', 'Provision', 'Probes', 'All')][string]$Stage = 'Plan',
    [switch]$Apply,
    [string[]]$Only,
    [string]$TenantId,
    [int]$ModelCapacity = 50,
    [switch]$SkipInteractive,
    [switch]$TryScriptedBrowser,
    [switch]$SkipPipInstall,
    [switch]$NatGateway,
    [bool]$DefaultOutboundAccess = $true
)
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/ProbeCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/ProbeEntra.ps1')
$probes = Join-Path $PSScriptRoot 'probes'

if (($Stage -in 'Provision', 'All') -and -not $Apply) { throw "-Stage $Stage creates resources and Entra objects: pass -Apply after the Impactful-Action Gate approval (run -Stage Plan first)." }
Initialize-ProbeOut
$common = @{}
if ($TenantId) { $common.TenantId = $TenantId }
# network-shape switches forwarded to New-ProbeInfra.ps1 (NAT gateway is the PR-11 egress fallback; default-outbound-access is set explicitly)
$infraSwitches = @{ DefaultOutboundAccess = $DefaultOutboundAccess }
if ($NatGateway) { $infraSwitches.NatGateway = $true }
$infraParams = @{ NotifyEmail = $NotifyEmail; ModelCapacity = $ModelCapacity } + $infraSwitches

function Invoke-Probe {
    param([string]$Id, [string]$Script, [hashtable]$Params = @{})
    if ($Only -and ($Only -notcontains $Id)) { return }
    Write-Step "---- $Id ----"
    try { & (Join-Path $probes $Script) @Params @common }
    catch {
        $null = Write-ProbeResult -Id $Id -Status blocked -Verdict "Probe script error (not a feature verdict): $(Hide-Secrets $_.Exception.Message)" -Evidence @{ scriptStack = (Hide-Secrets $_.ScriptStackTrace) }
    }
}

function Invoke-Guarded {
    <# D2 (G0 report): PR-01, PR-02 and PR-10 used to be called directly, so one error (D1) aborted the Plan and Provision stages before anything else ran.
       This runs a probe script ignoring the -Only filter (these are stage preconditions), records a `blocked` result with the error on a throw, and CONTINUES. #>
    param([string]$Id, [string]$Script, [hashtable]$Params = @{})
    try { & (Join-Path $probes $Script) @Params @common }
    catch {
        $null = Write-ProbeResult -Id $Id -Status blocked -Verdict "Probe script error (not a feature verdict): $(Hide-Secrets $_.Exception.Message)" -Evidence @{ scriptStack = (Hide-Secrets $_.ScriptStackTrace) }
        Write-Warn "$Id failed with a script error and was recorded as blocked; the stage continues."
    }
}

function Write-G0Summary {
    $ids = 'PR-01', 'PR-02', 'PR-03', 'PR-04', 'PR-05', 'PR-06', 'PR-07', 'PR-08', 'PR-09', 'PR-10', 'PR-11'
    $res = [ordered]@{}
    foreach ($i in $ids) { $r = Read-ProbeResult -Id $i; $res[$i] = if ($r) { $r.status } else { 'not-run' } }
    $required = 'PR-01', 'PR-02', 'PR-03', 'PR-04', 'PR-05', 'PR-07', 'PR-08', 'PR-10', 'PR-11'
    $p10 = Read-ProbeResult -Id 'PR-10'; $p11 = Read-ProbeResult -Id 'PR-11'
    $stopUser = @()
    foreach ($x in @($p10, $p11)) {
        if ($x) { $e = Get-Prop $x 'evidence'; if ((Get-Prop $e 'stopForUser' $false) -or (Get-Prop $e 'stopForUserInput' $false)) { $stopUser += [string]$x.id } }
    }
    $verdict = if ($res['PR-03'] -in 'fail') { 'STOP: PR-03 (Document Intelligence) failed; return to the user, no further build phase starts.' }
    elseif ($stopUser.Count) { "STOP FOR USER INPUT (design-level): $($stopUser -join ', ') - a planned-public service forced private, a failed Flex deploy with private storage or a blocking deny; this is not a fallback." }
    elseif (@($required | Where-Object { $res[$_] -in 'fail', 'blocked' }).Count) { "FAIL: $((@($required | Where-Object { $res[$_] -in 'fail','blocked' })) -join ', ') did not pass and have no recorded in-decision fallback yet." }
    elseif (@($required | Where-Object { $res[$_] -in 'not-run', 'pending', 'info' }).Count) { "PENDING: $((@($required | Where-Object { $res[$_] -in 'not-run','pending','info' })) -join ', ') not complete." }
    elseif (@($required | Where-Object { $res[$_] -eq 'fallback' }).Count) { 'PASS WITH FALLBACK: see the fallback fields of the listed probes.' }
    else { 'PASS' }
    $p4 = Read-ProbeResult -Id 'PR-04'; $p7 = Read-ProbeResult -Id 'PR-07'; $p9 = Read-ProbeResult -Id 'PR-09'; $p8 = Read-ProbeResult -Id 'PR-08'; $p6 = Read-ProbeResult -Id 'PR-06'
    $g0 = [ordered]@{
        generatedUtc = (Get-Date).ToUniversalTime().ToString('o'); verdictSuggestion = $verdict; probeStatus = $res
        note = 'Suggestion only: the deployer records the G0 verdict. PR-03 failure returns control to the user; a forced-private Foundry account or a failed Flex-with-private-storage deploy is a stop for user input.'
        recorded = [ordered]@{
            apimTierVerdict = $(if ($p4) { "Developer: $($p4.status) - $($p4.verdict)" } else { 'PR-04 not run' })
            quotaOutcome = $(if ($p4) { Get-Prop $p4.evidence 'quotaOutcome' } else { $null })
            narrowestFoundryDataPlaneRole = Get-StateValue 'azure.dataPlaneRole'
            narrowestAcsRole = Get-StateValue 'azure.acsRole'
            dtsSku = Get-StateValue 'azure.dtsSku'
            signingMethod = Get-StateValue 'azure.signingMethod'
            operatorInteractiveMfa = Get-StateValue 'azure.operatorInteractiveMfa'
            immutabilityBlocksDeletion = 'recorded by Remove-ProbeResources.ps1 in PR-08.json evidence.checks.immutability.immutabilityRgDelete'
            promptShields = $(if ($p6) { "$($p6.status): $($p6.verdict)" } else { 'PR-06 not run' })
            pr10 = $(if ($p10) { @{ status = $p10.status; verdict = $p10.verdict; implications = (Get-Prop $p10.evidence 'iacCostTeardownImplications'); billing = (Get-Prop $p10.evidence 'billingInterpretation'); effectMatrix = (Get-Prop $p10.evidence 'effectMatrix'); enumeration = (Get-Prop $p10.evidence 'enumeration') } } else { 'PR-10 not run' })
            pr11 = $(if ($p11) { @{ status = $p11.status; verdict = $p11.verdict; egressNeedsNatGateway = (Get-Prop (Get-Prop (Get-Prop $p11.evidence 'checks') 'egress') 'egressNeedsNatGateway'); flexDeploy = (Get-StateValue 'azure.flexDeploy'); opsRunnerPing = (Get-StateValue 'azure.opsRunnerPing')
                        publicNetworkAccessAfterCreate = (Get-StateValue 'azure.pna.afterCreate'); publicNetworkAccessAtEnd = (Get-StateValue 'azure.pna.atEnd'); deletionOrder = 'recorded by Remove-ProbeResources.ps1 in PR-11.json evidence.deletionOrder' } } else { 'PR-11 not run' })
            toolsTokenAsIssuedToManagedIdentity = Get-StateValue 'azure.observedToolsToken'
            audiencesInUse = @{ tools = Get-StateValue 'entra.toolsAudience'; platform = Get-StateValue 'entra.platformAudience'; workbench = Get-StateValue 'entra.workbenchAudience'; tenantQualified = Get-StateValue 'entra.usedTenantQualifiedAudience' }
            policyVariant = Get-StateValue 'azure.policyVariant'; packPolicySha256 = Get-StateValue 'azure.policySha256Pack'; appliedPolicySha256 = Get-StateValue 'azure.policySha256Applied'
            foundryConnectionMethod = Get-StateValue 'azure.connections'
        }
        cleanup = 'Run ./Remove-ProbeResources.ps1 -Confirm:$false in the same session (probe APIM bills hourly); then confirm out/results/T04-CLEANUP.json is pass.'
    }
    Set-Content -Path (Join-Path $script:OutDir 'g0-summary.json') -Value (ConvertTo-SafeJson $g0) -Encoding utf8
    Write-Host ''
    Write-Host ('{0,-8} {1}' -f 'Probe', 'Status') -ForegroundColor Cyan
    foreach ($k in $res.Keys) { Write-Host ('{0,-8} {1}' -f $k, $res[$k]) }
    Write-Host ''
    Write-Host "G0 suggestion: $verdict" -ForegroundColor $(if ($verdict -like 'PASS*') { 'Green' } elseif ($verdict -like 'PENDING*') { 'Yellow' } else { 'Red' })
    Write-Host "Evidence: $(Join-Path $script:OutDir 'g0-summary.json') and out/results/*.json. Remember: ./Remove-ProbeResources.ps1 -Confirm:`$false in this session." -ForegroundColor Yellow
}

# ------------------------------------------------------------------------------------------------------------ preflight
foreach ($t in 'az', 'python') { if (-not (Get-Command $t -ErrorAction SilentlyContinue) -and -not ($t -eq 'python' -and (Get-Command python3 -ErrorAction SilentlyContinue))) { throw "Required tool not found on PATH: $t" } }
Write-Host "CS22 phase-0 probes. Stage=$Stage Apply=$([bool]$Apply). Tenant prefix $($script:Const.TenantPrefix), subscription $($script:Const.SubscriptionId), region $($script:Const.Location), probe RG $($script:Const.ResourceGroup)." -ForegroundColor Cyan

# ------------------------------------------------------------------------------------------------------------ Plan (always cheap and read-only)
if ($Stage -eq 'Plan') {
    Invoke-Guarded -Id 'PR-01' -Script 'Probe-PR01-Context.ps1' -Params @{ NotifyEmail = $NotifyEmail }
    Invoke-Guarded -Id 'PR-02' -Script 'Probe-PR02-Registrations.ps1'
    Invoke-Guarded -Id 'PR-10' -Script 'Probe-PR10-BillingPolicy.ps1'
    Invoke-Guarded -Id 'T01-INFRA-PLAN' -Script 'New-ProbeInfra.ps1' -Params $infraParams
    Write-Host ''
    Write-Host 'PLAN ONLY: nothing was created, registered or changed. Review out/results/*.json and out/whatif-summary.json, state the cost, get explicit approval, then run with -Stage All -Apply.' -ForegroundColor Yellow
    Write-Host "Cost: APIM Developer about USD $($script:Const.ApimHourlyUsd)/hour + five private endpoints about USD $([math]::Round(5 * $script:Const.PrivateEndpointHourlyUsd, 3))/hour$(if ($NatGateway) { ' + NAT gateway' }). Registrations that would be requested are listed in PR-02.json. Entra objects to be created: 4 app registrations (tf-demo-smoke, tf-workbench-demo, tf-agent-tools-demo, tf-platform-demo), their service principals, 1 probe user, app-role grants. The operator signs in interactively with MFA; PR-09 needs the operator at the keyboard." -ForegroundColor Yellow
    return
}

# ------------------------------------------------------------------------------------------------------------ Provision
if ($Stage -in 'Provision', 'All') {
    Invoke-Guarded -Id 'PR-01' -Script 'Probe-PR01-Context.ps1' -Params @{ NotifyEmail = $NotifyEmail }
    Invoke-Guarded -Id 'PR-02' -Script 'Probe-PR02-Registrations.ps1' -Params @{ Apply = $true }
    Invoke-Guarded -Id 'PR-10' -Script 'Probe-PR10-BillingPolicy.ps1'
    $pr10 = Read-ProbeResult -Id 'PR-10'
    if ($pr10 -and $pr10.status -eq 'fail') { Write-Warn 'PR-10 reports a billing or policy problem. Continuing, but the deployer must read PR-10.json; a deny policy may block probe resources too.' }
    $pr02 = Read-ProbeResult -Id 'PR-02'
    if ($pr02 -and $pr02.status -eq 'pending') { Write-Warn 'PR-02 is pending (a provider or the Document Intelligence feature is still registering). Provisioning continues; PR-03 will wait or report pending.' }
    $null = Connect-ProbeContext @common
    $null = Initialize-ProbeRun -NotifyEmail $NotifyEmail
    New-ProbeEntraApps
    & (Join-Path $probes 'New-ProbeInfra.ps1') -NotifyEmail $NotifyEmail -ModelCapacity $ModelCapacity -Apply @infraSwitches @common
    $rt = @{}; if ($SkipPipInstall) { $rt.SkipPipInstall = $true }
    & (Join-Path $probes 'Initialize-ProbeRuntime.ps1') -Phase Core @rt @common
    Invoke-Guarded -Id 'PR-01' -Script 'Probe-PR01-Context.ps1' -Params @{ NotifyEmail = $NotifyEmail; Phase = 'Final' }
    & (Join-Path $probes 'Initialize-ProbeRuntime.ps1') -Phase Apim @common
    & (Join-Path $probes 'Initialize-ProbeRuntime.ps1') -Phase Foundry @rt @common
}

# ------------------------------------------------------------------------------------------------------------ Probes
if ($Stage -in 'Probes', 'All') {
    if (-not (Test-ProbeInfraReady)) { throw 'The probe estate is not provisioned (no state and nothing to rebuild it from). Run -Stage Provision -Apply first.' }
    $sp = @{}; if ($SkipPipInstall) { $sp.SkipPipInstall = $true }
    Invoke-Probe -Id 'PR-03' -Script 'Probe-PR03-DocIntelligence.ps1' -Params $sp
    $pr03 = Read-ProbeResult -Id 'PR-03'
    if ($pr03 -and $pr03.status -eq 'fail' -and (-not $Only)) {
        Write-Warn 'PR-03 FAILED: STOP the whole demo build (no fallback). Remaining probes are skipped; return control to the user. Clean up with ./Remove-ProbeResources.ps1 -Confirm:$false.'
        Write-G0Summary
        return
    }
    Invoke-Probe -Id 'PR-04' -Script 'Probe-PR04-McpChain.ps1'
    Invoke-Probe -Id 'PR-05' -Script 'Probe-PR05-StructuredOutput.ps1'
    Invoke-Probe -Id 'PR-06' -Script 'Probe-PR06-PromptShields.ps1'
    Invoke-Probe -Id 'PR-07' -Script 'Probe-PR07-AcsEmail.ps1' -Params @{ NotifyEmail = $NotifyEmail }
    Invoke-Probe -Id 'PR-08' -Script 'Probe-PR08-IdentityRuntime.ps1'
    Invoke-Probe -Id 'PR-11' -Script 'Probe-PR11-PrivateNetwork.ps1'
    $p9 = @{}; if ($SkipInteractive) { $p9.SkipInteractive = $true }; if ($TryScriptedBrowser) { $p9.TryScriptedBrowser = $true }
    Invoke-Probe -Id 'PR-09' -Script 'Probe-PR09-StepUpAuth.ps1' -Params $p9
    # PR-10 again now that the services exist: compares the effect matrix with the publicNetworkAccess that was actually observed (D4 plus plan K8).
    Invoke-Probe -Id 'PR-10' -Script 'Probe-PR10-BillingPolicy.ps1' -Params @{ Phase = 'Final' }
    Write-G0Summary
}
