#requires -Version 7.0
<#
.SYNOPSIS
    Operator side of `seed-demo`, `reset-demo` and `sync-user-directory`. Dot-source after Demo/scripts/hooks/lib/HookCommon.ps1 and Invoke-OpsRunner.ps1; it defines functions only.
.DESCRIPTION
    The operator machine cannot reach the private SQL, Blob or Key Vault data planes, so every data step runs in the in-VNet `ops-runner` job (ADR-006, interfaces section 20). These functions
    build the NON-SECRET arguments, start the job through `Invoke-OpsRunner` and check its result. The Python payload they call is `Demo/scripts/seed/payload/tfdemo_seed` (staged into the image
    as /payload/seed by the postprovision hook). Nothing here opens a firewall rule, calls SQL, Blob or Key Vault, or reads a secret.

      Invoke-SeedDemo            seed: reference data, scenario data and packs for a run date (idempotent)
      Invoke-ResetDemo           reset: delete the demo runtime data (never a ledger table), restore switches and lists, re-seed the relative dates
      Invoke-SyncUserDirectory   sync-user-directory: the 11 persona users, their roles and `otherMails` notify address, read from Entra HERE and passed to the job
      Invoke-SeedOperation       one scenario hook (SC-7 engine switch, RJ-11 refusal faults, RL-3 quote lifetime and expiry, SC-8 list update) as a seed operation, not a public route
#>
Set-StrictMode -Version Latest
if (-not (Get-Command Test-NotifyAddress -ErrorAction SilentlyContinue)) { . (Join-Path $PSScriptRoot '../../entra/lib/EntraUsers.ps1') }     # Test-NotifyAddress (functions only)
$script:SeedParts = @('reference', 'scenarios', 'switches', 'packs')
$script:SeedOperations = @('set-switch', 'restore-switches', 'list-update', 'restore-lists', 'expire-fee-quote')
$script:SeedTimeoutSeconds = 1800     # the job's replica timeout; the runner stops itself at 1500 s

function Get-SeedDatasetRoot { return (Join-Path (Get-DemoRoot) 'data/dataset') }

function Get-SeedCalendarCoverage {
    <# The run dates the seed accepts, from the dataset's holiday table and the coverage rule (run date minus 30 days and plus 90 days inside the table). #>
    param([string]$DatasetRoot = (Get-SeedDatasetRoot), [int]$BackDays = 30, [int]$ForwardDays = 90)
    $cal = Get-Content (Join-Path $DatasetRoot 'reference/holiday_calendar.json') -Raw | ConvertFrom-Json -DateKind String
    $from = [datetime]::ParseExact([string]$cal.place.coverage_from, 'yyyy-MM-dd', [cultureinfo]::InvariantCulture)
    $to = [datetime]::ParseExact([string]$cal.place.coverage_to, 'yyyy-MM-dd', [cultureinfo]::InvariantCulture)
    return @{ CoverageFrom = $from; CoverageTo = $to; MinRunDate = $from.AddDays($BackDays); MaxRunDate = $to.AddDays(-$ForwardDays) }
}

function Resolve-SeedRunDate {
    <# Returns the run date as YYYY-MM-DD (today, invariant culture, when none is given) and throws when it is not a date or lies outside the calendar coverage: the seed fails fast, before a job is started. #>
    param([string]$RunDate, [hashtable]$Coverage = (Get-SeedCalendarCoverage))
    if ([string]::IsNullOrWhiteSpace($RunDate)) { $RunDate = [DateTime]::Now.ToString('yyyy-MM-dd', [cultureinfo]::InvariantCulture) }
    $d = [datetime]::MinValue
    if ($RunDate -notmatch '^\d{4}-\d{2}-\d{2}$' -or -not [datetime]::TryParseExact($RunDate, 'yyyy-MM-dd', [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::None, [ref]$d)) {
        throw "RunDate '$RunDate' is not a date (use YYYY-MM-DD)."
    }
    if ($d -lt $Coverage.MinRunDate -or $d -gt $Coverage.MaxRunDate) {
        throw ("RunDate {0} is outside the banking calendar coverage: the holiday table covers {1} to {2}, so run dates from {3} to {4} are accepted." -f $RunDate, $Coverage.CoverageFrom.ToString('yyyy-MM-dd'), $Coverage.CoverageTo.ToString('yyyy-MM-dd'), $Coverage.MinRunDate.ToString('yyyy-MM-dd'), $Coverage.MaxRunDate.ToString('yyyy-MM-dd'))
    }
    return $RunDate
}

function New-SeedArguments {
    <# The non-secret job arguments of `seed` (and of the re-seed inside `reset`). Pure. `eicar` is present only when the operator opted in. #>
    param([Parameter(Mandatory)][string]$RunDate, [string[]]$Scenarios, [string[]]$Parts, [switch]$IncludeEicar)
    $a = [ordered]@{ runDate = $RunDate }
    if ($Scenarios -and $Scenarios.Count -gt 0) {
        foreach ($s in $Scenarios) { if ($s -cnotmatch '^[A-Z]{2,3}-\d{1,2}[a-z]?$') { throw "Scenario id '$s' is not a catalogue id such as HP-1 or RL-1b." } }
        $a.scenarios = @($Scenarios)
    }
    if ($Parts -and $Parts.Count -gt 0) {
        foreach ($p in $Parts) { if ($p -notin $script:SeedParts) { throw "Unknown seed part '$p'. Known: $($script:SeedParts -join ', ')." } }
        $a.parts = @($Parts)
    }
    if ($IncludeEicar) { $a.eicar = $true }
    return $a
}

function Invoke-SeedRunner {
    <# One job execution, checked. Returns @{ Run; Result; Counts }. Throws with the redacted log tail when the job did not end ok. #>
    param([Parameter(Mandatory)][string[]]$Mode, [Parameter(Mandatory)]$Arguments, [Parameter(Mandatory)][string]$What)
    $run = Invoke-OpsRunner -Mode $Mode -Arguments $Arguments -TimeoutSeconds $script:SeedTimeoutSeconds
    $result = Assert-OpsResult -Run $run -What $What
    $status = [string](Get-Prop $result 'status' '')
    if ($status -eq 'not-built') { throw "$What reported 'not-built': the seed payload is not in the ops-runner image. Run the postprovision hook (it stages Demo/scripts/seed/payload and rebuilds the image), then retry." }
    return @{ Run = $run; Result = $result; Counts = (Get-Prop $result 'counts' @{}) }
}

function Write-SeedRecord {
    <# `.azure/<env>/seed-<kind>-<UTC>.json`: status and counts only (no data, no secret). Returns the path. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$Kind, [Parameter(Mandatory)]$Outcome, [hashtable]$Extra = @{})
    $dir = Get-AzdEnvDir $Environment
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $run = $Outcome.Run
    $report = [ordered]@{ kind = $Kind; environment = $Environment; capturedUtc = (Get-UtcStamp); runId = $run.RunId; status = [string](Get-Prop $Outcome.Result 'status' ''); exitCode = $run.ExitCode
        requestToStartSec = $run.RequestToStartSec; durationSec = $run.DurationSec; counts = $Outcome.Counts }
    foreach ($k in $Extra.Keys) { $report[$k] = $Extra[$k] }
    $file = Join-Path $dir ("seed-{0}-{1}.json" -f $Kind, [DateTimeOffset]::UtcNow.ToString('yyyyMMddTHHmmssZ', [cultureinfo]::InvariantCulture))
    Set-Content -Path $file -Value ($report | ConvertTo-Json -Depth 6) -Encoding utf8
    return $file
}

function Format-SeedCounts { param($Counts) return ((@($Counts.Keys) | Sort-Object | ForEach-Object { "$_=$($Counts[$_])" }) -join ', ') }

# ---------------------------------------------------------------------------------------------------------------
# seed-demo
# ---------------------------------------------------------------------------------------------------------------
function Invoke-SeedDemo {
    param([Parameter(Mandatory)][string]$Environment, [string]$RunDate, [string[]]$Scenarios, [string[]]$Parts, [switch]$SkipPacks, [switch]$IncludeEicar, [switch]$PlanOnly)
    $run = Resolve-SeedRunDate -RunDate $RunDate
    if ($SkipPacks) { $Parts = @(@(if ($Parts) { $Parts } else { $script:SeedParts }) | Where-Object { $_ -ne 'packs' }) }
    $args_ = New-SeedArguments -RunDate $run -Scenarios $Scenarios -Parts $Parts -IncludeEicar:$IncludeEicar
    Write-HookPlan -Hook 'seed-demo' -Reads @("dataset coverage: run date $run is inside it") -Items @(
        'start the ops-runner job once (mode seed); no SQL, Blob or Key Vault call is made from this machine',
        "in the job: load reference data and scenario data for $run (upserts; rows of other credit references are left alone), restore the simulator switches to their defaults",
        $(if ($args_.Contains('parts') -and 'packs' -notin $args_.parts) { 'skip the scenario packs (-SkipPacks / -Parts)' } else { 'generate the scenario packs for the run date and upload them to the scenario-packs container (Blob private endpoint)' }),
        $(if ($IncludeEicar) { 'INCLUDE the EICAR test file of INT-1 (explicit opt-in; workstation antivirus may react to it only if it is downloaded)' } else { 'withhold the EICAR test file of INT-1 (pass -IncludeEicar to upload it)' }),
        'register nothing: registering the presentations stays a workbench action of the trade operations officer')
    if ($PlanOnly) { return @{ Planned = $true; Arguments = $args_ } }
    $o = Invoke-SeedRunner -Mode 'seed' -Arguments $args_ -What 'seed-demo'
    $file = Write-SeedRecord -Environment $Environment -Kind 'seed' -Outcome $o -Extra @{ runDate = $run }
    Write-Step "seed-demo ok in $($o.Run.DurationSec) s: $(Format-SeedCounts $o.Counts). Record: $file"
    return @{ Planned = $false; Arguments = $args_; Outcome = $o; Record = $file }
}

# ---------------------------------------------------------------------------------------------------------------
# reset-demo
# ---------------------------------------------------------------------------------------------------------------
# ---------------------------------------------------------------------------------------------------------------
# workflow (Durable Task Scheduler) instances of the data reset-demo deletes
#
# The reset deletes every wf.* row, but the Durable instances of the task hub keep timers that later call the activities
# against rows that no longer exist (the 2026-11 `record_clock_fired` KeyError). So the reset first terminates the
# non-terminal instances and, on request, purges the old terminal ones after the SQL reset.
#
# Routes (the DTS dashboard data-plane API, the same calls the dashboard at dashboard.durabletask.io makes; header `x-taskhub`;
# token: `az account get-access-token --resource https://durabletask.io`; role: Durable Task Data Contributor on the task hub):
#   POST   /v1/taskhubs/orchestrations/query            list (paged: pagination.startIndex / count) ........ proven live (clock-fired diagnosis)
#   POST   /v1/taskhubs/orchestrations/addhistoryevents graceful terminate (`executionTerminated` event) ... proven live (`.../terminate` is 404)
#   DELETE /v1/taskhubs/orchestrations/<instanceId>     purge one terminal instance ........................ taken from the dashboard's own client, NOT yet exercised live: behind -PurgeInstances
# ---------------------------------------------------------------------------------------------------------------
$script:DtsResource = 'https://durabletask.io'
$script:DtsTerminalStatuses = @('COMPLETED', 'FAILED', 'TERMINATED', 'CANCELED')
$script:DtsRetryDelaySeconds = 2
$script:DtsTokenCache = $null

function Get-DtsAccessToken {
    <# A data-plane token for the operator's current az context (DEMO_AUTH_MODE=Spn or the interactive user). Cached for 20 minutes in this process; never printed or recorded. #>
    if ($script:DtsTokenCache -and $script:DtsTokenCache.Expires -gt [DateTimeOffset]::UtcNow) { return $script:DtsTokenCache.Token }
    $t = [string](Invoke-Az -ArgList @('account', 'get-access-token', '--resource', $script:DtsResource, '--query', 'accessToken', '-o', 'tsv') -Text -NoRelogin)
    if ([string]::IsNullOrWhiteSpace($t)) { throw 'az returned no access token for the Durable Task Scheduler. Sign in first (az login, or DEMO_AUTH_MODE=Spn with the deployer service principal).' }
    $script:DtsTokenCache = @{ Token = $t; Expires = [DateTimeOffset]::UtcNow.AddMinutes(20) }
    return $t
}

function Get-DtsConnection {
    <# The scheduler endpoint (azd value DTS_ENDPOINT) and task hub (TASK_HUB_NAME, default th-presentations). The endpoint must be a *.durabletask.io host: the token is sent to it. #>
    $ep = ([string](Get-EnvValue -Name 'DTS_ENDPOINT' -Default '')).Trim().TrimEnd('/')
    if (-not $ep) { throw 'azd environment value DTS_ENDPOINT is missing (the Durable Task Scheduler endpoint). Provision first, or pass -SkipInstances to leave the workflow instances alone.' }
    if ($ep -notmatch '^https://[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.durabletask\.io$') { throw "DTS_ENDPOINT '$ep' is not an https://<scheduler>.<region>.durabletask.io endpoint: the access token is not sent to any other host." }
    $hub = ([string](Get-EnvValue -Name 'TASK_HUB_NAME' -Default 'th-presentations')).Trim()
    if ($hub -notmatch '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$') { throw "TASK_HUB_NAME '$hub' is not a task hub name." }
    return @{ Endpoint = $ep; TaskHub = $hub }
}

function Get-DtsErrorStatus {
    param($ErrorRecord)
    $e = $ErrorRecord.Exception
    $r = Get-Prop $e 'Response'
    if ($r -and (Get-Prop $r 'StatusCode')) { return [int]$r.StatusCode }
    $s = Get-Prop $e 'StatusCode'
    if ($s) { return [int]$s }
    return 0
}

function Invoke-DtsApi {
    <# One DTS dashboard-API call with the operator token and the `x-taskhub` header. Retries transient answers (408, 429, 5xx) twice; every call here is safe to repeat. #>
    param([Parameter(Mandatory)]$Connection, [Parameter(Mandatory)][ValidateSet('GET', 'POST', 'DELETE')][string]$Method, [Parameter(Mandatory)][string]$Path, $Body = $null)
    $p = @{ Method = $Method; Uri = "$($Connection.Endpoint)$Path"; Headers = @{ Authorization = "Bearer $(Get-DtsAccessToken)"; 'x-taskhub' = $Connection.TaskHub }; ContentType = 'application/json'; TimeoutSec = 60 }
    if ($null -ne $Body) { $p.Body = ($Body | ConvertTo-Json -Depth 10 -Compress) }
    $attempt = 0
    while ($true) {
        $attempt++
        try { return (Invoke-RestMethod @p) }
        catch {
            $status = Get-DtsErrorStatus $_
            if ($attempt -lt 3 -and ($status -in 408, 429, 500, 502, 503, 504 -or $status -eq 0)) { Start-Sleep -Seconds ($script:DtsRetryDelaySeconds * $attempt); continue }
            throw
        }
    }
}

function ConvertTo-DtsInstant {
    <# A DateTimeOffset (UTC) from what the API returns: a string with up to 9 fraction digits, or a [datetime] when the JSON parser converted it. $null when missing or unreadable. #>
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [DateTimeOffset]) { return $Value.ToUniversalTime() }
    if ($Value -is [datetime]) { return [DateTimeOffset]::new($Value.ToUniversalTime()) }
    $d = [DateTimeOffset]::MinValue
    if ([DateTimeOffset]::TryParse([string]$Value, [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal, [ref]$d)) { return $d.ToUniversalTime() }
    return $null
}

function ConvertTo-DtsInstance {
    param($O)
    $status = ([string](Get-Prop $O 'orchestrationStatus' '')) -replace '^ORCHESTRATION_STATUS_', ''
    return [pscustomobject]@{ InstanceId = [string](Get-Prop $O 'instanceId' ''); Name = [string](Get-Prop $O 'name' ''); Status = $status; Terminal = ($status -in $script:DtsTerminalStatuses)
        Created = (ConvertTo-DtsInstant (Get-Prop $O 'createdTimestamp')) }
}

function Get-DtsInstances {
    <# Every instance of the task hub, paged (100 per page), de-duplicated by instance ID. Read-only. #>
    param([Parameter(Mandatory)]$Connection, [int]$PageSize = 100)
    $byId = [ordered]@{}
    $start = 0; $guard = 0
    do {
        $r = Invoke-DtsApi -Connection $Connection -Method POST -Path '/v1/taskhubs/orchestrations/query' -Body @{ pagination = @{ startIndex = $start; count = $PageSize } }
        $page = @(Get-Prop $r 'orchestrations' @())
        foreach ($o in $page) { $i = ConvertTo-DtsInstance $o; if ($i.InstanceId) { $byId[$i.InstanceId] = $i } }
        $start += $page.Count
        $total = [int](Get-Prop $r 'totalCount' -1)
        $more = ($page.Count -ge $PageSize) -and ($total -lt 0 -or $start -lt $total)
        $guard++
    } while ($more -and $guard -lt 200)
    return @($byId.Values)
}

function Select-DtsInstances {
    <# Pure. The non-terminal (-Terminal:$false) or terminal (-Terminal) instances, only those created strictly before -Before when it is given (an instance with an unreadable creation time is then left out). #>
    param([object[]]$Instances = @(), [switch]$Terminal, $Before = $null)
    return @(@($Instances) | Where-Object { ($_.Terminal -eq [bool]$Terminal) -and ($null -eq $Before -or ($null -ne $_.Created -and $_.Created -lt $Before)) })
}

function Stop-DtsInstances {
    <# Graceful terminate: one `executionTerminated` history event per instance, sent in batches. The scheduler answers the list of instances it did NOT accept; acceptance is only a request (the instance
       reaches TERMINATED a few seconds later), so the caller waits and checks. Returns @{ Requested; Rejected (instance IDs and messages) }. #>
    param([Parameter(Mandatory)]$Connection, [object[]]$Instances = @(), [Parameter(Mandatory)][string]$Reason, [int]$BatchSize = 20)
    $rejected = [System.Collections.Generic.List[object]]::new()
    $ids = @(@($Instances) | ForEach-Object { $_.InstanceId })
    for ($i = 0; $i -lt $ids.Count; $i += $BatchSize) {
        $batch = @($ids[$i..([Math]::Min($i + $BatchSize, $ids.Count) - 1)])
        $events = [ordered]@{}
        $now = [DateTimeOffset]::UtcNow.ToString('o', [cultureinfo]::InvariantCulture)
        foreach ($id in $batch) { $events[$id] = [ordered]@{ eventId = -1; timestamp = $now; executionTerminated = [ordered]@{ input = $Reason; recurse = $true } } }
        try {
            $r = Invoke-DtsApi -Connection $Connection -Method POST -Path '/v1/taskhubs/orchestrations/addhistoryevents' -Body @{ events = $events }
            foreach ($id in @($r | Where-Object { $_ -is [string] -and $_ })) { if ($id -in $batch) { $rejected.Add(@{ instanceId = $id; error = 'not accepted by the scheduler' }) } }
        }
        catch {
            $m = Hide-Secrets ([string]$_.Exception.Message)
            foreach ($id in $batch) { $rejected.Add(@{ instanceId = $id; error = "terminate request failed: $m" }) }
        }
    }
    return @{ Requested = $ids.Count; Rejected = @($rejected) }
}

function Invoke-DtsTerminate {
    <# Terminates the given instances gracefully and waits (up to -WaitSeconds) until each is terminal. Instances that end terminal by themselves count as settled, not failed.
       Returns @{ Requested; Terminated (final status TERMINATED); Settled (ended some other way meanwhile); Failed (@{ phase; instanceId; error }) }. Idempotent: a re-run lists only what is left. #>
    param([Parameter(Mandatory)]$Connection, [object[]]$Instances = @(), [Parameter(Mandatory)][string]$Reason, [int]$WaitSeconds = 180, [int]$IntervalSeconds = 5)
    $out = @{ Requested = @($Instances).Count; Terminated = 0; Settled = 0; Failed = @() }
    if ($out.Requested -eq 0) { return $out }
    $req = Stop-DtsInstances -Connection $Connection -Instances $Instances -Reason $Reason
    $why = @{}; foreach ($r in $req.Rejected) { $why[$r.instanceId] = $r.error }
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds($WaitSeconds)
    $pending = @(@($Instances) | ForEach-Object { $_.InstanceId })
    $final = @{}
    while ($true) {
        $now = Get-DtsInstances -Connection $Connection
        $state = @{}; foreach ($n in $now) { $state[$n.InstanceId] = $n }
        $still = [System.Collections.Generic.List[string]]::new()
        foreach ($id in $pending) {
            if (-not $state.ContainsKey($id)) { $final[$id] = 'GONE'; continue }       # purged meanwhile: nothing left to terminate
            if ($state[$id].Terminal) { $final[$id] = $state[$id].Status } else { $still.Add($id) }
        }
        $pending = @($still)
        if ($pending.Count -eq 0 -or [DateTimeOffset]::UtcNow -ge $deadline) { break }
        Start-Sleep -Seconds $IntervalSeconds
    }
    foreach ($id in $final.Keys) { if ($final[$id] -eq 'TERMINATED') { $out.Terminated++ } else { $out.Settled++ } }
    $out.Failed = @($pending | ForEach-Object { @{ phase = 'terminate'; instanceId = $_; error = $(if ($why.ContainsKey($_)) { $why[$_] } else { "still not terminal after $WaitSeconds s" }) } })
    return $out
}

function Remove-DtsInstances {
    <# Purge: DELETE of each given terminal instance (history and metadata). Only ever called with an explicit list, so nothing outside it can be removed. A 404 (already gone) counts as purged. #>
    param([Parameter(Mandatory)]$Connection, [object[]]$Instances = @())
    $purged = 0; $failed = [System.Collections.Generic.List[object]]::new()
    foreach ($i in @($Instances)) {
        try { $null = Invoke-DtsApi -Connection $Connection -Method DELETE -Path ('/v1/taskhubs/orchestrations/' + [uri]::EscapeDataString($i.InstanceId)); $purged++ }
        catch {
            if ((Get-DtsErrorStatus $_) -eq 404) { $purged++ }
            else { $failed.Add(@{ phase = 'purge'; instanceId = $i.InstanceId; error = (Hide-Secrets ([string]$_.Exception.Message)) }) }
        }
    }
    return @{ Purged = $purged; Failed = @($failed) }
}

function ConvertTo-InstanceCutoff {
    <# The -Before value: an ISO 8601 instant (no offset means UTC). Refused when unreadable or later than five minutes from now (a future cut-off would sweep up live cases). #>
    param([Parameter(Mandatory)][string]$Value)
    $d = ConvertTo-DtsInstant $Value
    if ($null -eq $d) { throw "-Before '$Value' is not a date and time (use ISO 8601 UTC, for example 2026-11-26T21:44:00Z)." }
    if ($d -gt [DateTimeOffset]::UtcNow.AddMinutes(5)) { throw "-Before $($d.ToString('o')) lies in the future: it would include instances of live cases." }
    return $d
}

function Write-InstancesRecord {
    <# `.azure/<env>/seed-instances-<UTC>.json`: the workflow instance step on its own (-InstancesOnly), or a reset stopped before its SQL step. IDs, statuses and counts only. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$Status, [Parameter(Mandatory)][hashtable]$Fields)
    $dir = Get-AzdEnvDir $Environment
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $report = [ordered]@{ kind = 'instances'; environment = $Environment; capturedUtc = (Get-UtcStamp); status = $Status }
    foreach ($k in $Fields.Keys) { $report[$k] = $Fields[$k] }
    $file = Join-Path $dir ("seed-instances-{0}.json" -f [DateTimeOffset]::UtcNow.ToString('yyyyMMddTHHmmssZ', [cultureinfo]::InvariantCulture))
    Set-Content -Path $file -Value ($report | ConvertTo-Json -Depth 6) -Encoding utf8
    return $file
}

function Format-InstanceFailures { param($Failures) return ((@($Failures) | ForEach-Object { "$($_.instanceId) ($($_.phase): $($_.error))" }) -join '; ') }

function Invoke-ResetDemo {
    <#
    .SYNOPSIS
        reset-demo. Order: list the hub's workflow instances (read-only) -> confirm -> terminate the non-terminal ones and wait -> SQL reset in the ops-runner job -> (with -PurgeInstances) purge the terminal ones created before the reset started.
    .PARAMETER InstancesOnly
        Only the workflow instance step, NO data reset. Needs -Before (UTC): terminate the non-terminal instances created before it and, with -PurgeInstances, purge the terminal ones created before it. The one-off orphan cleanup.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
    param([Parameter(Mandatory)][string]$Environment, [string]$RunDate, [string[]]$Scenarios, [switch]$NoReseed, [switch]$SkipPacks, [switch]$IncludeEicar, [switch]$Force, [switch]$PlanOnly,
        [switch]$SkipInstances, [switch]$PurgeInstances, [switch]$InstancesOnly, [string]$Before, [int]$InstanceWaitSeconds = 180)
    if ($InstancesOnly -and $SkipInstances) { throw '-InstancesOnly and -SkipInstances contradict each other.' }
    if ($PurgeInstances -and $SkipInstances) { throw '-PurgeInstances needs the workflow instance step; drop -SkipInstances.' }
    if ($InstancesOnly -and -not $Before) { throw '-InstancesOnly needs -Before <UTC instant>: only instances created before it are touched (for example -Before 2026-11-26T21:44:00Z).' }
    if ($Before -and -not $InstancesOnly) { throw '-Before applies to -InstancesOnly. A full reset uses the moment it starts as its cut-off, so nothing created later is ever purged.' }
    $resetStart = [DateTimeOffset]::UtcNow                       # the cut-off of the purge: instances created at or after it are never purged
    $cutoff = if ($InstancesOnly) { ConvertTo-InstanceCutoff -Value $Before } else { $resetStart }
    $stamp = $resetStart.ToString('yyyyMMddTHHmmssZ', [cultureinfo]::InvariantCulture)
    $reason = "reset-demo $stamp"
    $run = $null; $args_ = $null
    if (-not $InstancesOnly) {
        $run = Resolve-SeedRunDate -RunDate $RunDate
        $args_ = [ordered]@{ runDate = $run }
        $seedArgs = New-SeedArguments -RunDate $run -Scenarios $Scenarios -IncludeEicar:$IncludeEicar
        foreach ($k in 'scenarios', 'eicar') { if ($seedArgs.Contains($k)) { $args_[$k] = $seedArgs[$k] } }
        if ($NoReseed) { $args_.reseed = $false }
        if ($SkipPacks) { $args_.packs = $false }
    }

    # ---- read-only: what is in the task hub ------------------------------------------------------------------------------------------
    $conn = $null; $toStop = @(); $toPurgePreview = @(); $listNote = $null; $listed = $null
    if (-not $SkipInstances) {
        try {
            $conn = Get-DtsConnection
            $all = @(Get-DtsInstances -Connection $conn)
            $listed = $all.Count
            $toStop = @(Select-DtsInstances -Instances $all -Before $(if ($InstancesOnly) { $cutoff } else { $null }))
            $toPurgePreview = @(Select-DtsInstances -Instances $all -Terminal -Before $cutoff)
        }
        catch {
            if (-not $PlanOnly) { throw }
            $listNote = Hide-Secrets ([string]$_.Exception.Message)       # -PlanOnly runs without a sign-in: say so instead of failing
        }
    }
    $instanceItems = @(
        if ($SkipInstances) { 'leave the workflow (Durable) instances alone (-SkipInstances): their timers will call activities for rows the reset deletes' }
        elseif ($listNote) { "workflow instances: NOT LISTED ($listNote). Sign in (az login, or DEMO_AUTH_MODE=Spn) and run -PlanOnly again to see the count" }
        else {
            "gracefully TERMINATE $($toStop.Count) non-terminal workflow instance(s) of task hub $($conn.TaskHub) ($listed in the hub)$(if ($InstancesOnly) { ", created before $($cutoff.ToString('o'))" } else { ' (every one: the reset deletes all wf.* data)' }), reason '$reason', then wait up to $InstanceWaitSeconds s until they are terminal; a failure stops the run before any data is deleted unless -Force"
            if ($PurgeInstances) { "after the$(if ($InstancesOnly) { '' } else { ' SQL' }) step, PURGE the terminal instances created before $($cutoff.ToString('o')) ($($toPurgePreview.Count) terminal now, more after the terminate; instances created later are never purged). Route not yet exercised live" }
            else { 'purge nothing (-PurgeInstances purges the terminal instances created before the reset started; terminated instances stay as history until then)' }
        })
    if ($InstancesOnly) {
        Write-HookPlan -Hook 'reset-demo (instances only)' -Reads @("Durable Task Scheduler task hub: all instances, read-only") -Items (@($instanceItems) + @('NO data reset: the ops-runner job is not started, no SQL, Blob or Key Vault is touched'))
    }
    else {
        Write-HookPlan -Hook 'reset-demo' -Reads @("dataset coverage: run date $run is inside it", $(if ($SkipInstances) { 'workflow instances: skipped' } else { 'Durable Task Scheduler task hub: all instances, read-only' })) -Items (@($instanceItems) + @(
            'start the ops-runner job once (mode reset)',
            'DELETE the demo runtime data: workflow state and events, clocks, notices, gate contexts, documents and extractions, approval gates and signer history, fee quotes, approved cases, holds and clocks, AML alerts, screening runs, payment instructions',
            'KEEP (never touched): the approval token ledger (apr.approval_token), the workflow journal (wf.journal), the nonce stores, the agent kill switches, dir.user_directory, reference data, the layout cache, and all infrastructure',
            'restore the simulator switches to their defaults and the sanctions lists to the baseline versions',
            $(if ($NoReseed) { 'no re-seed (-NoReseed)' } else { "re-seed the relative dates for $run$(if ($SkipPacks) { ' without regenerating the packs (-SkipPacks)' } else { ' and regenerate the packs' })" }),
            'presentations registered afterwards get NEW references (the ledgers keep the old ones)'))
    }
    $preview = @{ Listed = $listed; ToTerminate = $toStop.Count; TerminalNow = $toPurgePreview.Count; Cutoff = $cutoff; Reason = $reason; Note = $listNote }
    if ($PlanOnly) { return @{ Planned = $true; Arguments = $args_; Instances = $preview } }
    $what = if ($InstancesOnly) { "terminate $($toStop.Count) workflow instance(s) created before $($cutoff.ToString('o'))$(if ($PurgeInstances) { ' and purge the old terminal ones' }) (no data reset)" }
            else { "delete the demo runtime data (ledgers are kept)$(if (-not $SkipInstances) { " and gracefully terminate $($toStop.Count) workflow instance(s)" })$(if ($PurgeInstances) { ', then purge the old terminal instances' })" }
    if (-not $Force -and -not $PSCmdlet.ShouldProcess("environment $Environment", $what)) { return @{ Planned = $false; Declined = $true } }

    # ---- 1. terminate (before any data is deleted) ---------------------------------------------------------------------------------------
    $term = @{ Requested = 0; Terminated = 0; Settled = 0; Failed = @() }
    $failures = @()
    if (-not $SkipInstances -and $toStop.Count -gt 0) {
        Write-Step "terminating $($toStop.Count) workflow instance(s) (reason '$reason'); waiting up to $InstanceWaitSeconds s"
        $term = Invoke-DtsTerminate -Connection $conn -Instances $toStop -Reason $reason -WaitSeconds $InstanceWaitSeconds
        $failures = @($term.Failed)
        Write-Step "workflow instances: $($term.Terminated) terminated, $($term.Settled) ended meanwhile, $($failures.Count) failed"
    }
    $fields = @{ instances_listed = $listed; instances_cutoffUtc = $cutoff.ToString('o'); instances_terminated = $term.Terminated; instances_settled = $term.Settled; instances_purged = 0; failures = @($failures) }
    if ($failures.Count -gt 0) {
        if (-not $Force) {
            $file = Write-InstancesRecord -Environment $Environment -Status 'terminate-failed-before-reset' -Fields $fields
            throw "reset-demo stopped BEFORE the data reset: $($failures.Count) workflow instance(s) could not be terminated: $(Format-InstanceFailures $failures). Nothing was deleted. Record: $file. Run it again (idempotent), or pass -Force to reset anyway."
        }
        Write-Warn "-Force: $($failures.Count) workflow instance(s) are still not terminal and the reset goes on: $(Format-InstanceFailures $failures)"
    }

    # ---- 2. SQL reset ------------------------------------------------------------------------------------------------------------------------
    $o = $null; $file = $null
    if (-not $InstancesOnly) {
        try { $o = Invoke-SeedRunner -Mode 'reset' -Arguments $args_ -What 'reset-demo' }
        catch {
            $null = Write-InstancesRecord -Environment $Environment -Status 'reset-job-failed-after-terminate' -Fields $fields
            throw
        }
    }

    # ---- 3. purge (only with -PurgeInstances; never an instance created at or after the cut-off) ------------------------------------------------------
    if ($PurgeInstances -and $conn) {
        $now = @(Get-DtsInstances -Connection $conn)
        $victims = @(Select-DtsInstances -Instances $now -Terminal -Before $cutoff)
        Write-Step "purging $($victims.Count) terminal workflow instance(s) created before $($cutoff.ToString('o'))"
        $p = Remove-DtsInstances -Connection $conn -Instances $victims
        $fields.instances_purged = $p.Purged
        $fields.failures = @(@($fields.failures) + @($p.Failed))
        if ($p.Failed.Count -gt 0) { Write-Warn "purge failed for $($p.Failed.Count) instance(s): $(Format-InstanceFailures $p.Failed)" }
    }

    if ($InstancesOnly) {
        $file = Write-InstancesRecord -Environment $Environment -Status $(if (@($fields.failures).Count -gt 0) { 'completed-with-failures' } else { 'ok' }) -Fields $fields
        Write-Step "reset-demo (instances only) done: $($fields.instances_terminated) terminated, $($fields.instances_purged) purged, $(@($fields.failures).Count) failure(s). Record: $file"
        return @{ Planned = $false; InstancesOnly = $true; Instances = $fields; Record = $file }
    }
    $extra = @{ runDate = $run; instancesSkipped = [bool]$SkipInstances }
    if (-not $SkipInstances) { foreach ($k in $fields.Keys) { $extra[$k] = $fields[$k] } }
    $file = Write-SeedRecord -Environment $Environment -Kind 'reset' -Outcome $o -Extra $extra
    Write-Step "reset-demo ok in $($o.Run.DurationSec) s: $(Format-SeedCounts $o.Counts)$(if (-not $SkipInstances) { "; workflow instances: $($fields.instances_terminated) terminated, $($fields.instances_purged) purged, $(@($fields.failures).Count) failure(s)" }). Record: $file"
    return @{ Planned = $false; Arguments = $args_; Outcome = $o; Record = $file; Instances = $fields }
}

# ---------------------------------------------------------------------------------------------------------------
# sync-user-directory
# ---------------------------------------------------------------------------------------------------------------
function Get-DemoUserSyncList {
    <#
    Reads the recorded persona users from the Entra manifest and, for each, the object ID, UPN and `otherMails` from Graph on THIS machine (the job holds no Graph permission). Roles are the persona's
    own plus any optional live-demo extra role recorded in the manifest for that user. Returns the list of non-secret user objects the job takes. Throws on a missing user, a UPN that does not match the
    record, or a missing notify address (unless -AllowMissingNotify).
    #>
    param([Parameter(Mandatory)][string]$Environment, [switch]$AllowMissingNotify)
    $m = Read-EntraManifest -Environment $Environment
    $assignments = @($m.entries | Where-Object { $_.kind -eq 'appRoleAssignment' })
    $list = [System.Collections.Generic.List[object]]::new()
    foreach ($p in (Get-DemoPersonas)) {
        $entry = Find-EntraManifestEntry -Manifest $m -Kind 'user' -LogicalName $p.short
        if (-not $entry) { throw "Persona user '$($p.short)' is not in the Entra manifest: run New-EntraUsers.ps1 first." }
        $u = Invoke-Graph -Method GET -Path "/users/$($entry.id)?`$select=id,userPrincipalName,displayName,otherMails,accountEnabled" -AllowFail
        if (Test-AzFailed $u) { throw "Reading user '$($p.short)' from Graph failed (HTTP $($u.ExitCode)): $($u.Error)" }
        $upn = ([string](Get-Prop $u 'userPrincipalName' '')).ToLowerInvariant()
        $recorded = ([string](Get-Prop (Get-Prop $entry 'extra') 'upn' '')).ToLowerInvariant()
        if ($recorded -and $upn -ne $recorded) { throw "User '$($p.short)': Graph says UPN '$upn' but the manifest recorded '$recorded'. Re-run New-EntraUsers.ps1 to record the current UPN." }
        $mails = @(Get-Prop $u 'otherMails' @() | Where-Object { $_ })
        $notify = if ($mails.Count -gt 0) { [string]$mails[0] } else { $null }
        if ($notify -and -not (Test-NotifyAddress $notify)) { throw "User '$($p.short)' has otherMails entry '$notify', which is not an e-mail address." }
        if (-not $notify -and -not $AllowMissingNotify) { throw "User '$($p.short)' has no otherMails address, so notices cannot reach it. Run New-EntraUsers.ps1 -NotifyEmail <address>, or pass -AllowMissingNotify." }
        $roles = [System.Collections.Generic.List[string]]::new()
        foreach ($r in $p.roles) { $roles.Add([string]$r) }
        foreach ($a in $assignments) {
            $x = Get-Prop $a 'extra'
            if ((Get-Prop $x 'optionalExtra' $false) -and ([string](Get-Prop $x 'principalId' '') -eq [string]$entry.id)) {
                $rv = [string](Get-Prop $x 'roleValue' ''); if ($rv -and -not $roles.Contains($rv)) { $roles.Add($rv) }
            }
        }
        $user = [ordered]@{ persona = $p.short; upn = $upn; oid = ([string]$entry.id).ToLowerInvariant(); displayName = [string]$p.displayName; roles = @($roles) }
        if ($notify) { $user.notifyAddress = $notify }
        $list.Add($user)
    }
    return @($list)
}

function Invoke-SyncUserDirectory {
    param([Parameter(Mandatory)][string]$Environment, [switch]$AllowMissingNotify, [switch]$PlanOnly)
    $users = @(Get-DemoUserSyncList -Environment $Environment -AllowMissingNotify:$AllowMissingNotify)
    $args_ = [ordered]@{ users = $users; complete = $true }
    $json = $args_ | ConvertTo-Json -Depth 6 -Compress
    $null = Test-OpsArgumentsSafe -Json $json                       # non-secret and at most 16 KB, the same guard Invoke-OpsRunner applies
    Write-HookPlan -Hook 'sync-user-directory' -Reads @('Entra manifest (object IDs of the persona users)', 'Microsoft Graph: userPrincipalName, otherMails of each recorded user (this machine, interactive or deployer identity)') -Items @(
        "pass $($users.Count) users (UPN, object ID, role set, notify address) to the ops-runner job (mode sync-user-directory); the job holds no Graph permission",
        'in the job: write dir.user_directory (upsert by UPN; one row per object ID; users the demo no longer has are disabled, not deleted)')
    if ($PlanOnly) { return @{ Planned = $true; Arguments = $args_; Users = $users } }
    $o = Invoke-SeedRunner -Mode 'sync-user-directory' -Arguments $args_ -What 'sync-user-directory'
    $file = Write-SeedRecord -Environment $Environment -Kind 'sync-user-directory' -Outcome $o
    Write-Step "sync-user-directory ok: $(Format-SeedCounts $o.Counts). Record: $file"
    return @{ Planned = $false; Arguments = $args_; Users = $users; Outcome = $o; Record = $file }
}

# ---------------------------------------------------------------------------------------------------------------
# scenario hooks (seed operations)
# ---------------------------------------------------------------------------------------------------------------
function New-SeedOperationArguments {
    <# Pure: validates the operation and its arguments the way the payload does, so a mistake costs no job start. #>
    param([Parameter(Mandatory)][string]$Operation, [string]$Name, [string]$Value, [string]$File = 'SC-8', [string]$PresentationRef)
    if ($Operation -notin $script:SeedOperations) { throw "Unknown operation '$Operation'. Known: $($script:SeedOperations -join ', ')." }
    $a = [ordered]@{ operation = $Operation }
    switch ($Operation) {
        'set-switch' {
            if ($Name -cnotmatch '^SIM_[A-Z0-9_]{3,60}$') { throw "Switch name '$Name' is not a simulator switch (SIM_...)." }
            if ([string]::IsNullOrWhiteSpace($Value) -or $Value.Length -gt 32) { throw 'A switch value is required (at most 32 characters).' }
            $a.name = $Name; $a.value = $Value
        }
        'list-update' { if ($File -cnotmatch '^[A-Z]{2}-\d{1,2}[a-z]?$') { throw "File '$File' must be a scenario id such as SC-8." }; $a.file = $File }
        'expire-fee-quote' { if ($PresentationRef -notmatch '^[A-Za-z0-9._-]{1,32}$') { throw 'PresentationRef must be a presentation reference.' }; $a.presentationRef = $PresentationRef }
    }
    return $a
}

function Invoke-SeedOperation {
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$Operation, [string]$Name, [string]$Value, [string]$File = 'SC-8', [string]$PresentationRef, [switch]$PlanOnly)
    $args_ = New-SeedOperationArguments -Operation $Operation -Name $Name -Value $Value -File $File -PresentationRef $PresentationRef
    Write-HookPlan -Hook "seed operation $Operation" -Items @('start the ops-runner job once (mode seed with an operation): no public route is involved') -Reads @()
    if ($PlanOnly) { return @{ Planned = $true; Arguments = $args_ } }
    $o = Invoke-SeedRunner -Mode 'seed' -Arguments $args_ -What "seed operation $Operation"
    Write-Step "seed operation $Operation ok: $(Format-SeedCounts $o.Counts)"
    return @{ Planned = $false; Arguments = $args_; Outcome = $o }
}
