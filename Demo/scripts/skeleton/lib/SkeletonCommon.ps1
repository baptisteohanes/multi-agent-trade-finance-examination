#requires -Version 7.0
<#
.SYNOPSIS
    Shared helpers of the CS22 walking-skeleton harness: result records, the Gate GS summary, native-tool wrapper, approvals, Log Analytics reads, APIM gateway-log evidence.
    Dot-source this file; it defines functions only.
.DESCRIPTION
    Builds on the hook libraries (HookCommon, ApimKillSwitch, Invoke-OpsRunner, Teardown, TeardownChecks) and, through them, on Demo/scripts/entra/lib: tenant guard, `az` and REST wrappers
    (fresh token per call, one interactive re-login on an MFA challenge), the invariant-culture rule (the operator machine may run a non-English locale: D15), `Hide-Secrets`, the Entra manifest.
    Nothing is duplicated from them. What is new here:
      * one JSON result record per Gate GS check under `Demo/scripts/skeleton/out/results/` (gitignored) and a summary `gate-gs-summary.json`;
      * every native tool is called by exit code and JSON, never by parsing a localised message;
      * an approval record (`out/approvals.jsonl`) for every impactful step, typed by the operator or given as a recorded approval reference;
      * no token, password, key or document text is ever written: every line passes `Hide-Secrets` before it reaches a file.
#>
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot '../../hooks/lib/HookCommon.ps1')
. (Join-Path $PSScriptRoot '../../hooks/lib/ApimKillSwitch.ps1')
. (Join-Path $PSScriptRoot '../../hooks/lib/Invoke-OpsRunner.ps1')
. (Join-Path $PSScriptRoot '../../hooks/lib/Teardown.ps1')
. (Join-Path $PSScriptRoot '../../hooks/lib/TeardownChecks.ps1')

$script:SkelRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$script:SkelOutOverride = $null
$script:SkelInv = [System.Globalization.CultureInfo]::InvariantCulture
$script:GsIds = @('GS-01', 'GS-02', 'GS-03', 'GS-04', 'GS-05', 'GS-06', 'GS-07', 'GS-08', 'GS-09', 'GS-10', 'GS-11')
$script:GsTitles = [ordered]@{
    'GS-01' = 'What-if, provision, cost guardrails (K1, K2, K4), second what-if within the known-noise list'
    'GS-02' = 'PR-04 replay in the final estate: agent A 200, agent B 403, no token 401, stopped 403, provision does not re-arm'
    'GS-03' = 'Function app managed identity calls the Foundry Responses agent (role from G0)'
    'GS-04' = 'HP-1 presentation to EXTRACTED through real ClamAV, Document Intelligence and the real extraction agent'
    'GS-05' = 'Warm-window first tool round trip under 90 s (DEMO_WARM=true, after warm-up.ps1; the fully cold figure is information only, the SQL resume is not tested)'
    'GS-06' = 'Security probes: T1 auth matrix, T4 verifier cannot sign, T5 no policy write, role listing'
    'GS-07' = 'Teardown rehearsal: azd down --force --purge, postdown, Entra removal, verify-teardown'
    'GS-08' = 'Private data path: SQL, Key Vault, Blob names private from inside; ops-runner schema, sql-users, sql-ping, seed'
    'GS-09' = 'Closed operator data plane (T13): SQL, Key Vault, Blob refused from the operator machine, ARM works'
    'GS-10' = 'Egress from the integrated subnets to Foundry, Entra and ACS'
    'GS-11' = 'Policy re-read: effective publicNetworkAccess of Foundry, APIM, ACS, DTS, ACR'
}

# ---------------------------------------------------------------------------------------------------------------
# Paths, output, culture-safe formatting
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelRoot { return $script:SkelRoot }

# Model deployments of the estate (DEV-094 mechanism; DEV-095, project decision 2026-11-28: GPT-5.1 again after the GPT-6-sol trial). Mirrors the defaults of Demo/infra/main.bicep modelGeneral / modelExam and the RAI policy each one binds in
# Demo/infra/modules/ai/foundry-rai.bicep. The preflight checks the quota family OpenAI.GlobalStandard.<model>; the live checks read these names, models and versions. Change them together with main.bicep.
$script:SkelModelDeployments = [ordered]@{
    General = [pscustomobject]@{ Role = 'general'; Deployment = 'gpt-51-general'; Model = 'gpt-5.1'; Version = '2025-11-13'; RaiPolicy = 'rai-tf-strict'; CapacityKey = 'MODEL_CAPACITY_GENERAL' }
    Exam    = [pscustomobject]@{ Role = 'exam'; Deployment = 'gpt-51-exam'; Model = 'gpt-5.1'; Version = '2025-11-13'; RaiPolicy = 'rai-tf-strict-outbound'; CapacityKey = 'MODEL_CAPACITY_EXAM' }
}
function Get-SkelModelDeployment {
    <# The expected model deployment of a role ('General' or 'Exam'). #>
    param([Parameter(Mandatory)][ValidateSet('General', 'Exam')][string]$Role)
    return $script:SkelModelDeployments[$Role]
}

function Get-SkelQuotaNeeds {
    <# Pure. Thousands of TPM needed per GlobalStandard quota family (one entry per distinct model): general + exam when both use the same model (default: gpt-5.1 500 + 250 = 750). `Capacity` = Get-SkelModelCapacity. #>
    param([Parameter(Mandatory)]$Capacity)
    $needs = [ordered]@{}
    foreach ($r in @(@('General', [int]$Capacity.General), @('Exam', [int]$Capacity.Exam))) {
        $m = (Get-SkelModelDeployment -Role $r[0]).Model
        $needs[$m] = [int]($needs[$m] ?? 0) + $r[1]
    }
    return $needs
}

# Model capacity (thousands of TPM) the harness writes to the azd environment and the preflight checks the quota against. Defaults follow Demo/infra/main.bicepparam: gpt-51-general 500 (DEV-006), gpt-51-exam 250 (restored by DEV-095).
# Override for a low-quota subscription: set MODEL_CAPACITY_GENERAL / MODEL_CAPACITY_EXAM in the PROCESS environment of the harness run (for example `$env:MODEL_CAPACITY_GENERAL = '250'`); the harness writes the
# same value to the azd environment and the quota headroom check (general + exam) follows it. An invalid value (not an integer 1 to 1000) is refused, never silently replaced.
$script:SkelModelCapacityDefaults = [ordered]@{ MODEL_CAPACITY_GENERAL = 500; MODEL_CAPACITY_EXAM = 250 }
function Get-SkelModelCapacity {
    $r = [ordered]@{}
    foreach ($k in $script:SkelModelCapacityDefaults.Keys) {
        $raw = [Environment]::GetEnvironmentVariable($k)
        if ([string]::IsNullOrWhiteSpace($raw)) { $r[$k] = [int]$script:SkelModelCapacityDefaults[$k]; continue }
        $n = 0
        if (-not [int]::TryParse($raw.Trim(), [System.Globalization.NumberStyles]::None, $script:SkelInv, [ref]$n) -or $n -lt 1 -or $n -gt 1000) { throw "$k='$raw' is not an integer from 1 to 1000 (thousands of TPM)" }
        $r[$k] = $n
    }
    return [pscustomobject]@{ General = [int]$r['MODEL_CAPACITY_GENERAL']; Exam = [int]$r['MODEL_CAPACITY_EXAM']; Total = ([int]$r['MODEL_CAPACITY_GENERAL'] + [int]$r['MODEL_CAPACITY_EXAM']) }
}

function Set-SkelOutRoot {
    <# Tests redirect the output folder; the harness itself always uses Demo/scripts/skeleton/out. #>
    param([string]$Path)
    $script:SkelOutOverride = $Path
}

function Get-SkelDir {
    param([ValidateSet('', 'results', 'logs', 'evidence', 'history')][string]$Name = '')
    $base = if ($script:SkelOutOverride) { $script:SkelOutOverride } else { Join-Path $script:SkelRoot 'out' }
    $dir = if ($Name) { Join-Path $base $Name } else { $base }
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    return $dir
}

function Format-Inv {
    <# Invariant-culture number formatting (D15): never "1,5" on an fr-FR operator machine. #>
    param([Parameter(Mandatory)]$Value, [string]$Format = '0.0')
    return ([double]$Value).ToString($Format, $script:SkelInv)
}

function Get-SkelStamp { return [DateTimeOffset]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffZ', $script:SkelInv) }
function ConvertTo-SkelStamp { param([DateTimeOffset]$At) return $At.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss.fffZ', $script:SkelInv) }

function Format-SkelStampValue {
    <# A time stamp read back from a JSON record: `ConvertFrom-Json` turns an ISO string into a [datetime] (local kind), whose default text is culture-dependent. Returns the invariant ISO 8601 UTC text (or the text of anything else). #>
    param($Value)
    if ($Value -is [datetime] -or $Value -is [DateTimeOffset]) { return (ConvertTo-SkelStamp ([DateTimeOffset]$Value)) }
    return [string]$Value
}

function Write-SkelJson {
    <# UTF-8 without BOM; the whole text passes Hide-Secrets first. Written to a temporary file beside the target and moved over it (atomic replace, retried on a sharing violation), so a reader in the other lane of a parallel run
       (Read-SkelJson) never sees half a file. #>
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)]$Object, [int]$Depth = 12)
    $dir = Split-Path $Path -Parent
    if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $text = Hide-Secrets ($Object | ConvertTo-Json -Depth $Depth)
    $tmp = "$Path.$PID.$([guid]::NewGuid().ToString('N').Substring(0, 6)).tmp"
    [System.IO.File]::WriteAllBytes($tmp, [System.Text.UTF8Encoding]::new($false).GetBytes($text))
    for ($try = 1; $try -le 10; $try++) {
        try { [System.IO.File]::Move($tmp, $Path, $true); return }
        catch [System.IO.IOException], [System.UnauthorizedAccessException] {
            if ($try -eq 10) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue; throw }
            Start-Sleep -Milliseconds (40 * $try)
        }
    }
}

function Read-SkelJson {
    <# The JSON file as a hashtable, or $null when it does not exist. Opened with sharing (including Delete), so the atomic replace of Write-SkelJson by the other lane of a parallel run never blocks it; a sharing violation or a
       half-written file is retried a few times. #>
    param([Parameter(Mandatory)][string]$Path)
    for ($try = 1; $try -le 6; $try++) {
        if (-not (Test-Path $Path)) { return $null }
        try {
            $fs = [System.IO.FileStream]::new($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, ([System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete))
            try { $text = [System.IO.StreamReader]::new($fs, [System.Text.UTF8Encoding]::new($false)).ReadToEnd() } finally { $fs.Dispose() }
            return ($text | ConvertFrom-Json -AsHashtable -Depth 30)
        }
        catch { if ($try -eq 6) { throw }; Start-Sleep -Milliseconds (50 * $try) }
    }
}

function Write-SkelEvidence {
    <# One evidence file per name under out/evidence (counts, statuses, identifiers, timings: never a secret or a document text). Returns the file path. #>
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)]$Object)
    if ($Name -notmatch '^[A-Za-z0-9._-]{1,80}$') { throw "Invalid evidence name '$Name'." }
    $p = Join-Path (Get-SkelDir 'evidence') "$Name.json"
    Write-SkelJson -Path $p -Object $Object
    return $p
}

# ---------------------------------------------------------------------------------------------------------------
# Run record, approvals
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelRun {
    <# The run record: created once per skeleton run (`New-SkelRun`), read by every phase. #>
    return (Read-SkelJson -Path (Join-Path (Get-SkelDir) 'run.json'))
}

function New-SkelRun {
    param([Parameter(Mandatory)][string]$Environment, [string]$ApprovalRef = '', [switch]$Force)
    $existing = Get-SkelRun
    if ($existing -and -not $Force -and $existing.environment -eq $Environment) { return $existing }
    $run = [ordered]@{
        schemaVersion = 1; runId = [guid]::NewGuid().ToString(); environment = $Environment; startedUtc = (Get-SkelStamp)
        subscriptionId = $script:DemoConst.SubscriptionId; tenantId = $script:DemoConst.TenantId; location = $script:DemoConst.Location
        signingMethod = 'recorded-interactive'; gateSigningInSkeleton = 'none: no gate is signed before EXTRACTED; no password flow, no unattended sign-in'
        approvalRef = $ApprovalRef; harness = 'Demo/scripts/skeleton'
    }
    Write-SkelJson -Path (Join-Path (Get-SkelDir) 'run.json') -Object $run
    return $run
}

function Add-SkelTextLine {
    <# Appends one line (UTF-8 without BOM) to a file that two lanes of a parallel run (Run-Skeleton.ps1 without -Sequential) may append to at the same time. A named mutex (one per file) makes the append of
       a lane atomic: two handles opened in append mode at the same end of file would overwrite each other's line. The file is opened with sharing (readers are not blocked) and a sharing violation is retried. Callers redact first (Hide-Secrets). #>
    param([Parameter(Mandatory)][string]$Path, [Parameter(Mandatory)][AllowEmptyString()][string]$Line)
    $bytes = [System.Text.UTF8Encoding]::new($false).GetBytes($Line + "`n")
    $key = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::HashData([System.Text.Encoding]::UTF8.GetBytes($Path.ToLowerInvariant()))).Replace('-', '').Substring(0, 24)
    $mutex = [System.Threading.Mutex]::new($false, "Local\cs22skel-$key")
    $owned = $false
    try {
        try { $owned = $mutex.WaitOne(15000) } catch [System.Threading.AbandonedMutexException] { $owned = $true }
        for ($try = 1; $try -le 8; $try++) {
            try {
                $fs = [System.IO.FileStream]::new($Path, [System.IO.FileMode]::Append, [System.IO.FileAccess]::Write, [System.IO.FileShare]::ReadWrite)
                try { $fs.Write($bytes, 0, $bytes.Length) } finally { $fs.Dispose() }
                return
            }
            catch [System.IO.IOException] { if ($try -eq 8) { throw }; Start-Sleep -Milliseconds (50 * $try) }
        }
    }
    finally { if ($owned) { try { $mutex.ReleaseMutex() } catch { } }; $mutex.Dispose() }
}

function Add-SkelApproval {
    param([Parameter(Mandatory)][string]$Action, [string]$ApprovalRef = '', [string]$How = 'typed')
    $line = (@{ utc = (Get-SkelStamp); action = $Action; approvalRef = $ApprovalRef; how = $How } | ConvertTo-Json -Compress)
    Add-SkelTextLine -Path (Join-Path (Get-SkelDir) 'approvals.jsonl') -Line (Hide-Secrets $line)
}

# ---------------------------------------------------------------------------------------------------------------
# Estate record and invocation (reuse mode): which estate a result belongs to, and which invocation of the runner wrote it
# ---------------------------------------------------------------------------------------------------------------
$script:SkelInvocation = @{ id = ''; mode = 'full' }

function Set-SkelInvocation {
    <# One invocation of Run-Skeleton.ps1: `mode` is `full` (the default sequence) or `reuse` (-ReuseEstate); `id` is short and goes into every result record, so the summary can say which run produced which result. #>
    param([ValidateSet('full', 'reuse')][string]$Mode = 'full', [string]$Id = '')
    if (-not $Id) { $Id = [guid]::NewGuid().ToString('N').Substring(0, 8) }
    $script:SkelInvocation = @{ id = $Id; mode = $Mode }
    return $script:SkelInvocation
}

function Get-SkelInvocation { return $script:SkelInvocation }

function Get-SkelEstatePath { return (Join-Path (Get-SkelDir) 'estate.json') }
function Read-SkelEstate { return (Read-SkelJson -Path (Get-SkelEstatePath)) }
function Write-SkelEstate { param([Parameter(Mandatory)]$Record) Write-SkelJson -Path (Get-SkelEstatePath) -Object $Record; return $Record }

function Get-SkelEstateId {
    <# The id of the estate the harness is working on ('' before any estate was started: results then carry no estate id and match each other, which is the behaviour of the full mode before reuse existed). #>
    $e = Read-SkelEstate
    if ($e -and $e.ContainsKey('estateId')) { return [string]$e.estateId }
    return ''
}

# ---------------------------------------------------------------------------------------------------------------
# The Impactful-Action Gate
# ---------------------------------------------------------------------------------------------------------------
function Confirm-SkelAction {
    <# The Impactful-Action Gate at the keyboard: shows what will happen and waits for the operator to type YES, or accepts a recorded approval reference with -AssumeApproved. #>
    param([Parameter(Mandatory)][string]$Action, [string[]]$Details = @(), [string]$ApprovalRef = '', [switch]$AssumeApproved)
    Write-Host ''
    Write-Host "== IMPACTFUL ACTION: $Action ==" -ForegroundColor Yellow
    foreach ($d in $Details) { Write-Host "   - $d" -ForegroundColor Yellow }
    if ($AssumeApproved) {
        if (-not $ApprovalRef) { throw '-AssumeApproved needs -ApprovalRef: the reference of the recorded Impactful-Action Gate approval (for example the deployer decision of this turn).' }
        Add-SkelApproval -Action $Action -ApprovalRef $ApprovalRef -How 'recorded-reference'
        Write-Step "Approved by recorded reference '$ApprovalRef'."
        return $true
    }
    if (-not [Environment]::UserInteractive -or [Console]::IsInputRedirected) { throw "'$Action' needs the operator's approval at the keyboard: run this harness in an interactive window (or pass -AssumeApproved -ApprovalRef <recorded approval>)." }
    $answer = Read-Host "Type YES (capitals) to approve '$Action', anything else to stop"
    if ($answer -cne 'YES') { throw "Not approved: '$Action' was not run." }
    Add-SkelApproval -Action $Action -How 'typed'
    return $true
}

# ---------------------------------------------------------------------------------------------------------------
# Check results and the Gate GS summary
# ---------------------------------------------------------------------------------------------------------------
function New-SubCheck {
    <# status: pass | fail | blocked | inconclusive | not-run | info (informational: not counted). `blocked` = a prerequisite was missing; `inconclusive` = it ran but the result cannot prove the claim
       (for example a refusal that may have an RBAC cause); `not-run` = the resource or step does not exist, with the reason in Detail. None of the three is a pass. Evidence is a small hashtable of counts, statuses, identifiers. #>
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][ValidateSet('pass', 'fail', 'blocked', 'inconclusive', 'not-run', 'info')][string]$Status, [string]$Detail = '', $Evidence = $null)
    return @{ name = $Name; status = $Status; detail = (Hide-Secrets $Detail); evidence = $Evidence }
}

function Resolve-CheckStatus {
    <# fail beats blocked beats inconclusive beats not-run beats pass; no countable sub-check = blocked (nothing was proven). Only `pass` passes. #>
    param([object[]]$SubChecks)
    $counted = @($SubChecks | Where-Object { $_.status -ne 'info' })
    if ($counted.Count -eq 0) { return 'blocked' }
    foreach ($s in 'fail', 'blocked', 'inconclusive', 'not-run') { if (@($counted | Where-Object { $_.status -eq $s }).Count -gt 0) { return $s } }
    return 'pass'
}

function Write-CheckResult {
    <# Writes out/results/<Id>.json. A re-run replaces the record of that check and keeps the previous one as <Id>.previous.json (so a retry never hides an earlier failure).
       Reuse mode: every record also carries the estate it was measured on (`estateId`), the invocation of the runner that wrote it (`invocationId`, `runMode` full | reuse), and is appended to out/history/<Id>.jsonl,
       so the per-check history survives re-runs; the Gate GS verdict reads the latest record of each check on the CURRENT estate (Get-GateSummary). #>
    param(
        [Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][object[]]$SubChecks, [string]$Owner = '', [string[]]$Limitations = @(), $Evidence = @{}, [string]$Title = ''
    )
    $run = Get-SkelRun
    $inv = Get-SkelInvocation
    $status = Resolve-CheckStatus -SubChecks $SubChecks
    $rec = [ordered]@{
        schemaVersion = 1; id = $Id; title = $(if ($Title) { $Title } elseif ($script:GsTitles.Contains($Id)) { $script:GsTitles[$Id] } else { $Id }); status = $status; capturedUtc = (Get-SkelStamp)
        runId = $(if ($run) { $run.runId } else { '' }); environment = $(if ($run) { $run.environment } else { '' })
        estateId = (Get-SkelEstateId); invocationId = [string]$inv.id; runMode = [string]$inv.mode
        routeOnFailure = $Owner; subChecks = @($SubChecks); limitations = @($Limitations); evidence = $Evidence
    }
    $path = Join-Path (Get-SkelDir 'results') "$Id.json"
    if (Test-Path $path) { Copy-Item $path (Join-Path (Get-SkelDir 'results') "$Id.previous.json") -Force }
    Write-SkelJson -Path $path -Object $rec
    $counts = [ordered]@{}
    foreach ($s in @($SubChecks)) { $k = [string]$s.status; $counts[$k] = 1 + [int]($counts[$k] ?? 0) }
    $line = [ordered]@{ capturedUtc = $rec.capturedUtc; id = $Id; status = $status; estateId = $rec.estateId; runId = $rec.runId; invocationId = $rec.invocationId; runMode = $rec.runMode; subChecks = $counts } | ConvertTo-Json -Compress
    Add-SkelTextLine -Path (Join-Path (Get-SkelDir 'history') "$Id.jsonl") -Line (Hide-Secrets $line)
    $color = switch ($status) { 'pass' { 'Green' } 'fail' { 'Red' } default { 'Yellow' } }
    Write-Host ("[{0,-7}] {1} {2}" -f $status.ToUpper(), $Id, $rec.title) -ForegroundColor $color
    foreach ($s in $SubChecks) { if ($s.status -in 'fail', 'blocked', 'inconclusive', 'not-run') { Write-Host ("          {0}: {1} {2}" -f $s.status, $s.name, $s.detail) -ForegroundColor $color } }
    return $rec
}

function Read-SkelCheckHistory {
    <# The history lines (newest last) of one check; with -EstateId only those measured on that estate. #>
    param([Parameter(Mandatory)][string]$Id, [string]$EstateId = $null)
    $p = Join-Path (Get-SkelDir 'history') "$Id.jsonl"
    if (-not (Test-Path $p)) { return @() }
    $rows = foreach ($l in @(Get-Content $p)) { if ([string]::IsNullOrWhiteSpace($l)) { continue }; try { $l | ConvertFrom-Json -AsHashtable -Depth 6 } catch { } }
    if ($PSBoundParameters.ContainsKey('EstateId') -and $null -ne $EstateId) { $rows = @($rows | Where-Object { [string]$_.estateId -eq $EstateId }) }
    return @($rows)
}

function Get-GateSummary {
    <# Reads the eleven records and returns the verdict. GS passes only when every one of the eleven checks is `pass`; a missing record is `not-run`.
       Reuse mode: the verdict is the LATEST result of each check ON THE CURRENT ESTATE (out/estate.json). A record measured on another estate (a torn-down one) is `not-run` here and says so (`staleEstate`); nothing
       measured on an earlier estate can pass this one. Each row names where its result came from (capturedUtc, runMode, invocationId, estateId) and carries the per-check history of this estate. #>
    $estateId = Get-SkelEstateId
    $rows = foreach ($id in $script:GsIds) {
        $r = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') "$id.json")
        $recEstate = if ($r -and $r.ContainsKey('estateId')) { [string]$r.estateId } else { '' }
        $stale = [bool]($r -and ($recEstate -ne $estateId))
        $hist = @(Read-SkelCheckHistory -Id $id -EstateId $estateId | Select-Object -Last 5 | ForEach-Object { [ordered]@{ capturedUtc = (Format-SkelStampValue $_.capturedUtc); status = [string]$_.status; runMode = [string]$_.runMode; invocationId = [string]$_.invocationId } })
        [ordered]@{ id = $id; title = $script:GsTitles[$id]; status = $(if ($r -and -not $stale) { [string]$r.status } else { 'not-run' }); capturedUtc = $(if ($r -and -not $stale) { Format-SkelStampValue $r.capturedUtc } else { '' })
            route = $(if ($r -and -not $stale) { [string]$r.routeOnFailure } else { '' }); limitations = @(if ($r -and -not $stale) { @($r.limitations) })
            runMode = $(if ($r -and -not $stale -and $r.ContainsKey('runMode')) { [string]$r.runMode } else { '' }); invocationId = $(if ($r -and -not $stale -and $r.ContainsKey('invocationId')) { [string]$r.invocationId } else { '' })
            estateId = $(if ($r -and -not $stale) { $recEstate } else { '' }); staleEstate = $(if ($stale) { $recEstate } else { '' }); history = $hist }
    }
    $passed = @($rows | Where-Object { $_.status -eq 'pass' }).Count
    $run = Get-SkelRun
    $pending = @(@($rows | Where-Object { $_.id -eq 'GS-07' -and $_.status -ne 'pass' }) | ForEach-Object { 'GS-07 (teardown rehearsal) runs only in the final run: Run-Skeleton.ps1 -ReuseEstate -Teardown, or -Phase Teardown' })
    return [ordered]@{
        schemaVersion = 1; gate = 'GS'; verdict = $(if ($passed -eq $script:GsIds.Count) { 'PASS' } else { 'FAIL' }); passed = $passed; total = $script:GsIds.Count; capturedUtc = (Get-SkelStamp)
        runId = $(if ($run) { $run.runId } else { '' }); environment = $(if ($run) { $run.environment } else { '' }); estateId = $estateId; signingMethod = 'recorded-interactive'
        checks = @($rows); pending = @($pending)
        note = 'GS passes only when all eleven checks pass, each the latest result on the same estate; the implementation and later phases do not start before that. A failure routes to the owner named in the record.'
    }
}

function Write-GateSummary {
    $s = Get-GateSummary
    Write-SkelJson -Path (Join-Path (Get-SkelDir) 'gate-gs-summary.json') -Object $s
    $md = [System.Collections.Generic.List[string]]::new()
    $md.Add("# Gate GS summary: $($s.verdict) ($($s.passed) of $($s.total))"); $md.Add('')
    $md.Add("Run $($s.runId), environment $($s.environment), estate $(if ($s.estateId) { $s.estateId } else { '(none recorded)' }), captured $($s.capturedUtc). Signing method: recorded-interactive."); $md.Add('')
    $md.Add('Verdict rule: the LATEST result of each check on the same estate. The column "Result from" names the invocation that produced it (mode `full` = the default sequence, `reuse` = -ReuseEstate).'); $md.Add('')
    $md.Add('| Check | Status | Result from | Title | Route on failure |'); $md.Add('|---|---|---|---|---|')
    foreach ($c in $s.checks) {
        $from = if ($c.capturedUtc) { "$($c.capturedUtc) $(if ($c.runMode) { $c.runMode } else { 'full' }) $(if ($c.invocationId) { '#' + $c.invocationId } else { '' })".Trim() } elseif ($c.staleEstate) { "stale: measured on estate $($c.staleEstate)" } else { 'no result' }
        $md.Add("| $($c.id) | $($c.status) | $from | $($c.title) | $($c.route) |")
    }
    foreach ($p in @($s.pending)) { $md.Add(''); $md.Add("Pending: $p.") }
    $withHist = @($s.checks | Where-Object { @($_.history).Count -gt 1 })
    if ($withHist.Count -gt 0) {
        $md.Add(''); $md.Add('## History on this estate (latest last)')
        foreach ($c in $withHist) { $md.Add("* $($c.id): $((@($c.history) | ForEach-Object { "$($_.capturedUtc) $($_.runMode) #$($_.invocationId) $($_.status)" }) -join '; ')") }
    }
    $lim = @($s.checks | Where-Object { @($_.limitations).Count -gt 0 })
    if ($lim.Count -gt 0) { $md.Add(''); $md.Add('## Limitations recorded by the checks'); foreach ($c in $lim) { foreach ($l in $c.limitations) { $md.Add("* $($c.id): $l") } } }
    [System.IO.File]::WriteAllText((Join-Path (Get-SkelDir) 'gate-gs-summary.md'), (Hide-Secrets ($md -join "`n")) + "`n", [System.Text.UTF8Encoding]::new($false))
    Write-Host ''
    Write-Host "GATE GS: $($s.verdict) ($($s.passed) of $($s.total) checks pass)" -ForegroundColor $(if ($s.verdict -eq 'PASS') { 'Green' } else { 'Red' })
    foreach ($c in $s.checks) { Write-Host ("  {0} {1,-8} {2}{3}" -f $c.id, $c.status, $c.title, $(if ($c.capturedUtc) { "  [$(if ($c.runMode) { $c.runMode } else { 'full' })$(if ($c.invocationId) { ' #' + $c.invocationId }) $($c.capturedUtc)]" } elseif ($c.staleEstate) { "  [stale: estate $($c.staleEstate)]" } else { '' })) }
    foreach ($p in @($s.pending)) { Write-Host "  Pending: $p" -ForegroundColor Yellow }
    return $s
}

# ---------------------------------------------------------------------------------------------------------------
# Native tools: exit code and captured text, redacted, logged
# ---------------------------------------------------------------------------------------------------------------
function Invoke-SkelNative {
    <# Runs a native tool; returns @{ ExitCode; Lines; Seconds }. Output is redacted, echoed (unless -Quiet) and appended to out/logs/<LogName>.log. Never parses localised text: callers use the exit code. #>
    param([Parameter(Mandatory)][string]$File, [string[]]$Arguments = @(), [string]$LogName = '', [string]$WorkingDirectory = '', [switch]$Quiet, [hashtable]$Environment = @{})
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $lines = [System.Collections.Generic.List[string]]::new()
    $log = if ($LogName) { Join-Path (Get-SkelDir 'logs') "$LogName.log" } else { $null }
    $saved = @{}
    foreach ($k in $Environment.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k); [Environment]::SetEnvironmentVariable($k, [string]$Environment[$k]) }
    if ($WorkingDirectory) { Push-Location $WorkingDirectory }
    try {
        & $File @Arguments 2>&1 | ForEach-Object {
            $l = Hide-Secrets ([string]$_)
            $lines.Add($l)
            if ($log) { Add-SkelTextLine -Path $log -Line $l }
            if (-not $Quiet) { Write-Host $l }
        }
        $code = $LASTEXITCODE
    }
    finally {
        if ($WorkingDirectory) { Pop-Location }
        foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k]) }
    }
    return @{ ExitCode = [int]$code; Lines = @($lines); Seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1) }
}

function Invoke-SkelNativeRetry {
    <# DEV-090. Invoke-SkelNative with in-step retries of a TRANSIENT PLATFORM failure of an idempotent azd step (provision, deploy): when the exit is non-zero and the tail of the output names an API Management ServiceLocked,
       a throttle (429 / TooManyRequests), a 503 or a 5xx (Get-RestRetryPlan on the text), the SAME approved command runs again after a pause of 60 s, then 120 s (at most `-MaxRetries`, default 2). A validation or authorization
       error, a hook failure and every other exit code are final. Returns the last result with `Retries` (how many repeats ran) and `RetryKinds`. #>
    param([Parameter(Mandatory)][string]$File, [string[]]$Arguments = @(), [string]$LogName = '', [string]$WorkingDirectory = '', [switch]$Quiet, [hashtable]$Environment = @{}, [int]$MaxRetries = 2)
    $retries = 0; $kinds = @(); $total = 0.0
    while ($true) {
        $r = Invoke-SkelNative -File $File -Arguments $Arguments -LogName $LogName -WorkingDirectory $WorkingDirectory -Quiet:$Quiet -Environment $Environment
        $total += [double]$r.Seconds
        if ($r.ExitCode -eq 0 -or $retries -ge $MaxRetries) { break }
        $plan = Get-RestRetryPlan -Status 0 -Text ((@($r.Lines) | Select-Object -Last 200) -join "`n") -Method 'PUT' -Attempt 0
        if (-not $plan.Retry) { break }
        $retries++; $kinds += [string]$plan.Kind
        $pause = [math]::Max(60, [double]$plan.DelaySeconds) * $retries
        Write-Warn "$File $($Arguments[0]) failed with a transient platform error ($($plan.Kind)): the same command runs again in $([int]$pause) s (repeat $retries of $MaxRetries)."
        Start-SkelPoll -Seconds $pause
    }
    $r.Retries = $retries; $r.RetryKinds = @($kinds); $r.Seconds = [math]::Round($total, 1)
    return $r
}

function Get-SkelPython {
    <# The managed hook Python (hash-locked venv, Initialize-HookPython): build.py, vendor_common.py, build_package.py and the Foundry helper all run with it, so PyYAML never has to be installed by hand (DEV-021). #>
    return (Initialize-HookPython)
}

function Get-SkelAgentsPython {
    <# The same managed venv as Deploy-Agents.ps1 (PyYAML and requests only, from scripts/agents/requirements.lock). #>
    return (Initialize-HookPython)
}

function Sync-SkelEnv {
    <# Reloads the azd environment values into this process, OVERWRITING stale ones (Import-AzdEnvironment keeps what is already set): needed after provision and deploy, whose hooks change values such as
       APIM_POLICY_MODE and OPS_RUNNER_EXISTS. Values are non-secret by contract. #>
    param([Parameter(Mandatory)][string]$Environment)
    $lines = & azd env get-values -e $Environment 2>$null
    if ($LASTEXITCODE -ne 0) { throw "azd env get-values -e $Environment failed: is the environment created (phase Env)?" }
    foreach ($l in @($lines)) {
        if ($l -match '^([A-Z][A-Z0-9_]*)=(.*)$') {
            $k = $Matches[1]; $v = $Matches[2]
            if ($v.StartsWith('"')) { try { $v = $v | ConvertFrom-Json } catch { $v = $v.Trim('"') } }
            Set-Item -Path "Env:$k" -Value ([string]$v)
        }
    }
    $env:AZURE_ENV_NAME = $Environment
}

function Compare-SkelVersion {
    <# $true when $Actual >= $Minimum. Both are dotted numbers; parsed with [version] (culture-free). #>
    param([Parameter(Mandatory)][string]$Actual, [Parameter(Mandatory)][string]$Minimum)
    $a = $null; $m = $null
    $ma = [regex]::Match($Actual, '\d+(\.\d+){1,3}'); $mm = [regex]::Match($Minimum, '\d+(\.\d+){1,3}')
    if (-not $ma.Success -or -not $mm.Success -or -not [version]::TryParse($ma.Value, [ref]$a) -or -not [version]::TryParse($mm.Value, [ref]$m)) { return $false }
    return ($a -ge $m)
}

# ---------------------------------------------------------------------------------------------------------------
# Log Analytics and the APIM gateway logs (the evidence of every refusal: Foundry reports 401 and 403 as 400 or 424, G0 finding 7)
# ---------------------------------------------------------------------------------------------------------------
function Invoke-SkelLogQuery {
    <# Runs one KQL query; returns the rows as @(@{ column = value }). DEV-083: a query that WORKED and returned no row, and a query that FAILED, both come back as nothing / $null (an empty array is unrolled by the pipeline):
       the caller must decide on the READ STATE (Get-LogReadState, Get-SkelLogReadFailure, Get-SkelLogReadKind), never on `$null`.
       DEV-073: through Invoke-LogAnalyticsQuery, so a 401 / 403 of the data API falls back to the ARM query route and, when both fail, the refusal is recorded (Get-LogReadState, Get-SkelLogReadFailure) instead of being read as "no rows yet".
       -ProxyQuery: the text for the ARM route when the table shape differs (the gateway and console queries below pass the resource-specific form). #>
    param([Parameter(Mandatory)][string]$Query, [string]$WorkspaceId, [string]$ProxyQuery = '')
    if (-not $WorkspaceId) { $WorkspaceId = Get-EnvValue -Name 'LOG_ANALYTICS_WORKSPACE_ID' -Required }
    $r = Invoke-LogAnalyticsQuery -WorkspaceId $WorkspaceId -Query $Query -ProxyQuery $ProxyQuery -ResourceGroup (Get-EnvValue -Name 'AZURE_RESOURCE_GROUP' -Default '')
    if (-not $r.Ok) { return $null }
    $cols = @($r.Columns)
    if ($cols.Count -eq 0 -and @($r.Rows).Count -eq 0) { return @() }
    $out = foreach ($row in @($r.Rows)) { $h = [ordered]@{}; for ($i = 0; $i -lt $cols.Count; $i++) { $h[$cols[$i]] = @($row)[$i] }; $h }
    return @($out)
}

function Get-SkelLogReadFailure {
    <# DEV-073. '' when the last Log Analytics read worked (or nothing was read); otherwise the text that says Log Analytics REFUSED or failed on both routes (HTTP status and code). A check that sees this reports `blocked`
       with that text: the outcome is unknown, it is not "ingestion lag" and it is not a product failure. #>
    return (Get-LogReadFailureText -State (Get-LogReadState))
}

function Get-SkelLogReadKind {
    <# Pure (DEV-083). The state of ONE Log Analytics read: `refused` (the data API said 401 / 403 and the ARM route failed too), `error` (both routes failed for another reason), `ok-empty` (the read worked and returned no
       row: the rows are not ingested yet), `ok-rows`. `State` = Get-LogReadState (or $null when nothing was recorded: the read is then taken as having worked); `RowCount` = the rows that came back. #>
    param($State, [int]$RowCount = 0)
    if ($null -ne $State -and -not [bool](Get-Prop $State 'ok' $true)) { return $(if ([bool](Get-Prop $State 'refused' $false)) { 'refused' } else { 'error' }) }
    return $(if ($RowCount -gt 0) { 'ok-rows' } else { 'ok-empty' })
}

# The clock and the sleep of the polling waits: functions, so the tests can run them on a virtual clock.
function Get-SkelNow { return [DateTimeOffset]::UtcNow }
function Start-SkelPoll { param([Parameter(Mandatory)][double]$Seconds) Start-Sleep -Seconds $Seconds }

function Get-SkelGatewayWaitSeconds {
    <# DEV-083. The bounded window in which APIM gateway log rows are waited for after a call. The rows of an earlier run arrived 42 to 121 s after the calls, so the default is 420 s (at least 300). Configurable:
       SKEL_GATEWAY_LOG_WAIT_SECONDS (seconds, 30 to 7200). The end of the window with ZERO rows is `blocked` (the outcome is unknown), never `fail`. #>
    $v = [string](Get-EnvValue -Name 'SKEL_GATEWAY_LOG_WAIT_SECONDS' -Default '')
    if ($v -match '^[0-9]{2,4}$' -and [int]$v -ge 30 -and [int]$v -le 7200) { return [int]$v }
    return 420
}

function Get-ApimGatewayRows {
    <# MCP gateway rows since an instant: ApiId, ResponseCode, backend code (empty when API Management answered by itself, as the policy does for 401 and 403), time. Zero rows and a failed read both return nothing:
       read the state (Get-LogReadState) to tell them apart. #>
    param([Parameter(Mandatory)][DateTimeOffset]$Since, [string]$ApiPrefix = 'mcp-tf-extraction', [string]$WorkspaceId)
    if ($ApiPrefix -notmatch '^[a-z0-9-]{3,60}$') { throw 'ApiPrefix must be a plain API name prefix.' }
    $q = "ApiManagementGatewayLogs | where TimeGenerated >= datetime($(ConvertTo-SkelStamp $Since)) | where ApiId startswith '$ApiPrefix' | extend Backend = toint(column_ifexists('BackendResponseCode', int(null))) | project TimeGenerated, ApiId, Method, ResponseCode = toint(ResponseCode), Backend | order by TimeGenerated asc"
    return (Invoke-SkelLogQuery -Query $q -WorkspaceId $WorkspaceId)
}

function Wait-ApimGatewayRows {
    <#
    .SYNOPSIS Polls the gateway logs until -Until accepts the rows or the bounded window ends. Returns @{ Rows; Satisfied; LogReadFailure; NoRows; BlockReason; Reads; EmptyReads; WaitedSeconds }.
    .DESCRIPTION
        DEV-083: the wait decides on the READ STATE of every poll (Get-SkelLogReadKind), not on whether rows came back:
          refused / error   the read failed on both routes: it counts toward `$script:LogReadFailureLimit` consecutive failures, after which the wait stops (DEV-073); `LogReadFailure` carries the text;
          ok-empty          the read worked and no row is ingested yet: the wait KEEPS WAITING (it never counts as a failed read), until the window of `-TimeoutSeconds` ends (default Get-SkelGatewayWaitSeconds: 420 s);
          ok-rows           the rows are handed to -Until; when it accepts them the wait returns `Satisfied`.
        `BlockReason` says why a check must be `blocked` and not `fail`: the read failed (the text of the refusal), or the window ended with ZERO rows (the outcome is unknown). It is empty when rows arrived but are not what was
        expected (a real result: `fail`).
    #>
    param([Parameter(Mandatory)][DateTimeOffset]$Since, [Parameter(Mandatory)][scriptblock]$Until, [int]$TimeoutSeconds = 0, [int]$IntervalSeconds = 15, [string]$ApiPrefix = 'mcp-tf-extraction')
    if ($TimeoutSeconds -le 0) { $TimeoutSeconds = Get-SkelGatewayWaitSeconds }
    $started = Get-SkelNow
    $deadline = $started.AddSeconds($TimeoutSeconds)
    $rows = @(); $failed = 0; $failure = ''; $reads = 0; $empty = 0
    do {
        Reset-LogReadState
        $got = Get-ApimGatewayRows -Since $Since -ApiPrefix $ApiPrefix
        $reads++
        $kind = Get-SkelLogReadKind -State (Get-LogReadState) -RowCount @(@($got) | Where-Object { $null -ne $_ }).Count
        switch ($kind) {
            { $_ -in 'refused', 'error' } { $failed++; $failure = Get-SkelLogReadFailure; if ($failed -ge $script:LogReadFailureLimit -and $IntervalSeconds -gt 0) { $deadline = $started.AddSeconds(-1) } }
            'ok-empty' { $failed = 0; $failure = ''; $rows = @(); $empty++ }
            'ok-rows' {
                $failed = 0; $failure = ''; $rows = @(@($got) | Where-Object { $null -ne $_ })
                if (& $Until $rows) { return @{ Rows = $rows; Satisfied = $true; LogReadFailure = ''; NoRows = $false; BlockReason = ''; Reads = $reads; EmptyReads = $empty; WaitedSeconds = [int]((Get-SkelNow) - $started).TotalSeconds } }
            }
        }
        if ($IntervalSeconds -gt 0 -and (Get-SkelNow) -lt $deadline) { Start-SkelPoll -Seconds $IntervalSeconds }
    } while ((Get-SkelNow) -lt $deadline)
    $noRows = ($failure -eq '' -and $rows.Count -eq 0)
    $reason = if ($failure) { $failure } elseif ($noRows) { "no APIM gateway log row arrived in Log Analytics within $TimeoutSeconds s of the call ($reads read(s), all empty): the rows are ingested late, or the call never reached the gateway. The outcome is unknown, not failed (SKEL_GATEWAY_LOG_WAIT_SECONDS sets the window)" } else { '' }
    return @{ Rows = $rows; Satisfied = $false; LogReadFailure = $failure; NoRows = $noRows; BlockReason = $reason; Reads = $reads; EmptyReads = $empty; WaitedSeconds = [int]((Get-SkelNow) - $started).TotalSeconds }
}

function Get-GatewayRowSummary {
    <# Counts by status; `refusedByApim` = rows with that status and no backend answer (the policy returned it). Pure. #>
    param([object[]]$Rows)
    $by = @{}
    foreach ($r in @($Rows)) {
        $code = [string](Get-Prop $r 'ResponseCode' '')
        $backend = Get-Prop $r 'Backend'
        $key = "$code"
        if (-not $by.ContainsKey($key)) { $by[$key] = @{ total = 0; byApim = 0 } }
        $by[$key].total++
        if ($null -eq $backend -or [int]$backend -le 0) { $by[$key].byApim++ }
    }
    return $by
}
