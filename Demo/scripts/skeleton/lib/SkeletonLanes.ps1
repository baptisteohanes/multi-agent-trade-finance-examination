#requires -Version 7.0
<#
.SYNOPSIS
    Parallel lanes of the walking-skeleton runner (DEV-086, project decision): the phases that do not depend on each other run at the same time, as separate pwsh processes with their own logs and result records.
    Dot-source after SkeletonCommon.ps1. Functions only; the planning, the argument building, the lane state files and the log splitting are pure or local and are covered by the self-test.
.DESCRIPTION
    Two lanes, after the sequential prefix (Preflight .. Deploy) and before the sequential suffix (Teardown, Summary):

      chain         Hp1 > Function > Pr04 > Cold     GS-04 (HP-1), GS-03, GS-02 (kill switch, second provision), GS-05
      independent   Closed > Policy > Security > Private     GS-09, GS-11, GS-06 + GS-10, GS-08

    The dependencies were read from the code, not assumed:
      * GS-06 (T1, T4, T5, role listing), GS-09 (operator data plane), GS-11 (policy re-read) read nothing of HP-1 and write nothing it reads: fully independent.
      * GS-10 reads the HP-1 evidence (`Get-SkelFunctionEgressStatus`: the Function subnet is proven by the agent step of the HP-1 run) and GS-08 reads it too (`Get-SkelPrivatePathEvidence`). GS-08 also RUNS the real seed through the
        ops-runner job (schema, sql-users, sql-ping, seed), which writes the same SQL database the HP-1 run registers its presentation in: it starts only after HP-1 has finished (`Wait-SkelLanePhase`). Closed, Policy and the client
        run of Security (T1, T4, T5, egress from the Container Apps subnet) overlap HP-1; GS-10 itself is written after HP-1 is done.
      * Pr04 stops the extraction agent (kill switch), creates and deletes throwaway agents, and its second `azd provision` re-runs ARM for the whole estate and the hooks (API Management, the ops-runner job, schema, SQL users): that
        provision starts only after the independent lane has finished (`-BeforeProvision` of Invoke-SkelCheckPr04). Everything of Pr04 before it overlaps the independent lane; nothing in that lane calls the agent.
      * Cold (GS-05) runs a presentation through the agent: it stays in the chain after Pr04 has re-armed the kill switch.
    Each lane is `Run-Skeleton.ps1 -Lane <name> -LanePhases ...` with the same estate, run record, invocation id and approvals; it writes out/lanes/<lane>.json (phase states) and out/logs/lane-<lane>.log, and the parent splits that log
    into out/logs/phase-<Phase>.log and prints one summary. The estate record is written only by the chain lane while the lanes run. Needs -AssumeApproved (a lane has no keyboard); without it the run is sequential.
#>
Set-StrictMode -Version Latest

$script:SkelLanePhases = [ordered]@{
    chain       = @('Hp1', 'Function', 'Pr04', 'Cold')
    independent = @('Closed', 'Policy', 'Security', 'Private')
}

function Get-SkelLanePlan {
    <#
    Pure. Splits a resolved phase list into the sequential prefix, the two lanes and the sequential suffix. `parallel` is $false (with the reason) for -Sequential, a run that cannot approve its gates without the keyboard,
    a list where one lane has no phase, or a list where the lane phases are not one block. Returns @{ parallel; reason; prefix; chain; independent; suffix; waitHp1 }.
    #>
    param([Parameter(Mandatory)][string[]]$Phases, [switch]$Sequential, [bool]$AssumeApproved = $false)
    $all = @($Phases)
    $chain = @($script:SkelLanePhases.chain | Where-Object { $_ -in $all })
    $indep = @($script:SkelLanePhases.independent | Where-Object { $_ -in $all })
    $plan = @{ parallel = $false; reason = ''; prefix = $all; chain = $chain; independent = $indep; suffix = @(); waitHp1 = ('Hp1' -in $chain) }
    if ($Sequential) { $plan.reason = '-Sequential'; return $plan }
    if (-not $AssumeApproved) { $plan.reason = 'a lane has no keyboard for the gates: pass -AssumeApproved -ApprovalRef to run in parallel'; return $plan }
    if ($chain.Count -eq 0 -or $indep.Count -eq 0) { $plan.reason = 'only one lane has work in this plan'; return $plan }
    $lanePhases = @($script:SkelLanePhases.chain) + @($script:SkelLanePhases.independent)
    $idx = @(0..($all.Count - 1) | Where-Object { $all[$_] -in $lanePhases })
    $first = $idx[0]; $last = $idx[-1]
    if (($last - $first + 1) -ne $idx.Count) { $plan.reason = 'the lane phases are not one block of the plan'; return $plan }
    $plan.parallel = $true; $plan.reason = 'the chain and the independent lane run at the same time'
    $plan.prefix = @(if ($first -gt 0) { $all[0..($first - 1)] })
    $plan.suffix = @(if ($last -lt $all.Count - 1) { $all[($last + 1)..($all.Count - 1)] })
    return $plan
}

function Format-SkelLanePlan {
    <# Pure. The console lines that say what runs in parallel. #>
    param([Parameter(Mandatory)]$Plan)
    if (-not $Plan.parallel) { return @("Lanes     : sequential ($($Plan.reason))") }
    return @("Lanes     : PARALLEL ($($Plan.reason))", "  chain       : $(@($Plan.chain) -join ' > ')", "  independent : $(@($Plan.independent) -join ' > ')$(if ($Plan.waitHp1) { '   (Security waits for HP-1 before GS-10, Private starts after HP-1, the second provision of Pr04 waits for this lane)' })")
}

function ConvertTo-SkelProcessArgument {
    <# Pure. One argument of a child command line: quoted when it holds white space or a quote. #>
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Value)
    if ($Value -eq '') { return '""' }
    if ($Value -notmatch '[\s"]') { return $Value }
    return '"' + ($Value -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
}

function Get-SkelLaneArguments {
    <# Pure. The command line (without the executable) of one lane child: the same script, the same estate, the invocation id of the parent, only the phases of the lane. #>
    param(
        [Parameter(Mandatory)][string]$ScriptPath, [Parameter(Mandatory)][string]$Lane, [Parameter(Mandatory)][string[]]$Phases, [Parameter(Mandatory)][string]$EnvironmentName, [Parameter(Mandatory)][string]$InvocationId,
        [string]$AuthMode = '', [string]$NotifyEmail = '', [string]$ApprovalRef = '', [switch]$ReuseEstate, [int]$ColdThresholdSeconds = 90, [switch]$SkipProvisionAgain, [switch]$SkipWarmupVariant, [switch]$WaitHp1
    )
    $a = [System.Collections.Generic.List[string]]::new()
    foreach ($x in @('-NoProfile', '-NonInteractive', '-File', $ScriptPath)) { $a.Add($x) }
    $a.Add('-Lane'); $a.Add($Lane); $a.Add('-LanePhases'); $a.Add(($Phases -join ',')); $a.Add('-InvocationId'); $a.Add($InvocationId)
    $a.Add('-EnvironmentName'); $a.Add($EnvironmentName)
    if ($AuthMode) { $a.Add('-AuthMode'); $a.Add($AuthMode) }
    if ($NotifyEmail) { $a.Add('-NotifyEmail'); $a.Add($NotifyEmail) }
    $a.Add('-AssumeApproved'); $a.Add('-ApprovalRef'); $a.Add($ApprovalRef)
    if ($ReuseEstate) { $a.Add('-ReuseEstate') }
    $a.Add('-ColdThresholdSeconds'); $a.Add([string]$ColdThresholdSeconds)
    if ($SkipProvisionAgain) { $a.Add('-SkipProvisionAgain') }
    if ($SkipWarmupVariant) { $a.Add('-SkipWarmupVariant') }
    if ($WaitHp1) { $a.Add('-LaneWaitHp1') }
    return @($a)
}

# ---------------------------------------------------------------------------------------------------------------
# Lane state files (out/lanes/<lane>.json): written by the lane child, read by the other lane and by the parent
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelLanesDir {
    $d = Join-Path (Get-SkelDir) 'lanes'
    if (-not (Test-Path $d)) { New-Item -ItemType Directory -Force -Path $d | Out-Null }
    return $d
}

function Get-SkelLaneStatePath { param([Parameter(Mandatory)][string]$Lane) return (Join-Path (Get-SkelLanesDir) "$Lane.json") }

function Write-SkelLaneState {
    <# Atomic (Write-SkelJson writes beside the target and replaces it): the other lane never reads half a file. #>
    param([Parameter(Mandatory)][string]$Lane, [Parameter(Mandatory)]$State)
    Write-SkelJson -Path (Get-SkelLaneStatePath -Lane $Lane) -Object $State
}

function Read-SkelLaneState {
    <# The state of a lane, or $null (no file yet, or unreadable after the retries of Read-SkelJson). #>
    param([Parameter(Mandatory)][string]$Lane)
    try { return (Read-SkelJson -Path (Get-SkelLaneStatePath -Lane $Lane)) } catch { return $null }
}

function Initialize-SkelLaneState {
    param([Parameter(Mandatory)][string]$Lane, [Parameter(Mandatory)][string[]]$Phases)
    $st = [ordered]@{ lane = $Lane; pid = $PID; status = 'running'; startedUtc = (Get-SkelStamp); endedUtc = ''; phases = @($Phases | ForEach-Object { [ordered]@{ name = $_; status = 'pending'; startedUtc = ''; endedUtc = ''; seconds = 0; error = '' } }) }
    Write-SkelLaneState -Lane $Lane -State $st
    return $st
}

function Set-SkelLanePhase {
    <# status: running | done | failed. `Error` = the redacted message of a failed phase. #>
    param([Parameter(Mandatory)][string]$Lane, [Parameter(Mandatory)][string]$Phase, [Parameter(Mandatory)][ValidateSet('running', 'done', 'failed')][string]$Status, [string]$Error = '')
    $st = Read-SkelLaneState -Lane $Lane
    if (-not $st) { return }
    foreach ($p in @($st.phases)) {
        if ($p.name -ne $Phase) { continue }
        $p.status = $Status
        if ($Status -eq 'running') { $p.startedUtc = (Get-SkelStamp) }
        else {
            $p.endedUtc = (Get-SkelStamp)
            if ($p.startedUtc) { $p.seconds = [int]((ConvertTo-DateTimeOffset $p.endedUtc) - (ConvertTo-DateTimeOffset $p.startedUtc)).TotalSeconds }
            $p.error = (Hide-Secrets $Error)
        }
    }
    Write-SkelLaneState -Lane $Lane -State $st
}

function Complete-SkelLane {
    param([Parameter(Mandatory)][string]$Lane, [Parameter(Mandatory)][ValidateSet('done', 'failed')][string]$Status)
    $st = Read-SkelLaneState -Lane $Lane
    if (-not $st) { return }
    $st.status = $Status; $st.endedUtc = (Get-SkelStamp)
    Write-SkelLaneState -Lane $Lane -State $st
}

function Get-SkelLaneWaitState {
    <# Pure. `State` = the state of a lane; `Phase` = '' to wait for the whole lane. Returns 'done' (the phase or the lane is over and went well), 'failed' (it failed, or the lane ended without it), 'waiting', 'absent' (no state file). #>
    param($State, [string]$Phase = '')
    if (-not $State) { return 'absent' }
    $laneStatus = [string]$State.status
    if (-not $Phase) { return $(if ($laneStatus -eq 'done') { 'done' } elseif ($laneStatus -eq 'failed') { 'failed' } else { 'waiting' }) }
    $p = @($State.phases | Where-Object { $_.name -eq $Phase }) | Select-Object -First 1
    if (-not $p) { return $(if ($laneStatus -in 'done', 'failed') { 'failed' } else { 'waiting' }) }
    if ($p.status -eq 'done') { return 'done' }
    if ($p.status -eq 'failed') { return 'failed' }
    if ($laneStatus -in 'done', 'failed') { return 'failed' }   # the lane ended and the phase never finished
    return 'waiting'
}

function Get-SkelLanePollSeconds {
    <# How often a lane polls the state file of the other one (and the parent its children): 5 s by default, SKEL_LANE_POLL_SECONDS (1 to 60) overrides it (the self-test uses 1). #>
    $v = [string][Environment]::GetEnvironmentVariable('SKEL_LANE_POLL_SECONDS')
    if ($v -match '^[0-9]{1,2}$' -and [int]$v -ge 1 -and [int]$v -le 60) { return [int]$v }
    return 5
}

function Wait-SkelLanePhase {
    <#
    Waits until a phase of the OTHER lane is over (or the whole lane when -Phase is empty). Returns 'done', 'failed' (the phase failed or the lane ended without it: the caller goes on and its own check reports what it
    could not read), 'timeout' or 'absent' (the lane never started within the time). Prints what it waits for, once a minute.
    #>
    param([Parameter(Mandatory)][string]$Lane, [string]$Phase = '', [int]$TimeoutSeconds = 7200, [int]$PollSeconds = 0, [string]$Why = '')
    if ($PollSeconds -le 0) { $PollSeconds = Get-SkelLanePollSeconds }
    $what = if ($Phase) { "phase $Phase of lane $Lane" } else { "lane $Lane" }
    $started = Get-SkelNow; $deadline = $started.AddSeconds($TimeoutSeconds); $nextNote = $started.AddSeconds(60)
    Write-Step "Waiting for $what$(if ($Why) { ": $Why" })."
    while ($true) {
        $w = Get-SkelLaneWaitState -State (Read-SkelLaneState -Lane $Lane) -Phase $Phase
        if ($w -in 'done', 'failed') { Write-Step "$what is $w (waited $([int]((Get-SkelNow) - $started).TotalSeconds) s)."; return $w }
        if ((Get-SkelNow) -ge $deadline) { Write-Warn "Gave up waiting for $what after $TimeoutSeconds s."; return $(if ($w -eq 'absent') { 'absent' } else { 'timeout' }) }
        if ((Get-SkelNow) -ge $nextNote) { Write-Step "Still waiting for $what ($([int]((Get-SkelNow) - $started).TotalSeconds) s)."; $nextNote = (Get-SkelNow).AddSeconds(60) }
        Start-SkelPoll -Seconds $PollSeconds
    }
}

# ---------------------------------------------------------------------------------------------------------------
# Logs and the merged summary
# ---------------------------------------------------------------------------------------------------------------
function Split-SkelLaneLog {
    <# Splits the console log of a lane child at its `######## Phase <name> ########` banners into out/logs/phase-<name>.log (one file per phase, banner included). The lane log stays whole. Returns the list of files written. #>
    param([Parameter(Mandatory)][string]$LogPath, [Parameter(Mandatory)][string]$Lane)
    if (-not (Test-Path $LogPath)) { return @() }
    $dir = Get-SkelDir 'logs'
    $files = [System.Collections.Generic.List[string]]::new()
    $current = $null; $buf = [System.Collections.Generic.List[string]]::new()
    $flush = {
        if ($current) {
            $p = Join-Path $dir "phase-$current.log"
            [System.IO.File]::WriteAllText($p, ((@($buf) -join "`n") + "`n"), [System.Text.UTF8Encoding]::new($false))
            $files.Add($p)
        }
    }
    foreach ($l in @(Get-Content -LiteralPath $LogPath)) {
        if ($l -match '^#{8} Phase (?<n>[A-Za-z0-9]+) #{8}\s*$') { & $flush; $current = $Matches['n']; $buf = [System.Collections.Generic.List[string]]::new() }
        if ($current) { $buf.Add([string]$l) }
    }
    & $flush
    return @($files)
}

function Format-SkelLanesSummary {
    <# Pure. `Results` = @{ lane; exitCode; seconds; state } per lane. One line per phase, then one line per lane. #>
    param([Parameter(Mandatory)][object[]]$Results)
    $l = [System.Collections.Generic.List[string]]::new()
    $l.Add('Parallel lanes, merged summary:')
    foreach ($r in $Results) {
        $l.Add(("  lane {0,-12} exit {1}  {2} s   log out/logs/lane-{0}.log" -f $r.lane, $r.exitCode, [int]$r.seconds))
        foreach ($p in @($r.state.phases)) { $l.Add(("    {0,-9} {1,-8} {2,5} s{3}   out/logs/phase-{0}.log" -f $p.name, $p.status, [int]$p.seconds, $(if ($p.error) { "  $($p.error)" } else { '' }))) }
    }
    return @($l)
}

function Invoke-SkelLanes {
    <#
    Starts one pwsh child per lane (`Arguments` = scriptblock lane -> argument array), waits for both, prints a progress line every minute, splits their logs per phase and returns the results.
    A child that is still running when this function is left early (an error, Ctrl+C) is stopped. Never throws for a failed lane: the caller reads `exitCode`.
    #>
    param(
        [Parameter(Mandatory)]$Plan, [Parameter(Mandatory)][scriptblock]$Arguments, [int]$ProgressSeconds = 60, [int]$PollSeconds = 0
    )
    if ($PollSeconds -le 0) { $PollSeconds = [math]::Min(3, (Get-SkelLanePollSeconds)) }
    $pwsh = (Get-Process -Id $PID).Path
    $logs = Get-SkelDir 'logs'
    $procs = [ordered]@{}
    $lanes = @(@('chain', @($Plan.chain)), @('independent', @($Plan.independent)))
    try {
        foreach ($ln in $lanes) {
            $lane = [string]$ln[0]; $phases = @($ln[1])
            $null = Initialize-SkelLaneState -Lane $lane -Phases $phases
            $out = Join-Path $logs "lane-$lane.log"; $err = Join-Path $logs "lane-$lane.err.log"
            foreach ($f in $out, $err) { if (Test-Path $f) { Remove-Item -LiteralPath $f -Force } }
            $argText = (@(& $Arguments $lane $phases) | ForEach-Object { ConvertTo-SkelProcessArgument -Value ([string]$_) }) -join ' '
            $p = Start-Process -FilePath $pwsh -ArgumentList $argText -RedirectStandardOutput $out -RedirectStandardError $err -NoNewWindow -PassThru
            $procs[$lane] = @{ proc = $p; started = (Get-SkelNow); out = $out; err = $err; phases = $phases }
            Write-Step "Lane $lane started (pid $($p.Id)): $($phases -join ' > '). Log: out/logs/lane-$lane.log"
        }
        $nextNote = (Get-SkelNow).AddSeconds($ProgressSeconds)
        while (@($procs.Values | Where-Object { -not $_.proc.HasExited }).Count -gt 0) {
            Start-SkelPoll -Seconds $PollSeconds
            if ((Get-SkelNow) -ge $nextNote) {
                $parts = foreach ($k in $procs.Keys) {
                    $st = Read-SkelLaneState -Lane $k
                    $cur = if ($st) { @($st.phases | Where-Object { $_.status -eq 'running' }) | Select-Object -First 1 } else { $null }
                    $doneN = if ($st) { @($st.phases | Where-Object { $_.status -eq 'done' }).Count } else { 0 }
                    "$k $(if ($procs[$k].proc.HasExited) { 'finished' } elseif ($cur) { "$($cur.name) running" } else { 'between phases' }) ($doneN of $(@($procs[$k].phases).Count) done)"
                }
                Write-Step "Lanes: $($parts -join ' | ')"
                $nextNote = (Get-SkelNow).AddSeconds($ProgressSeconds)
            }
        }
    }
    finally {
        foreach ($k in @($procs.Keys)) { $p = $procs[$k].proc; if (-not $p.HasExited) { try { $p.Kill($true) } catch { } } }
    }
    $results = foreach ($k in $procs.Keys) {
        $p = $procs[$k].proc; $p.WaitForExit()
        $files = @(Split-SkelLaneLog -LogPath $procs[$k].out -Lane $k)
        [ordered]@{ lane = $k; exitCode = [int]$p.ExitCode; seconds = ((Get-SkelNow) - $procs[$k].started).TotalSeconds; state = (Read-SkelLaneState -Lane $k); log = $procs[$k].out; errLog = $procs[$k].err; phaseLogs = $files }
    }
    return @($results)
}

function Get-SkelLaneFailures {
    <# Pure. The one-line reasons of the lanes that did not end well: a non-zero exit, a failed phase, a phase that never finished. #>
    param([Parameter(Mandatory)][object[]]$Results)
    $out = foreach ($r in $Results) {
        $bad = @(@($r.state.phases) | Where-Object { $_.status -ne 'done' })
        if ([int]$r.exitCode -eq 0 -and $bad.Count -eq 0) { continue }
        $why = if ($bad.Count -gt 0) { (@($bad | ForEach-Object { "$($_.name) $($_.status)$(if ($_.error) { ': ' + $_.error })" }) -join '; ') } else { 'the lane process exited non-zero' }
        "lane $($r.lane) (exit $($r.exitCode)): $why. See out/logs/lane-$($r.lane).log and out/logs/lane-$($r.lane).err.log."
    }
    return @($out)
}

function Get-SkelRunExitCode {
    <#
    Pure (observation O-1 of an earlier run). The exit code of a run that wrote the Gate GS summary: 0 when the verdict is PASS, or when the only check that does not pass is GS-07 and the run is a reuse run that does not tear down
    (GS-07 runs only in the final `-ReuseEstate -Teardown` run: pending by design); 2 otherwise (the verdict is FAIL). A run that stopped on an error exits 1 elsewhere. `Summary` = Get-GateSummary.
    #>
    param([Parameter(Mandatory)]$Summary, [bool]$ReuseWithoutTeardown = $false)
    $notPass = @(@($Summary.checks) | Where-Object { [string]$_.status -ne 'pass' })
    if ([string]$Summary.verdict -eq 'PASS' -or $notPass.Count -eq 0) { return @{ code = 0; reason = 'Gate GS PASS.' } }
    if ($ReuseWithoutTeardown -and $notPass.Count -eq 1 -and [string]$notPass[0].id -eq 'GS-07') { return @{ code = 0; reason = 'Gate GS: all checks pass except GS-07, which is pending by design (it runs in the final -ReuseEstate -Teardown run).' } }
    return @{ code = 2; reason = "Gate GS FAIL ($($Summary.passed) of $($Summary.total)): $((@($notPass | ForEach-Object { "$($_.id) $($_.status)" })) -join ', ')." }
}
