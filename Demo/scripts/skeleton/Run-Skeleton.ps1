#requires -Version 7.5
<#
.SYNOPSIS
    Walking-skeleton harness of the CS22 demo: deploys the REAL IaC with the extraction agent only, runs the eleven Gate GS checks of Details section 16, rehearses the teardown and writes the verdict.
.DESCRIPTION
    Run by the DEPLOYER as the interactive MFA operator, behind the Impactful-Action Gate. The developer who wrote it made no Azure call. Phases (run them in order, or `-Phase All`):

      Preflight  tools (azd >= 1.12, az, pwsh >= 7.5, python >= 3.12, uv, Bicep), the tenant of AZURE_TENANT_ID, subscription, providers, gpt-5.1 GlobalStandard quota (DEV-095, GPT-5.1 fallback 2026-11-28; 500 general + 250 exam = 750K TPM; MODEL_CAPACITY_GENERAL=250 in the session is the low-quota fallback and needs 500), leftovers. Read-only.
      Env        azd environment (default `skel`): subscription, swedencentral, NOTIFY_EMAIL, DEMO_AGENTS=extraction, persona users off, DEMO_WARM=true (DEV-084: a fresh estate is provisioned WARM from the start, so GS-05 needs no
                 second provision; -NoWarmFromStart keeps the old cold first provision). Local files only.
      WhatIf     GATE A: runs the preprovision hook (three Entra app registrations, FOUNDRY_NAME_SALT, and since DEV-065 the resource group, the estate ACR and the pinned ClamAV import by digest), then the ARM validate (with the real salt) and the what-if of the real IaC (group and registry show NoChange); prints it with the cost line. Nothing else is created.
      Provision  GATE B: `azd provision` (slow: API Management Developer, 30 to 60 minutes; hooks included).
      WhatIf2    second what-if (must show only the known-noise list), live cost guardrails (K1, K2, K4), GS-01.
      Deploy     GATE C: proves the azd workflow package carries tfdemo_common/auth.py, `azd deploy` of workflow, docs-service and mcp-adapters (fallback: -AllowFallback), health, agent verify. The postdeploy hook (agents) runs ONCE,
                 after the last service (DEV-088: azd runs that project-level hook after every `azd deploy <service>`; the earlier services defer it with DEMO_DEFER_POSTDEPLOY=true).
      Hp1        GATE D (first use): skeleton client job; HP-1 presentation to EXTRACTED (GS-04).
      Function   GS-03.     Security  GS-06 and GS-10 (T1, T4, T5, role listing, egress).     Private  GS-08.     Closed  GS-09 (T13).     Policy  GS-11.
      Pr04       GATE E (second provision): GS-02 (agent A 200, C 403 (role first, off the allow-list), B 401 (no role), no token 401, stopped 403, still stopped after provision, re-arm). DEV-078: the re-arm is always attempted
                 once a stop was requested, and verified by an ARM read of the named value; it fails loudly when it cannot be verified. DEV-087: in reuse mode the second provision is SKIPPED when infra and hooks have the content
                 hash of the provision whose "does not re-arm" sub-check already passed on this estate; that result is reused with its run id (a changed hash or a fresh estate runs it).
      Cold       GS-05 (rules: the demo runs warm, and the SQL resume case is not tested). The estate must be warm: DEMO_WARM=true and minReplicas >= 1 on all SIX apps with `warm: true` (docs-service, mcp-adapters
                 and the four simulators). A fresh estate already is (Env set DEMO_WARM=true before the first provision): GS-05 only VERIFIES that, records it (`warm` in out/estate.json), runs warm-up.ps1 and the GATING run
                 (first request to first tool <= 90 s; needs_human accepted). Only an estate that is not warm (provisioned cold) gets the DEMO_WARM `azd provision`. The fully cold figure is information only, from the first HP-1 upload
                 of GS-04 (no extra wait). DEMO_WARM stays true while the estate stays; the Teardown phase (postdown) resets it.
      Parallel   (default for -Phase All and -ReuseEstate, opt out with -Sequential; needs -AssumeApproved) after Deploy the phases run as two lanes at the same time, each a separate pwsh process with its own log and result records:
                 chain = Hp1 > Function > Pr04 > Cold, independent = Closed > Policy > Security > Private. Dependencies (read from the code): GS-10 and GS-08 read the HP-1 evidence and GS-08 seeds the database HP-1 writes, so Private
                 starts and GS-10 is written after HP-1; the second provision of Pr04 waits for the independent lane. Details in lib/SkeletonLanes.ps1. Logs: out/logs/lane-<lane>.log, out/logs/phase-<Phase>.log; states: out/lanes.
      Reprovision  reuse mode only (-ReuseEstate): an incremental `azd provision` on the kept estate when infra/** or the hooks changed since the last recorded provision (records the new content hash).
      Teardown   GATE F: `azd down --force --purge`, postdown, Entra removal, verify-teardown (GS-07).
      Summary    writes out/gate-gs-summary.json and .md: PASS only when all eleven checks pass, each the latest result on the SAME estate; it says which invocation produced which result.
      Cleanup    safety net after an aborted run (client job, throwaway agent B, temporary role, kill switch running, verified by an ARM read).

    Estate reuse mode (project decision): `-ReuseEstate` keeps the estate between runs. Fresh run keeping the estate: `-Phase All -ReuseEstate` (or just `-ReuseEstate`) with no estate yet. Later runs skip Gate A and the fresh-estate
    parts, run `azd provision` only when infra or the hooks changed (content hash in out/estate.json), `azd deploy` only for the services whose source changed, and re-run only `-Checks` (default: the checks whose latest result is not
    `pass`). GS-07 and the teardown run only with `-Teardown` (the final run). See Demo/scripts/skeleton/README.md and lib/SkeletonReuse.ps1.

    Every result is a JSON file under Demo/scripts/skeleton/out/ (gitignored). No token, password, key or document text is written. Locale-safe: invariant culture, exit codes and JSON only.
    Signing method: recorded-interactive. No gate is signed in the skeleton and no password flow is used.
.PARAMETER AuthMode
    `Interactive` (the MFA operator, the default when DEMO_AUTH_MODE is unset) or `Spn` (the certificate service principal tf-demo-deployer-<env>: no MFA prompt; needs DEMO_DEPLOYER_CLIENT_ID and
    DEMO_DEPLOYER_CERT_THUMBPRINT, see Demo/scripts/identity/README.md). Sets DEMO_AUTH_MODE for this run. In Spn mode the harness signs `az` AND `azd` in with the certificate. Gate signing is unchanged
    (recorded-interactive): no persona signs in.
.PARAMETER AssumeApproved
    Skips the typed YES of every gate; needs -ApprovalRef (the recorded deployer approval). Without it every gate asks at the keyboard.
.PARAMETER ReuseEstate
    Keep the estate between runs (see the description). Without it the runner behaves exactly as before (`-Phase All` ends with the teardown).
.PARAMETER Checks
    With -ReuseEstate: the checks to re-run on the kept estate, for example `-Checks GS-02,GS-04` (default: the checks whose latest result on this estate is not `pass`). GS-07 is not selectable: use -Teardown.
.PARAMETER Teardown
    With -ReuseEstate: add the Teardown phase (GS-07), the final run. Without it the estate is kept.
.PARAMETER ForceProvision
    With -ReuseEstate: run the incremental `azd provision` even when infra and hooks are unchanged.
.PARAMETER ForceDeploy
    With -ReuseEstate: `azd deploy` the three services even when their sources are unchanged.
.PARAMETER Sequential
    Opt out of the parallel lanes (see Parallel above): every phase runs one after the other in this process, as before. Also the behaviour when -AssumeApproved is not given (a lane has no keyboard for the gates).
.PARAMETER NoWarmFromStart
    Fresh estate only: keep the old cold first provision (DEMO_WARM=false); GS-05 then asks for the DEMO_WARM provision itself.
.PARAMETER AdoptInfraHash
    With -ReuseEstate, an explicit decision of the coordinator: the infra and hooks content hash changed, but the change does not alter what a provision does to the estate (for example a hook library that only changed how it reads
    logs or retries). The new hash is recorded as the hash of the last provision WITHOUT provisioning (out/estate.json `provisionAdopted` keeps the old and the new hash, the time and the approval reference; behind the Impactful-Action
    Gate), so the run neither re-provisions nor re-runs GS-01 and the second provision of GS-02 for that change. The proof of "no re-arm" and the client job are carried over to the new hash.
.NOTES
    EXIT CODE (observation O-1 of an earlier run): 1 = the run STOPPED on an error (a gate was refused, a phase threw, a lane failed). 0 and 2 apply only to a run that wrote the Gate GS summary (the Summary phase): 0 when the verdict is PASS,
    or when every check passes except GS-07 in a reuse run without -Teardown (GS-07 runs only in the final `-ReuseEstate -Teardown` run: pending by design); 2 when the verdict is FAIL (any other check is not `pass`). A run
    of single phases that does not reach the Summary phase exits 0 as before. Read the per-check results in out/gate-gs-summary.json.
    INTERNAL: -Lane, -LanePhases, -InvocationId and -LaneWaitHp1 are set by the parent run for its lane children; do not pass them.
.EXAMPLE
    pwsh -File Demo/scripts/skeleton/Run-Skeleton.ps1 -Phase Preflight
    pwsh -File Demo/scripts/skeleton/Run-Skeleton.ps1 -Phase All
    pwsh -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -AssumeApproved -ApprovalRef <ref> -ReuseEstate                 # (a) fresh run that KEEPS the estate (no estate yet), then every later run
    pwsh -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -AssumeApproved -ApprovalRef <ref> -ReuseEstate -Checks GS-02,GS-04   # (b) targeted re-run on the kept estate
    pwsh -File Demo/scripts/skeleton/Run-Skeleton.ps1 -AuthMode Spn -AssumeApproved -ApprovalRef <ref> -ReuseEstate -Teardown            # (c) final run: remaining checks, then the teardown (GS-07)
#>
[CmdletBinding()]
param(
    [ValidateSet('Preflight', 'Env', 'WhatIf', 'Provision', 'Reprovision', 'WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold', 'Teardown', 'Summary', 'Cleanup', 'All')]
    [string[]]$Phase = @('Preflight'),
    [ValidatePattern('^[a-z0-9][a-z0-9-]{1,14}$')][string]$EnvironmentName = 'skel',
    [ValidateSet('', 'Interactive', 'Spn')][string]$AuthMode = '',
    [string]$NotifyEmail = $env:NOTIFY_EMAIL,   # default: the NOTIFY_EMAIL setting (process environment, else the azd environment file); the Env phase stops when neither holds one
    [switch]$AssumeApproved,
    [string]$ApprovalRef = '',
    [switch]$AllowFallback,
    [switch]$SkipProvisionAgain,
    [switch]$SkipColdWait,   # obsolete (GS-05 no longer waits for SQL to pause); accepted and ignored
    [switch]$SkipWarmupVariant,
    [int]$ColdThresholdSeconds = 90,
    [int]$MaxColdMinutes = 100,   # obsolete, as -SkipColdWait
    [switch]$ReuseEstate,
    [string[]]$Checks = @(),
    [switch]$Teardown,
    [switch]$ForceProvision,
    [switch]$ForceDeploy,
    [switch]$Sequential,
    [switch]$NoWarmFromStart,
    [switch]$AdoptInfraHash,
    [string]$Lane = '',
    [string]$LanePhases = '',
    [string]$InvocationId = '',
    [switch]$LaneWaitHp1
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'lib/SkeletonCommon.ps1')
. (Join-Path $PSScriptRoot 'lib/SkeletonPreflight.ps1')
. (Join-Path $PSScriptRoot 'lib/SkeletonProvision.ps1')
. (Join-Path $PSScriptRoot 'lib/SkeletonClient.ps1')
. (Join-Path $PSScriptRoot 'lib/SkeletonChecks.ps1')
. (Join-Path $PSScriptRoot 'lib/SkeletonTeardown.ps1')
. (Join-Path $PSScriptRoot 'lib/SkeletonLanes.ps1')
. (Join-Path $PSScriptRoot 'lib/SkeletonReuse.ps1')

if ($AuthMode) { $env:DEMO_AUTH_MODE = $AuthMode }
$null = Get-DemoAuthMode   # a mistyped DEMO_AUTH_MODE stops here, before any phase
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Set-InvariantCulture
Set-Location (Get-DemoRoot)   # azd runs against Demo/azure.yaml
$script:ClientReady = $false
$script:ReusePlan = $null
$runnerPath = $PSCommandPath   # the lane children run this very script
if (-not $ReuseEstate -and ($Checks.Count -gt 0 -or $Teardown -or $ForceProvision -or $ForceDeploy)) { Write-Host 'STOPPED: -Checks, -Teardown, -ForceProvision and -ForceDeploy belong to -ReuseEstate (the full mode always ends with the Teardown phase; run -Phase Teardown for it alone).' -ForegroundColor Red; exit 1 }
if (-not $PSBoundParameters.ContainsKey('Phase') -and $ReuseEstate) { $Phase = @('All') }   # -ReuseEstate alone means the reuse sequence
if ($AdoptInfraHash -and -not $ReuseEstate) { Write-Host 'STOPPED: -AdoptInfraHash belongs to -ReuseEstate (it records a new infra and hooks hash on a kept estate).' -ForegroundColor Red; exit 1 }
if ($SkipColdWait -or $PSBoundParameters.ContainsKey('MaxColdMinutes')) { Write-Host 'NOTE: -SkipColdWait and -MaxColdMinutes are obsolete: GS-05 no longer waits for SQL to pause.' -ForegroundColor Yellow }
if ($Lane) {
    # a lane child of a parallel run: the phases of its lane only, the invocation id and the approval of the parent, no keyboard (the parent created the client job and signed az and azd in)
    if ($Lane -notin $script:SkelLanePhases.Keys -or -not $LanePhases -or -not $AssumeApproved) { Write-Host 'STOPPED: -Lane is internal (set by the parent run of Run-Skeleton.ps1) and needs -LanePhases and -AssumeApproved.' -ForegroundColor Red; exit 1 }
    $Phase = @($LanePhases -split ',' | Where-Object { $_ })
    foreach ($lp in $Phase) { if ($lp -notin $script:SkelLanePhases[$Lane]) { Write-Host "STOPPED: phase '$lp' does not belong to lane '$Lane'." -ForegroundColor Red; exit 1 } }
    $script:ClientReady = $true
}
$null = Set-SkelInvocation -Mode $(if ($ReuseEstate) { 'reuse' } else { 'full' }) -Id $InvocationId
$script:GateSummary = $null

function Confirm-Gate {
    param([string]$Action, [string[]]$Details)
    return (Confirm-SkelAction -Action $Action -Details $Details -ApprovalRef $ApprovalRef -AssumeApproved:$AssumeApproved)
}

function Initialize-ClientOnce {
    <# GATE D: the first use of the skeleton client job creates it. Reuse mode: a client job that exists and was created for the current provision hash is kept (no gate, no PUT); a provision that changed infra or hooks
       (the ops-runner image, the identities) re-creates it. #>
    if ($script:ClientReady) { return }
    $provHash = ''
    $est = Read-SkelEstate
    if ($est -and $est.ContainsKey('provision') -and $est.provision) { $provHash = [string]$est.provision.hash }
    if ($ReuseEstate -and $est -and $est.ContainsKey('clientJob') -and $est.clientJob -and [string]$est.clientJob.provisionHash -eq $provHash) {
        $rg = Get-DemoResourceGroup -Environment $EnvironmentName
        $job = Get-SkelJobResource -ResourceGroup $rg -JobName (Get-SkelClientJobName -Environment $EnvironmentName)
        if (-not (Test-AzFailed $job.Body)) { Write-Step 'The skeleton client job of this estate exists and is current: not re-created (reuse mode).'; $script:ClientReady = $true; return }
    }
    $null = Confirm-Gate -Action 'Create the skeleton client job and run the test mutations of Gate GS' -Details @(
        "creates job job-skel-client-$EnvironmentName (SKELETON-ONLY, same environment as the ops-runner, identities id-ops-runner, id-workbench, id-workflow; deleted at teardown)",
        'it registers the HP-1 presentation as the workbench would, sets the kill switch as the workflow writer, runs the T4 and T5 negative tests and reads SQL counts; its only SQL write is the calendar coverage of the skeleton database',
        'GS-02 later creates two throwaway agents (project B = examination without the role, project C = sharia, which gets the Tools.Extraction role BEFORE its first token) and removes the grant and both agents afterwards')
    $null = Initialize-SkelClientJob -Environment $EnvironmentName
    $null = Set-SkelEstateClientJob -ProvisionHash $provHash
    $script:ClientReady = $true
}

function New-ReusePlan {
    <# Reads the facts (read-only: the resource group, the record, the hashes, the latest result of each check on this estate) and returns the plan of Get-SkelReusePlan. #>
    $null = Connect-DemoContext
    $rg = Get-DemoResourceGroup -Environment $EnvironmentName
    $exists = [bool](Get-DemoResourceGroupExists -Name $rg)
    $rec = Read-SkelEstate
    $salt = ''
    if ($exists) { try { Sync-SkelEnv -Environment $EnvironmentName; $salt = [string](Get-EnvValue -Name 'FOUNDRY_NAME_SALT' -Default '') } catch { $salt = '' } }
    $assess = Get-SkelReuseAssessment -Record $rec -ResourceGroupExists $exists -AzdSalt $salt -Environment $EnvironmentName
    $status = @{}; foreach ($c in @((Get-GateSummary).checks)) { $status[$c.id] = [string]$c.status }
    $hp1Usable = Test-SkelHp1Usable -Hp1 (Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'hp1-first.json')) -EstateId (Get-SkelEstateId)
    $infra = ''; $svcHashes = @{}
    if ($assess.state -eq 'match') { $infra = Get-SkelInfraHash; $svcHashes = Get-SkelServiceHashes }
    # DEV-082: a function that returns an empty array returns NOTHING, and `-RequestedChecks (<that call>)` binds $null (one element for @($null)): the plan then thought checks were requested and planned none. Wrapped in @(...).
    return (Get-SkelReusePlan -Assessment $assess -Record $rec -InfraHash $infra -ServiceHashes $svcHashes -CheckStatus $status -Hp1Usable $hp1Usable -RequestedChecks @(ConvertTo-SkelCheckIds -Checks $Checks) -Teardown:$Teardown -ForceProvision:$ForceProvision -ForceDeploy:$ForceDeploy)
}

function Resolve-Phases {
    param([string[]]$Requested)
    if ($Requested -contains 'All') {
        if ($ReuseEstate -and $script:ReusePlan) { return @($script:ReusePlan.phases) }
        return @('Preflight', 'Env', 'WhatIf', 'Provision', 'WhatIf2', 'Deploy', 'Hp1', 'Function', 'Security', 'Private', 'Closed', 'Policy', 'Pr04', 'Cold', 'Teardown', 'Summary')
    }
    return @($Requested)
}

$run = $null
$currentPhase = ''
try {
    if (-not $Lane -and (Test-DemoSpnMode) -and (@($Phase | Where-Object { $_ -ne 'Summary' }).Count -gt 0)) { Connect-DemoSpn -Azd }   # az and azd sign in with the certificate: no prompt (a lane child inherits the parent's isolated az and azd profiles)
    if ($ReuseEstate -and $Phase -contains 'All') {
        $script:ReusePlan = New-ReusePlan
        foreach ($l in (Format-SkelReusePlan -Plan $script:ReusePlan)) { Write-Host $l -ForegroundColor Cyan }
        if ($script:ReusePlan.mode -eq 'blocked') { throw "Reuse mode stopped: $($script:ReusePlan.reason)" }
        if ($script:ReusePlan.mode -eq 'incremental') {
            $null = New-SkelRun -Environment $EnvironmentName -ApprovalRef $ApprovalRef   # the run record of the estate (kept across the iterations)
            if ($script:ReusePlan.provision.run -and -not $ForceProvision) {
                if ($AdoptInfraHash) {
                    # an explicit decision of the coordinator: the infra or hooks changed in a way that does not alter what a provision does to the estate (for example a hook library that only changed how it reads logs)
                    $newHash = Get-SkelInfraHash
                    $null = Confirm-Gate -Action 'Adopt the current infra and hooks content hash as the hash of the last provision (NO provision runs)' -Details @(
                        'only for a change that does not alter what a provision does to the estate (log reading, retries, harness code under hooks/lib); the coordinator decides, not the harness',
                        "out/estate.json keeps the old hash, the new hash ($(Format-SkelShortHash $newHash)), the time and the approval reference in provisionAdopted; the skeleton client job and the proof of 'no re-arm' are carried over to the new hash",
                        'without this a provision (10 to 25 minutes), the second what-if, GS-01 and the second provision of GS-02 run for that change')
                    $adopted = Add-SkelEstateAdoptedHash -NewHash $newHash -ApprovalRef $ApprovalRef
                    if ($adopted) {
                        Write-Step "Infra and hooks hash adopted: $(Format-SkelShortHash ([string]$adopted.provisionAdopted[-1].fromHash)) -> $(Format-SkelShortHash $newHash) (no provision). Planning again."
                        $script:ReusePlan = New-ReusePlan
                        foreach ($l in (Format-SkelReusePlan -Plan $script:ReusePlan)) { Write-Host $l -ForegroundColor Cyan }
                    }
                }
                else { Write-Host "  hint      : if this change does not alter what a provision does to the estate (for example a hook library that only changed how it reads logs), -AdoptInfraHash records the new hash WITHOUT provisioning (a coordinator decision, behind the gate)." -ForegroundColor DarkCyan }
            }
        }
    }
    $phaseList = @(Resolve-Phases -Requested $Phase)
    $lanePlan = $null
    if (-not $Lane) {
        $lanePlan = Get-SkelLanePlan -Phases $phaseList -Sequential:$Sequential -AssumeApproved:([bool]$AssumeApproved -and [bool]$ApprovalRef)
        if (@($lanePlan.chain).Count -gt 0 -or @($lanePlan.independent).Count -gt 0) { foreach ($l in (Format-SkelLanePlan -Plan $lanePlan)) { Write-Host $l -ForegroundColor Cyan } }
        if ($lanePlan.parallel) { $phaseList = @($lanePlan.prefix) + @('Lanes') + @($lanePlan.suffix) }
    }
    else { $null = Initialize-SkelLaneState -Lane $Lane -Phases $phaseList }
    foreach ($p in $phaseList) {
        Write-Host ''
        Write-Host "######## Phase $p ########" -ForegroundColor Magenta
        $currentPhase = $p
        if ($Lane) { Set-SkelLanePhase -Lane $Lane -Phase $p -Status running }
        if ($p -notin 'Preflight', 'Env', 'Summary') { $run = Get-SkelRun; if (-not $run) { throw 'No run record: run the Env phase first.' }; if ($run.environment -ne $EnvironmentName) { throw "The run record is for environment '$($run.environment)', not '$EnvironmentName'." } }
        if ($p -notin 'Preflight', 'Env', 'WhatIf', 'Summary') { Sync-SkelEnv -Environment $EnvironmentName; $null = Connect-DemoContext }
        switch ($p) {
            'Preflight' { $r = Invoke-SkelPreflight -Environment $EnvironmentName; if ($r.status -ne 'pass') { throw 'Preflight failed: fix the failing items (out/results/GS-00-preflight.json) and run it again.' } }
            'Env' {
                $null = Connect-DemoContext
                if (-not $NotifyEmail) { $NotifyEmail = Get-DemoSetting -Name 'NOTIFY_EMAIL' -Required }
                $run = New-SkelRun -Environment $EnvironmentName -ApprovalRef $ApprovalRef
                $vals = Initialize-SkelEnv -Environment $EnvironmentName -NotifyEmail $NotifyEmail -ResourceGroupExists (Get-DemoResourceGroupExists -Name (Get-DemoResourceGroup -Environment $EnvironmentName)) -Warm:(-not $NoWarmFromStart)   # DEV-084: warm from the start
                Write-Step "Run $($run.runId): environment '$EnvironmentName', values: $((($vals.Keys | ForEach-Object { "$_=$($vals[$_])" }) -join ', '))"
            }
            'WhatIf' {
                $null = Connect-DemoContext; Sync-SkelEnv -Environment $EnvironmentName
                $null = Start-SkelEstate -Environment $EnvironmentName -ResourceGroupExists ([bool](Get-DemoResourceGroupExists -Name (Get-DemoResourceGroup -Environment $EnvironmentName)))   # which estate the results of this run belong to (a retry of Gate A keeps it)
                $null = Confirm-Gate -Action 'Preprovision hook (Entra apps, Foundry name salt, resource group, ACR, ClamAV import), then ARM validate and the what-if' -Details @(
                    'creates or updates tf-workbench-demo, tf-agent-tools-demo, tf-platform-demo (marker cs22-demo:<env>; no secret, no Graph application permission) and writes ENTRA_* to the azd environment',
                    'DEV-062: generates FOUNDRY_NAME_SALT once per estate (azd value; the Foundry account is aif-cs22demo-<env>-<salt>)',
                    'DEV-065: CREATES rg-cs22demo-<env>-sdc (demo and tenant governance opt-out tags) and the estate container registry (Basic, about USD 0.17 per day) through infra/bootstrap/acr-bootstrap.bicep (subscription deployment record cs22demo-acr-<env>, kept as metadata), then imports the pinned ClamAV image by digest (infra/clamav-image.json; Docker Hub is pulled once, here). An abort after this point leaves the group and the registry: azd down finds the group by its azd-env-name tag',
                    'the what-if itself changes nothing in Azure; it reads the real infra/main.bicep with the azd parameters. The group and the registry now show NoChange in the first what-if (a tag-only N02 row on the registry is expected)',
                    'a read-only ARM validate (az deployment sub validate, Provider level, infra/tests/Test-ArmValidate.ps1, with the real FOUNDRY_NAME_SALT written by preprovision, never a placeholder) runs FIRST and gates this step with the resource-provider preflight azd provision runs; then the what-if at --validation-level Template previews the real IaC including foundry-rai (RAI policies and both model deployments); neither creates anything')
                Invoke-SkelPreprovision -Environment $EnvironmentName   # DEV-068: a hook failure writes GS-01 `fail` (hook, step, error) before the run stops
                Sync-SkelEnv -Environment $EnvironmentName
                $null = Set-SkelEstateSalt -Salt ([string](Get-EnvValue -Name 'FOUNDRY_NAME_SALT' -Default ''))   # the estate is identified by its group and its salt (reuse mode checks both)
                # DEV-052: the read-only ARM validate (Test-ArmValidate.ps1 -SubscriptionId -Location -AzdEnvironment -EvidencePath) runs BEFORE the first what-if, as the IaC handoff says: an RP preflight error stops
                # here, at Gate A (Provider level), and the what-if (Template level, DEV-053) is not started. DEV-051: a failed first what-if writes a GS-01 `fail` record too (as the Provision branch does).
                $null = Sync-DemoPrincipalEnv -Principal (Get-DemoOperator)   # AZURE_PRINCIPAL_ID / _TYPE of whoever deploys (the deployer SPN in Spn mode), as the what-if does; process only
                $av = Invoke-SkelArmValidate -Environment $EnvironmentName
                if ($av.status -eq 'fail') {
                    $null = Write-SkelGateAFailure -ArmValidate $av -WhatIfNotRun
                    throw "ARM validate failed (exit $($av.exitCode)): $($av.message). See out/evidence/arm-validate.json and out/logs/arm-validate.log. Stopped before the what-if and before Gate B: the provision would fail its own preflight (owner: iac-author)."
                }
                $w = $null; $whatIfError = ''
                try { $w = Invoke-SkelWhatIf -Label first -Environment $EnvironmentName } catch { $whatIfError = Hide-Secrets $_.Exception.Message }
                if ($whatIfError) {
                    $null = Write-SkelGateAFailure -WhatIfError $whatIfError -ArmValidate $av
                    throw $whatIfError
                }
                $guard = @(Test-WhatIfGuardrails -Changes $w.Changes)
                $null = Write-SkelEvidence -Name 'whatif-guardrails' -Object @{ capturedUtc = (Get-SkelStamp); subChecks = $guard }
                Write-Host ''; foreach ($l in (Format-WhatIfSummary -WhatIf $w)) { Write-Host $l -ForegroundColor White }
                # DEV-004: the permanent APIM policy pre-check (Demo/infra/tests/Test-ApimPolicies.ps1 -SubscriptionId -Location -PolicyDir -EnsureProbe -EvidencePath) runs AFTER the validate and the what-if and BEFORE Gate B:
                # the generated MCP policies are saved on the standing probe API Management service (rg-tfdemo-policyprobe, which survives every teardown). A non-zero exit fails Gate A with a GS-01 `fail` record.
                $pc = Invoke-SkelApimPolicyCheck
                if ($pc.status -ne 'pass') {
                    $null = Write-SkelGateAFailure -ArmValidate $av -PolicyCheck $pc -WhatIfGuardrails @($guard)
                    throw "APIM policy check failed (exit $($pc.exitCode)): $($pc.message). See out/evidence/apim-policy-check.json and out/logs/apim-policy-check.log. Stopped before Gate B: postprovision would send the same policies to the new APIM after a 28 minute create (owner: developer for the policy text, iac-author for the probe script)."
                }
                Write-Step "What-if evidence: out/evidence/whatif-first.json (guardrails failing: $(@($guard | Where-Object { $_.status -eq 'fail' }).Count)); APIM policy check passed ($(@($pc.policyFiles).Count) policies). Review it, then run the Provision phase."
            }
            'Provision' {
                if (-not (Test-Path (Join-Path (Get-SkelDir 'evidence') 'whatif-first.json'))) { throw 'No what-if yet: run the WhatIf phase and review it first.' }
                $avRec = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'arm-validate.json')
                if ($avRec -and [string]$avRec.status -eq 'fail') { throw 'The last ARM validate failed (out/evidence/arm-validate.json): the provision would fail its own preflight. Fix the IaC and run the WhatIf phase again.' }
                $pcRec = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'apim-policy-check.json')   # DEV-004: the policy pre-check is permanent; no passed record, no Gate B
                if (-not $pcRec -or [string]$pcRec.status -ne 'pass') { throw 'The APIM policy check has not passed (out/evidence/apim-policy-check.json is missing or failed): the generated MCP policies are not proven to save. Fix them (python -B Demo/src/agents/build/build.py) and run the WhatIf phase again.' }
                $null = Confirm-Gate -Action "azd provision (real IaC, demoWarm=$(if (Test-SkelDemoWarm) { 'true: warm from the start' } else { 'false' }))" -Details @(
                    "subscription $($script:DemoConst.SubscriptionId), group rg-cs22demo-$EnvironmentName-sdc, swedencentral; what-if reviewed: out/evidence/whatif-first.json",
                    'slow: API Management Developer 30 to 60 minutes; private endpoints, DNS zones, VNet, Container Apps environment, SQL serverless, Foundry with two gpt-5.1 GlobalStandard deployments, ACR, Key Vault, Storage, DTS Consumption',
                    $(if (Test-SkelDemoWarm) { 'DEMO_WARM=true (DEV-084): the six apps with warm: true (docs-service, mcp-adapters, sim-trade-finance, sim-core-banking, sim-screening, sim-payment-hub) get minReplicas 1 from the start, so GS-05 needs no second provision; they cost a little per hour while the estate stays (the teardown resets DEMO_WARM)' } else { 'DEMO_WARM=false: every app scales to zero; GS-05 later asks for a DEMO_WARM provision' }),
                    'cost while it exists: about USD 48 per month for APIM Developer plus small pay-per-use items; budget USD 300; the skeleton ends with teardown',
                    'hooks run as you: preprovision (already run at Gate A: salt, group, ACR, ClamAV import by digest; re-run idempotent), postprovision (ClamAV pin check read-only, ops-runner image build, app roles, SQL schema through the job, kill-switch values, policy arming)')
                $provHash = Get-SkelInfraHash   # the content hash of infra + hooks this provision runs with; recorded only after it succeeds (reuse mode compares it)
                try { $null = Invoke-SkelProvision -Environment $EnvironmentName }
                catch { $null = Write-SkelProvisionFailure -Message $_.Exception.Message; throw }   # DEV-056: keeps the Gate A results that passed and names the failing hook step
                $null = Set-SkelEstateProvision -Hash $provHash -Kind fresh
                if (Test-SkelDemoWarm) { $null = Update-SkelEstate -Changes @{ warm = [ordered]@{ warm = $false; requested = $true; envWarm = $true; apps = [ordered]@{}; verifiedUtc = ''; source = 'provisioned with DEMO_WARM=true; GS-05 verifies the six warm apps'; invocationId = [string](Get-SkelInvocation).id } } }
                Sync-SkelEnv -Environment $EnvironmentName
            }
            'Reprovision' {
                # reuse mode: an incremental azd provision on the kept estate (infra or hooks changed since the last recorded provision, or -ForceProvision). No Gate A: the estate, its group and its ACR exist.
                $provHash = Get-SkelInfraHash
                $why = if ($script:ReusePlan) { [string]$script:ReusePlan.provision.reason } else { 'requested' }
                $null = Confirm-Gate -Action 'Incremental azd provision on the kept estate' -Details @(
                    "why: $why",
                    "group rg-cs22demo-$EnvironmentName-sdc, swedencentral; the estate is NOT re-created: azd compares the template with the last deployment and applies only the difference; the hooks run again (preprovision, postprovision; idempotent; DEMO_WARM stays as it is)",
                    'a provision never re-arms a stopped agent (ADR-002); it can take 10 to 25 minutes; the second what-if and GS-01 are re-run afterwards')
                try { $null = Invoke-SkelProvision -Environment $EnvironmentName -LogName 'azd-provision-incremental' }
                catch { $null = Write-SkelProvisionFailure -Message $_.Exception.Message -ProvisionEvidence 'azd-provision-incremental' -FailedName 'incremental azd provision completed (reuse run)'; throw }
                $null = Set-SkelEstateProvision -Hash $provHash -Kind incremental
                Sync-SkelEnv -Environment $EnvironmentName
            }
            'WhatIf2' {
                $w2 = Invoke-SkelWhatIf -Label second -Environment $EnvironmentName
                Write-Step "Second what-if: $($w2.Rows.Count) change(s); known noise $($w2.Classification.noise.Count); unexplained $($w2.Classification.unexplained.Count). Rules seen: $($w2.Classification.observedRules -join ', ')"
                $null = Complete-SkelGs01 -Environment $EnvironmentName
            }
            'Deploy' {
                # DEV-080: an empty array returned from an `if` is unrolled to $null, and `$null.Count` / a lone string's `.Count` throw under Set-StrictMode -Version Latest (an earlier run stopped here): the whole expression is wrapped in @(...)
                $deployServices = @(if ($ReuseEstate -and $script:ReusePlan -and $script:ReusePlan.mode -eq 'incremental') { $script:ReusePlan.deploy.services })   # none listed = the three skeleton services
                $null = Confirm-Gate -Action "azd deploy of $(if ($deployServices.Count -gt 0) { $deployServices -join ', ' } else { 'workflow, docs-service and mcp-adapters' }) (skeleton slice)" -Details @(
                    'workflow: Function app code (azd package checked for tfdemo_common/auth.py first; fallback config-zip with -AllowFallback, never az functionapp deploy)',
                    'docs-service and mcp-adapters: remote ACR builds and new Container App revisions; the other six apps keep the placeholder image',
                    'the postdeploy hook then waits for the Function health route and deploys the extraction agent (DEMO_AGENTS=extraction)',
                    $(if ($deployServices.Count -gt 0) { "reuse mode: only the services whose source changed since their last recorded deploy ($(($deployServices | ForEach-Object { "$_ ($($script:ReusePlan.deploy.reasons[$_]))" }) -join '; '))" } else { 'every service of the slice' }))
                $svcHashes = Get-SkelServiceHashes   # source hashes before the deploy; recorded per service after it succeeds
                $d = Invoke-SkelDeploy -Environment $EnvironmentName -AllowFallback:$AllowFallback -Services $deployServices
                foreach ($s in @($d.selectedServices)) { $null = Set-SkelEstateService -Service $s -Hash ([string]$svcHashes[$s]) }
                Sync-SkelEnv -Environment $EnvironmentName
                $h = Wait-SkelHealth
                $null = Write-SkelEvidence -Name 'health' -Object @{ capturedUtc = (Get-SkelStamp); health = $h }
                & (Join-Path $PSScriptRoot '../agents/Deploy-Agents.ps1') -EnvironmentName $EnvironmentName -Agents 'extraction' -VerifyOnly
                Write-Step "Deploy done ($($d.workflowPath)); health: $((@($h | ForEach-Object { "$($_.name)=$($_.status)" })) -join ', '). Next: Hp1."
            }
            'Hp1' { Initialize-ClientOnce; $null = Invoke-SkelCheckHp1 -Environment $EnvironmentName }
            'Function' { $null = Invoke-SkelCheckFunctionToResponses -Environment $EnvironmentName }
            'Security' {
                Initialize-ClientOnce
                $prep = Invoke-SkelPrepare -Environment $EnvironmentName
                $null = Invoke-SkelCheckSecurity -Environment $EnvironmentName -PrepareRun $prep   # GS-06: nothing of HP-1 is read
                # parallel lane: GS-10 reads the HP-1 evidence (the Function subnet is proven by the agent step of the HP-1 run), so it is written after the chain lane has finished HP-1
                if ($Lane -eq 'independent' -and $LaneWaitHp1) { $null = Wait-SkelLanePhase -Lane 'chain' -Phase 'Hp1' -Why 'GS-10 reads the HP-1 evidence' }
                $null = Invoke-SkelCheckEgress -Environment $EnvironmentName -PrepareRun $prep
            }
            'Private' {
                # parallel lane: GS-08 runs the real seed through the ops-runner job (it writes the database the HP-1 run registers its presentation in) and reads the HP-1 evidence: it starts after HP-1 has finished
                if ($Lane -eq 'independent' -and $LaneWaitHp1) { $null = Wait-SkelLanePhase -Lane 'chain' -Phase 'Hp1' -Why 'the seed writes the database HP-1 uses, and GS-08 reads the HP-1 evidence' }
                $null = Invoke-SkelCheckPrivateDataPath -Environment $EnvironmentName
            }
            'Closed' {
                $null = Confirm-Gate -Action 'GS-09: temporary data roles for the caller (Storage Blob Data Reader on one container, Key Vault Crypto User on the vault)' -Details @(
                    'a refusal from the operator machine only proves the NETWORK is closed if the caller holds a data role, so the harness creates two Azure role assignments for the signed-in deployment principal (the certificate service principal in Spn mode)',
                    'scopes: the container scenario-packs of the data storage account, and the Key Vault; assignment names carry the marker cs22-skeleton-gs09; the harness deletes both afterwards, always (also after an error), and records grant and removal in out/results/GS-09.json',
                    'if the grant fails or the role does not take effect within 10 minutes the Blob and Key Vault sub-checks are reported inconclusive, never passed; the Cleanup phase also removes them')
                $null = Invoke-SkelCheckClosedDataPlane -Environment $EnvironmentName
            }
            'Policy' { $null = Invoke-SkelCheckPolicyReread -Environment $EnvironmentName }
            'Pr04' {
                Initialize-ClientOnce
                $confirm = { Confirm-Gate -Action 'Second azd provision (proves that provisioning does not re-arm a stopped agent)' -Details @('the kill switch tf-ks-extraction is stopped at this moment; the provision must leave it stopped', 'about 10 to 25 minutes; changes nothing else on an unchanged estate') }
                # DEV-087: reuse mode only. The second provision is skipped when infra and hooks have the content hash of the provision whose "does not re-arm" sub-check already passed on this estate (a changed hash, a fresh estate or
                # a full run provisions again); the result is reused with its run id.
                $rearmReuse = $null
                if ($ReuseEstate) {
                    $rearmReuse = Get-SkelRearmCheckReuse -Estate (Read-SkelEstate) -InfraHash (Get-SkelInfraHash) -Gs02 (Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') 'GS-02.json'))
                    Write-Step "Second azd provision of GS-02: $(if ($rearmReuse.reuse) { 'SKIPPED, the earlier passing result is reused. ' } else { 'RUNS. ' })$($rearmReuse.reason)"
                }
                # parallel run: the second provision re-runs ARM and the hooks for the whole estate (API Management, the ops-runner job, schema, SQL users), so it starts when the independent lane is over
                $beforeProvision = if ($Lane -eq 'chain') { { $null = Wait-SkelLanePhase -Lane 'independent' -Why 'the second provision re-runs ARM and the hooks for the whole estate' } } else { {} }
                $null = Invoke-SkelCheckPr04 -Environment $EnvironmentName -ConfirmProvision $confirm -SkipProvisionAgain:$SkipProvisionAgain -RearmReuse $rearmReuse -BeforeProvision $beforeProvision
                Sync-SkelEnv -Environment $EnvironmentName
            }
            'Cold' {
                Initialize-ClientOnce
                $confirmWarm = { Confirm-Gate -Action 'GS-05 warm window: azd env set DEMO_WARM true, then azd provision (the six apps with warm: true get minReplicas 1)' -Details @(
                        'only when the estate is not warm yet (DEMO_WARM=true and minReplicas >= 1 on the six warm apps, read from ARM, are checked first: a fresh estate is provisioned warm and needs no provision here): the estate is switched to the demo-window configuration by IaC (no az containerapp update, no drift)',
                        'about 10 to 25 minutes; changes the Container Apps minReplicas of the SIX apps with warm: true (docs-service, mcp-adapters, sim-trade-finance, sim-core-banking, sim-screening, sim-payment-hub) and nothing else on an unchanged estate; the hooks run again (DEV-069: an APIM that cannot be read stops the preprovision hook, it never downgrades the policies)',
                        'no SQL-pause wait, no cold run. DEMO_WARM STAYS true while the estate stays (warm apps cost a little per hour); the teardown (postdown) resets it to false') }
                $null = Invoke-SkelCheckColdStart -Environment $EnvironmentName -ThresholdSeconds $ColdThresholdSeconds -SkipWarmupVariant:$SkipWarmupVariant -ConfirmProvision $confirmWarm
                Sync-SkelEnv -Environment $EnvironmentName
            }
            'Lanes' {
                # DEV-086: the chain and the independent lane at the same time (see lib/SkeletonLanes.ps1). The client job (Gate D) is created here, once, before the lanes start; az and azd are signed in already.
                if (@($lanePlan.chain) + @($lanePlan.independent) | Where-Object { $_ -in 'Hp1', 'Security', 'Pr04', 'Cold' }) { Initialize-ClientOnce }
                $invId = [string](Get-SkelInvocation).id
                $laneResults = @(Invoke-SkelLanes -Plan $lanePlan -Arguments {
                        param($laneName, $lanePhaseList)
                        Get-SkelLaneArguments -ScriptPath $runnerPath -Lane $laneName -Phases $lanePhaseList -EnvironmentName $EnvironmentName -InvocationId $invId -AuthMode $AuthMode -NotifyEmail $NotifyEmail -ApprovalRef $ApprovalRef `
                            -ReuseEstate:$ReuseEstate -ColdThresholdSeconds $ColdThresholdSeconds -SkipProvisionAgain:$SkipProvisionAgain -SkipWarmupVariant:$SkipWarmupVariant -WaitHp1:([bool]$lanePlan.waitHp1 -and $laneName -eq 'independent')
                    })
                Sync-SkelEnv -Environment $EnvironmentName
                foreach ($l in (Format-SkelLanesSummary -Results $laneResults)) { Write-Host $l -ForegroundColor Cyan }
                $laneFailures = @(Get-SkelLaneFailures -Results $laneResults)
                if ($laneFailures.Count -gt 0) {
                    $null = Write-GateSummary   # what the lanes did record is still in the verdict
                    throw "A parallel lane did not end well: $($laneFailures -join ' | ') Nothing after the lanes (Teardown) ran."
                }
            }
            'Teardown' {
                $null = Confirm-Gate -Action 'Teardown rehearsal: azd down --force --purge, postdown, Entra removal, verify-teardown' -Details @(
                    "deletes everything of environment '$EnvironmentName' (resource groups, including the group and the ACR that Gate A created; soft-deleted APIM, Key Vault and Cognitive Services purged, Entra objects by recorded object ID). The subscription deployment record cs22demo-acr-$EnvironmentName (and the azd records) stay as metadata: no cost, no resource, expected",
                    'API Management Developer takes tens of minutes to delete; the group delete can retry for up to 45 minutes on delegated subnets',
                    'the final deployment deploys from scratch afterwards (a second slow APIM create is accepted)')
                $null = Invoke-SkelTeardown -Environment $EnvironmentName
                if (-not (Get-DemoResourceGroupExists -Name (Get-DemoResourceGroup -Environment $EnvironmentName))) { $null = Set-SkelEstateTornDown }   # the estate record stays (the summary still matches its results); the next WhatIf phase starts a new estate
            }
            'Summary' {
                $script:GateSummary = Write-GateSummary
                if ($ReuseEstate -and $script:ReusePlan -and $script:ReusePlan.mode -ne 'blocked' -and -not $Teardown) { Write-Host "The estate is KEPT. Next: -ReuseEstate [-Checks GS-nn,...] to iterate, -ReuseEstate -Teardown for the final run (GS-07)." -ForegroundColor Cyan }
            }
            'Cleanup' {
                $null = Confirm-Gate -Action 'Cleanup after an aborted run' -Details @('removes the throwaway agents B and C and the temporary Tools.Extraction role of project C (and B), sets tf-ks-extraction back to running, deletes the skeleton client job')
                $c = Invoke-SkelCleanup -Environment $EnvironmentName
                Write-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'cleanup.json') -Object $c
                Write-Step 'Cleanup done: out/evidence/cleanup.json'
            }
        }
        if ($Lane) { Set-SkelLanePhase -Lane $Lane -Phase $p -Status done }
        $currentPhase = ''
    }
    if ($Lane) { Complete-SkelLane -Lane $Lane -Status done }
}
catch {
    Write-Host ''
    Write-Host "STOPPED: $(Hide-Secrets $_.Exception.Message)" -ForegroundColor Red
    Write-Host 'The record of every finished check is in Demo/scripts/skeleton/out/results. Fix the cause and run the failed phase again; every phase is idempotent.' -ForegroundColor Yellow
    if ($Lane) { try { if ($currentPhase) { Set-SkelLanePhase -Lane $Lane -Phase $currentPhase -Status failed -Error $_.Exception.Message }; Complete-SkelLane -Lane $Lane -Status failed } catch { } }
    exit 1
}
# DEV-089 (O-1): the exit code carries the Gate GS verdict of a run that wrote the summary (0 PASS, or only GS-07 pending in a reuse run without -Teardown; 2 FAIL); 1 is a run that STOPPED (above)
if ($script:GateSummary) {
    $exitInfo = Get-SkelRunExitCode -Summary $script:GateSummary -ReuseWithoutTeardown:([bool]$ReuseEstate -and -not $Teardown -and ($phaseList -notcontains 'Teardown'))
    Write-Host "EXIT CODE $($exitInfo.code): $($exitInfo.reason)" -ForegroundColor $(if ($exitInfo.code -eq 0) { 'Green' } else { 'Red' })
    exit $exitInfo.code
}
