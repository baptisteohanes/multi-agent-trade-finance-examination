#requires -Version 7.0
<#
.SYNOPSIS
    End-to-end scenario runner for the deployed CS22 demo estate: the 52 scenarios (23 demo-critical gate the final deployment), the security/edge/cost tests of Details section 17, and the static cross-checks.
.DESCRIPTION
    Written by the developer (no Azure call is made while writing or testing it); RUN BY THE DEPLOYER, as the interactive operator, against the deployed estate.

    Persona sign-in (interfaces section 4.4):
      * default `recorded-interactive`: a HEADED browser opens for each persona; YOU complete the Entra sign-in (Temporary Access Pass: user name, then "Use a Temporary Access Pass") for that demo user (a first sign-in per persona
        with `prompt=login`, and a fresh sign-in at every step-up with `prompt=login` and a positive `max_age`, default 180 s, `TF_STEPUP_MAX_AGE`; never `max_age=0`, which loops). Pop-ups are allowed. The runner never types or sees a password and records, per gate, who signed with how fresh an authentication.
      * `-AutoSignIn` (project decision, opt-in): UNATTENDED. The same headed Edge window, but the runner types the user name and the Temporary Access Pass itself, at the first sign-in and at EVERY
        step-up (the server-side 300 s step-up rule is unchanged: every gate still gets a real, fresh sign-in). The passes are read from the operator-only DPAPI file of
        `New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient` (`%LOCALAPPDATA%\cs22-demo\<env>\demo-users.clixml`), checked (missing / expired / expiring within 20 minutes: the run does not start, every persona is named)
        and piped to the runner on stdin only: never an argument, an environment variable, a file, a log, a result or a screenshot. `-PreSignIn` adds a warm phase: every persona of the selected scenarios signs in
        once before the first scenario (with `-AutoSignIn` it is automatic).
      * `-SignInCheck` (an earlier revision, "all personas automated like the three that already worked"): signs every persona in once (default: the actors of the 23 critical scenarios = all 11; or `-Personas a,b`)
        through the same machinery as `-PreSignIn` (with `-AutoSignIn`: unattended, the same Temporary Access Pass check and stdin piping), then re-authenticates once more, with a real step-up
        (`prompt=login` + `max_age`), every persona that signs gates or operates the agent kill switch (examiner, examlead, sharia, compliance, approver2, headops, modelowner; `-NoStepUp` skips it).
        It registers NO presentation and calls no estate route (Entra only). It writes out/<UTC stamp>/signin-check.md and signin-check.json (per persona: UPN, result, reason code, seconds, page states seen: names
        only, never a secret) and exits 1 if any persona fails. Use it before a long run to find a persona that Entra still interrupts (authentication-methods registration, forced password change).
      * `-SigningMethod ropc-optin -IHaveACaExclusion`: ONLY after the tenant owner granted a Conditional Access MFA exclusion for the demo-user group. Passwords come from the operator-only DPAPI
        file of New-EntraUsers.ps1 -IncludeSmokeClient (outside the repo) or from a SecureString prompt; they are piped to the runner in memory and never written, logged, passed as an argument or kept in
        an environment variable. Cannot be combined with -AutoSignIn.

    Scenario hooks (simulator switches, the SC-8 list data, fee-quote expiry, reset-demo) use Demo/scripts/seed/Invoke-SeedOperation.ps1 and Reset-Demo.ps1 (the operator machine cannot reach SQL).
    Concurrency: the runner executes ONE presentation at a time by default (-Concurrency 0 = the runner's default, now 1, until the model 429 storm of the diagnosis is re-measured). Pass -Concurrency 2 to 4 to override.
    Results: Demo/tests/e2e/out/<UTC stamp>/ (gitignored): results/<ID>.json, gates.jsonl, summary.json and summary.md, security.json and security.md.
.EXAMPLE
    ./Run-Scenarios.ps1 -Mode Dry                                           # no estate: every scenario file maps to runner steps and checks; coverage table
    ./Run-Scenarios.ps1 -EnvironmentName demo -RunDate 2026-11-23 -Mode Run -Critical -SeedFirst
    ./Run-Scenarios.ps1 -EnvironmentName demo -Mode Run -Scenario HP-1,RJ-1 -ExtraRoles examiner:SecondApprover
    ./Run-Scenarios.ps1 -EnvironmentName demo -Mode Run -Scenario HP-1 -AutoSignIn -PreSignIn -SeedFirst      # unattended: the runner types the user name and the pass
    ./Run-Scenarios.ps1 -EnvironmentName demo -Critical -AutoSignIn -SignInCheck                               # sign-in check: all 11 personas sign in once (+ a step-up for the gate signers); no scenario, no presentation, no estate route
    ./Run-Scenarios.ps1 -EnvironmentName demo -AutoSignIn -SignInCheck -Personas rm,sharia,payments -NoStepUp    # check only some personas, first sign-in only
    ./Run-Scenarios.ps1 -EnvironmentName demo -Mode Security -RmRef PRS-20261123-AB12CD
    ./Run-Scenarios.ps1 -EnvironmentName demo -Mode Security -RmRef PRS-20261123-AB12CD -Ref PRS-20261127-CD34EF   # -Ref: a tradeops case still in intake, for the T8 upload allow-list test
    ./Run-Scenarios.ps1 -EnvironmentName demo -Mode All -SigningMethod ropc-optin -IHaveACaExclusion
#>
[CmdletBinding()]
param(
    [string]$EnvironmentName = 'demo',
    [ValidateSet('Dry', 'Run', 'Security', 'All', 'Packs', 'CrossCheck', 'List')][string]$Mode = 'Run',
    [string]$RunDate,
    [switch]$Critical,
    [string[]]$Scenario,
    [ValidateSet('recorded-interactive', 'ropc-optin')][string]$SigningMethod = 'recorded-interactive',
    [switch]$IHaveACaExclusion,
    [string]$SmokeClientId,
    [string]$UpnDomain,
    [int]$Concurrency = 0,
    [string[]]$ExtraRoles,
    [switch]$SeedFirst,
    [switch]$ResetFirst,
    [switch]$IncludeEicar,
    [switch]$SkipWarmup,
    [switch]$NoSeedOps,
    [switch]$NoRerun,
    [switch]$NoVariants,
    [string]$OutDir,
    [string]$RmRef,
    [string]$Ref,
    [string]$PackCatalog,    [double]$WaitScale = 0,
    [switch]$Markdown,
    [switch]$Bootstrap,
    [switch]$PlanOnly,
    [switch]$AutoSignIn,
    [switch]$PreSignIn,
    [switch]$SignInCheck,
    [string[]]$Personas,
    [switch]$NoStepUp
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
[System.Threading.Thread]::CurrentThread.CurrentCulture = [System.Globalization.CultureInfo]::InvariantCulture
[System.Threading.Thread]::CurrentThread.CurrentUICulture = [System.Globalization.CultureInfo]::InvariantCulture
. (Join-Path $PSScriptRoot 'lib/SmokeCommon.ps1')

$command = @{ Dry = 'dry-run'; Run = 'run'; Security = 'security'; All = 'all'; Packs = 'packs'; CrossCheck = 'crosscheck'; List = 'list' }[$Mode]
if ($SignInCheck) { $command = 'signin-check' }   # -SignInCheck replaces the mode: every persona signs in once (+ one step-up for the approvers); no scenario, no presentation, no estate route
if (-not $RunDate -and $Mode -in @('Run', 'All', 'Packs', 'Dry') -and -not $SignInCheck) { $RunDate = Get-SmokeInvariantDate }
if ($SigningMethod -eq 'ropc-optin' -and -not $IHaveACaExclusion) {
    throw 'The password flow is opt-in: pass -IHaveACaExclusion only after the tenant owner granted a Conditional Access MFA exclusion for the demo-user group. Otherwise use the default recorded-interactive.'
}
$needsEstate = ($Mode -in @('Run', 'Security', 'All')) -or [bool]$SignInCheck
if ($AutoSignIn -and $SigningMethod -eq 'ropc-optin') {
    throw '-AutoSignIn types the Temporary Access Pass into the interactive browser sign-in: it cannot be combined with -SigningMethod ropc-optin.'
}

$argsList = New-SmokeArguments -Command $command -Environment $EnvironmentName -RunDate $RunDate -Critical:$Critical -Scenario $Scenario -SigningMethod $SigningMethod -IHaveACaExclusion:$IHaveACaExclusion `
    -CredentialsStdin:($SigningMethod -eq 'ropc-optin') -Concurrency $Concurrency -ExtraRoles $ExtraRoles -ResetFirst:$ResetFirst -IncludeEicar:$IncludeEicar -SkipWarmup:$SkipWarmup `
    -NoSeedOps:$NoSeedOps -NoRerun:$NoRerun -NoVariants:$NoVariants -OutDir $OutDir -RmRef $RmRef -Ref $Ref -PackCatalog $PackCatalog -WaitScale $WaitScale -UpnDomain $UpnDomain -SmokeClientId $SmokeClientId -Markdown:$Markdown `
    -AutoSignIn:$AutoSignIn -PreSignIn:$PreSignIn -Personas $Personas -NoStepUp:$NoStepUp
if (-not (Test-SmokeArgumentsHaveNoSecret -Arguments $argsList)) { throw 'Internal error: the command line would carry a secret.' }

if ($PlanOnly) {
    Write-Host 'PLAN (nothing is started):'
    Write-Host "  cwd:     $script:E2ERoot"
    Write-Host "  python:  Demo/.build/e2e-venv  $($argsList -join ' ')"
    if ($SignInCheck) { Write-Host "  check:   SIGN-IN CHECK: $(if ($Personas) { "personas $($Personas -join ', ')" } else { 'the actors of the selection (default: the 23 critical scenarios, all 11 personas)' }) sign in once$(if (-not $NoStepUp) { ', and the gate-signing personas re-authenticate once more with a fresh step-up (prompt=login + max_age)' }); no scenario, no presentation, no estate route; writes out/<UTC stamp>/signin-check.md and signin-check.json; exit code 1 if any persona fails" }
    if ($SeedFirst -and $needsEstate -and -not $SignInCheck) { Write-Host "  before:  Demo/scripts/seed/Seed-Demo.ps1 -EnvironmentName $EnvironmentName -RunDate $RunDate$(if ($IncludeEicar) { ' -IncludeEicar' })" }
    Write-Host "  signing: $SigningMethod$(if ($SigningMethod -eq 'ropc-optin') { ' (passwords from the DPAPI file or a SecureString prompt, piped to the runner; never an argument, file or environment variable)' })$(if ($AutoSignIn) { ' + AUTO SIGN-IN: the personas of the selection (python -m tfe2e actors) need an unexpired Temporary Access Pass in the DPAPI file; they are checked before anything starts and piped to the runner (stdin only), which types the user name and the pass at every sign-in and step-up' })$(if ($PreSignIn) { '; PRE-SIGN-IN: every persona signs in once before the first scenario' })"
    return [pscustomobject]@{ Plan = $true; Command = $command; Arguments = $argsList; SeedFirst = [bool]$SeedFirst; AutoSignIn = [bool]$AutoSignIn; PreSignIn = [bool]$PreSignIn; SignInCheck = [bool]$SignInCheck }
}

$py = Get-SmokePython -Bootstrap:$Bootstrap
if ($Bootstrap -and -not $PSBoundParameters.ContainsKey('Mode')) { Write-Host "e2e environment ready: $py"; return }
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'

# -AutoSignIn: check the Temporary Access Passes of every persona the selection signs in BEFORE anything is seeded, started or signed in; the JSON stays in memory for the pipe below.
$tapJson = $null
if ($AutoSignIn -and $needsEstate) {
    if ($SignInCheck -and $Personas) {
        $needed = @($Personas | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ } | Sort-Object -Unique)    # an explicit list (validated by New-SmokeArguments above)
    } else {
        $useCritical = $Critical -or ($SignInCheck -and -not $Scenario)                                                          # the check defaults to the 23 critical scenarios: all 11 personas
        $actorArgs = New-SmokeArguments -Command 'actors' -Environment $EnvironmentName -Critical:$useCritical -Scenario $Scenario -Everyone:($Mode -in @('Security', 'All') -and -not $SignInCheck)
        Push-Location $script:E2ERoot
        try { $actorText = (& $py @actorArgs | Out-String).Trim(); $actorExit = $LASTEXITCODE } finally { Pop-Location }
        if ($actorExit -ne 0 -or -not $actorText) { throw "Could not work out which personas the selected scenarios sign in (python -m tfe2e actors failed, exit $actorExit)." }
        $needed = @($actorText -split ',' | Where-Object { $_ })
    }
    $tapJson = Read-PersonaTapJson -Environment $EnvironmentName -Personas $needed
    Write-Host "AutoSignIn: Temporary Access Passes found and valid for $($needed.Count) persona(s): $($needed -join ', ') (read from the DPAPI file; piped to the runner, never written)."
}

if ($SeedFirst -and $needsEstate -and -not $SignInCheck) {
    $seedArgs = @('-NoProfile', '-File', (Join-Path $script:DemoRoot 'scripts/seed/Seed-Demo.ps1'), '-EnvironmentName', $EnvironmentName, '-RunDate', $RunDate)
    if ($IncludeEicar) { $seedArgs += '-IncludeEicar' }
    Write-Host "Seeding run date $RunDate through the ops-runner job ..."
    & pwsh @seedArgs
    if ($LASTEXITCODE -ne 0) { throw "Seed-Demo.ps1 failed (exit $LASTEXITCODE). The runner was not started." }
}

Push-Location $script:E2ERoot
$tlsState = Set-TfTlsEnvironment   # DEV-005: OPENSSL_CONF + TF_TLS_GROUPS for the runner's Python process only; TF_TLS_GROUPS=off leaves OpenSSL at its defaults
try {
    if ($SigningMethod -eq 'ropc-optin' -and $needsEstate) {
        $json = Read-PersonaCredentialsJson -Environment $EnvironmentName -UpnDomain $(if ($UpnDomain) { $UpnDomain } else { Get-DemoSetting -Name 'DEMO_TENANT_DOMAIN' -Required })
        try { $json | & $py @argsList } finally { $json = $null; [GC]::Collect() }
    } elseif ($AutoSignIn -and $needsEstate) {
        try { $tapJson | & $py @argsList } finally { $tapJson = $null; [GC]::Collect() }
    } else {
        & $py @argsList
    }
    exit $LASTEXITCODE
} finally {
    Restore-TfTlsEnvironment -State $tlsState
    Pop-Location
}
