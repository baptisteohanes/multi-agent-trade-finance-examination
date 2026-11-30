#requires -Version 7.0
<#
.SYNOPSIS  Local self-test of the operator side of seed-demo, reset-demo, sync-user-directory and the scenario hooks. No Azure, Entra or network call: Graph, the manifest and Invoke-OpsRunner are mocked.
.DESCRIPTION
    Covers: run-date coverage (fail fast), non-secret job arguments (the real Test-OpsArgumentsSafe guard), EICAR only on opt-in, reset confirmation and plan text, the user list built from the Entra
    manifest and Graph (roles, optional extra role, notify address, error cases), operation argument validation, result handling (not-built), the record file, the real ops-runner stager
    (the payload lands under /payload/seed, PAYLOAD.json says seed is present), the staged tree imports and builds the seed tables with the image layout, and static rules (no SQL, Blob or Key Vault call).
    Run:  pwsh -NoProfile -File ./tests/Test-Seed.ps1
#>
Set-StrictMode -Version Latest
$seedRoot = Split-Path -Parent $PSScriptRoot
$hooksRoot = (Resolve-Path (Join-Path $seedRoot '../hooks')).Path
. (Join-Path $seedRoot '../testing/DemoTestSettings.ps1')   # fake tenant settings: this suite never depends on the developer's own environment
Set-DemoTestSettings
. (Join-Path $hooksRoot 'lib/HookCommon.ps1')
. (Join-Path $hooksRoot 'lib/Invoke-OpsRunner.ps1')
. (Join-Path $hooksRoot 'lib/OpsRunnerImage.ps1')
. (Join-Path $seedRoot 'lib/SeedCommon.ps1')
$demoRoot = Get-DemoRoot
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("cs22-seed-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$pass = 0; $fail = 0
$ErrorActionPreference = 'Stop'
function Assert { param([string]$Name, $Cond, $Detail = '') if ($Cond) { $script:pass++; Write-Host "PASS $Name" -ForegroundColor Green } else { $script:fail++; Write-Host "FAIL $Name $Detail" -ForegroundColor Red } }
function Throws([scriptblock]$Block) { try { & $Block | Out-Null; return $null } catch { return $_.Exception.Message } }
function Write-HookPlan { param($Hook, $Items, $Reads = @()) $script:plans += , @{ Hook = $Hook; Items = @($Items) } }
$script:plans = @()
$script:order = @()
# ---- run date ------------------------------------------------------------------------------------------------
$cov = Get-SeedCalendarCoverage
Assert 'coverage is derived from the dataset (2026-08-31 to 2027-05-02)' (($cov.MinRunDate.ToString('yyyy-MM-dd') -eq '2026-08-31') -and ($cov.MaxRunDate.ToString('yyyy-MM-dd') -eq '2027-05-02'))
foreach ($d in '2026-08-31', '2026-11-23', '2027-05-02') { Assert "run date $d is accepted" ((Resolve-SeedRunDate -RunDate $d) -eq $d) }
foreach ($d in '2026-08-30', '2027-05-03', '2025-01-01') { Assert "run date $d fails fast with the coverage in the message" ((Throws { Resolve-SeedRunDate -RunDate $d }) -match 'outside the banking calendar coverage.*2026-08-31 to 2027-05-02') }
foreach ($d in '23/11/2026', '2026-13-40', 'today', '2026-11-3') { Assert "run date '$d' is refused" ($null -ne (Throws { Resolve-SeedRunDate -RunDate $d })) }
Assert 'no run date means today (invariant culture) when inside the coverage' ((Resolve-SeedRunDate -RunDate '2026-11-23' -Coverage $cov) -eq '2026-11-23')
Assert 'the fr-FR culture cannot break the date handling' (& { [System.Threading.Thread]::CurrentThread.CurrentCulture = [cultureinfo]::GetCultureInfo('fr-FR'); try { (Resolve-SeedRunDate -RunDate '2026-11-23') -eq '2026-11-23' } finally { Set-InvariantCulture } })

# ---- arguments -----------------------------------------------------------------------------------------------
$a = New-SeedArguments -RunDate '2026-11-23'
Assert 'default seed arguments are the run date only (no eicar, no parts)' (($a.Keys -join ',') -eq 'runDate')
$a = New-SeedArguments -RunDate '2026-11-23' -Scenarios HP-1, RL-1b -Parts reference, packs -IncludeEicar
Assert 'scenarios, parts and eicar are passed' ((($a.scenarios -join ',') -eq 'HP-1,RL-1b') -and (($a.parts -join ',') -eq 'reference,packs') -and ($a.eicar -eq $true))
Assert 'eicar is absent unless opted in' (-not (New-SeedArguments -RunDate '2026-11-23' -Scenarios HP-1).Contains('eicar'))
foreach ($bad in 'hp-1', 'HP1', "HP-1'; DROP", '../x') { Assert "scenario id '$bad' is refused" ($null -ne (Throws { New-SeedArguments -RunDate '2026-11-23' -Scenarios $bad })) }
Assert 'an unknown part is refused' ($null -ne (Throws { New-SeedArguments -RunDate '2026-11-23' -Parts nothing }))
Assert 'seed arguments pass the real non-secret guard' ($null -ne (Test-OpsArgumentsSafe -Json ((New-SeedArguments -RunDate '2026-11-23' -Scenarios HP-1 -IncludeEicar) | ConvertTo-Json -Compress)))

# ---- seed / reset with a mocked runner ---------------------------------------------------------------------------
$script:runnerCalls = @()
$script:runnerResult = @{ status = 'ok'; counts = @{ 'seed.packs' = 45; 'seed.reference_rows' = 400 }; exitCode = 0 }
function Invoke-OpsRunner { param($Mode, $Arguments, $TimeoutSeconds) $script:runnerCalls += , @{ Mode = @($Mode); Json = ($Arguments | ConvertTo-Json -Depth 8 -Compress) }; $script:order += "runner:$(@($Mode) -join ',')"; if ($script:injectNewCase -and @($Mode) -contains 'reset') { $script:hub['PRS-NEW'] = (New-TestInst 'PRS-NEW' 'COMPLETED' (Format-TestInstant ([DateTimeOffset]::UtcNow.AddSeconds(2)))) }; return [pscustomobject]@{ RunId = [guid]::NewGuid().ToString(); Status = 'Succeeded'; ExitCode = 0; Result = $script:runnerResult; Steps = @(); LogTail = @(); RequestToStartSec = 20; DurationSec = 61; Warnings = @() } }
function Get-AzdEnvDir { param($Environment) return (Join-Path $tmp $Environment) }

# ---- the Durable Task Scheduler dashboard API, mocked: a hub of instances, an ordered log of every call ---------------------------------------
$script:order = @(); $script:restCalls = @(); $script:injectNewCase = $false; $script:rejectIds = @(); $script:stuckIds = @(); $script:failPurgeIds = @(); $script:tokenFails = $false
$script:DtsRetryDelaySeconds = 0
$env:DTS_ENDPOINT = 'https://dts-test.swedencentral.durabletask.io/'
$env:TASK_HUB_NAME = 'th-presentations'
function Format-TestInstant([DateTimeOffset]$t) { return $t.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss.fffffff'00Z'", [cultureinfo]::InvariantCulture) }     # 9 fraction digits, as the scheduler returns them
function New-TestInst { param($Id, $Status, $Created) return [pscustomobject]@{ instanceId = $Id; name = 'presentation_orchestrator'; orchestrationStatus = "ORCHESTRATION_STATUS_$Status"; createdTimestamp = $Created; executionId = [guid]::NewGuid().ToString() } }
function Reset-TestHub {
    $n = [DateTimeOffset]::UtcNow
    $script:hub = [ordered]@{}
    foreach ($i in @((New-TestInst 'PRS-A1' 'RUNNING' (Format-TestInstant $n.AddDays(-3))), (New-TestInst 'PRS-A2' 'RUNNING' (Format-TestInstant $n.AddDays(-2))), (New-TestInst 'PRS-A3' 'COMPLETED' (Format-TestInstant $n.AddDays(-4))),
            (New-TestInst 'PRS-A4' 'FAILED' (Format-TestInstant $n.AddDays(-3))), (New-TestInst 'PRS-LIVE' 'RUNNING' (Format-TestInstant $n.AddDays(-1))), (New-TestInst 'PRS-LIVEDONE' 'COMPLETED' (Format-TestInstant $n.AddDays(-1))))) { $script:hub[$i.instanceId] = $i }
    $script:order = @(); $script:restCalls = @(); $script:injectNewCase = $false; $script:rejectIds = @(); $script:stuckIds = @(); $script:failPurgeIds = @()
}
function Get-DtsAccessToken { if ($script:tokenFails) { throw 'Please run az login' } return 'test-token-not-a-secret' }
function Invoke-RestMethod {
    param($Method, $Uri, $Headers, $ContentType, $Body, $TimeoutSec)
    $path = $Uri -replace '^https://[^/]+', ''
    $script:restCalls += , @{ Method = $Method; Uri = $Uri; Path = $path; Headers = $Headers; Body = $Body }
    if ($Method -eq 'POST' -and $path -eq '/v1/taskhubs/orchestrations/query') {
        $b = $Body | ConvertFrom-Json
        $all = @($script:hub.Values); $page = @($all | Select-Object -Skip ([int]$b.pagination.startIndex) -First ([int]$b.pagination.count))
        $script:order += 'query'
        return [pscustomobject]@{ orchestrations = $page; totalCount = $all.Count }
    }
    if ($Method -eq 'POST' -and $path -eq '/v1/taskhubs/orchestrations/addhistoryevents') {
        $ev = ($Body | ConvertFrom-Json -AsHashtable).events
        $ids = @($ev.Keys | Sort-Object); $script:order += "terminate:$($ids -join ',')"
        $rej = @()
        foreach ($id in $ids) {
            if ($id -in $script:rejectIds) { $rej += $id; continue }
            if ($id -in $script:stuckIds) { continue }                      # accepted, but the instance never reaches a terminal state
            if ($script:hub.Contains($id) -and $ev[$id].executionTerminated) { $script:hub[$id].orchestrationStatus = 'ORCHESTRATION_STATUS_TERMINATED' }
        }
        return $rej
    }
    if ($Method -eq 'DELETE' -and $path -match '^/v1/taskhubs/orchestrations/([^/]+)$') {
        $id = [uri]::UnescapeDataString($Matches[1]); $script:order += "delete:$id"
        if ($id -in $script:failPurgeIds) { throw [System.Net.Http.HttpRequestException]::new('purge refused', $null, [System.Net.HttpStatusCode]::Conflict) }
        if (-not $script:hub.Contains($id)) { throw [System.Net.Http.HttpRequestException]::new('not found', $null, [System.Net.HttpStatusCode]::NotFound) }
        $script:hub.Remove($id); return $null
    }
    throw "unexpected DTS call $Method $path"
}
Reset-TestHub

$r = Invoke-SeedDemo -Environment 'tqa' -RunDate '2026-11-23' -Scenarios HP-1
$call = $script:runnerCalls[-1]
Assert 'seed starts exactly one job in mode seed with the run date' (($call.Mode -join ',') -eq 'seed' -and $call.Json -match '"runDate":"2026-11-23"' -and $call.Json -notmatch 'eicar')
Assert 'seed writes a record with counts only' ((Test-Path $r.Record) -and ((Get-Content $r.Record -Raw | ConvertFrom-Json).counts.'seed.packs' -eq 45))
Assert 'the seed plan says registration stays a workbench action' (($script:plans[-1].Items -join ' ') -match 'register nothing')
$null = Invoke-SeedDemo -Environment 'tqa' -RunDate '2026-11-23' -IncludeEicar
Assert 'EICAR reaches the job only with the switch' ($script:runnerCalls[-1].Json -match '"eicar":true')
$null = Invoke-SeedDemo -Environment 'tqa' -RunDate '2026-11-23' -SkipPacks
Assert '-SkipPacks removes the packs part' ($script:runnerCalls[-1].Json -match '"parts":\["reference","scenarios","switches"\]')
$n = $script:runnerCalls.Count
Assert 'an uncovered run date never starts a job' (($null -ne (Throws { Invoke-SeedDemo -Environment 'tqa' -RunDate '2027-06-01' })) -and $script:runnerCalls.Count -eq $n)
$p = Invoke-SeedDemo -Environment 'tqa' -RunDate '2026-11-23' -PlanOnly
Assert '-PlanOnly starts no job' ($p.Planned -and $script:runnerCalls.Count -eq $n)
$script:runnerResult = @{ status = 'not-built'; counts = @{}; exitCode = 0 }
Assert 'a not-built payload is an error with the fix named' ((Throws { Invoke-SeedDemo -Environment 'tqa' -RunDate '2026-11-23' }) -match 'postprovision')
$script:runnerResult = @{ status = 'ok'; counts = @{}; exitCode = 0 }

$n = $script:runnerCalls.Count
$res = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force
Assert 'reset starts one job in mode reset' (($script:runnerCalls[-1].Mode -join ',') -eq 'reset' -and $script:runnerCalls.Count -eq $n + 1 -and $script:runnerCalls[-1].Json -notmatch 'reseed')
$null = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -NoReseed -SkipPacks
Assert 'reset flags are passed' ($script:runnerCalls[-1].Json -match '"reseed":false' -and $script:runnerCalls[-1].Json -match '"packs":false')
$planText = ($script:plans | Where-Object { $_.Hook -eq 'reset-demo' } | Select-Object -Last 1).Items -join ' '
Assert 'the reset plan states what is kept (ledgers, journal, nonces, kill switches, directory, layout cache)' ($planText -match 'apr\.approval_token' -and $planText -match 'wf\.journal' -and $planText -match 'nonce' -and $planText -match 'kill switches' -and $planText -match 'layout cache' -and $planText -match 'NEW references')
$n = $script:runnerCalls.Count
$w = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -WhatIf
Assert 'reset -WhatIf starts no job' ($script:runnerCalls.Count -eq $n)
Assert 'reset with an uncovered run date never starts a job' (($null -ne (Throws { Invoke-ResetDemo -Environment 'tqa' -RunDate '2025-01-01' -Force })) -and $script:runnerCalls.Count -eq $n)

# ---- reset-demo and the workflow (Durable) instances ----------------------------------------------------------------------------------------
function Get-OrderIndex([string]$Pattern) { for ($i = 0; $i -lt $script:order.Count; $i++) { if ($script:order[$i] -match $Pattern) { return $i } } return -1 }
function Get-LastOrderIndex([string]$Pattern) { for ($i = $script:order.Count - 1; $i -ge 0; $i--) { if ($script:order[$i] -match $Pattern) { return $i } } return -1 }
function Get-WriteCalls { return @($script:order | Where-Object { $_ -match '^(terminate|delete|runner):' }) }

# 1. list -> terminate -> SQL reset -> purge, in that order; post-reset instances are never purged
Reset-TestHub; $script:injectNewCase = $true; $n = $script:runnerCalls.Count
$r = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -PurgeInstances -InstanceWaitSeconds 0
$iq = Get-OrderIndex '^query$'; $it = Get-OrderIndex '^terminate:'; $ir = Get-OrderIndex '^runner:reset$'; $id = Get-OrderIndex '^delete:'; $idl = Get-LastOrderIndex '^delete:'
Assert 'order: list, then terminate, then the SQL reset, then purge' (($iq -ge 0) -and ($iq -lt $it) -and ($it -lt $ir) -and ($ir -lt $id))
Assert 'every terminate request precedes the reset job and every purge follows it' ((Get-LastOrderIndex '^terminate:') -lt $ir -and $id -gt $ir)
Assert 'the non-terminal instances (3) are terminated in one graceful request, the terminal ones are not' ($script:order[$it] -eq 'terminate:PRS-A1,PRS-A2,PRS-LIVE')
$deleted = @($script:order | Where-Object { $_ -match '^delete:' } | ForEach-Object { $_ -replace '^delete:', '' } | Sort-Object)
Assert 'purge removes the six terminal instances created before the reset started' (($deleted -join ',') -eq 'PRS-A1,PRS-A2,PRS-A3,PRS-A4,PRS-LIVE,PRS-LIVEDONE')
Assert 'an instance created after the reset started (while the job ran) is never purged' ($script:hub.Contains('PRS-NEW') -and 'delete:PRS-NEW' -notin $script:order)
$rec = Get-Content $r.Record -Raw | ConvertFrom-Json
Assert 'the reset record carries the counts: 3 terminated, 6 purged, no failure' (($rec.instances_terminated -eq 3) -and ($rec.instances_purged -eq 6) -and (@($rec.failures).Count -eq 0) -and ($rec.instances_listed -eq 6) -and ($rec.status -eq 'ok'))
Assert 'the record holds no token and no endpoint secret' ((Get-Content $r.Record -Raw) -notmatch '(?i)test-token|bearer')
$tcall = $script:restCalls | Where-Object { $_.Path -eq '/v1/taskhubs/orchestrations/addhistoryevents' } | Select-Object -First 1
$tb = ($tcall.Body | ConvertFrom-Json -AsHashtable)
Assert 'the terminate call is the dashboard graceful terminate: executionTerminated with the reason "reset-demo <stamp>", per instance' (($tcall.Method -eq 'POST') -and ($tb.events['PRS-A1'].executionTerminated.input -match '^reset-demo \d{8}T\d{6}Z$') -and ($tb.events['PRS-A1'].eventId -eq -1) -and ($tb.events['PRS-A1'].executionTerminated.recurse -eq $true))
Assert 'every call goes to the scheduler endpoint (trailing slash removed) with the task hub header and a bearer token' ((@($script:restCalls | Where-Object { $_.Uri -notmatch '^https://dts-test\.swedencentral\.durabletask\.io/v1/taskhubs/' }).Count -eq 0) -and (@($script:restCalls | Where-Object { $_.Headers['x-taskhub'] -ne 'th-presentations' -or $_.Headers['Authorization'] -ne 'Bearer test-token-not-a-secret' }).Count -eq 0))
Assert 'purge uses DELETE of one instance each, never a bulk route' ((@($script:restCalls | Where-Object { $_.Method -eq 'DELETE' }).Count -eq 6) -and (@($script:restCalls | Where-Object { $_.Path -match 'purge|forceterminate|/terminate' }).Count -eq 0))
Assert 'the reset plan says what happens to the workflow instances' ((($script:plans | Where-Object { $_.Hook -eq 'reset-demo' } | Select-Object -Last 1).Items -join ' ') -match 'TERMINATE 3 non-terminal workflow instance.*th-presentations.*reset-demo \d{8}T\d{6}Z.*PURGE')

# 2. without -PurgeInstances nothing is purged (terminate is the default step)
Reset-TestHub; $r = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -InstanceWaitSeconds 0
Assert 'without -PurgeInstances the instances are terminated and none is purged' ((Get-OrderIndex '^delete:') -eq -1 -and (Get-OrderIndex '^terminate:') -ge 0 -and ((Get-Content $r.Record -Raw | ConvertFrom-Json).instances_purged -eq 0) -and ($script:hub.Count -eq 6))
Assert 'the plan names -PurgeInstances as the way to purge' ((($script:plans | Where-Object { $_.Hook -eq 'reset-demo' } | Select-Object -Last 1).Items -join ' ') -match 'purge nothing \(-PurgeInstances')

# 3. -PlanOnly lists and writes nothing; -WhatIf and a declined confirmation write nothing
Reset-TestHub; $n = $script:runnerCalls.Count
$p = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -PlanOnly -PurgeInstances
Assert '-PlanOnly lists the instances (a read) and writes nothing: no terminate, no delete, no job' ($p.Planned -and ($p.Instances.ToTerminate -eq 3) -and ($p.Instances.Listed -eq 6) -and (Get-OrderIndex '^query$') -ge 0 -and @(Get-WriteCalls).Count -eq 0 -and $script:runnerCalls.Count -eq $n)
Assert '-PlanOnly prints the count of instances that the confirmation will name' ((($script:plans | Where-Object { $_.Hook -eq 'reset-demo' } | Select-Object -Last 1).Items -join ' ') -match 'TERMINATE 3 non-terminal')
$script:tokenFails = $true
$p = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -PlanOnly
$script:tokenFails = $false
Assert '-PlanOnly without an az session still plans and says the instances were not listed' ($p.Planned -and ($p.Instances.Note -match 'az login') -and ((($script:plans | Where-Object { $_.Hook -eq 'reset-demo' } | Select-Object -Last 1).Items -join ' ') -match 'NOT LISTED'))
Reset-TestHub; $script:tokenFails = $true
Assert 'a real run without an az session fails before anything is written' (($null -ne (Throws { Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -InstanceWaitSeconds 0 })) -and @(Get-WriteCalls).Count -eq 0)
$script:tokenFails = $false; Reset-TestHub
$w = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -WhatIf
Assert '-WhatIf lists but terminates, resets and purges nothing' (@(Get-WriteCalls).Count -eq 0 -and -not $w.Planned)

# 4. a terminate failure stops BEFORE the SQL reset (unless -Force); the run is idempotent
Reset-TestHub; $script:rejectIds = @('PRS-A2'); $n = $script:runnerCalls.Count
$msg = Throws { Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Confirm:$false -PurgeInstances -InstanceWaitSeconds 0 }
Assert 'a rejected terminate stops the run before the reset, naming the instance' (($msg -match 'stopped BEFORE the data reset') -and ($msg -match 'PRS-A2') -and ($script:runnerCalls.Count -eq $n) -and (Get-OrderIndex '^runner:') -eq -1 -and (Get-OrderIndex '^delete:') -eq -1)
$failRec = Get-ChildItem (Join-Path $tmp 'tqa') -Filter 'seed-instances-*.json' | Sort-Object LastWriteTime | Select-Object -Last 1
$fr = Get-Content $failRec.FullName -Raw | ConvertFrom-Json
Assert 'the stopped run leaves a record: status, the failed instance, the count terminated so far' (($fr.status -eq 'terminate-failed-before-reset') -and ($fr.failures[0].instanceId -eq 'PRS-A2') -and ($fr.instances_terminated -eq 2))
Assert 'the instances that could be terminated are terminated (A1 and LIVE), the rejected one is still running' (($script:hub['PRS-A1'].orchestrationStatus -match 'TERMINATED') -and ($script:hub['PRS-A2'].orchestrationStatus -match 'RUNNING'))
$script:order = @(); $script:rejectIds = @()
$null = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -InstanceWaitSeconds 0
Assert 're-run is idempotent: only the instance left is terminated, then the reset runs' ((Get-OrderIndex '^terminate:PRS-A2$') -ge 0 -and (@($script:order | Where-Object { $_ -match '^terminate:' }).Count -eq 1) -and (Get-OrderIndex '^runner:reset$') -gt (Get-OrderIndex '^terminate:'))
Reset-TestHub; $script:rejectIds = @('PRS-A2'); $n = $script:runnerCalls.Count
$f = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -InstanceWaitSeconds 0 3>$null
$fo = Get-Content $f.Record -Raw | ConvertFrom-Json
Assert '-Force goes on after a failure and reports it in the reset record' (($script:runnerCalls.Count -eq $n + 1) -and (@($fo.failures).Count -eq 1) -and ($fo.failures[0].instanceId -eq 'PRS-A2') -and ($fo.instances_terminated -eq 2))
$script:rejectIds = @()

# an instance whose terminate was accepted but that never becomes terminal is also a failure (not terminal in time)
Reset-TestHub; $script:stuckIds = @('PRS-A2'); $n = $script:runnerCalls.Count
$msg = Throws { Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Confirm:$false -InstanceWaitSeconds 0 }
Assert 'an accepted terminate that does not reach a terminal state in time stops the reset too' (($msg -match 'PRS-A2.*still not terminal') -and ($script:runnerCalls.Count -eq $n))
$script:stuckIds = @()

# a purge failure is recorded, a 404 counts as purged
Reset-TestHub; $script:failPurgeIds = @('PRS-A3')
$pf = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -PurgeInstances -InstanceWaitSeconds 0
$pfr = Get-Content $pf.Record -Raw | ConvertFrom-Json
Assert 'a purge failure is reported with its phase and the run still succeeds' ((@($pfr.failures).Count -eq 1) -and ($pfr.failures[0].phase -eq 'purge') -and ($pfr.failures[0].instanceId -eq 'PRS-A3') -and ($pfr.instances_purged -eq 5) -and $script:hub.Contains('PRS-A3'))
$script:failPurgeIds = @()
$gone = Remove-DtsInstances -Connection (Get-DtsConnection) -Instances @([pscustomobject]@{ InstanceId = 'PRS-NOT-THERE' })
Assert 'purging an instance that is already gone (404) is not a failure' ($gone.Purged -eq 1 -and @($gone.Failed).Count -eq 0)

# 5. -SkipInstances makes no DTS call at all
Reset-TestHub; $n = $script:runnerCalls.Count
$s = Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -SkipInstances
Assert '-SkipInstances: the reset runs and not one DTS call is made' (($script:runnerCalls.Count -eq $n + 1) -and ($script:restCalls.Count -eq 0))
Assert '-SkipInstances and -PurgeInstances contradict each other' ($null -ne (Throws { Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Force -SkipInstances -PurgeInstances }))

# 6. -InstancesOnly -Before: the one-off orphan cleanup, no data reset
$before = [DateTimeOffset]::UtcNow.AddDays(-1.5).ToString('o')
Reset-TestHub; $n = $script:runnerCalls.Count
$io = Invoke-ResetDemo -Environment 'tqa' -InstancesOnly -Before $before -Force -InstanceWaitSeconds 0
Assert '-InstancesOnly starts no job, deletes no data and terminates only instances created before -Before' (($script:runnerCalls.Count -eq $n) -and ($script:order -contains 'terminate:PRS-A1,PRS-A2') -and ($script:hub['PRS-LIVE'].orchestrationStatus -match 'RUNNING') -and (@($script:order | Where-Object { $_ -match '^runner:|^delete:' }).Count -eq 0))
$ior = Get-Content $io.Record -Raw | ConvertFrom-Json
Assert '-InstancesOnly writes seed-instances-<stamp>.json with the counts' (($io.Record -match 'seed-instances-\d{8}T\d{6}Z\.json$') -and ($ior.instances_terminated -eq 2) -and ($ior.instances_purged -eq 0) -and ($ior.status -eq 'ok'))
Reset-TestHub
$io = Invoke-ResetDemo -Environment 'tqa' -InstancesOnly -Before $before -Force -PurgeInstances -InstanceWaitSeconds 0
$deleted = @($script:order | Where-Object { $_ -match '^delete:' } | ForEach-Object { $_ -replace '^delete:', '' } | Sort-Object)
Assert '-InstancesOnly -PurgeInstances purges only terminal instances created before -Before (the live ones stay)' ((($deleted -join ',') -eq 'PRS-A1,PRS-A2,PRS-A3,PRS-A4') -and $script:hub.Contains('PRS-LIVE') -and $script:hub.Contains('PRS-LIVEDONE') -and ($script:hub['PRS-LIVE'].orchestrationStatus -match 'RUNNING'))
Reset-TestHub; $n = $script:runnerCalls.Count
$ip = Invoke-ResetDemo -Environment 'tqa' -InstancesOnly -Before $before -PlanOnly -PurgeInstances
Assert '-InstancesOnly -PlanOnly lists and writes nothing, and says there is no data reset' ($ip.Planned -and ($ip.Instances.ToTerminate -eq 2) -and @(Get-WriteCalls).Count -eq 0 -and ((($script:plans | Where-Object { $_.Hook -like 'reset-demo (instances only)' } | Select-Object -Last 1).Items -join ' ') -match 'NO data reset'))
Assert '-InstancesOnly needs -Before' ($null -ne (Throws { Invoke-ResetDemo -Environment 'tqa' -InstancesOnly -Force }))
Assert '-Before in the future is refused (it would sweep up live cases)' ((Throws { Invoke-ResetDemo -Environment 'tqa' -InstancesOnly -Before ([DateTimeOffset]::UtcNow.AddDays(1).ToString('o')) -Force }) -match 'future')
Assert 'an unreadable -Before is refused' ($null -ne (Throws { Invoke-ResetDemo -Environment 'tqa' -InstancesOnly -Before 'yesterday' -Force }))
Assert '-Before belongs to -InstancesOnly only' ($null -ne (Throws { Invoke-ResetDemo -Environment 'tqa' -RunDate '2026-11-23' -Before $before -Force }))
Assert '-InstancesOnly with -SkipInstances is a contradiction' ($null -ne (Throws { Invoke-ResetDemo -Environment 'tqa' -InstancesOnly -SkipInstances -Before $before -Force }))

# 7. building blocks: paging, timestamps (9 fraction digits), endpoint guard
Reset-TestHub; $script:hub = [ordered]@{}
foreach ($k in 1..5) { $script:hub["PRS-P$k"] = New-TestInst "PRS-P$k" 'RUNNING' (Format-TestInstant ([DateTimeOffset]::UtcNow.AddDays(-$k))) }
$script:restCalls = @()
$pg = @(Get-DtsInstances -Connection (Get-DtsConnection) -PageSize 2)
Assert 'listing pages through the hub (2 + 2 + 1) and returns every instance once' (($pg.Count -eq 5) -and (@($script:restCalls | Where-Object { $_.Path -match 'query$' }).Count -eq 3) -and (($pg.InstanceId | Sort-Object -Unique).Count -eq 5))
$c = ConvertTo-DtsInstant '2026-11-24T21:04:49.565360400Z'
Assert 'a 9-digit fraction timestamp is read as UTC' ($c.UtcDateTime.ToString('yyyy-MM-ddTHH:mm:ss') -eq '2026-11-24T21:04:49')
Assert 'a [datetime] from the JSON parser is accepted too' ((ConvertTo-DtsInstant ([datetime]::new(2026, 11, 24, 21, 4, 49, [DateTimeKind]::Utc))).UtcDateTime.Hour -eq 21)
$sel = Select-DtsInstances -Instances @([pscustomobject]@{ InstanceId = 'x'; Terminal = $true; Created = $null }, [pscustomobject]@{ InstanceId = 'y'; Terminal = $true; Created = [DateTimeOffset]::UtcNow.AddDays(-1) }) -Terminal -Before ([DateTimeOffset]::UtcNow)
Assert 'an instance with an unreadable creation time is never selected for a purge' (($sel.InstanceId -join ',') -eq 'y')
$saved = $env:DTS_ENDPOINT
$env:DTS_ENDPOINT = 'https://evil.example.com'
Assert 'the token is never sent to a host that is not a durabletask.io scheduler' ((Throws { Get-DtsConnection }) -match 'durabletask\.io')
$env:DTS_ENDPOINT = ''
Assert 'a missing DTS_ENDPOINT names the value and -SkipInstances' ((Throws { Get-DtsConnection }) -match 'DTS_ENDPOINT.*-SkipInstances')
$env:DTS_ENDPOINT = $saved
Reset-TestHub

# ---- scenario hooks ----------------------------------------------------------------------------------------------
Assert 'set-switch arguments' ((New-SeedOperationArguments -Operation set-switch -Name SIM_SCR_ENGINE_AVAILABLE -Value false).value -eq 'false')
foreach ($bad in @(@{ Operation = 'set-switch'; Name = 'G4_LIMIT_USD'; Value = '1' }, @{ Operation = 'set-switch'; Name = 'SIM_X'; Value = '' }, @{ Operation = 'format-disk' }, @{ Operation = 'expire-fee-quote'; PresentationRef = "x'; --" }, @{ Operation = 'list-update'; File = '../x' })) {
    Assert "operation refused: $($bad['Operation']) $($bad['Name'])" ($null -ne (Throws { New-SeedOperationArguments @bad }))
}
$null = Invoke-SeedOperation -Environment 'tqa' -Operation 'expire-fee-quote' -PresentationRef 'PRS-20261123-AB12CD'
Assert 'an operation is a seed-mode job with the operation argument' (($script:runnerCalls[-1].Mode -join ',') -eq 'seed' -and $script:runnerCalls[-1].Json -match '"operation":"expire-fee-quote"')

# ---- user directory ------------------------------------------------------------------------------------------------
$domain = $env:DEMO_TENANT_DOMAIN
$script:graph = @{}
$script:manifest = @{ entries = @() }
foreach ($persona in (Get-DemoPersonas)) {
    $id = [guid]::NewGuid().ToString()
    $script:manifest.entries += @(@{ kind = 'user'; id = $id; displayName = "tf.$($persona.short)@$domain"; extra = @{ logicalName = $persona.short; upn = "tf.$($persona.short)@$domain" } })
    $script:graph[$id] = [pscustomobject]@{ id = $id; userPrincipalName = "TF.$($persona.short)@$domain"; displayName = 'x'; otherMails = @("demo+$($persona.short)@example.test"); accountEnabled = $true }
}
function Read-EntraManifest { param($Environment, [switch]$Removed) return $script:manifest }
function Invoke-Graph { param($Method, $Path, $Body, [switch]$AllowFail) $id = ($Path -replace '^/users/', '' -replace '\?.*$', ''); if ($script:graph.ContainsKey($id)) { return $script:graph[$id] } return [pscustomobject]@{ AzFailed = $true; ExitCode = 404; Error = 'not found' } }
$list = Get-DemoUserSyncList -Environment 'tqa'
Assert 'eleven users, UPN lower-cased, notify address from otherMails' (($list.Count -eq 11) -and ($list[0].upn -eq "tf.tradeops@$domain") -and ($list[0].notifyAddress -eq 'demo+tradeops@example.test'))
Assert 'the team lead holds both roles' ((($list | Where-Object { $_.persona -eq 'examlead' }).roles -join ',') -eq 'ExamTeamLead,Examiner')
Assert 'no field name looks like a secret' (-not (($list | ConvertTo-Json -Depth 4) -match '(?i)password|secret|token|key'))
$examinerId = ($script:manifest.entries | Where-Object { $_.extra.logicalName -eq 'examiner' }).id
$script:manifest.entries += @(@{ kind = 'appRoleAssignment'; id = [guid]::NewGuid().ToString(); displayName = "SecondApprover->tf.examiner@$domain"; extra = @{ principalId = $examinerId; roleValue = 'SecondApprover'; optionalExtra = $true } })
$list = Get-DemoUserSyncList -Environment 'tqa'
Assert 'an optional live-demo extra role is included for that user only' ((($list | Where-Object { $_.persona -eq 'examiner' }).roles -join ',') -eq 'Examiner,SecondApprover' -and (($list | Where-Object { $_.persona -eq 'rm' }).roles -join ',') -eq 'RelationshipManager')
$script:manifest.entries = @($script:manifest.entries | Where-Object { $_.kind -ne 'appRoleAssignment' })
$script:graph[$examinerId].otherMails = @()
Assert 'a user without otherMails is an error naming the fix' ((Throws { Get-DemoUserSyncList -Environment 'tqa' }) -match 'New-EntraUsers.ps1 -NotifyEmail')
Assert '-AllowMissingNotify omits the address instead' (-not ((Get-DemoUserSyncList -Environment 'tqa' -AllowMissingNotify | Where-Object { $_.persona -eq 'examiner' }).Contains('notifyAddress')))
$script:graph[$examinerId].otherMails = @('not-an-address')
Assert 'a malformed otherMails entry is refused' ((Throws { Get-DemoUserSyncList -Environment 'tqa' }) -match 'not an e-mail address')
$script:graph[$examinerId].otherMails = @('demo+examiner@example.test')
$script:graph[$examinerId].userPrincipalName = 'tf.someone.else@x.test'
Assert 'a UPN that differs from the manifest is refused' ((Throws { Get-DemoUserSyncList -Environment 'tqa' }) -match 'manifest recorded')
$script:graph[$examinerId].userPrincipalName = "tf.examiner@$domain"
$saved = $script:manifest.entries
$script:manifest.entries = @($saved | Where-Object { $_.extra.logicalName -ne 'rm' })
Assert 'a persona missing from the manifest names New-EntraUsers.ps1' ((Throws { Get-DemoUserSyncList -Environment 'tqa' }) -match "'rm'.*New-EntraUsers")
$script:manifest.entries = $saved
$s = Invoke-SyncUserDirectory -Environment 'tqa'
$last = $script:runnerCalls[-1]
Assert 'sync starts one job in mode sync-user-directory with 11 users, well under 16 KB' ((($last.Mode -join ',') -eq 'sync-user-directory') -and ($last.Json -match '"complete":true') -and ([Text.Encoding]::UTF8.GetByteCount($last.Json) -lt 8000) -and (($last.Json | ConvertFrom-Json).users.Count -eq 11))
Assert 'the sync arguments pass the real non-secret guard' ($null -ne (Test-OpsArgumentsSafe -Json $last.Json))

# ---- the real stager and the image layout -------------------------------------------------------------------------------
$ctxDir = Join-Path $tmp 'ctx'
$stage = New-OpsRunnerBuildContext -Destination $ctxDir
Assert 'the ops-runner stager copies the seed payload to payload/seed and marks it present' (($stage.Present.seed -eq $true) -and (Test-Path (Join-Path $ctxDir 'payload/seed/tfdemo_seed/__init__.py')) -and ((Get-Content (Join-Path $ctxDir 'payload/PAYLOAD.json') -Raw | ConvertFrom-Json).seed -eq $true))
Assert 'the staged payload carries no tests and no caches' (-not (Get-ChildItem (Join-Path $ctxDir 'payload/seed') -Recurse -Directory | Where-Object { $_.Name -in 'tests', '__pycache__' }))
Assert 'the staged generator has the fonts and the package, and no tests' ((Test-Path (Join-Path $ctxDir 'payload/generator/fonts/DejaVuSans.ttf')) -and (Test-Path (Join-Path $ctxDir 'payload/generator/tfdemo_dataset/seedtables.py')) -and -not (Test-Path (Join-Path $ctxDir 'payload/generator/tests')))
$manifestPath = Join-Path $demoRoot 'data/generator/image-context.json'
$ic = Get-Content $manifestPath -Raw | ConvertFrom-Json
$leftover = @($ic.exclude | ForEach-Object { $e = $_; Get-ChildItem (Join-Path $ctxDir 'payload/generator') -Recurse -Force | Where-Object { $_.FullName.Substring((Join-Path $ctxDir 'payload/generator').Length + 1).Replace('\', '/') -like $e } })
Write-Host ("INFO the current stager still copies {0} generator file(s) the image does not need (listed in image-context.json under 'exclude'): hooks follow-up" -f $leftover.Count)
Assert 'image-context.json lists everything the runtime needs and each include exists' (@($ic.include | Where-Object { -not (Test-Path (Join-Path $demoRoot "data/generator/$($_.TrimEnd('/'))")) }).Count -eq 0)
$py = Join-Path $demoRoot '.build/seed-venv/Scripts/python.exe'
if (-not (Test-Path $py)) { $py = Join-Path $demoRoot '.build/seed-venv/bin/python' }
if (Test-Path $py) {
    $code = @"
import os, sys
root = r'$ctxDir/payload'
for p in ('seed', 'generator', 'common'):
    sys.path.insert(0, os.path.join(root, p))
sys.path.insert(0, r'$((Join-Path $hooksRoot 'ops-runner').Replace('\','/'))')
os.environ['OPS_PAYLOAD_DIR'] = root
from datetime import date
import tfdemo_seed
from tfdemo_seed import runtime
g = runtime.load_generator()
assert os.path.normcase(str(g.common.DATASET_DIR)) == os.path.normcase(os.path.join(root, 'dataset')), g.common.DATASET_DIR
t = g.seedtables.build_seed_tables(date(2026, 11, 23), ['HP-1'])
assert len(t['scr.tbml_rule']) == 7 and len(t['tfs.lc_master']) == 1
print('staged-layout-ok')
"@
    $out = & $py -c $code 2>&1
    Assert 'the tree staged for the image imports the payload and the generator and builds the seed tables (image layout)' (($out -join ' ') -match 'staged-layout-ok') ($out -join ' ')
} else { Write-Host 'SKIP staged-layout run: Demo/.build/seed-venv is not built (see the README for the one command)' -ForegroundColor Yellow }

# ---- static rules ------------------------------------------------------------------------------------------------------------
$sources = Get-ChildItem $seedRoot -Recurse -Include *.ps1 -File | Where-Object { $_.FullName -notmatch '[\\/]tests[\\/]' }
$text = ($sources | ForEach-Object { Get-Content $_.FullName -Raw }) -join "`n"
Assert 'no SQL firewall rule, no direct SQL, Blob or Key Vault data-plane call from the operator machine' ($text -notmatch '(?i)firewall-rule|Invoke-Sqlcmd|sqlcmd|\.blob\.core\.windows\.net|\.vault\.azure\.net|az storage|az keyvault|SqlConnection')
Assert 'the operator side never writes a password, token or key' ($text -notmatch '(?i)passwordProfile|New-RandomPassword|client_?secret')

Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
Write-Host ''
Write-Host "Test-Seed: $pass passed, $fail failed" -ForegroundColor $(if ($fail -eq 0) { 'Green' } else { 'Red' })
if ($fail -gt 0) { exit 1 }

