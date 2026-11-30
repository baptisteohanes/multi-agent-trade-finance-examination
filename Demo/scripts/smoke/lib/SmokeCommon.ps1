#requires -Version 7.0
<#
.SYNOPSIS
    Helpers of the scenario runner wrapper. Dot-source this file; it defines functions only.
.DESCRIPTION
    * No password is ever put in an argument, an environment variable, a file or a log. In the opt-in password mode the wrapper reads the demo users' passwords from the operator-only
      DPAPI file written by `New-EntraUsers.ps1 -IncludeSmokeClient` (outside the repository) or from a SecureString prompt, and hands them to Python over a PIPE (stdin) as one JSON object.
    * The same holds for the Temporary Access Passes of `-AutoSignIn`: Read-PersonaTapJson reads them from that DPAPI file (`tap:<upn>` and `tapexp:<upn>` entries), checks
      the expiry of every persona the selected scenarios sign in, and returns one JSON object for the pipe.
    * Every date and number is formatted with the invariant culture (the operator machine may run a non-English locale).
#>
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../../hooks/lib/TlsGroups.ps1')   # DEV-005: classical TLS key-exchange groups for the operator-side e2e Python client (Set-TfTlsEnvironment)
. (Join-Path $PSScriptRoot '../../identity/DemoSettings.ps1')   # DEMO_TENANT_DOMAIN for the persona user names (no domain is hard-coded)

$script:SmokeRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$script:DemoRoot = (Resolve-Path (Join-Path $script:SmokeRoot '../..')).Path
$script:E2ERoot = Join-Path $script:DemoRoot 'tests/e2e'
$script:PersonaShorts = @('tradeops', 'examiner', 'examlead', 'headops', 'sharia', 'compliance', 'approver2', 'payments', 'auditor', 'rm', 'modelowner')

function Get-SmokeInvariantDate {
    param([datetime]$Date = (Get-Date))
    return $Date.ToString('yyyy-MM-dd', [System.Globalization.CultureInfo]::InvariantCulture)
}

function Assert-SmokeEnvironmentName {
    param([Parameter(Mandatory)][string]$Name)
    if ($Name -notmatch '^[a-z][a-z0-9-]{1,23}$') { throw "Invalid environment name '$Name'." }
    return $Name
}

function Get-SmokePython {
    <# The e2e virtual environment (Demo/.build/e2e-venv). -Bootstrap creates it with uv from the hash-pinned generator lock (pytest, PyYAML and the dataset generator the pack catalogue needs)
       and installs the hash-pinned browser lock (Demo/tests/e2e/requirements-browser.lock: Playwright, which drives the headed Edge of the interactive sign-in). On an existing environment
       -Bootstrap installs the browser lock only when Playwright is missing. #>
    param([switch]$Bootstrap)
    $py = Join-Path $script:DemoRoot '.build/e2e-venv/Scripts/python.exe'
    if (-not (Test-Path $py) -and -not $IsWindows) { $py = Join-Path $script:DemoRoot '.build/e2e-venv/bin/python' }
    if (-not (Test-Path $py)) {
        if (-not $Bootstrap) { throw "The e2e environment is missing: run  pwsh -File Demo/scripts/smoke/Run-Scenarios.ps1 -Bootstrap  (needs uv)." }
        $venv = Join-Path $script:DemoRoot '.build/e2e-venv'
        & uv venv $venv --python 3.12 | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'uv venv failed.' }
        $py = Join-Path $venv 'Scripts/python.exe'
        if (-not (Test-Path $py) -and -not $IsWindows) { $py = Join-Path $venv 'bin/python' }
        $lock = Join-Path $script:DemoRoot 'data/generator/requirements-dev.lock'
        & uv pip install --python $py --require-hashes -r $lock | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'uv pip install of the generator lock failed.' }
    }
    if ($Bootstrap) {
        & $py -c 'import playwright.sync_api' *> $null
        if ($LASTEXITCODE -ne 0) {
            $browserLock = Join-Path $script:DemoRoot 'tests/e2e/requirements-browser.lock'
            & uv pip install --python $py --require-hashes -r $browserLock | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'uv pip install of the browser lock (Playwright) failed.' }
        }
    }
    return $py
}

function Get-SmokeDpapiPath {
    param([Parameter(Mandatory)][string]$Environment)
    if (-not $IsWindows -or -not $env:LOCALAPPDATA) { return $null }
    return (Join-Path (Join-Path (Join-Path $env:LOCALAPPDATA 'cs22-demo') (Assert-SmokeEnvironmentName $Environment)) 'demo-users.clixml')
}

function ConvertTo-PersonaPasswordJson {
    <# Builds {"<persona>": "<password>"} IN MEMORY from PSCredential objects (UserName tf.<short>@domain) and returns it as a string for a pipe. Never writes it anywhere. #>
    param([Parameter(Mandatory)][object[]]$Credentials)
    $map = [ordered]@{}
    foreach ($c in $Credentials) {
        $user = [string]$c.UserName
        if ($user -match '^tf\.([a-z0-9]+)@') {
            $short = $Matches[1]
            if ($script:PersonaShorts -contains $short) { $map[$short] = $c.GetNetworkCredential().Password }
        }
    }
    return ($map | ConvertTo-Json -Compress)
}

$script:TapMinRemainingSeconds = 1200   # a pass must stay valid this long after the start of the run (same margin as tfe2e.signin.MIN_REMAINING_SECONDS)

function ConvertTo-PersonaTapMap {
    <# Builds @{ <persona> = @{ tap; expiresUtc } } IN MEMORY from the PSCredential objects of the DPAPI file written by `New-EntraUsers.ps1 -IssueTap -IncludeSmokeClient`:
       `tap:tf.<short>@domain` holds the Temporary Access Pass, `tapexp:tf.<short>@domain` its expiry (ISO 8601 UTC). Never written anywhere. #>
    param([Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Credentials)
    $map = @{}
    foreach ($c in $Credentials) {
        $user = [string]$c.UserName
        if ($user -match '^(tap|tapexp):tf\.([a-z0-9]+)@') {
            $kind = $Matches[1]; $short = $Matches[2]
            if ($script:PersonaShorts -notcontains $short) { continue }
            if (-not $map.ContainsKey($short)) { $map[$short] = @{ tap = ''; expiresUtc = '' } }
            if ($kind -eq 'tap') { $map[$short].tap = $c.GetNetworkCredential().Password } else { $map[$short].expiresUtc = $c.GetNetworkCredential().Password }
        }
    }
    return $map
}

function Get-PersonaTapProblems {
    <# The personas of `-Personas` that cannot sign in unattended: without a pass (Missing), with a pass an older version of New-EntraUsers.ps1 stored wrongly (Invalid), without a recorded expiry
       (NoExpiry), expired (Expired) or expiring within the margin (Expiring). Names only: never a pass. #>
    param([Parameter(Mandatory)][AllowEmptyCollection()][hashtable]$TapMap, [Parameter(Mandatory)][string[]]$Personas, [DateTimeOffset]$Now = [DateTimeOffset]::UtcNow, [int]$MinRemainingSeconds = $script:TapMinRemainingSeconds)
    $r = [ordered]@{ Missing = @(); Invalid = @(); NoExpiry = @(); Expired = @(); Expiring = @() }
    foreach ($p in ($Personas | Sort-Object -Unique)) {
        $e = $TapMap[$p]
        if ($null -eq $e -or -not $e.tap) { $r.Missing += $p; continue }
        if ($e.tap -match '^System\.Collections') { $r.Invalid += $p; continue }
        if (-not $e.expiresUtc) { $r.NoExpiry += $p; continue }
        try { $exp = [DateTimeOffset]::Parse([string]$e.expiresUtc, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal) } catch { $r.NoExpiry += $p; continue }
        $when = $exp.UtcDateTime.ToString('yyyy-MM-dd HH:mm', [System.Globalization.CultureInfo]::InvariantCulture)
        if ($exp -le $Now) { $r.Expired += "$p (expired $when UTC)" }
        elseif ($exp -lt $Now.AddSeconds($MinRemainingSeconds)) { $r.Expiring += "$p (expires $when UTC)" }
    }
    return $r
}

function Read-PersonaTapJson {
    <# -AutoSignIn: reads the Temporary Access Passes from the operator-only DPAPI file (Get-SmokeDpapiPath), fails with ONE message naming every persona of `-Personas` that has no pass, a mis-stored
       pass, no recorded expiry, an expired pass or one expiring within the margin, and returns {"<persona>": {"tap": "...", "expiresUtc": "..."}} as a string for a PIPE (stdin of the runner).
       Nothing is written to a file, a variable of the environment, an argument or a log; the caller clears the returned string after the run. #>
    param([Parameter(Mandatory)][string]$Environment, [string[]]$Personas = $script:PersonaShorts, [string]$DpapiPath, [DateTimeOffset]$Now = [DateTimeOffset]::UtcNow)
    $path = if ($DpapiPath) { $DpapiPath } else { Get-SmokeDpapiPath -Environment $Environment }
    $reissue = "Re-issue them into the DPAPI file: pwsh -File Demo/scripts/entra/New-EntraUsers.ps1 -EnvironmentName $Environment -NotifyEmail <mailbox> -IssueTap -IncludeSmokeClient (it replaces every existing pass; add -OnlyPersonas to limit it)."
    if (-not $path -or -not (Test-Path $path)) { throw "-AutoSignIn needs the operator-only DPAPI file with the Temporary Access Passes (not found: $(if ($path) { $path } else { 'Windows only (%LOCALAPPDATA%)' })). $reissue" }
    $map = ConvertTo-PersonaTapMap -Credentials @(Import-Clixml -Path $path)
    $bad = Get-PersonaTapProblems -TapMap $map -Personas $Personas -Now $Now
    $parts = @()
    if ($bad.Missing.Count) { $parts += "no Temporary Access Pass for: $($bad.Missing -join ', ')" }
    if ($bad.Invalid.Count) { $parts += "pass stored wrongly by an older New-EntraUsers.ps1 for: $($bad.Invalid -join ', ')" }
    if ($bad.NoExpiry.Count) { $parts += "no recorded expiry for: $($bad.NoExpiry -join ', ')" }
    if ($bad.Expired.Count) { $parts += "expired: $($bad.Expired -join '; ')" }
    if ($bad.Expiring.Count) { $parts += "expiring within $([int]($script:TapMinRemainingSeconds / 60)) minutes: $($bad.Expiring -join '; ')" }
    if ($parts.Count -gt 0) { throw "-AutoSignIn cannot start: $($parts -join ' | '). $reissue" }
    $out = [ordered]@{}
    foreach ($p in ($Personas | Sort-Object -Unique)) { $out[$p] = [ordered]@{ tap = $map[$p].tap; expiresUtc = $map[$p].expiresUtc } }
    $json = $out | ConvertTo-Json -Compress
    foreach ($k in @($map.Keys)) { $map[$k].tap = $null }
    $map.Clear()
    return $json
}

function Read-PersonaCredentialsJson {
    <# DPAPI file first (written only with -IncludeSmokeClient, protected for the current Windows user), else one SecureString prompt per persona. Returns the JSON string for the pipe. #>
    param([Parameter(Mandatory)][string]$Environment, [string[]]$Personas = $script:PersonaShorts, [string]$UpnDomain, [string]$DpapiPath)
    if (-not $UpnDomain) { $UpnDomain = Get-DemoSetting -Name 'DEMO_TENANT_DOMAIN' -Required }
    $path = if ($DpapiPath) { $DpapiPath } else { Get-SmokeDpapiPath -Environment $Environment }
    if ($path -and (Test-Path $path)) {
        $creds = @(Import-Clixml -Path $path)
        $json = ConvertTo-PersonaPasswordJson -Credentials $creds
        $have = @(($json | ConvertFrom-Json).PSObject.Properties.Name)
        $missing = @($Personas | Where-Object { $have -notcontains $_ })
        if ($missing.Count -eq 0) { return $json }
        Write-Warning "The DPAPI file has no password for: $($missing -join ', '). They will be prompted."
        $map = [ordered]@{}
        foreach ($p in $have) { $map[$p] = ($json | ConvertFrom-Json).$p }
    } else {
        $map = [ordered]@{}
    }
    foreach ($p in $Personas) {
        if ($map.Contains($p)) { continue }
        $secure = Read-Host -AsSecureString -Prompt "Password for tf.$p@$UpnDomain (not echoed, not stored)"
        $cred = [System.Management.Automation.PSCredential]::new("tf.$p@$UpnDomain", $secure)
        $map[$p] = $cred.GetNetworkCredential().Password
    }
    return ($map | ConvertTo-Json -Compress)
}

function New-SmokeArguments {
    <# The Python command line. Returns an array of arguments. Contains NO secret by construction (a test asserts it). #>
    param(
        [Parameter(Mandatory)][string]$Command, [Parameter(Mandatory)][string]$Environment, [string]$RunDate, [switch]$Critical, [string[]]$Scenario, [string]$SigningMethod = 'recorded-interactive',
        [switch]$IHaveACaExclusion, [switch]$CredentialsStdin, [int]$Concurrency = 0, [string[]]$ExtraRoles, [switch]$ResetFirst, [switch]$IncludeEicar, [switch]$SkipWarmup,
        [switch]$NoSeedOps, [switch]$NoRerun, [switch]$NoVariants, [string]$OutDir, [string]$RmRef, [string]$Ref, [string]$PackCatalog, [double]$WaitScale = 0, [string]$UpnDomain, [string]$SmokeClientId, [switch]$Markdown,
        [switch]$AutoSignIn, [switch]$PreSignIn, [switch]$Everyone, [string[]]$Personas, [switch]$NoStepUp
    )
    $a = [System.Collections.Generic.List[string]]::new()
    $a.AddRange([string[]]@('-m', 'tfe2e', $Command, '--env', (Assert-SmokeEnvironmentName $Environment)))
    if ($RunDate) { if ($RunDate -notmatch '^\d{4}-\d{2}-\d{2}$') { throw "RunDate must be YYYY-MM-DD (got '$RunDate')." }; $a.AddRange([string[]]@('--run-date', $RunDate)) }
    if ($Critical) { $a.Add('--critical') }
    foreach ($s in @($Scenario)) { if ($s) { $a.AddRange([string[]]@('--scenario', $s)) } }
    if ($Command -eq 'actors' -and $Everyone) { $a.Add('--everyone') }
    if ($Command -in @('run', 'security', 'all', 'signin-check')) {
        $a.AddRange([string[]]@('--signing', $SigningMethod))
        if ($IHaveACaExclusion) { $a.Add('--i-have-a-ca-exclusion') }
        if ($CredentialsStdin) { $a.Add('--credentials-stdin') }
        if ($AutoSignIn) { $a.Add('--auto-sign-in') }
        if ($PreSignIn) { $a.Add('--pre-sign-in') }
        if ($Concurrency -gt 0) { $a.AddRange([string[]]@('--concurrency', $Concurrency.ToString([System.Globalization.CultureInfo]::InvariantCulture))) }
        $roles = @($ExtraRoles | Where-Object { $_ })
        if ($roles.Count -gt 0) { $a.AddRange([string[]]@('--extra-roles', ($roles -join ','))) }
        if ($ResetFirst) { $a.Add('--reset-first') }
        if ($IncludeEicar) { $a.Add('--include-eicar') }
        if ($SkipWarmup) { $a.Add('--skip-warmup') }
        if ($NoSeedOps) { $a.Add('--no-seed-ops') }
        if ($NoRerun) { $a.Add('--no-rerun') }
        if ($NoVariants) { $a.Add('--no-variants') }
        if ($RmRef) { $a.AddRange([string[]]@('--rm-ref', $RmRef)) }
        if ($Ref) {
            if ($Ref -notmatch '^PRS-\d{8}-[A-Z0-9]{6}$') { throw "-Ref must be a presentation reference like PRS-20261127-AB12CD (got '$Ref')." }
            $a.AddRange([string[]]@('--ref', $Ref))
        }
        if ($WaitScale -gt 0) { $a.AddRange([string[]]@('--wait-scale', $WaitScale.ToString([System.Globalization.CultureInfo]::InvariantCulture))) }
        if ($UpnDomain) { $a.AddRange([string[]]@('--upn-domain', $UpnDomain)) }
        if ($SmokeClientId) { $a.AddRange([string[]]@('--smoke-client-id', $SmokeClientId)) }
    }
    if ($Command -eq 'signin-check') {
        $names = @($Personas | Where-Object { $_ } | ForEach-Object { $_.Trim().ToLowerInvariant() })
        foreach ($n in $names) { if ($script:PersonaShorts -notcontains $n) { throw "Unknown persona '$n' (known: $($script:PersonaShorts -join ', '))." } }
        if ($names.Count -gt 0) { $a.AddRange([string[]]@('--personas', ($names -join ','))) }
        if ($NoStepUp) { $a.Add('--no-step-up') }
    }
    if ($OutDir) { $a.AddRange([string[]]@('--out', $OutDir)) }
    if ($PackCatalog) { $a.AddRange([string[]]@('--pack-catalog', $PackCatalog)) }
    if ($Markdown) { $a.Add('--markdown') }
    return ,$a.ToArray()
}

function Test-SmokeArgumentsHaveNoSecret {
    param([Parameter(Mandatory)][string[]]$Arguments)
    return -not (($Arguments -join ' ') -match '(?i)password|passwd|secret|eyJ[A-Za-z0-9_-]{8,}')
}
