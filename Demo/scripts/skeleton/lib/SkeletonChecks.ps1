#requires -Version 7.0
<#
.SYNOPSIS
    The Gate GS checks of Details section 16: GS-01 to GS-11. Dot-source after SkeletonCommon, SkeletonPreflight, SkeletonProvision and SkeletonClient.
.DESCRIPTION
    Every check writes ONE record (out/results/GS-nn.json) with sub-checks; the summary passes only when all eleven pass. Pure helpers (`Get-Hp1SubChecks`, `Test-RefusalRows`, `Get-RoleListingSubChecks`,
    `Get-ColdMetrics`, `Get-ProvisionSubChecks`) hold the pass rules so they are unit-tested without Azure; the `Invoke-SkelCheck*` functions only gather facts and call them.

    Evidence rules (G0 finding 7): Foundry reports an APIM 401 or 403 as 400 or 424, so every refusal is read from `ApiManagementGatewayLogs` (response code, and whether API Management answered by itself:
    no backend response code). A 200 is read the same way. No token, password, key or document text is stored: counts, statuses, identifiers and timings only.

    Limitations that are inherent to the skeleton are written into each record (`limitations`) so the deployer reports them instead of hiding them: no workbench so the registration is made by the
    labelled skeleton client with the workbench identity; no gate is signed (signing method `recorded-interactive`, no password flow); the extraction agent needs no MCP approval (`require_approval: never`),
    so the approval round trip is not exercised; the stop and re-arm HTTP routes need a forwarded user token that only an interactive browser session can obtain, so the kill switch is set by the
    `workflow` identity itself, which is what the route does after its checks.
#>
Set-StrictMode -Version Latest

$script:ToolNames = @('get_presentation_documents', 'get_layout_result', 'save_extraction_result')
$script:GsKillSwitchValue = 'tf-ks-extraction'

function New-SkelPresentationRef {
    param([Parameter(Mandatory)][string]$Prefix)
    return ("{0}-{1}" -f $Prefix, [DateTimeOffset]::UtcNow.ToString('yyMMddHHmmss', $script:SkelInv))
}

function Get-SkelToday { return [DateTimeOffset]::UtcNow.ToString('yyyy-MM-dd', $script:SkelInv) }

function Get-CheckStatus {
    param([Parameter(Mandatory)][string]$Id)
    $r = Read-SkelJson -Path (Join-Path (Get-SkelDir 'results') "$Id.json")
    if ($r) { return [string]$r.status } else { return 'not-run' }
}

# ---------------------------------------------------------------------------------------------------------------
# GS-04 HP-1 to EXTRACTED (and the facts GS-02, GS-03 and GS-05 build on)
# ---------------------------------------------------------------------------------------------------------------
function Get-Hp1SubChecks {
    <# Pure. `Steps` = label -> step line of the client run (seed-calendar, register, poll, report). -ExpectRealDi: the first run must have made real Document Intelligence calls (layout `ready`), a repeat run may hit the cache. #>
    param([Parameter(Mandatory)]$Steps, [switch]$ExpectRealDi)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $get = { param($l) if ($Steps.ContainsKey($l)) { $Steps[$l] } else { $null } }
    $seed = & $get 'seed-calendar'
    if ($seed) { $subs.Add((ConvertTo-SkelSubCheck -Step $seed -Name 'calendar coverage for the skeleton database (skeleton-only fallback: one idempotent UPDATE; the real seed loads the calendar reference data in GS-08)')) }
    $reg = & $get 'register'
    if (-not $reg) { $subs.Add((New-SubCheck -Name 'register' -Status 'blocked' -Detail 'no register step reported')); return @($subs) }
    $d = Get-Prop $reg 'detail'
    $uploads = @(Get-Prop $d 'uploads' @())
    $upOk = ($uploads.Count -eq 5) -and (@($uploads | Where-Object { [int]$_.status -in 200, 201 }).Count -eq 5)
    $subs.Add((New-SubCheck -Name 'register: 5 documents accepted by docs-service (ClamAV, type and size checks)' -Status $(if ($upOk) { 'pass' } else { 'fail' }) -Detail "$(@($uploads | ForEach-Object { "$($_.declaredType)=$($_.status)" }) -join ', ')" -Evidence @{ uploads = $uploads }))
    $start = Get-Prop $d 'start'
    $startOk = $start -and ([int](Get-Prop $start 'status' 0) -in 200, 201)
    $subs.Add((New-SubCheck -Name 'register: workflow start (POST /api/presentations)' -Status $(if ($startOk) { 'pass' } else { 'fail' }) -Detail "HTTP $(Get-Prop $start 'status' '?') $(Get-Prop $start 'error' '') $(Get-Prop $start 'detail' '')" -Evidence $start))
    # DEV-050: the orchestration waits at RECEIVED until the workbench raises intake_complete (the skeleton client does it as id-workbench, 202); without it HP-1 can only end in a poll timeout at RECEIVED
    $intake = Get-Prop $d 'intake'
    $intakeOk = $intake -and ([int](Get-Prop $intake 'status' 0) -eq 202)
    $subs.Add((New-SubCheck -Name 'register: intake_complete raised (POST .../events/intake_complete answers 202; the presentation leaves RECEIVED)' -Status $(if ($intakeOk) { 'pass' } else { 'fail' }) -Detail $(if ($intake) { "HTTP $(Get-Prop $intake 'status' '?') $(Get-Prop $intake 'error' '')" } else { 'no intake_complete call recorded (the start did not succeed, or the client predates DEV-050)' }) -Evidence $intake))
    $poll = & $get 'poll'
    $pd = Get-Prop $poll 'detail'
    $reached = $poll -and ([string](Get-Prop $poll 'status') -eq 'ok') -and ([string](Get-Prop $pd 'finalState') -eq 'EXTRACTED')
    $subs.Add((New-SubCheck -Name 'workflow: presentation reached EXTRACTED' -Status $(if ($reached) { 'pass' } elseif (-not $poll) { 'blocked' } else { 'fail' }) -Detail "final state $(Get-Prop $pd 'finalState' '?') $(Get-Prop $pd 'reason' '')" -Evidence $pd))
    $rep = & $get 'report'
    $rd = Get-Prop $rep 'detail'
    if (-not $rep) { $subs.Add((New-SubCheck -Name 'report (read-only SQL counts)' -Status 'blocked' -Detail 'no report step: the SQL read through the job did not report')); return @($subs) }
    $docs = @(Get-Prop $rd 'documents' @())
    $n = { param($f, $v) [int](@($docs | Where-Object { $_[$f] -eq $v } | ForEach-Object { [int]$_['documents'] } | Measure-Object -Sum).Sum) }
    $total = [int](@($docs | ForEach-Object { [int]$_['documents'] } | Measure-Object -Sum).Sum)
    $subs.Add((New-SubCheck -Name 'docs: real ClamAV scan (malware_status clean for every document)' -Status $(if ($total -eq 5 -and (& $n 'malware' 'clean') -eq 5) { 'pass' } else { 'fail' }) -Detail "documents $total, clean $(& $n 'malware' 'clean')" -Evidence @{ documents = $docs }))
    $subs.Add((New-SubCheck -Name 'docs: Prompt Shields clean for every document' -Status $(if ($total -eq 5 -and (& $n 'promptShield' 'clean') -eq 5) { 'pass' } else { 'fail' }) -Detail "clean $(& $n 'promptShield' 'clean')"))
    $ready = & $n 'layout' 'ready'; $hit = & $n 'layout' 'cache_hit'
    $diOk = if ($ExpectRealDi) { $ready -eq 5 } else { ($ready + $hit) -eq 5 }
    $subs.Add((New-SubCheck -Name $(if ($ExpectRealDi) { 'docs: real Document Intelligence layout for every document (layout_status ready)' } else { 'docs: layout ready or served from the SHA-256 cache (T12)' }) -Status $(if ($diOk) { 'pass' } else { 'fail' }) -Detail "ready $ready, cache hits $hit"))
    $props = @(Get-Prop $rd 'proposals' @())
    $ext = @($props | Where-Object { ([string]$_.agent) -like '*extraction*' }) | Select-Object -First 1
    $tokOk = $ext -and ([int](Get-Prop $ext 'inputTokens' 0) -gt 0) -and ([int](Get-Prop $ext 'outputTokens' 0) -gt 0)
    $subs.Add((New-SubCheck -Name 'agent: real extraction agent answered (proposal with token usage)' -Status $(if ($tokOk) { 'pass' } else { 'fail' }) -Detail $(if ($ext) { "in $($ext.inputTokens), cached $($ext.cachedInputTokens), out $($ext.outputTokens), version $($ext.version)" } else { 'no proposal of the extraction agent' })))
    $res = Get-Prop $rd 'extractionResults' @{}
    $saved = [int](@($res.Keys | Where-Object { $_ -ne 'rejected' } | ForEach-Object { [int]$res[$_] } | Measure-Object -Sum).Sum)
    $subs.Add((New-SubCheck -Name 'docs-service: extraction saved through the MCP tool route (not rejected)' -Status $(if ($saved -ge 1) { 'pass' } else { 'fail' }) -Detail "saved results $saved" -Evidence @{ results = $res }))
    $ev = @(Get-Prop $rd 'events' @())
    $stepDone = @($ev | Where-Object { $_.type -eq 'agent_step_completed' }).Count -ge 1
    $runIds = [int](Get-Prop $rd 'distinctFoundryRunIds' 0)
    $subs.Add((New-SubCheck -Name 'workflow: events carry the Foundry run ID (replay correlation)' -Status $(if ($stepDone -and $runIds -ge 1) { 'pass' } else { 'fail' }) -Detail "agent_step_completed $stepDone, distinct Foundry run IDs $runIds" -Evidence @{ events = $ev }))
    return @($subs)
}

function Get-Hp1Cost {
    <# Pure. The measured counts for the per-presentation cost estimate (cost-and-teardown.md section 5 is re-run with these): pages, tokens, Document Intelligence calls. #>
    param($ReportDetail)
    $docs = @(Get-Prop $ReportDetail 'documents' @()); $props = @(Get-Prop $ReportDetail 'proposals' @())
    $sum = { param($rows, $f) [int](@($rows | ForEach-Object { [int](Get-Prop $_ $f 0) } | Measure-Object -Sum).Sum) }
    return [ordered]@{
        documents = (& $sum $docs 'documents'); pages = (& $sum $docs 'pages'); inputTokens = (& $sum $props 'inputTokens'); cachedInputTokens = (& $sum $props 'cachedInputTokens'); outputTokens = (& $sum $props 'outputTokens')
        diLayoutDocuments = [int](@($docs | Where-Object { $_['layout'] -eq 'ready' } | ForEach-Object { [int]$_['documents'] } | Measure-Object -Sum).Sum)
        layoutCacheHitDocuments = [int](@($docs | Where-Object { $_['layout'] -eq 'cache_hit' } | ForEach-Object { [int]$_['documents'] } | Measure-Object -Sum).Sum)
        note = 'Counts only. Re-run the per-presentation estimate with these numbers (cost follow-up).'
    }
}

function Invoke-SkelHp1Run {
    <# One presentation through the skeleton client: [seed-calendar], register (uploads, start, intake_complete as the workbench, DEV-050), poll (must leave RECEIVED and reach EXTRACTED), report. Returns @{ Ref; Run; T0 } .
       -AcceptNeedsHuman (GS-05 only, DEV-072): the poll accepts the designed needs_human outcome (manual-queue overlay, then EXTRACTED) and records it; GS-04 keeps requiring EXTRACTED without the overlay failing the poll's contract. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$RefPrefix, [switch]$SeedCalendar, [int]$PollTimeoutSec = 900, [switch]$AcceptNeedsHuman)
    $ref = New-SkelPresentationRef -Prefix $RefPrefix
    $today = Get-SkelToday
    $ops = @()
    if ($SeedCalendar) { $ops += @{ op = 'seed-calendar'; label = 'seed-calendar'; params = @{ runDate = $today } } }
    $ops += @{ op = 'register'; label = 'register'; params = @{ presentationRef = $ref; creditRef = 'LC-SKEL-0001'; presentationDate = $today; amount = '48250.00'; currency = 'USD' } }
    $pollParams = @{ presentationRef = $ref; timeoutSec = $PollTimeoutSec }
    if ($AcceptNeedsHuman) { $pollParams.acceptNeedsHuman = $true }
    $ops += @{ op = 'poll'; label = 'poll'; params = $pollParams }
    $ops += @{ op = 'report'; label = 'report'; params = @{ presentationRef = $ref } }
    $run = Invoke-SkelClient -Environment $Environment -Ops $ops -WithFiles -TimeoutSeconds ($PollTimeoutSec + 600)
    return @{ Ref = $ref; Run = $run }
}

function Invoke-SkelCheckHp1 {
    param([Parameter(Mandatory)][string]$Environment)
    $r = Invoke-SkelHp1Run -Environment $Environment -RefPrefix 'GS-HP1' -SeedCalendar
    # DEV-045: the synthetic pack is deterministic, so a re-run on the same estate hits the SHA-256 cache (T12). Real Document Intelligence is demanded once per estate; after a run proved it
    # (marker out/evidence/hp1-real-di.json) a cache hit is accepted.
    $diMarker = Join-Path (Get-SkelDir 'evidence') 'hp1-real-di.json'
    $expectReal = -not (Test-Path $diMarker)
    $subs = @(Get-Hp1SubChecks -Steps $r.Run.Steps -ExpectRealDi:$expectReal)
    if ($expectReal -and @($subs | Where-Object { $_.name -like 'docs: real Document Intelligence layout*' -and $_.status -eq 'pass' }).Count -eq 1) {
        $null = Write-SkelEvidence -Name 'hp1-real-di' -Object @{ capturedUtc = (Get-SkelStamp); presentationRef = $r.Ref; note = 'a HP-1 run of this estate made real Document Intelligence calls (layout ready for every document); later runs may be cache hits' }
    }
    foreach ($w in $r.Run.Warnings) { $subs += @(New-SubCheck -Name 'client run' -Status 'blocked' -Detail $w) }
    $reg = Get-SkelStep -ClientRun $r.Run -Label 'register'; $rep = Get-SkelStep -ClientRun $r.Run -Label 'report'; $poll = Get-SkelStep -ClientRun $r.Run -Label 'poll'
    $ev = [ordered]@{
        presentationRef = $r.Ref; estateId = (Get-SkelEstateId); capturedUtc = (Get-SkelStamp); invocationId = [string](Get-SkelInvocation).id; clientRunId = $r.Run.Run.RunId; t0Utc = $(if (Get-PropPath $reg 'detail.t0Utc') { ConvertTo-SkelStamp (ConvertTo-DateTimeOffset (Get-PropPath $reg 'detail.t0Utc')) } else { $null }); t1Utc = (Get-PropPath $reg 'detail.t1Utc')
        transitions = (Get-PropPath $poll 'detail.transitions'); cost = $(if ($rep) { Get-Hp1Cost -ReportDetail (Get-Prop $rep 'detail') } else { $null }); report = (Get-Prop $rep 'detail')
        actor = 'skeleton-client job with the id-workbench identity (stand-in for the unbuilt workbench); no human persona signed in; no gate signed'
    }
    $null = Write-SkelEvidence -Name 'hp1-first' -Object $ev
    # the FIRST HP-1 upload of the estate keeps its own record (hp1-estate-first.json): GS-05 reads the fully cold figure from it (information only, no extra wait), and a later re-run of GS-04 does not overwrite it
    $estId = Get-SkelEstateId
    $firstRec = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'hp1-estate-first.json')
    if (-not $firstRec -or [string](Get-Prop $firstRec 'estateId' '') -ne $estId) {
        $ss = @((Get-PropPath $rep 'detail.events') | Where-Object { $_ -and $_.type -eq 'agent_step_started' } | Sort-Object { $_.first }) | Select-Object -First 1
        $null = Write-SkelEvidence -Name 'hp1-estate-first' -Object ([ordered]@{ estateId = $estId; capturedUtc = (Get-SkelStamp); presentationRef = $r.Ref; t0Utc = $ev.t0Utc; stepStartUtc = $(if ($ss) { $ss.first } else { $null }); note = 'the first HP-1 upload of this estate (information for GS-05: the fully cold figure, no extra wait)' })
    }
    return (Write-CheckResult -Id 'GS-04' -SubChecks $subs -Owner 'developer: docs-service, workflow, agents or schema; evidence out/evidence/hp1-first.json' -Evidence @{ presentationRef = $r.Ref; evidenceFile = 'out/evidence/hp1-first.json' } -Limitations @(
        'The presentation is registered by the skeleton client with the workbench identity (the workbench, is not built); no persona (tf.tradeops) signs in at the skeleton and no gate is signed (signing method recorded-interactive, no password flow).'
        'The pack is the skeleton-only synthetic pack of five one-page PDFs, not the HP-1 scenario pack of the implementation.'))
}

# ---------------------------------------------------------------------------------------------------------------
# GS-03 Function app identity to Responses
# ---------------------------------------------------------------------------------------------------------------
function Get-RoleAssignmentsOf {
    <# az role assignment list --all for one principal: @(@{ role; scope }). #>
    param([Parameter(Mandatory)][string]$PrincipalId)
    $r = Invoke-Az -ArgList @('role', 'assignment', 'list', '--assignee', $PrincipalId, '--all', '--query', '[].{role:roleDefinitionName,scope:scope}', '--output', 'json') -AllowFail
    if (Test-AzFailed $r) { return $null }
    return @(@($r) | Where-Object { $_ } | ForEach-Object { @{ role = [string]$_.role; scope = [string]$_.scope } })
}

function Invoke-SkelCheckFunctionToResponses {
    param([Parameter(Mandatory)][string]$Environment)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $hp1 = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'hp1-first.json')
    # DEV-059: a HP-1 record whose `report` step produced no detail (the run never reached the report) has `report: null` (or no such property): GS-03 is `blocked`, never a crash
    $rep = if ($hp1) { Get-Prop $hp1 'report' $null } else { $null }
    if (-not $hp1) { $subs.Add((New-SubCheck -Name 'HP-1 evidence' -Status 'blocked' -Detail 'GS-04 has not produced out/evidence/hp1-first.json: run the HP-1 check first')) }
    elseif (-not $rep) { $subs.Add((New-SubCheck -Name 'HP-1 report' -Status 'blocked' -Detail 'out/evidence/hp1-first.json has no report step (the HP-1 run never reached the report): the Function app agent step cannot be read; fix GS-04 first')) }
    else {
        $steps = @(@(Get-Prop $rep 'events' @()) | Where-Object { $_.type -in 'agent_step_started', 'agent_step_completed' })
        $runIds = [int](Get-Prop $rep 'distinctFoundryRunIds' 0)
        $subs.Add((New-SubCheck -Name 'Function app ran the agent step through Responses (agent_step_started and agent_step_completed events with Foundry run IDs)' -Status $(if (@($steps | Where-Object { $_.type -eq 'agent_step_completed' -and [int](Get-Prop $_ 'withFoundryRunId' 0) -ge 1 }).Count -ge 1 -and $runIds -ge 1) { 'pass' } else { 'fail' }) -Detail "distinct Foundry run IDs $runIds" -Evidence @{ events = $steps }))
        $p = @(Get-Prop $rep 'proposals' @()) | Select-Object -First 1
        $subs.Add((New-SubCheck -Name 'the step produced a validated proposal with token usage (Responses call completed)' -Status $(if ($p -and [int](Get-Prop $p 'outputTokens' 0) -gt 0) { 'pass' } else { 'fail' }) -Detail $(if ($p) { "agent $(Get-Prop $p 'agent' '?') version $(Get-Prop $p 'version' '?'), tokens in $(Get-Prop $p 'inputTokens' 0) out $(Get-Prop $p 'outputTokens' 0)" } else { 'no proposal' })))
        $subs.Add((New-SubCheck -Name 'MCP approval round trip' -Status 'info' -Detail "the extraction agent has require_approval never, so the Function app answers no approval request here (approval requests logged: $(Get-PropPath $rep 'toolApprovals.requests')); the loop is exercised with the action servers (screening, release)" ))
    }
    $wf = (Get-DemoIdentity -Service 'workflow').principalId
    $ra = if ($wf) { Get-RoleAssignmentsOf -PrincipalId $wf } else { $null }
    if ($null -eq $ra) { $subs.Add((New-SubCheck -Name 'role of id-workflow on the Foundry account' -Status 'blocked' -Detail 'role assignments could not be listed')) }
    else {
        $acct = Get-EnvValue -Name 'FOUNDRY_ACCOUNT_NAME' -Required
        $mine = @($ra | Where-Object { $_.scope -like "*/Microsoft.CognitiveServices/accounts/$acct" -or $_.scope -like "*/Microsoft.CognitiveServices/accounts/$acct/*" })
        $roles = @($mine | ForEach-Object { $_.role } | Sort-Object -Unique)
        $subs.Add((New-SubCheck -Name 'id-workflow holds exactly the narrowest data-plane role proven in G0 (Cognitive Services User) on the Foundry account' -Status $(if ($roles.Count -eq 1 -and $roles[0] -eq 'Cognitive Services User') { 'pass' } else { 'fail' }) -Detail "roles at the account: $($roles -join ', ')" -Evidence @{ roles = $roles }))
    }
    return (Write-CheckResult -Id 'GS-03' -SubChecks @($subs) -Owner 'developer (runtime) or iac-author (role assignment)' -Limitations @(
        'The extraction agent needs no MCP approval (require_approval never): the approval round trip with the Function identity is proven only for the action servers.'))
}

# ---------------------------------------------------------------------------------------------------------------
# GS-02 PR-04 replay: agent A 200, no token 401, agent C 403 (role first, off the allow-list), agent B 401 (no role), stopped 403, provision does not re-arm
# ---------------------------------------------------------------------------------------------------------------
function Test-RefusalRows {
    <# Pure. Gateway rows (ResponseCode, Backend) since the start of one step. ok = at least one row with the expected code and no 200. -RequireApim: the row was answered by API Management itself (no backend
       code). -RequireBackend: the row is a refusal from the BACKEND (a backend code is present), which proves that API Management let the call through. -IgnoreOk: 200 rows (tool listing) do not spoil it. #>
    param([object[]]$Rows, [Parameter(Mandatory)][int]$Expect, [switch]$RequireApim, [switch]$RequireBackend, [switch]$IgnoreOk)
    $by = Get-GatewayRowSummary -Rows $Rows
    $k = "$Expect"
    $hit = $by.ContainsKey($k) -and ($by[$k].total -gt 0)
    if ($hit -and $RequireApim) { $hit = $by[$k].byApim -gt 0 }
    if ($hit -and $RequireBackend) { $hit = ($by[$k].total - $by[$k].byApim) -gt 0 }
    return @{ ok = [bool]($hit -and ($IgnoreOk -or -not $by.ContainsKey('200'))); summary = $by; has200 = $by.ContainsKey('200') }
}

function Get-FirstGatewayOk {
    <# Pure. The earliest row with ResponseCode 200 at or after $Since; $null when none. #>
    param([object[]]$Rows, [Parameter(Mandatory)][DateTimeOffset]$Since)
    $ok = @($Rows | Where-Object { [int](Get-Prop $_ 'ResponseCode' 0) -eq 200 -and (ConvertTo-DateTimeOffset (Get-Prop $_ 'TimeGenerated')) -ge $Since } | Sort-Object { ConvertTo-DateTimeOffset $_['TimeGenerated'] })
    if ($ok.Count -eq 0) { return $null }
    return (ConvertTo-DateTimeOffset (Get-Prop $ok[0] 'TimeGenerated'))
}

function Get-SkelRefusalStatus {
    <# Pure (DEV-073). The status of a refusal sub-check: `pass` when the gateway showed the expected rows; `blocked` when it did not AND the gateway logs could not be read (Log Analytics refused or failed on both
       routes: the outcome is unknown, not a failure of the product); otherwise `fail`. #>
    param($Test, [string]$LogReadFailure = '')
    if ($Test -and [bool](Get-Prop $Test 'ok' $false)) { return 'pass' }
    if ($LogReadFailure) { return 'blocked' }
    return 'fail'
}

function Invoke-SkelRefusalAttempts {
    <# Calls the agent up to $Attempts times (named-value and role changes take about a minute to reach the gateway and the token) until the gateway shows the expected refusal. Returns @{ Test; Calls; Rows; LogReadFailure }.
       DEV-073: when the gateway logs cannot be read at all (both routes failed), calling the agent again cannot help: the attempts stop and `LogReadFailure` says why (the caller reports `blocked`).
       DEV-083: rows that are not ingested YET are waited for (Wait-ApimGatewayRows: the window is Get-SkelGatewayWaitSeconds, 420 s by default; the rows of an earlier run arrived 42 to 121 s late). A window that ends with ZERO rows
       is `blocked` too (`LogReadFailure` carries the reason; calling again cannot help), never `fail`; rows that arrived but are not the expected ones are a real result and are retried as before. #>
    param([Parameter(Mandatory)][scriptblock]$Call, [Parameter(Mandatory)][int]$Expect, [switch]$RequireApim, [switch]$RequireBackend, [switch]$IgnoreOk, [int]$Attempts = 4, [int]$WaitSeconds = 60, [int]$LogWaitSeconds = 0)
    $calls = @(); $rows = @(); $test = @{ ok = $false; summary = @{}; has200 = $false }; $logFailure = ''
    for ($i = 1; $i -le $Attempts; $i++) {
        $since = (Get-SkelNow).AddSeconds(-5)
        $calls += @(& $Call)
        $w = Wait-ApimGatewayRows -Since $since -TimeoutSeconds $LogWaitSeconds -Until { param($r) (Test-RefusalRows -Rows $r -Expect $Expect -RequireApim:$RequireApim -RequireBackend:$RequireBackend -IgnoreOk:$IgnoreOk).ok }
        $rows = $w.Rows
        $logFailure = [string](Get-Prop $w 'BlockReason' (Get-Prop $w 'LogReadFailure' ''))
        $test = Test-RefusalRows -Rows $rows -Expect $Expect -RequireApim:$RequireApim -RequireBackend:$RequireBackend -IgnoreOk:$IgnoreOk
        if ($test.ok) { $logFailure = ''; break }
        if ($logFailure) { Write-Step "Attempt ${i}: $logFailure"; break }
        if ($i -lt $Attempts -and $WaitSeconds -gt 0) { Write-Step "Attempt ${i}: the gateway did not show the expected $Expect yet; waiting $WaitSeconds s (propagation) and trying again."; Start-SkelPoll -Seconds $WaitSeconds }
    }
    return @{ Test = $test; Calls = $calls; Rows = $rows; LogReadFailure = $logFailure }
}

function Wait-SkelPropagation {
    <# The only sleep of the negative-agent checks (replaced by the tests); prints what it waits for. #>
    param([Parameter(Mandatory)][int]$Seconds, [Parameter(Mandatory)][string]$What)
    Write-Step "Waiting $Seconds s: $What."
    Start-Sleep -Seconds $Seconds
}

function ConvertTo-SkelFoundryCallEvidence {
    <# Pure (DEV-064). The evidence rows of the Foundry tool calls of a refusal check. A failed `invoke` (for example a TLS error) returns `{ error; message }` WITHOUT `status`, a call can also return $null:
       every property read is StrictMode-safe, so a failed tool call never crashes the check (the failure shows in the row as `error`). #>
    param($Calls)
    return @(@($Calls) | ForEach-Object {
            @{ status = (Get-Prop $_ 'status' (Get-Prop $_ 'error' 'unknown')); mcpCalls = (Get-Prop $_ 'mcpCalls' $null); mcpErrors = (Get-Prop $_ 'mcpErrors' $null); error = (Get-Prop $_ 'error' $null); message = (Hide-Secrets ([string](Get-Prop $_ 'message' ''))) }
        })
}

function Invoke-SkelNegativeAgentChecks {
    <#
    .SYNOPSIS The two refusals of agents that are NOT on the allow-list (PR-04), redesigned for DEV-028. Returns the sub-checks.
    .DESCRIPTION
        agent C (project `sharia`, `role` variant): the Tools.Extraction role is granted to the project identity FIRST and given `RolePropagationSeconds` to propagate; only then the throwaway agent is
                created and called. The identity never had a token before, so its first token carries the role and the gateway's role check passes: the refusal (403) can only come from the allow-list.
        agent B (project `examination`, `norole` variant): never holds the role, so the gateway refuses with 401. This case stays separate and needs no waiting.
        Cleanup in `finally`: the grant and both agents are removed and the read-back must be 0 (unknown is not 0).
        The old order (call without the role, grant, call again) can never give 403: Foundry caches the project identity token, which was issued without the role (45 minutes of 401).
    #>
    param([Parameter(Mandatory)][string]$Environment, [int]$RolePropagationSeconds = 90)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $created = @{ role = $false; norole = $false }
    $gw = { param($t) "gateway: $((($t.summary.Keys | Sort-Object) | ForEach-Object { "$_=$($t.summary[$_].total) (by APIM $($t.summary[$_].byApim))" }) -join ', ')" }
    try {
        # ---- C: the right role BEFORE the first token, not on the allow-list: 403 by the allow-list ----
        $granted = Grant-SkelBRole -Environment $Environment -Variant 'role'
        if (-not $granted) { $subs.Add((New-SubCheck -Name 'temporary Tools.Extraction grant to the negative-test project C (before its first token)' -Status 'fail' -Detail 'the app role assignment failed')) }
        else {
            Wait-SkelPropagation -Seconds $RolePropagationSeconds -What 'the Tools.Extraction assignment of project C propagates BEFORE its identity gets a first token (the throwaway agent does not exist yet)'
            $cc = Invoke-SkelBTool -Command 'create-b' -Environment $Environment -Variant 'role'
            $created.role = [bool](Get-Prop $cc 'created' $false)
            $subs.Add((New-SubCheck -Name 'throwaway agent C created in negative-test project C (connection conn-skeleton-c-extraction bound to the extraction MCP endpoint), after the role grant' -Status $(if ($created.role) { 'pass' } else { 'fail' }) -Detail $(if ($created.role) { "version $($cc.version)" } else { "$($cc.error) $($cc.message)" })))
            if ($created.role) {
                $callC = { Invoke-SkelAgentCall -Agent 'skeleton-agent-c' -ProjectAgent 'sharia' -Text 'Run the test.' -Approve }
                $c1 = Invoke-SkelRefusalAttempts -Call $callC -Expect 403 -RequireApim -Attempts 3 -WaitSeconds 60
                $subs.Add((New-SubCheck -Name 'agent C (project identity holding the right role from before its first token, NOT on the allow-list): refused 403 by APIM (the allow-list, not the role)' -Status (Get-SkelRefusalStatus -Test $c1.Test -LogReadFailure ([string](Get-Prop $c1 'LogReadFailure' ''))) -Detail ((& $gw $c1.Test) + $(if (Get-Prop $c1 'LogReadFailure' '') { "; $($c1.LogReadFailure)" } else { '' })) -Evidence @{ gateway = $c1.Test.summary; foundry = @(ConvertTo-SkelFoundryCallEvidence -Calls $c1.Calls) }))
            }
        }
        # ---- B: no role: 401 by APIM (separate case) ----
        $bc = Invoke-SkelBTool -Command 'create-b' -Environment $Environment -Variant 'norole'
        $created.norole = [bool](Get-Prop $bc 'created' $false)
        $subs.Add((New-SubCheck -Name 'throwaway agent B created in project B (connection conn-skeleton-b-extraction bound to the extraction MCP endpoint)' -Status $(if ($created.norole) { 'pass' } else { 'fail' }) -Detail $(if ($created.norole) { "version $($bc.version)" } else { "$($bc.error) $($bc.message)" })))
        if ($created.norole) {
            $callB = { Invoke-SkelAgentCall -Agent 'skeleton-agent-b' -ProjectAgent 'examination' -Text 'Run the test.' -Approve }
            $b1 = Invoke-SkelRefusalAttempts -Call $callB -Expect 401 -RequireApim -Attempts 2 -WaitSeconds 45
            $subs.Add((New-SubCheck -Name 'agent B (project B identity WITHOUT the Tools.Extraction role): refused 401 by APIM' -Status (Get-SkelRefusalStatus -Test $b1.Test -LogReadFailure ([string](Get-Prop $b1 'LogReadFailure' ''))) -Detail ((& $gw $b1.Test) + $(if (Get-Prop $b1 'LogReadFailure' '') { "; $($b1.LogReadFailure)" } else { '' })) -Evidence @{ gateway = $b1.Test.summary; foundry = @(ConvertTo-SkelFoundryCallEvidence -Calls $b1.Calls) }))
        }
    }
    finally {
        $rv = try { Revoke-SkelBRole -Environment $Environment -Variant 'all' } catch { @{ removed = 0; stillAssigned = -1 } }
        $rmB = try { Invoke-SkelBTool -Command 'remove-b' -Environment $Environment -Variant 'norole' } catch { @{ removed = $false; error = (Hide-Secrets $_.Exception.Message) } }
        $rmC = try { Invoke-SkelBTool -Command 'remove-b' -Environment $Environment -Variant 'role' } catch { @{ removed = $false; error = (Hide-Secrets $_.Exception.Message) } }
        $gone = ((Get-Prop $rmB 'removed' $false) -and (Get-Prop $rmC 'removed' $false))
        $subs.Add((New-SubCheck -Name 'cleanup: Tools.Extraction removed from the negative-test project and both throwaway agents and connections removed' -Status (Get-SkelCleanupStatus -StillAssigned $rv.stillAssigned -ToolB $rmB -ToolC $rmC) -Detail "role assignments still present $(if ($rv.stillAssigned -lt 0) { 'unknown (read-back failed)' } else { $rv.stillAssigned }); agent B gone $(Get-Prop $rmB 'agentGone' '?'), connection B gone $(Get-Prop $rmB 'connectionGone' '?'); agent C gone $(Get-Prop $rmC 'agentGone' '?'), connection C gone $(Get-Prop $rmC 'connectionGone' '?')"))
    }
    return @($subs)
}

function Get-SkelCleanupStatus {
    <# Pure (DEV-042, DEV-047). pass: no assignment left and both throwaway agents and connections removed. fail: an assignment was READ and is still there, or a tool answered and reported something left.
       inconclusive (reported as unknown, not as a failure): the read-back or a tool call itself failed (for example an SSL error from the operator network after its bounded retries), so nothing was proven either way. #>
    param([int]$StillAssigned, $ToolB, $ToolC)
    $gone = ((Get-Prop $ToolB 'removed' $false) -eq $true) -and ((Get-Prop $ToolC 'removed' $false) -eq $true)
    if ($StillAssigned -eq 0 -and $gone) { return 'pass' }
    if ($StillAssigned -gt 0) { return 'fail' }
    $unknown = ($StillAssigned -lt 0) -or [bool](Get-Prop $ToolB 'error' $null) -or [bool](Get-Prop $ToolC 'error' $null)
    if ($unknown) { return 'inconclusive' }
    return 'fail'
}

function Invoke-SkelCheckPr04 {
    <# Agent A 200 (from the HP-1 window), tools exposed, no token 401, throwaway agent C (role granted before its first token: 403 by the allow-list) and agent B (never holds the role: 401), stopped kill switch 403, a second `azd provision` leaves it stopped, re-arm.
       The second provision is an Impactful action: `ConfirmProvision` is the caller's gate.
       DEV-087: `RearmReuse` (Get-SkelRearmCheckReuse, reuse mode only) says that the provision whose "does not re-arm" sub-check already passed on this estate ran with the SAME infra and hooks content hash: the second provision is then skipped and that
       result is reused (recorded with its run id). A changed hash or a fresh estate runs it. `BeforeProvision` runs right before the provision (the parallel run waits there for the other lane). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][scriptblock]$ConfirmProvision, [switch]$SkipProvisionAgain, $RearmReuse = $null, [scriptblock]$BeforeProvision = {})
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $rg = Get-DemoResourceGroup -Environment $Environment
    $apimId = Get-ApimServiceId -ResourceGroup $rg -ApimName (Get-EnvValue -Name 'APIM_NAME' -Required)
    $ep = (Get-EnvJson -Name 'APIM_MCP_ENDPOINTS' -Required)['mcp-tf-extraction']

    # A: tools exposed and 200 during the HP-1 run
    $t = Invoke-Arm -Method GET -IdPath "$apimId/apis/mcp-tf-extraction/tools" -ApiVersion $script:ApimMcpApiVersion -AllowFail
    $names = @(if (Test-AzFailed $t) { @() } else { @(@(Get-Prop $t 'value' @()) | ForEach-Object { [string]$_.name }) })   # DEV-080 class: an empty array returned from an `if` is $null, and `.Count` of $null (or of one string) throws under strict mode
    $missing = @($script:ToolNames | Where-Object { $_ -notin $names })
    $subs.Add((New-SubCheck -Name 'MCP tool names exposed by APIM equal the operation IDs the agent allows' -Status $(if ($missing.Count -eq 0 -and $names.Count -gt 0) { 'pass' } else { 'fail' }) -Detail $(if ($missing.Count) { "missing: $($missing -join ', ')" } else { "exposed: $($names -join ', ')" })))
    $hp1 = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'hp1-first.json')
    if ($hp1 -and $hp1.t0Utc) {
        $since = ConvertTo-DateTimeOffset $hp1.t0Utc
        $w = Wait-ApimGatewayRows -Since $since -Until { param($r) (Get-GatewayRowSummary -Rows $r).ContainsKey('200') }
        $by = Get-GatewayRowSummary -Rows $w.Rows
        $why = [string](Get-Prop $w 'BlockReason' (Get-Prop $w 'LogReadFailure' ''))   # DEV-083: a refused read, or a window that ended with zero rows, is `blocked` (unknown), never `fail`
        $subs.Add((New-SubCheck -Name 'agent A (extraction, allow-listed project identity): tool call 200 through APIM during the HP-1 run' -Status $(if ($w.Satisfied) { 'pass' } elseif ($why) { 'blocked' } else { 'fail' }) -Detail "gateway rows since the HP-1 start: $((($by.Keys | Sort-Object) | ForEach-Object { "$_=$($by[$_].total)" }) -join ', ')$(if ($why) { '; ' + $why } else { '' })" -Evidence @{ byResponseCode = $by }))
    }
    else { $subs.Add((New-SubCheck -Name 'agent A: tool call 200 through APIM' -Status 'blocked' -Detail 'no HP-1 evidence (GS-04 first)')) }

    # no token
    $r = Invoke-WebRequest -Uri $ep -Method POST -ContentType 'application/json' -Headers @{ Accept = 'application/json, text/event-stream' } -Body '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' -SkipHttpErrorCheck -TimeoutSec 60
    $subs.Add((New-SubCheck -Name 'no token at the MCP endpoint: 401' -Status $(if ([int]$r.StatusCode -eq 401) { 'pass' } else { 'fail' }) -Detail "HTTP $([int]$r.StatusCode)"))
    $tok = Invoke-Az -ArgList @('account', 'get-access-token', '--resource', 'api://tf-agent-tools-demo', '--query', 'accessToken', '--output', 'tsv') -AllowFail -Text -NoRelogin
    $who = if (Test-DemoSpnMode) { 'deployer service principal' } else { 'operator (user)' }
    if (Test-AzFailed $tok) { $subs.Add((New-SubCheck -Name 'operator token without a Tools role at the MCP endpoint' -Status 'info' -Detail "the $who cannot obtain a token for the tools audience (no consent or no app role): nothing to send; the no-token case above stands")) }
    else {
        $r2 = Invoke-WebRequest -Uri $ep -Method POST -ContentType 'application/json' -Headers @{ Accept = 'application/json, text/event-stream'; Authorization = "Bearer $tok" } -Body '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' -SkipHttpErrorCheck -TimeoutSec 60
        $subs.Add((New-SubCheck -Name $(if (Test-DemoSpnMode) { 'deployer service principal token at the MCP endpoint: 401' } else { 'operator (user) token at the MCP endpoint: 401' }) -Status $(if ([int]$r2.StatusCode -eq 401) { 'pass' } else { 'fail' }) -Detail "HTTP $([int]$r2.StatusCode)")); $tok = $null
    }

    # B and C: the two throwaway agents (no role: 401; role granted before the first token, not on the allow-list: 403)
    # DEV-064: guarded like the kill-switch part below. A crash in this block is a `fail` sub-check; the kill switch, Gate E (second provision) and the always-written GS-02 follow.
    try { foreach ($sc in @(Invoke-SkelNegativeAgentChecks -Environment $Environment)) { $subs.Add($sc) } }
    catch { $subs.Add((New-SubCheck -Name 'negative-agent checks (throwaway agents C and B) completed' -Status 'fail' -Detail "aborted: $(Hide-Secrets $_.Exception.Message)")) }

    # kill switch: stopped by the workflow writer, 403 at APIM, stays stopped across a second provision, re-arm
    # DEV-078: `$stopRequested` (the stop was ASKED for: the client job may run the op whether or not its line is read back) is separate from `$stopped` (the stop was CONFIRMED). The `finally` re-arms whenever a stop
    # was requested, and verifies the value by an ARM read of the named value (no Log Analytics needed); it never leaves tf-ks-extraction stopped without saying so loudly.
    $stopped = $false; $stopRequested = $false; $rearm = $null
    try {
        $stopRequested = $true
        $stop = Invoke-SkelClient -Environment $Environment -Ops @(@{ op = 'ks'; label = 'ks-stop'; params = @{ value = 'stopped' } })
        $s = Get-SkelStep -ClientRun $stop -Label 'ks-stop'
        $stopped = $s -and ([string](Get-Prop $s 'status') -eq 'ok')
        $armStop = $null
        if (-not $stopped) {   # the client line was not read (for example Log Analytics refused the read): the named value itself, read from ARM, says whether the agent is stopped
            $armStop = Get-SkelKillSwitchValue -Environment $Environment
            $stopped = ([bool]$armStop.ok -and [string]$armStop.value -eq 'stopped')
        }
        if ($stopped -and -not ($s -and [string](Get-Prop $s 'status') -eq 'ok')) {
            $subs.Add((New-SubCheck -Name 'kill switch tf-ks-extraction set to stopped by the workflow writer identity and read back' -Status 'pass' -Detail 'the client line was not read; the named value read from ARM is stopped'))
        }
        else { $subs.Add((ConvertTo-SkelSubCheck -Step $s -Name 'kill switch tf-ks-extraction set to stopped by the workflow writer identity and read back' -Detail $(if ($stopped) { "read back after $(Get-PropPath $s 'detail.confirmedSec') s" } else { '' }))) }
        if ($stopped) {
            $env_ = Get-SkelExtractionEnvelope -Ref 'GS-STOPPED-1'
            $st = Invoke-SkelRefusalAttempts -Call { Invoke-SkelAgentCall -Agent 'tf-extraction' -ProjectAgent 'extraction' -Text $env_ } -Expect 403 -RequireApim -Attempts 4 -WaitSeconds 45
            $attempted = @($st.Calls | Where-Object { Get-Prop $_ 'toolCallAttempted' $false }).Count -gt 0
            $subs.Add((New-SubCheck -Name 'stopped kill switch: the extraction agent is refused 403 by APIM itself (no 200)' -Status (Get-SkelRefusalStatus -Test $st.Test -LogReadFailure ([string](Get-Prop $st 'LogReadFailure' ''))) -Detail "gateway: $((($st.Test.summary.Keys | Sort-Object) | ForEach-Object { "$_=$($st.Test.summary[$_].total) (by APIM $($st.Test.summary[$_].byApim))" }) -join ', '); Foundry reported a tool call attempt: $attempted (a refused tool listing ends the run before any call)$(if (Get-Prop $st 'LogReadFailure' '') { '; ' + $st.LogReadFailure } else { '' })" -Evidence @{ gateway = $st.Test.summary }))
            if ($RearmReuse -and [bool](Get-Prop $RearmReuse 'reuse' $false)) {
                # DEV-087: infra and hooks have the content hash of the provision whose "does not re-arm" sub-check already PASSED on this estate: the second provision is skipped and that result is REUSED, with its run id.
                # The stop, the 403 above and the re-arm below still run on every attempt; only the 10 minute re-provision of unchanged content is not repeated.
                $rr = Get-Prop $RearmReuse 'rearm'
                $null = Update-SkelEstate -Changes @{ rearmCheck = $rr }   # a proof read from the GS-02 record is kept in the estate record (the GS-02 record is replaced by this run's)
                $subs.Add((New-SubCheck -Name 'provision does not re-arm a stopped agent: tf-ks-extraction is still stopped after a second azd provision (ADR-002)' -Status 'pass' -Detail "REUSED, not re-run: $($RearmReuse.reason) Result of run $(Get-Prop $rr 'runId' '?') (invocation $(Get-Prop $rr 'invocationId' '?'), $(Format-SkelStampValue (Get-Prop $rr 'recordedUtc' '')))$(if (Get-Prop $rr 'derived' $false) { ', read from the GS-02 record of that invocation' })." -Evidence @{ reused = $true; infraHash = [string](Get-Prop $rr 'hash' ''); reusedFrom = @{ runId = [string](Get-Prop $rr 'runId' ''); invocationId = [string](Get-Prop $rr 'invocationId' ''); recordedUtc = (Format-SkelStampValue (Get-Prop $rr 'recordedUtc' '')) } }))
            }
            elseif (-not $SkipProvisionAgain) {
                if (& $ConfirmProvision) {
                    # DEV-061: a failed second provision (Gate E) must not drop the sub-checks gathered so far: the failure is a `fail` sub-check with the hook / ARM message, the re-arm comparison is `blocked`,
                    # the `finally` below still re-arms, and GS-02 is always written
                    $prov = $null; $provErr = ''
                    # parallel mode (DEV-086): a provision touches API Management, the ops-runner job and the hooks, so it waits until the independent lane has finished; no-op in a sequential run
                    try { & $BeforeProvision } catch { Write-Warn "waiting for the other lane: $(Hide-Secrets $_.Exception.Message)" }
                    $hashAtProvision = Get-SkelInfraHash   # the content hash of infra and hooks this provision runs with (recorded with the passing sub-check below)
                    try { $prov = Invoke-SkelProvision -Environment $Environment -LogName 'azd-provision-rearm-check' -NoState }   # DEV-043: --no-state, so ARM really runs and the policy/named-value path is exercised, not only the hook
                    catch { $provErr = Hide-Secrets $_.Exception.Message }
                    if ($provErr) {
                        $subs.Add((New-SubCheck -Name 'second azd provision (--no-state) completes' -Status 'fail' -Detail $provErr))
                        $subs.Add((New-SubCheck -Name 'provision does not re-arm a stopped agent: tf-ks-extraction is still stopped after a second azd provision (ADR-002)' -Status 'blocked' -Detail 'the second provision failed before it could be compared (see the failing sub-check above); the re-arm below still runs'))
                    }
                    else {
                        $chk = Invoke-SkelClient -Environment $Environment -Ops @(@{ op = 'ks'; label = 'ks-after-provision'; params = @{} })
                        $a = Get-SkelStep -ClientRun $chk -Label 'ks-after-provision'
                        $val = [string](Get-PropPath $a 'detail.before')
                        $viaArm = ''
                        if (-not $a) { $ak = Get-SkelKillSwitchValue -Environment $Environment; if ($ak.ok) { $val = [string]$ak.value; $viaArm = ' (read from ARM: the client line was not read)' } }
                        $rearmStatus = if ($val -eq 'stopped' -and ($a -or $viaArm)) { 'pass' } elseif (-not $a -and -not $viaArm) { 'blocked' } else { 'fail' }
                        $subs.Add((New-SubCheck -Name 'provision does not re-arm a stopped agent: tf-ks-extraction is still stopped after a second azd provision (ADR-002)' -Status $rearmStatus -Detail "value after provision: $val$viaArm (azd provision --no-state, exit $($prov.exitCode): ARM was re-run, not skipped as unchanged)"))
                        if ($rearmStatus -eq 'pass') { $null = Set-SkelEstateRearmCheck -Hash $hashAtProvision -Source 'second-provision' }   # the next run on this estate can reuse this proof while infra and hooks are unchanged
                    }
                }
                else { $subs.Add((New-SubCheck -Name 'provision does not re-arm a stopped agent' -Status 'blocked' -Detail 'the second provision was not approved')) }
            }
            else { $subs.Add((New-SubCheck -Name 'provision does not re-arm a stopped agent' -Status 'blocked' -Detail '-SkipProvisionAgain: not proven')) }
        }
    }
    catch { $subs.Add((New-SubCheck -Name 'kill-switch part of GS-02 completed' -Status 'fail' -Detail "aborted: $(Hide-Secrets $_.Exception.Message)")) }   # DEV-061: the sub-checks gathered so far are never dropped; GS-02 is always written
    finally {
        if ($stopRequested) {
            $rearm = try { Restore-SkelKillSwitch -Environment $Environment } catch { @{ ok = $false; attempts = 0; method = 'none'; finalValue = $null; detail = "the re-arm itself failed: $(Hide-Secrets $_.Exception.Message)" } }
            $subs.Add((New-SubCheck -Name 're-arm: tf-ks-extraction set back to running and verified by an ARM read of the named value' -Status $(if ($rearm.ok) { 'pass' } else { 'fail' }) -Detail $rearm.detail -Evidence @{ attempts = $rearm.attempts; method = $rearm.method; finalValue = $rearm.finalValue }))
            if ($rearm.ok -and $stopped) {
                $env2 = Get-SkelExtractionEnvelope -Ref 'GS-REARMED-1'
                $ra = Invoke-SkelRefusalAttempts -Call { Invoke-SkelAgentCall -Agent 'tf-extraction' -ProjectAgent 'extraction' -Text $env2 } -Expect 403 -RequireBackend -IgnoreOk -Attempts 3 -WaitSeconds 45
                $by = $ra.Test.summary
                $subs.Add((New-SubCheck -Name 'after the re-arm the call passes the APIM gate (the refusal now comes from the backend: no step lease)' -Status (Get-SkelRefusalStatus -Test $ra.Test -LogReadFailure ([string](Get-Prop $ra 'LogReadFailure' ''))) -Detail "gateway: $((($by.Keys | Sort-Object) | ForEach-Object { "$_=$($by[$_].total) (by APIM $($by[$_].byApim))" }) -join ', ')$(if (Get-Prop $ra 'LogReadFailure' '') { '; ' + $ra.LogReadFailure } else { '' })" -Evidence @{ gateway = $by }))
            }
        }
    }
    $result = Write-CheckResult -Id 'GS-02' -SubChecks @($subs) -Owner 'iac-author (policy, allow-list, named values) or developer (hooks, agents); evidence rows are in this record' -Limitations @(
        'Foundry reports an APIM 401 or 403 to the caller as 400 or 424: every refusal is read from ApiManagementGatewayLogs (response code; no backend code means API Management answered itself).'
        'The stop is written by the workflow identity directly (ARM, custom writer role): the HTTP stop route needs a forwarded user token that only an interactive browser session can obtain.')
    # DEV-078: the record is written first (it carries the failing re-arm sub-check), then the run stops LOUDLY: an agent left stopped must never go unnoticed
    if ($rearm -and -not $rearm.ok) { throw "SAFETY: tf-ks-extraction could NOT be verified as 'running' after the GS-02 kill-switch test ($($rearm.detail)). The demo agent may be STOPPED. Fix it now: run Run-Skeleton.ps1 -Phase Cleanup, or set the named value tf-ks-extraction of the API Management service to 'running'." }
    return $result
}

function Get-SkelKillSwitchValue {
    <# DEV-078. The value of the named value tf-ks-extraction read from ARM (the deployer reads named values; no Log Analytics, no client job). Returns @{ ok; exists; value; error }; `ok` is $false when the read failed
       (unknown is never "running"). #>
    param([Parameter(Mandatory)][string]$Environment)
    try {
        $rg = Get-DemoResourceGroup -Environment $Environment
        $id = Get-KillSwitchNamedValueId -ResourceGroup $rg -ApimName (Get-EnvValue -Name 'APIM_NAME' -Required) -Agent 'extraction'
        $st = Get-NamedValueState -NamedValueId $id
        return @{ ok = $true; exists = [bool]$st.exists; value = $(if ($st.exists) { [string]$st.value } else { $null }); error = '' }
    }
    catch { return @{ ok = $false; exists = $false; value = $null; error = (Hide-Secrets $_.Exception.Message) } }
}

function Restore-SkelKillSwitch {
    <#
    .SYNOPSIS DEV-078. Sets tf-ks-extraction back to `running` and VERIFIES it by an ARM read of the named value, retrying; the verification never depends on Log Analytics.
    .DESCRIPTION
        Attempt n: read the value from ARM. `running` = done (nothing is written). Otherwise write it: earlier runs through the skeleton client job (the workflow writer identity, the normal route; its line need not be read),
        the last attempt as the operator by ARM (the deployer holds Owner; this is the safety net, it writes only the documented default `running`). After every write the named value is polled until it reads `running`.
        A value that cannot be read, or stays something else, after all attempts is a FAILURE: `ok = $false`, and the caller says so loudly. Returns @{ ok; attempts; method; finalValue; detail }.
    #>
    param([Parameter(Mandatory)][string]$Environment, [int]$MaxAttempts = 3, [int]$VerifySeconds = 90, [int]$VerifyPollSeconds = 5)
    $methods = @('client', 'client', 'operator')
    $log = [System.Collections.Generic.List[string]]::new(); $method = 'none'; $final = $null; $attempt = 0
    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
        $cur = Get-SkelKillSwitchValue -Environment $Environment
        if ($cur.ok -and [string]$cur.value -eq 'running') { $final = 'running'; $log.Add("attempt ${attempt}: the named value reads running"); return @{ ok = $true; attempts = $attempt; method = $(if ($method -eq 'none') { 'already-running' } else { $method }); finalValue = 'running'; detail = ($log -join '; ') } }
        $method = $methods[[math]::Min($attempt - 1, $methods.Count - 1)]
        $log.Add("attempt ${attempt}: value $(if ($cur.ok) { "'$($cur.value)'" } else { 'unreadable (' + $cur.error + ')' }); writing running by the $method route")
        try {
            if ($method -eq 'client') { $null = Invoke-SkelClient -Environment $Environment -Ops @(@{ op = 'ks'; label = 'ks-rearm'; params = @{ value = 'running' } }) }
            else {
                $rg = Get-DemoResourceGroup -Environment $Environment
                $id = Get-KillSwitchNamedValueId -ResourceGroup $rg -ApimName (Get-EnvValue -Name 'APIM_NAME' -Required) -Agent 'extraction'
                $null = Invoke-Arm -Method PUT -IdPath $id -ApiVersion $script:ApimApiVersion -Body @{ properties = @{ displayName = 'tf-ks-extraction'; value = 'running'; secret = $false } }
            }
        }
        catch { $log.Add("attempt ${attempt}: the $method write failed: $(Hide-Secrets $_.Exception.Message)") }
        $polls = if ($VerifyPollSeconds -gt 0) { [math]::Max(1, [int][math]::Ceiling($VerifySeconds / $VerifyPollSeconds)) } else { 1 }
        for ($k = 1; $k -le $polls; $k++) {
            $v = Get-SkelKillSwitchValue -Environment $Environment
            if ($v.ok) { $final = $v.value }
            if ($v.ok -and [string]$v.value -eq 'running') { $log.Add("attempt ${attempt}: verified by an ARM read (running)"); return @{ ok = $true; attempts = $attempt; method = $method; finalValue = 'running'; detail = ($log -join '; ') } }
            if ($k -lt $polls) { Start-SkelBackoff -Seconds $VerifyPollSeconds }
        }
        $log.Add("attempt ${attempt}: the named value did not read running ($(if ($null -eq $final) { 'unreadable' } else { "'$final'" }))")
    }
    return @{ ok = $false; attempts = [math]::Min($attempt, $MaxAttempts); method = $method; finalValue = $final; detail = "NOT re-armed after $MaxAttempts attempt(s): $($log -join '; ')" }
}

# ---------------------------------------------------------------------------------------------------------------
# GS-06 security probes, GS-10 egress (one client run: Prepare)
# ---------------------------------------------------------------------------------------------------------------
function Get-AuthMatrixCases {
    <# T1 for the deployed skeleton apps: unauthenticated 401 on every protected route tried; an app that is not on the Easy Auth list, or holds the wrong role, gets 403. Health routes answer 200. #>
    $docs = (Get-EnvValue -Name 'SERVICE_DOCS_SERVICE_URI' -Required).TrimEnd('/'); $mcp = (Get-EnvValue -Name 'SERVICE_MCP_ADAPTERS_URI' -Required).TrimEnd('/'); $wf = (Get-EnvValue -Name 'SERVICE_WORKFLOW_URI' -Required).TrimEnd('/')
    return @(
        @{ name = 'docs-service healthz is public'; identity = 'none'; method = 'GET'; url = "$docs/healthz"; expect = @(200) }
        @{ name = 'docs-service upload without a token'; identity = 'none'; method = 'POST'; url = "$docs/docs/presentations/GS-AUTH/files?declared_type=draft"; expect = @(401) }
        @{ name = 'docs-service upload with the workflow identity (right app, wrong role)'; identity = 'workflow'; method = 'POST'; url = "$docs/docs/presentations/GS-AUTH/files?declared_type=draft"; expect = @(403) }
        @{ name = 'mcp-adapters tool route without a token'; identity = 'none'; method = 'POST'; url = "$mcp/mcp-tf-extraction/get_presentation_documents"; expect = @(401) }
        @{ name = 'mcp-adapters tool route with the workbench identity (not on the Easy Auth list)'; identity = 'workbench'; method = 'POST'; url = "$mcp/mcp-tf-extraction/get_presentation_documents"; expect = @(403) }
        @{ name = 'workflow healthz is public'; identity = 'none'; method = 'GET'; url = "$wf/api/healthz"; expect = @(200) }
        @{ name = 'workflow start without a token'; identity = 'none'; method = 'POST'; url = "$wf/api/presentations"; expect = @(401) }
        @{ name = 'workflow start with the workflow identity (not on the Easy Auth list)'; identity = 'workflow'; method = 'POST'; url = "$wf/api/presentations"; expect = @(403) }
    )
}

function Get-EgressTargets {
    $t = @(@{ name = 'entra'; url = 'https://login.microsoftonline.com/' })
    $f = Get-EnvValue -Name 'FOUNDRY_ENDPOINT' -Default ''; if ($f) { $t += @{ name = 'foundry'; url = $f.TrimEnd('/') + '/' } }
    $a = Get-EnvValue -Name 'ACS_ENDPOINT' -Default ''; if ($a) { $t += @{ name = 'acs'; url = $a.TrimEnd('/') + '/' } }
    return $t
}

function Select-SkelRoleListing {
    <# Pure. The role assignments of one resource group out of a subscription-wide listing, scope compared WITHOUT regard to case (`/resourceGroups/` and `/resourcegroups/` both occur; DEV-024). Like the earlier `contains` query it is a
       substring match on `/resourceGroups/<rg>`, so the infrastructure group `<rg>-cae` of the Container Apps environment stays in the listing. Returns @(@{ principalId; role; roleDefinitionId; scope }). #>
    param([object[]]$Items, [Parameter(Mandatory)][string]$ResourceGroup)
    $needle = "/resourceGroups/$ResourceGroup"
    return @(@($Items) | Where-Object { $_ -and ([string](Get-Prop $_ 'scope' '')).IndexOf($needle, [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
            ForEach-Object { @{ principalId = [string](Get-Prop $_ 'principalId' ''); role = [string](Get-Prop $_ 'role' ''); roleDefinitionId = [string](Get-Prop $_ 'roleDefinitionId' ''); scope = [string](Get-Prop $_ 'scope' '') } })
}

function Get-RoleListingSubChecks {
    <# Pure. `Listing` = @(@{ principalId; role; scope }) of the resource group; `P` = principal IDs by service name (approval-service, workbench, workflow); `Operator` = the operator's object ID (allowed to hold what it needs to deploy). #>
    param([object[]]$Listing, [Parameter(Mandatory)][hashtable]$P, [string]$Operator = '', [string]$KillSwitchWriterRoleId = '')
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $sign = @($Listing | Where-Object { $_.role -match 'Crypto' -and $_.scope -match 'Microsoft\.KeyVault' })
    $badSign = @($sign | Where-Object { $_.principalId -ne $P['approval-service'] -and $_.principalId -ne $Operator })
    $subs.Add((New-SubCheck -Name 'T4 role listing: only id-approval-service holds a signing-capable Key Vault role' -Status $(if ($badSign.Count -eq 0 -and @($sign | Where-Object { $_.principalId -eq $P['approval-service'] }).Count -ge 1) { 'pass' } else { 'fail' }) -Detail "signing-capable assignments: $($sign.Count); holders other than approval-service and the operator: $($badSign.Count)" -Evidence @{ others = @($badSign | ForEach-Object { @{ principalId = $_.principalId; role = $_.role } }) }))
    $wbApim = @($Listing | Where-Object { $_.principalId -eq $P['workbench'] -and $_.scope -match 'Microsoft\.ApiManagement' })
    $subs.Add((New-SubCheck -Name 'T5 role listing: id-workbench holds no API Management role' -Status $(if ($wbApim.Count -eq 0) { 'pass' } else { 'fail' }) -Detail "assignments at APIM scopes: $($wbApim.Count)"))
    # DEV-025: the custom role is named `tf-killswitch-writer (<env>)` in Azure, so the display name never equals 'tf-killswitch-writer'. Match the role DEFINITION ID (KILLSWITCH_WRITER_ROLE_ID, bare GUID or full ID);
    # only without an ID (not in the azd environment) fall back to the display-name prefix.
    $wantRole = ([string]$KillSwitchWriterRoleId).Split('/')[-1]
    $writer = @($Listing | Where-Object {
            $_.principalId -eq $P['workflow'] -and $(if ($wantRole) { ([string](Get-Prop $_ 'roleDefinitionId' '')).Split('/')[-1] -ieq $wantRole } else { ([string]$_.role) -like 'tf-killswitch-writer*' }) })
    $wide = @($writer | Where-Object { $_.scope -notmatch '/namedValues/tf-ks-' })
    $subs.Add((New-SubCheck -Name 'S5 role listing: id-workflow holds tf-killswitch-writer at exactly the six tf-ks-* named values and nowhere else' -Status $(if ($writer.Count -eq 6 -and $wide.Count -eq 0) { 'pass' } else { 'fail' }) -Detail "writer assignments $($writer.Count), outside the named values $($wide.Count)"))
    $subs.Add((New-SubCheck -Name 'role listing recorded' -Status 'info' -Detail "$(@($Listing).Count) assignment(s) in the resource group scope; the line-by-line comparison with interfaces section 3 is a reviewer action (out/evidence/role-listing.json)"))
    return @($subs)
}

function Invoke-SkelPrepare {
    <# One client run: T1 auth matrix, T4 verifier cannot sign, T5 no policy write, egress from the Container Apps subnet. Returns the run (steps t1, t4, t5, egress). #>
    param([Parameter(Mandatory)][string]$Environment)
    $ops = @(
        @{ op = 'authmatrix'; label = 't1'; params = @{ cases = @(Get-AuthMatrixCases) } }
        @{ op = 't4'; label = 't4'; params = @{} }
        @{ op = 't5'; label = 't5'; params = @{} }
        @{ op = 'egress'; label = 'egress'; params = @{ targets = @(Get-EgressTargets) } }
    )
    return (Invoke-SkelClient -Environment $Environment -Ops $ops)
}

function Invoke-SkelCheckSecurity {
    param([Parameter(Mandatory)][string]$Environment, $PrepareRun)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    if (-not $PrepareRun) { $PrepareRun = Invoke-SkelPrepare -Environment $Environment }
    $t1 = Get-SkelStep -ClientRun $PrepareRun -Label 't1'
    $subs.Add((ConvertTo-SkelSubCheck -Step $t1 -Name 'T1 auth matrix of the deployed skeleton apps: unauthenticated 401, wrong caller or role 403, health 200' -Detail $(if ($t1) { "failed cases: $(@((Get-PropPath $t1 'detail.failed')) -join ', ')" } else { '' })))
    $subs.Add((ConvertTo-SkelSubCheck -Step (Get-SkelStep -ClientRun $PrepareRun -Label 't4') -Name 'T4 verifier identity (id-workflow) cannot sign: Key Vault answers 403 through the private endpoint'))
    $t5 = Get-SkelStep -ClientRun $PrepareRun -Label 't5'
    $subs.Add((ConvertTo-SkelSubCheck -Step $t5 -Name 'T5 neither the workbench identity nor the workflow writer can PUT an API policy or a foreign named value (403)' -Detail $(if ($t5) { "failed cases: $(@((Get-PropPath $t5 'detail.failed')) -join ', ')" } else { '' })))
    $subs.Add((New-SubCheck -Name 'wrong token TYPE (a user token on a Svc.* route) is refused 403' -Status 'info' -Detail 'a user token for the platform audience needs an interactive browser sign-in (recorded-interactive); the middleware rule is covered by the unit tests of common'))
    $rg = Get-DemoResourceGroup -Environment $Environment
    # DEV-024: JMESPath `contains` is case-sensitive and Bicep-created assignments carry `/resourcegroups/` (8 of about 40 were listed). List everything and filter here, ignoring case.
    $l = Invoke-Az -ArgList @('role', 'assignment', 'list', '--all', '--query', '[].{principalId:principalId,role:roleDefinitionName,roleDefinitionId:roleDefinitionId,scope:scope}', '--output', 'json') -AllowFail
    if (Test-AzFailed $l) { $subs.Add((New-SubCheck -Name 'role listing' -Status 'blocked' -Detail "az role assignment list failed: $($l.Error)")) }
    else {
        $listing = @(Select-SkelRoleListing -Items @($l) -ResourceGroup $rg)
        $P = @{ 'approval-service' = (Get-DemoIdentity -Service 'approval-service').principalId; workbench = (Get-DemoIdentity -Service 'workbench').principalId; workflow = (Get-DemoIdentity -Service 'workflow').principalId }
        $null = Write-SkelEvidence -Name 'role-listing' -Object @{ capturedUtc = (Get-SkelStamp); resourceGroup = $rg; count = $listing.Count; assignments = @($listing | ForEach-Object { @{ principalId = $_.principalId; role = $_.role; scope = ($_.scope -replace '^/subscriptions/[0-9a-f-]+/resourceGroups/[^/]+', '...') } }) }
        foreach ($s in (Get-RoleListingSubChecks -Listing $listing -P $P -Operator (Get-EnvValue -Name 'AZURE_PRINCIPAL_ID' -Default '') -KillSwitchWriterRoleId (Get-EnvValue -Name 'KILLSWITCH_WRITER_ROLE_ID' -Default ''))) { $subs.Add($s) }
    }
    return (Write-CheckResult -Id 'GS-06' -SubChecks @($subs) -Owner 'iac-author (roles) or developer (middleware, the implementation)' -Limitations @('The auth matrix covers the routes of the three skeleton apps; the other six apps are placeholders and join the matrix.'))
}

function Invoke-SkelCheckEgress {
    param([Parameter(Mandatory)][string]$Environment, $PrepareRun)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    if (-not $PrepareRun) { $PrepareRun = Invoke-SkelPrepare -Environment $Environment }
    $subs.Add((ConvertTo-SkelSubCheck -Step (Get-SkelStep -ClientRun $PrepareRun -Label 'egress') -Name 'Container Apps subnet reaches Entra, Foundry and ACS (any HTTP answer)'))
    $fe = Get-SkelFunctionEgressStatus -Hp1 (Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'hp1-first.json'))
    $subs.Add((New-SubCheck -Name 'Function app subnet reaches Entra (token) and Foundry (Responses): proven by the agent step of the HP-1 run evidence' -Status $fe.status -Detail $fe.detail))
    return (Write-CheckResult -Id 'GS-10' -SubChecks @($subs) -Owner 'iac-author (subnets, NAT)' -Limitations @('Egress of the Function subnet is inferred from the successful agent step (the app has no outbound probe route); ACS is reached from the Container Apps subnet only.'))
}

# ---------------------------------------------------------------------------------------------------------------
# GS-08 private data path, GS-09 closed operator data plane, GS-11 policy re-read
# ---------------------------------------------------------------------------------------------------------------
function Get-SkelSqlIdentityMap {
    param([Parameter(Mandatory)][string]$Environment)
    $m = [ordered]@{}
    foreach ($svc in (Get-DemoSqlIdentityNames)) { $id = Get-DemoIdentity -Service $svc; if ($id.clientId) { $m["id-$svc-$Environment"] = $id.clientId } }
    return $m
}

function Test-SkelHasKey {
    <# Pure. Does a hashtable or object carry this key / property (value irrelevant)? #>
    param($Object, [Parameter(Mandatory)][string]$Key)
    if ($null -eq $Object) { return $false }
    if ($Object -is [System.Collections.IDictionary]) { return [bool]$Object.Contains($Key) }
    return [bool]($Object.PSObject.Properties[$Key])
}

function Get-SkelNetCheckSubCheck {
    <# Pure (DEV-044). The counts of the net-check job step. A result without the counts (the log read ended before the result line, or the line was not parsed) is `blocked`, NEVER read as zero targets. #>
    param($Counts, [string]$LogFailure = '')
    $name = 'from inside (the job): SQL, Key Vault and Blob, queue and table names resolve to private addresses and accept TCP'
    if (-not ((Test-SkelHasKey -Object $Counts -Key 'net-check.targets') -and (Test-SkelHasKey -Object $Counts -Key 'net-check.private'))) {
        return (New-SubCheck -Name $name -Status 'blocked' -Detail $(if ($LogFailure) { "the job result carried no net-check counts: $LogFailure" } else { 'the job result carried no net-check counts (the result line was not read): the execution log may have been read before the job wrote it; read the job log by execution name' }))
    }
    $t = [int](Get-Prop $Counts 'net-check.targets' 0); $p = [int](Get-Prop $Counts 'net-check.private' 0)
    return (New-SubCheck -Name $name -Status $(if ($t -ge 5 -and $t -eq $p) { 'pass' } else { 'fail' }) -Detail "targets $t, private $p" -Evidence @{ targets = $t; private = $p })
}

function Get-SkelFunctionEgressStatus {
    <# Pure (DEV-046). Does the evidence of THIS estate prove that the Function app subnet reached Entra (a token) and Foundry? `Hp1` is out/evidence/hp1-first.json. Own evidence, not the status of GS-03:
       a completed Responses call (run ID), or a Foundry HTTP answer other than 401 recorded on an agent_step_failed event (429, 403, 400, 5xx: the network path and the token worked). #>
    param($Hp1)
    if (-not $Hp1) { return @{ status = 'blocked'; detail = 'no HP-1 evidence (out/evidence/hp1-first.json)' } }
    $rep = Get-Prop $Hp1 'report'
    $events = @(Get-Prop $rep 'events' @())
    $completed = @($events | Where-Object { $_.type -eq 'agent_step_completed' -and [int](Get-Prop $_ 'withFoundryRunId' 0) -ge 1 }).Count
    $codes = @(@(Get-Prop $rep 'failures' @()) | ForEach-Object { [int](Get-Prop $_ 'httpStatus' 0) } | Where-Object { $_ -ge 100 -and $_ -ne 401 } | Sort-Object -Unique)
    if ($completed -ge 1) { return @{ status = 'pass'; detail = "a Responses call completed with a Foundry run ID ($completed completed step event(s))" } }
    if ($codes.Count -gt 0) { return @{ status = 'pass'; detail = "Foundry answered the Function app (HTTP $($codes -join ', ')): the path and the token worked; the call itself failed for another reason (see GS-03/GS-04)" } }
    if (@($events | Where-Object { $_.type -eq 'agent_step_started' }).Count -ge 1) { return @{ status = 'inconclusive'; detail = 'the agent step started but no Foundry answer was recorded (no completion, no HTTP status)' } }
    return @{ status = 'blocked'; detail = 'the HP-1 run recorded no agent step' }
}

function Get-SkelPrivatePathEvidence {
    <# Pure (DEV-046). Do the deployed apps work through the private endpoints (SQL, Blob)? From the HP-1 evidence: docs-service wrote documents (Blob and SQL: every registered document scanned clean) and the Function app wrote SQL
       (workflow events or step leases). Own evidence, not the status of GS-04. #>
    param($Hp1)
    if (-not $Hp1) { return @{ status = 'blocked'; detail = 'no HP-1 evidence (out/evidence/hp1-first.json)' } }
    $rep = Get-Prop $Hp1 'report'
    # DEV-077: an HP-1 record whose run never produced its `report` step (the SQL read through the job was not read back: Log Analytics refused, or the job failed) proves nothing about the private path:
    # `blocked`, never `fail` ("documents 0, workflow rows 0" was a cascade, not a result). GS-03 and GS-10 already answer `blocked` in the same situation.
    if ($null -eq $rep -or ($rep -is [System.Collections.IDictionary] -and $rep.Count -eq 0)) { return @{ status = 'blocked'; detail = 'HP-1 report not read: out/evidence/hp1-first.json has no report step (the HP-1 run never reached the report); fix GS-04 first' } }
    $docs = @(Get-Prop $rep 'documents' @())
    $total = [int](@($docs | ForEach-Object { [int](Get-Prop $_ 'documents' 0) } | Measure-Object -Sum).Sum)
    $clean = [int](@($docs | Where-Object { (Get-Prop $_ 'malware' '') -eq 'clean' } | ForEach-Object { [int](Get-Prop $_ 'documents' 0) } | Measure-Object -Sum).Sum)
    $wf = @(Get-Prop $rep 'events' @()).Count + @(Get-Prop $rep 'leases' @()).Count
    if ($total -ge 1 -and $clean -eq $total -and $wf -ge 1) { return @{ status = 'pass'; detail = "docs-service stored and scanned $total document(s) (Blob, SQL); the Function app wrote $wf workflow event/lease row(s) to SQL" } }
    return @{ status = 'fail'; detail = "documents $total (clean $clean), workflow rows $wf" }
}

function Resolve-SkelSeedRunDate {
    <# The run date of the seed step: today (UTC), checked against the banking calendar coverage of the dataset by the same function the operator command uses (`Resolve-SeedRunDate`, Demo/scripts/seed/lib/SeedCommon.ps1).
       Throws, naming the accepted range, when today is outside it: the step is then a failed sub-check, not a job that fails late. #>
    if (-not (Get-Command Resolve-SeedRunDate -ErrorAction SilentlyContinue)) { . (Join-Path $PSScriptRoot '../../seed/lib/SeedCommon.ps1') }
    return (Resolve-SeedRunDate -RunDate (Get-SkelToday))
}

function Get-SkelSeedSubCheck {
    <# Pure. The seed is REAL: the ops-runner `seed` mode runs the `tfdemo_seed` payload of the image and must end `ok`. The contract it is held to (Demo/scripts/hooks/ops-runner/ops_runner/modes.py, interfaces section 20):
         pass   the execution Succeeded with exit code 0, the `seed` step status is `ok`, and its counts report the three loads of a full seed (reference_rows, scenario_rows and packs each >= 1) and the credit references;
         blocked (DEV-070) the execution Succeeded with exit code 0 but NO result line and NO seed step line were read from Log Analytics (ingestion lags the job by 4 to 8 minutes): the outcome is unknown;
         fail   `not-built` (the payload is not in the image: it used to be the walking-skeleton expectation and no longer is), a `failed` step, any other status, no `seed` step although a result line was read, or a non-zero exit code. The exit code is named:
                2 argument (for example a run date outside the calendar coverage), 3 dependency, 4 SQL, 5 Blob, 6 payload (the payload raised, or imports a module the image lacks: the module-missing case), 7 job timeout.
       `Run` is the result of Invoke-OpsRunner (Status, ExitCode, Result, Steps). #>
    param([Parameter(Mandatory)]$Run, [string]$RunDate = '')
    $name = 'ops-runner seed (real seed mode: reference data, scenario data and packs for the run date)'
    $exitNames = @{ 2 = 'argument error (for example a run date outside the calendar coverage)'; 3 = 'dependency error'; 4 = 'SQL error'; 5 = 'Blob error'; 6 = 'payload error (the seed payload raised, or imports a module the image lacks: rebuild the image with the generator lock)'; 7 = 'job timeout' }
    $steps = @(@(Get-Prop $Run 'Steps' @()) | Where-Object { [string](Get-Prop $_ 'mode' '') -eq 'seed' })
    $step = if ($steps.Count -gt 0) { $steps[0] } else { $null }
    $stepStatus = if ($step) { [string](Get-Prop $step 'status' '') } else { 'not reported' }
    $exit = [int](Get-Prop $Run 'ExitCode' -1)
    $runStatus = [string](Get-Prop $Run 'Status' '')
    $result = Get-Prop $Run 'Result'
    $err = [string](Get-Prop $result 'error' '')
    $exitText = if ($exitNames.ContainsKey($exit)) { "exit ${exit}: $($exitNames[$exit])" } else { "exit ${exit}" }
    $evidence = @{ runDate = $RunDate; seedStatus = $stepStatus; executionStatus = $runStatus; exitCode = $exit }
    if ($stepStatus -eq 'not-built') {
        return (New-SubCheck -Name $name -Status 'fail' -Detail "the seed reported 'not-built': the seed payload is not in the ops-runner image (it is no longer an expected state; the real seed is built). Run the postprovision hook (it stages Demo/scripts/seed/payload and rebuilds the image)." -Evidence $evidence)
    }
    if ($runStatus -ne 'Succeeded' -or $exit -ne 0) {
        return (New-SubCheck -Name $name -Status 'fail' -Detail "the seed did not complete: execution $runStatus, $exitText, seed step '$stepStatus'$(if ($err) { ": $err" })" -Evidence $evidence)
    }
    if ($stepStatus -ne 'ok') {
        if (-not $step -and (Test-SkelOpsLogNotIngested -Run $Run)) {
            # DEV-070: the execution Succeeded (exit 0) but its log lines are not in Log Analytics yet: the seed outcome is unknown, not failed (ingestion 7 min 41 s after the job ended, every step was `ok` in the log)
            # DEV-073: or Log Analytics REFUSED the read (403 for hours): the refusal is named
            $refusal = Get-SkelOpsLogRefusal -Run $Run
            $why = if ($refusal) { $refusal } else { 'neither the seed step line nor the result line was found in Log Analytics (ingestion lags the job by 4 to 8 minutes, 7 min 41 s measured).' }
            return (New-SubCheck -Name $name -Status 'blocked' -Detail "execution $(Get-Prop $Run 'ExecutionName' '?') Succeeded with exit 0, but $why The seed outcome is unknown, not failed: read the job log by execution name or run the Private phase again." -Evidence $evidence)
        }
        return (New-SubCheck -Name $name -Status 'fail' -Detail "the seed step status is '$stepStatus', expected 'ok' (execution $runStatus, $exitText)" -Evidence $evidence)
    }
    $counts = Get-Prop $step 'counts' @{}
    $missing = @('reference_rows', 'scenario_rows', 'credit_references', 'packs' | Where-Object { [int](Get-Prop $counts $_ 0) -lt 1 })
    $evidence.counts = $counts
    if ($missing.Count -gt 0) {
        return (New-SubCheck -Name $name -Status 'fail' -Detail "the seed reported ok but not what a full seed loads: $($missing -join ', ') missing or zero in the counts" -Evidence $evidence)
    }
    $countKeys = @(if ($counts -is [System.Collections.IDictionary]) { $counts.Keys } elseif ($counts) { $counts.PSObject.Properties.Name })
    $detail = (@($countKeys | Sort-Object | ForEach-Object { "$_=$(Get-Prop $counts $_)" }) -join ', ')
    return (New-SubCheck -Name $name -Status 'pass' -Detail "the seed ran for $RunDate and ended ok ($detail)" -Evidence $evidence)
}

function Get-SkelOpsLogRefusal {
    <# Pure (DEV-073). The text of a FAILED Log Analytics read of an ops-runner / client run (the data API refused and the ARM query route failed too), or '' when the run's logs were read (or no read state is known). #>
    param($Run)
    return (Get-LogReadFailureText -State (Get-Prop $Run 'LogRead'))
}

function Test-SkelOpsLogNotIngested {
    <# Pure (DEV-070). True when the ops-runner EXECUTION Succeeded with exit code 0 but no result line of the job was read from Log Analytics: the console lines are ingested minutes after the job ends
       (4 to 8 minutes, 7 min 41 s measured in an earlier run) and the read ended before they arrived. The outcome of the steps is then UNKNOWN, not failed. `Run` is the result of Invoke-OpsRunner. #>
    param($Run)
    return (([string](Get-Prop $Run 'Status' '') -eq 'Succeeded') -and ([int](Get-Prop $Run 'ExitCode' -1) -eq 0) -and ($null -eq (Get-Prop $Run 'Result')))
}

function Get-SkelOpsPrepareSubCheck {
    <# Pure (DEV-070). The schema, sql-users and sql-ping steps of the GS-08 job. pass: the three steps were reported `ok`; blocked: the execution Succeeded (exit 0) but its log lines were not ingested yet
       or Log Analytics REFUSED the read (DEV-073: the refusal is named; never `fail`); fail: a step was reported with another status, or the execution did not succeed. #>
    param([Parameter(Mandatory)]$Run)
    $name = 'ops-runner schema, sql-users and sql-ping ran again idempotently through the in-VNet job'
    $steps = @(Get-Prop $Run 'Steps' @())
    $pre = @($steps | Where-Object { [string](Get-Prop $_ 'mode' '') -in 'schema', 'sql-users', 'sql-ping' })
    $preOk = ($pre.Count -eq 3) -and (@($pre | Where-Object { [string](Get-Prop $_ 'status' '') -ne 'ok' }).Count -eq 0)
    $runId = [string](Get-Prop $Run 'RunId' '')
    $stepText = @($steps | ForEach-Object { "$(Get-Prop $_ 'mode' '?')=$(Get-Prop $_ 'status' '?')" }) -join ', '
    $evidence = @{ counts = (Get-Prop (Get-Prop $Run 'Result') 'counts' @{}); steps = @($steps | ForEach-Object { @{ mode = [string](Get-Prop $_ 'mode' ''); status = [string](Get-Prop $_ 'status' '') } }) }
    if ($preOk) { return (New-SubCheck -Name $name -Status 'pass' -Detail "run ${runId}: start in $(Get-Prop $Run 'RequestToStartSec' '?') s, execution $(Get-Prop $Run 'DurationSec' '?') s" -Evidence $evidence) }
    $refusal = Get-SkelOpsLogRefusal -Run $Run
    if ($pre.Count -lt 3 -and $refusal -and (Test-SkelOpsLogNotIngested -Run $Run)) {
        return (New-SubCheck -Name $name -Status 'blocked' -Detail "run ${runId} (execution $(Get-Prop $Run 'ExecutionName' '?')): the execution Succeeded with exit 0, but $refusal Steps read: $(if ($stepText) { $stepText } else { 'none' }). The outcome is unknown, not failed: read the job log by execution name or run the Private phase again." -Evidence $evidence)
    }
    if ($pre.Count -lt 3 -and (Test-SkelOpsLogNotIngested -Run $Run)) {
        return (New-SubCheck -Name $name -Status 'blocked' -Detail "run ${runId} (execution $(Get-Prop $Run 'ExecutionName' '?')): the execution Succeeded with exit 0, but only $($pre.Count) of 3 step lines (and no result line) were found in Log Analytics (ingestion lags the job by 4 to 8 minutes, 7 min 41 s measured; steps read: $stepText). The outcome is unknown, not failed: read the job log by execution name or run the Private phase again." -Evidence $evidence)
    }
    return (New-SubCheck -Name $name -Status 'fail' -Detail "run ${runId}: the three preparation steps did not all end ok (steps: $stepText)" -Evidence $evidence)
}

function Invoke-SkelCheckPrivateDataPath {
    param([Parameter(Mandatory)][string]$Environment)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $kvHost = ([Uri](Get-EnvValue -Name 'KEY_VAULT_URI' -Required)).Host
    $runDate = $null
    try { $runDate = Resolve-SkelSeedRunDate }
    catch { $subs.Add((New-SubCheck -Name 'ops-runner seed (real seed mode: reference data, scenario data and packs for the run date)' -Status 'fail' -Detail "no job was started: $(Hide-Secrets $_.Exception.Message)")) }
    if ($runDate) {
        try {
            # DEV-070: -LogWaitSeconds 1200 (the wait of the client job) covers the measured Log Analytics ingestion lag of 7 min 41 s; the default of Invoke-OpsRunner is the same
            $run = Invoke-OpsRunner -Mode 'schema', 'sql-users', 'sql-ping', 'seed' -Arguments @{ env = $Environment; identities = (Get-SkelSqlIdentityMap -Environment $Environment); runDate = $runDate } -TimeoutSeconds 1500 -LogWaitSeconds 1200
            $subs.Add((Get-SkelOpsPrepareSubCheck -Run $run))
            $subs.Add((Get-SkelSeedSubCheck -Run $run -RunDate $runDate))
        }
        catch { $subs.Add((New-SubCheck -Name 'ops-runner schema, sql-users, sql-ping, seed' -Status 'fail' -Detail (Hide-Secrets $_.Exception.Message))) }
    }
    try {
        $nc = Invoke-OpsRunner -Mode 'net-check' -Arguments @{ keyVaultHost = $kvHost } -TimeoutSeconds 900 -LogWaitSeconds 1200
        $r = Assert-OpsResult -Run $nc -What 'ops-runner net-check'
        $c = Get-Prop $r 'counts' @{}
        $subs.Add((Get-SkelNetCheckSubCheck -Counts $c -LogFailure (Get-SkelOpsLogRefusal -Run $nc)))
    }
    catch { $subs.Add((New-SubCheck -Name 'net-check from inside' -Status 'fail' -Detail (Hide-Secrets $_.Exception.Message))) }
    $pp = Get-SkelPrivatePathEvidence -Hp1 (Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'hp1-first.json'))
    $subs.Add((New-SubCheck -Name 'the deployed apps and the Function app work through the private endpoints (SQL, Blob): proven by the HP-1 run evidence' -Status $pp.status -Detail $pp.detail))
    return (Write-CheckResult -Id 'GS-08' -SubChecks @($subs) -Owner 'iac-author (private endpoints, DNS zones) or developer (ops-runner)' -Limitations @(
        'Name resolution is measured from the ops-runner job (Container Apps subnet). For the Function app subnet it is inferred from the successful SQL and Blob use of the HP-1 run.'
        'Key Vault from an app: approval-service is a placeholder at the skeleton, so Key Vault is checked by name resolution and TCP from the job only.'))
}

function Get-SkelHeader {
    <#
    .SYNOPSIS One response header as text ('' when absent); case-insensitive; never throws (DEV-026).
    .DESCRIPTION The real shape of `Invoke-WebRequest(...).Headers` is a generic `Dictionary[string,string[]]`: `IDictionary.Contains` is an EXPLICIT interface member there, invisible to PowerShell (the first
                 GS-09 probe crashed with "Cannot find an overload for Contains"). Handled shapes: `HttpHeaders` (HttpResponseMessage.Headers / Content.Headers: TryGetValues), any dictionary
                 (generic or Hashtable; keys compared case-insensitively; a value that is a string or an array), a sequence of `Name: value` strings or of key/value pairs, one multi-line string, and $null.
                 Several values are joined with a comma.
    #>
    param($Headers, [Parameter(Mandatory)][string]$Name)
    if ($null -eq $Headers) { return '' }
    if ($Headers -is [System.Net.Http.Headers.HttpHeaders]) {
        $vals = $null
        if ($Headers.TryGetValues($Name, [ref]$vals)) { return (@($vals | ForEach-Object { [string]$_ }) -join ',') }
        return ''
    }
    if ($Headers -is [System.Collections.IDictionary]) {
        foreach ($k in @($Headers.Keys)) { if ([string]$k -ieq $Name) { return (@($Headers[$k] | ForEach-Object { [string]$_ }) -join ',') } }
        return ''
    }
    $lines = if ($Headers -is [string]) { @($Headers -split "\r?\n") } else { @($Headers) }
    foreach ($l in $lines) {
        if ($null -eq $l) { continue }
        if ($l -is [string]) { if ($l -match '^\s*([^:\s]+)\s*:\s*(.*?)\s*$' -and $Matches[1] -ieq $Name) { return $Matches[2] }; continue }
        $key = $null; $val = $null
        if ($l.PSObject.Properties['Key']) { $key = $l.Key; $val = $l.Value } elseif ($l.PSObject.Properties['Name']) { $key = $l.Name; $val = $l.Value }
        if ($null -ne $key -and [string]$key -ieq $Name) { return (@($val | ForEach-Object { [string]$_ }) -join ',') }
    }
    return ''
}

function Get-SkelRefusalClass {
    <#
    .SYNOPSIS Pure. What a refused data-plane answer proves, for a caller that HOLDS a data role (GS-09, T13).
    .OUTPUTS  `network` (the service refused the connection: Blob `AuthorizationFailure`, Key Vault `ForbiddenByConnection`), `rbac` (the service evaluated the role and refused it: Blob
              `AuthorizationPermissionMismatch`, Key Vault `ForbiddenByRbac`: the role is not effective yet, so nothing is proven), `reachable` (2xx), `other` (anything else: not a proof).
    #>
    param([Parameter(Mandatory)][ValidateSet('blob', 'keyvault')][string]$Service, [int]$Status, [string]$Code = '', [string]$Detail = '')
    if ($Status -ge 200 -and $Status -lt 300) { return 'reachable' }
    if ($Status -ne 403) { return 'other' }
    if ($Service -eq 'blob') {
        if ($Code -ieq 'AuthorizationFailure') { return 'network' }
        if ($Code -ieq 'AuthorizationPermissionMismatch') { return 'rbac' }
        return 'other'
    }
    if ("$Code $Detail" -match '(?i)ForbiddenByConnection|Client address is not authorized') { return 'network' }
    if ("$Code $Detail" -match '(?i)ForbiddenByRbac|not authorized to perform action') { return 'rbac' }
    return 'other'
}

function Start-SkelPause {
    <# The only sleep of the GS-09 role wait; a function so the tests can replace it. #>
    param([Parameter(Mandatory)][double]$Seconds)
    Start-Sleep -Seconds $Seconds
}

function Wait-SkelRefusal {
    <# Probes until the answer is no longer an RBAC refusal (a freshly granted data role takes minutes to take effect) or the cap expires. Returns @{ probe; class; tries; waitedSeconds }. #>
    param([Parameter(Mandatory)][ValidateSet('blob', 'keyvault')][string]$Service, [Parameter(Mandatory)][scriptblock]$Probe, [int]$TimeoutSeconds = 600, [int]$IntervalSeconds = 20)
    $waited = 0; $tries = 0
    do {
        $p = & $Probe; $tries++
        $class = Get-SkelRefusalClass -Service $Service -Status ([int]$p.status) -Code ([string]$p.code) -Detail ([string]$p.detail)
        if ($class -ne 'rbac' -or ($waited + $IntervalSeconds) -gt $TimeoutSeconds) { break }
        Start-SkelPause -Seconds $IntervalSeconds; $waited += $IntervalSeconds
    } while ($true)
    return @{ probe = $p; class = $class; tries = $tries; waitedSeconds = $waited }
}

function Get-SkelDataRolePlan {
    <#
    .SYNOPSIS The temporary data roles GS-09 grants to the CALLER (the deployer service principal, or the operator user) so that a refusal can only be network-based:
              Storage Blob Data Reader on ONE container, Key Vault Crypto User on the vault. Pure: scopes and deterministic assignment names, no Azure call.
    .NOTES    The assignment name carries a harness marker, so the harness only ever deletes assignments it created itself.
    #>
    param([Parameter(Mandatory)][hashtable]$Principal, [string]$ResourceGroup, [string]$StorageAccount = '', [string]$KeyVaultUri = '', [string]$Container = 'scenario-packs')
    $sub = $script:DemoConst.SubscriptionId
    $items = [System.Collections.Generic.List[hashtable]]::new()
    $add = {
        param($key, $roleName, $roleId, $scope)
        $def = "/subscriptions/$sub/providers/Microsoft.Authorization/roleDefinitions/$roleId"
        $items.Add(@{ key = $key; role = $roleName; roleId = $roleId; roleDefinitionId = $def; scope = $scope; name = (New-DeterministicGuid -Name "$scope|$($Principal.oid)|$def|cs22-skeleton-gs09") })
    }
    if ($StorageAccount) { & $add 'blob' 'Storage Blob Data Reader' '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1' "/subscriptions/$sub/resourceGroups/$ResourceGroup/providers/Microsoft.Storage/storageAccounts/$StorageAccount/blobServices/default/containers/$Container" }
    if ($KeyVaultUri) { & $add 'keyvault' 'Key Vault Crypto User' '12338af0-0e69-4776-bea7-57ae8d297424' "/subscriptions/$sub/resourceGroups/$ResourceGroup/providers/Microsoft.KeyVault/vaults/$(([Uri]$KeyVaultUri).Host.Split('.')[0])" }
    return @{ principalId = [string]$Principal.oid; principalType = [string]$Principal.principalType; items = @($items) }
}

function Grant-SkelDataRoles {
    <# Creates the planned role assignments. Returns one row per item: @{ key; role; scope; assignmentName; status = created | pre-existing | failed; error }. `pre-existing` = the caller already held that role (never removed). #>
    param([Parameter(Mandatory)][hashtable]$Plan)
    $rows = foreach ($i in @($Plan.items)) {
        $row = @{ key = $i.key; role = $i.role; scope = $i.scope; assignmentName = $i.name; status = 'failed'; error = '' }
        try {
            $body = @{ properties = @{ roleDefinitionId = $i.roleDefinitionId; principalId = $Plan.principalId; principalType = $Plan.principalType; description = 'cs22 walking skeleton GS-09: temporary data role so that a refusal can only be network-based (removed by the harness)' } }
            $r = Invoke-Arm -Method PUT -IdPath "$($i.scope)/providers/Microsoft.Authorization/roleAssignments/$($i.name)" -ApiVersion $script:RbacApiVersion -Body $body -AllowFail
            if (-not (Test-AzFailed $r)) { $row.status = 'created' }
            elseif ($r.ExitCode -eq 409 -or [string]$r.Error -match 'RoleAssignmentExists') { $row.status = 'pre-existing' }
            else { $row.error = [string]$r.Error }
        }
        catch { $row.error = Hide-Secrets $_.Exception.Message }
        $row
    }
    return @($rows)
}

function Remove-SkelDataRoles {
    <# Deletes the harness-named assignments of the plan (404 = already gone) and confirms with a GET. Idempotent; also the cleanup path. Returns one row per item: @{ key; assignmentName; removed; error }. #>
    param([Parameter(Mandatory)][hashtable]$Plan)
    $rows = foreach ($i in @($Plan.items)) {
        $row = @{ key = $i.key; assignmentName = $i.name; scope = $i.scope; removed = $false; error = '' }
        try {
            $path = "$($i.scope)/providers/Microsoft.Authorization/roleAssignments/$($i.name)"
            $d = Invoke-Arm -Method DELETE -IdPath $path -ApiVersion $script:RbacApiVersion -AllowFail
            if (Test-AzFailed $d) { if ($d.ExitCode -ne 404) { $row.error = "DELETE failed: $($d.Error)" } }
            $g = Invoke-Arm -Method GET -IdPath $path -ApiVersion $script:RbacApiVersion -AllowFail
            if (Test-AzFailed $g) { if ($g.ExitCode -eq 404) { $row.removed = $true } else { $row.error = (@($row.error, "confirming GET failed: $($g.Error)") | Where-Object { $_ }) -join '; ' } }
            else { $row.error = (@($row.error, 'the assignment still exists after DELETE') | Where-Object { $_ }) -join '; ' }
        }
        catch { $row.error = Hide-Secrets $_.Exception.Message }
        $row
    }
    return @($rows)
}

function Get-SkelRefusalSubCheck {
    <# Pure. One T13 sub-check from the grant row of the data role and the outcome of Wait-SkelRefusal. Only a NETWORK refusal with an effective data role passes; everything that cannot prove it is `inconclusive`. #>
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$RoleName, $Grant, $Wait)
    if (-not $Grant -or $Grant.status -eq 'failed') {
        return (New-SubCheck -Name $Name -Status 'inconclusive' -Detail "the temporary data role ($RoleName) could not be granted$(if ($Grant) { ": $($Grant.error)" }); a refusal for a caller WITHOUT a data role does not prove that the network is closed" -Evidence @{ grant = $(if ($Grant) { $Grant.status } else { 'not-attempted' }) })
    }
    $p = $Wait.probe
    $facts = "HTTP $($p.status) $($p.code), $RoleName granted ($($Grant.status)), $($Wait.tries) probe(s), waited $($Wait.waitedSeconds) s"
    $ev = @{ status = [int]$p.status; code = [string]$p.code; class = $Wait.class; tries = $Wait.tries; waitedSeconds = $Wait.waitedSeconds; role = $RoleName; grant = $Grant.status }
    switch ($Wait.class) {
        'network' { return (New-SubCheck -Name $Name -Status 'pass' -Detail "${facts}: the data role is effective and the service still refused the connection (network refusal)" -Evidence $ev) }
        'reachable' { return (New-SubCheck -Name $Name -Status 'fail' -Detail "${facts}: the data plane ANSWERED from the operator machine" -Evidence $ev) }
        'rbac' { return (New-SubCheck -Name $Name -Status 'inconclusive' -Detail "${facts}: still refused by RBAC after the wait, so the role never became effective and the refusal proves nothing about the network" -Evidence $ev) }
        default { return (New-SubCheck -Name $Name -Status 'inconclusive' -Detail "${facts}: not a recognised network refusal ($($p.detail))" -Evidence $ev) }
    }
}

function Invoke-SkelDataPlaneRefusals {
    <#
    .SYNOPSIS Operator-side data-plane calls that must be refused. Returns sub-checks. Blob and Key Vault by REST with the CALLER's own token, SQL by sqlcmd when present, else by ARM facts.
    .NOTES    A refusal only proves network closure when the caller HAS a data role (otherwise RBAC may be the reason). The harness therefore grants the caller, temporarily, Storage Blob Data Reader on
              one container and Key Vault Crypto User on the vault, waits for the roles to take effect (up to -RoleWaitSeconds), requires a NETWORK refusal, and removes both assignments afterwards
              (always, also after an error). Grant and removal are recorded as sub-checks; a failed grant makes the refusal `inconclusive`, a role that cannot be removed fails the check.
    #>
    param([Parameter(Mandatory)][string]$Environment, [int]$RoleWaitSeconds = 600)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $acct = [string](Get-EnvValue -Name 'STORAGE_DATA_ACCOUNT' -Default '')
    $kvUri = [string](Get-EnvValue -Name 'KEY_VAULT_URI' -Default '')
    $rg = Get-DemoResourceGroup -Environment $Environment
    $plan = Get-SkelDataRolePlan -Principal (Get-DemoOperator) -ResourceGroup $rg -StorageAccount $acct -KeyVaultUri $kvUri
    $grants = @(); $removal = @()
    try {
        if (@($plan.items).Count -gt 0) {
            $grants = @(Grant-SkelDataRoles -Plan $plan)
            foreach ($g in $grants) { $subs.Add((New-SubCheck -Name "temporary data role: $($g.role) granted to the caller" -Status 'info' -Detail "$($g.status) at $($g.scope) (assignment $($g.assignmentName))$(if ($g.error) { ": $($g.error)" })" -Evidence @{ role = $g.role; scope = $g.scope; assignment = $g.assignmentName; status = $g.status })) }
        }
        $blobName = 'T13 Blob data plane from the operator machine is refused by the network (caller holds Storage Blob Data Reader on one container)'
        if ($acct) {
            $probe = { $b = Invoke-BearerRest -Method GET -Url "https://$acct.blob.core.windows.net/scenario-packs?restype=container&comp=list&maxresults=1" -Resource 'https://storage.azure.com' -Headers @{ 'x-ms-version' = '2023-11-03' } -TimeoutSec 40
                @{ status = [int]$b.status; code = (Get-SkelHeader -Headers $b.headers -Name 'x-ms-error-code'); detail = [string](Get-Prop $b 'error' '') } }   # runs inside Wait-SkelRefusal: $acct resolves through the call stack
            $grant = @($grants | Where-Object { $_.key -eq 'blob' }) | Select-Object -First 1
            $w = if ($grant -and $grant.status -ne 'failed') { Wait-SkelRefusal -Service 'blob' -Probe $probe -TimeoutSeconds $RoleWaitSeconds } else { $null }
            $subs.Add((Get-SkelRefusalSubCheck -Name $blobName -RoleName 'Storage Blob Data Reader' -Grant $grant -Wait $w))
        }
        else { $subs.Add((New-SubCheck -Name $blobName -Status 'not-run' -Detail 'STORAGE_DATA_ACCOUNT is not in the azd environment (the storage account was not provisioned)')) }
        $kvName = 'T13 Key Vault data plane from the operator machine is refused by the network (caller holds Key Vault Crypto User)'
        if ($kvUri) {
            $kv = $kvUri.TrimEnd('/')
            $probe = { $k = Invoke-BearerRest -Method GET -Url "$kv/keys?api-version=7.4" -Resource 'https://vault.azure.net' -TimeoutSec 40
                $inner = [string](Get-PropPath $k.body 'error.innererror.code'); $code = [string](Get-PropPath $k.body 'error.code')
                @{ status = [int]$k.status; code = $(if ($inner) { $inner } else { $code }); detail = ([string](Get-PropPath $k.body 'error.message') + ' ' + [string](Get-Prop $k 'error' '')) } }   # $kv resolves through the call stack
            $grant = @($grants | Where-Object { $_.key -eq 'keyvault' }) | Select-Object -First 1
            $w = if ($grant -and $grant.status -ne 'failed') { Wait-SkelRefusal -Service 'keyvault' -Probe $probe -TimeoutSeconds $RoleWaitSeconds } else { $null }
            $subs.Add((Get-SkelRefusalSubCheck -Name $kvName -RoleName 'Key Vault Crypto User' -Grant $grant -Wait $w))
        }
        else { $subs.Add((New-SubCheck -Name $kvName -Status 'not-run' -Detail 'KEY_VAULT_URI is not in the azd environment (the vault was not provisioned)')) }
    }
    finally {
        if (@($plan.items).Count -gt 0) { $removal = @(Remove-SkelDataRoles -Plan $plan) }
    }
    foreach ($r in $removal) {
        $subs.Add((New-SubCheck -Name "temporary data role $($r.key) removed again (assignment deleted and confirmed gone)" -Status $(if ($r.removed) { 'pass' } else { 'fail' }) -Detail $(if ($r.removed) { "assignment $($r.assignmentName) removed" } else { "assignment $($r.assignmentName) at $($r.scope) is STILL THERE: $($r.error). Remove it by hand (Invoke-SkelCleanup does it)" }) -Evidence @{ assignment = $r.assignmentName; removed = $r.removed }))
    }
    $fq = [string](Get-EnvValue -Name 'SQL_SERVER_FQDN' -Default ''); $db = [string](Get-EnvValue -Name 'SQL_DATABASE' -Default '')
    if (-not $fq -or -not $db) { $subs.Add((New-SubCheck -Name 'T13 SQL data plane from the operator machine is refused' -Status 'not-run' -Detail 'SQL_SERVER_FQDN or SQL_DATABASE is not in the azd environment (the SQL server was not provisioned)')); return @($subs) }
    $tcp = $false
    try { $c = [System.Net.Sockets.TcpClient]::new(); $a = $c.ConnectAsync($fq, 1433); $tcp = $a.Wait(8000) -and $c.Connected; $c.Dispose() } catch { $tcp = $false }
    $sqlcmd = Get-Command sqlcmd -ErrorAction SilentlyContinue
    if ($sqlcmd) {
        $null = & $sqlcmd.Source -S $fq -d $db -G -Q 'SELECT 1' -l 20 2>&1
        $subs.Add((New-SubCheck -Name 'T13 SQL data plane from the operator machine is refused (sqlcmd login fails)' -Status $(if ($LASTEXITCODE -ne 0) { 'pass' } else { 'fail' }) -Detail "sqlcmd exit $LASTEXITCODE; TCP 1433 reachable from here: $tcp" -Evidence @{ tcp1433 = $tcp }))
    }
    else { $subs.Add((New-SubCheck -Name 'SQL data plane from the operator machine: no sqlcmd on this machine' -Status 'info' -Detail "the refusal is proven by ARM facts below (publicNetworkAccess Disabled, no firewall rule); TCP 1433 reachable from here: $tcp (the gateway can answer TCP while refusing the login)" -Evidence @{ tcp1433 = $tcp })) }
    return @($subs)
}

function Invoke-SkelCheckClosedDataPlane {
    <# GS-09 (T13). A resource that is not in the estate (a partial estate after a failed provision) is `not-run` with the reason, never a crash and never a pass. #>
    param([Parameter(Mandatory)][string]$Environment)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $rg = Get-DemoResourceGroup -Environment $Environment
    $listErr = ''
    try { $res = @(Get-SkelEstateResources -ResourceGroup $rg) } catch { $res = @(); $listErr = Hide-Secrets $_.Exception.Message }
    $api = Get-SkelLiveApiVersions
    foreach ($t in @(@('microsoft.storage/storageaccounts', 'Storage'), @('microsoft.keyvault/vaults', 'Key Vault'), @('microsoft.sql/servers', 'SQL server'))) {
        $name = "$($t[1]): effective publicNetworkAccess is Disabled (read from ARM, which works from here)"
        $m = @($res | Where-Object { $_.type -eq $t[0] }) | Select-Object -First 1
        if (-not $m) { $subs.Add((New-SubCheck -Name $name -Status 'not-run' -Detail "no $($t[0]) resource in resource group $rg$(if ($listErr) { " (the listing failed: $listErr)" } else { ' (not provisioned)' })")); continue }
        $b = Invoke-Arm -Method GET -IdPath $m.id -ApiVersion $api[$t[0]] -AllowFail
        $v = if (-not (Test-AzFailed $b)) { [string](Get-PropPath $b 'properties.publicNetworkAccess') } else { '' }
        $subs.Add((New-SubCheck -Name $name -Status $(if ($v -ieq 'Disabled') { 'pass' } else { 'fail' }) -Detail "value '$v'"))
    }
    $sqlServer = @($res | Where-Object { $_.type -eq 'microsoft.sql/servers' }) | Select-Object -First 1
    $fwName = 'no SQL firewall rule exists'; $adName = 'the job identity is the only SQL administrator'
    if ($sqlServer) {
        $fw = Invoke-Arm -Method GET -IdPath "$($sqlServer.id)/firewallRules" -ApiVersion '2023-08-01' -AllowFail
        $subs.Add((New-SubCheck -Name $fwName -Status $(if (-not (Test-AzFailed $fw) -and @(Get-Prop $fw 'value' @()).Count -eq 0) { 'pass' } else { 'fail' }) -Detail $(if (Test-AzFailed $fw) { "read failed: $($fw.Error)" } else { "rules: $(@(Get-Prop $fw 'value' @()).Count)" })))
        $ad = Invoke-Arm -Method GET -IdPath "$($sqlServer.id)/administrators" -ApiVersion '2023-08-01' -AllowFail
        $adm = @(if (Test-AzFailed $ad) { @() } else { @(Get-Prop $ad 'value' @()) })   # DEV-080 class: see the tools list of GS-02 (an empty list or one administrator must not make `.Count` throw)
        $opsPid = (Get-DemoIdentity -Service 'ops-runner').principalId
        $subs.Add((New-SubCheck -Name $adName -Status $(if ($adm.Count -eq 1 -and ([string](Get-PropPath $adm[0] 'properties.sid')) -ieq $opsPid) { 'pass' } else { 'fail' }) -Detail "administrators: $($adm.Count)"))
    }
    else {
        $why = "no microsoft.sql/servers resource in resource group $rg$(if ($listErr) { " (the listing failed: $listErr)" } else { ' (not provisioned)' })"
        $subs.Add((New-SubCheck -Name $fwName -Status 'not-run' -Detail $why))
        $subs.Add((New-SubCheck -Name $adName -Status 'not-run' -Detail $why))
    }
    $foundry = @($res | Where-Object { $_.type -eq 'microsoft.cognitiveservices/accounts' }) | Select-Object -First 1
    if ($foundry) { $fb = Invoke-Arm -Method GET -IdPath $foundry.id -ApiVersion $api['microsoft.cognitiveservices/accounts'] -AllowFail; $subs.Add((New-SubCheck -Name 'AIServices account publicNetworkAccess recorded' -Status 'info' -Detail "value '$(if (Test-AzFailed $fb) { 'unreadable' } else { Get-PropPath $fb 'properties.publicNetworkAccess' })'")) }
    $subs.Add((New-SubCheck -Name 'ARM works from the operator machine (resource group and estate listing read)' -Status $(if ($res.Count -gt 0) { 'pass' } else { 'fail' }) -Detail $(if ($listErr) { "listing failed: $listErr" } else { "$($res.Count) resources listed" })))
    foreach ($s in (Invoke-SkelDataPlaneRefusals -Environment $Environment)) { $subs.Add($s) }
    try {
        & (Join-Path (Get-DemoRoot) 'scripts/hooks/Test-OpsRunnerIsolation.ps1') -EnvironmentName $Environment | Out-Null
        $subs.Add((New-SubCheck -Name 'no workload identity can start or alter the ops-runner job; only the deployment principal can (the operator, or the deployer service principal, which holds Owner: ADR-007)' -Status 'pass' -Detail 'Test-OpsRunnerIsolation passed'))
    }
    catch { $subs.Add((New-SubCheck -Name 'no workload identity can start or alter the ops-runner job; only the deployment principal can' -Status 'fail' -Detail (Hide-Secrets $_.Exception.Message))) }
    $q = Invoke-SkelLogQuery -Query "union isfuzzy=true ContainerAppConsoleLogs_CL, ContainerAppConsoleLogs | where TimeGenerated > ago(12h) | extend L = coalesce(column_ifexists('Log_s',''), column_ifexists('Log','')) | where L matches regex @'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.' | count" -ProxyQuery "ContainerAppConsoleLogs | where TimeGenerated > ago(12h) | where Log matches regex @'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.' | count"   # DEV-073: the ARM route queries the resource-specific table alone
    $n = if ($null -eq $q) { -1 } elseif (@($q).Count -gt 0) { [int]@($q)[0]['Count'] } else { 0 }
    $subs.Add((New-SubCheck -Name 'no secret in the job and app console logs (JWT pattern, last 12 hours): T10, T13' -Status $(if ($n -eq 0) { 'pass' } elseif ($n -lt 0) { 'blocked' } else { 'fail' }) -Detail "matching lines: $n$(if ($n -lt 0) { ' (' + (Get-SkelLogReadFailure) + ')' })"))
    return (Write-CheckResult -Id 'GS-09' -SubChecks @($subs) -Owner 'iac-author (networking) or developer (job isolation)' -Limitations @(
        'Log Analytics ingestion lags by minutes: the secret scan covers lines that had arrived when it ran.'
        'Blob and Key Vault: a refusal proves network closure only for a caller that holds a data role, so the harness grants the caller Storage Blob Data Reader (one container) and Key Vault Crypto User (the vault) temporarily, requires a NETWORK refusal (Blob AuthorizationFailure, Key Vault ForbiddenByConnection) and removes both assignments afterwards. If the grant fails or the role never takes effect within the wait, the sub-check is `inconclusive`, never a pass.'
        'SQL: the caller has no database user, so a failed sqlcmd login does not by itself prove the network refusal; the ARM facts (publicNetworkAccess Disabled, no firewall rule) carry that proof.'))
}

function Invoke-SkelCheckPolicyReread {
    <# Effective publicNetworkAccess of Foundry, APIM, ACR, DTS, ACS against the G0 re-run (Enabled where the template says Enabled). A flip of Foundry to Disabled is a stop for user input. #>
    param([Parameter(Mandatory)][string]$Environment)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    $rg = Get-DemoResourceGroup -Environment $Environment
    $res = Get-SkelEstateResources -ResourceGroup $rg
    $api = Get-SkelLiveApiVersions
    $rows = @(
        @{ name = 'Foundry (AIServices account)'; type = 'microsoft.cognitiveservices/accounts'; expect = 'Enabled'; stop = $true }
        @{ name = 'API Management'; type = 'microsoft.apimanagement/service'; expect = 'Enabled'; stop = $false }
        @{ name = 'Container Registry'; type = 'microsoft.containerregistry/registries'; expect = 'Enabled'; stop = $false }
    )
    foreach ($r in $rows) {
        $m = @($res | Where-Object { $_.type -eq $r.type }) | Select-Object -First 1
        $b = if ($m) { Invoke-Arm -Method GET -IdPath $m.id -ApiVersion $api[$r.type] -AllowFail } else { $null }
        $v = if ($b -and -not (Test-AzFailed $b)) { [string](Get-PropPath $b 'properties.publicNetworkAccess') } else { '' }
        $subs.Add((New-SubCheck -Name "$($r.name): effective publicNetworkAccess equals the G0 re-run ($($r.expect))" -Status $(if ($v -ieq $r.expect) { 'pass' } else { 'fail' }) -Detail "value '$v'$(if ($r.stop -and $v -ieq 'Disabled') { ' - STOP for user input: a Disabled Foundry account needs a private endpoint decision (ADR-006)' })"))
    }
    $dts = @($res | Where-Object { $_.type -eq 'microsoft.durabletask/schedulers' }) | Select-Object -First 1
    $subs.Add((New-SubCheck -Name 'Durable Task Scheduler: no publicNetworkAccess property; the IP allow-list is recorded' -Status 'info' -Detail $(if ($dts) { "scheduler $($dts.name) sku $(Get-PropPath $dts.sku 'name')" } else { 'no scheduler found' })))
    $acs = @($res | Where-Object { $_.type -eq 'microsoft.communication/communicationservices' }) | Select-Object -First 1
    $subs.Add((New-SubCheck -Name 'Azure Communication Services: no publicNetworkAccess property (data plane is Entra-authenticated)' -Status 'info' -Detail $(if ($acs) { "service $($acs.name)" } else { 'no ACS found' })))
    return (Write-CheckResult -Id 'GS-11' -SubChecks @($subs) -Owner 'coordinator and user (a policy flip is a decision), iac-author')
}

# ---------------------------------------------------------------------------------------------------------------
# GS-01 provision record and GS-05 cold start
# ---------------------------------------------------------------------------------------------------------------
function Get-ProvisionSubChecks {
    <# Pure. `First` and `Second` are what-if evidence records (or $null), `Provision` the provision evidence, `Live` the live guardrail sub-checks. #>
    param($First, $Second, $Provision, [object[]]$Live = @(), [object[]]$WhatIfGuardrails = @(), $ArmValidate = $null, [switch]$HasArmValidate, $PolicyCheck = $null, [switch]$HasPolicyCheck, $IncrementalProvision = $null)
    $subs = [System.Collections.Generic.List[hashtable]]::new()
    # the Gate A block (first what-if, ARM validate DEV-051, guardrails, APIM policy check DEV-004) is shared with the failed-provision record (Write-SkelProvisionFailure, DEV-056)
    foreach ($s in (Get-SkelGateASubChecks -First $First -ArmValidate $ArmValidate -WhatIfGuardrails $WhatIfGuardrails -PolicyCheck $PolicyCheck -HasArmValidate:$HasArmValidate -HasPolicyCheck:$HasPolicyCheck)) { $subs.Add($s) }
    # DEV-022: the diagnostics of the what-if are part of the evidence; modules it did not evaluate are named, and the preview is recorded as partial (their guardrails stand on the live estate only)
    foreach ($w in @(@('first', $First), @('second', $Second))) {
        $rec = $w[1]; $dc = if ($rec) { [int](Get-Prop $rec 'diagnosticCount' 0) } else { 0 }
        if (-not $rec -or $dc -eq 0) { continue }
        $mods = @(Get-Prop $rec 'skippedModules' @())
        $subs.Add((New-SubCheck -Name "$($w[0]) what-if diagnostics recorded: $(@($mods).Count) module(s) not evaluated (partial preview)" -Status 'info' -Detail "$dc diagnostic(s) ($((@((Get-Prop $rec 'diagnosticsByCode' @{}).Keys) | ForEach-Object { "$_ x $((Get-Prop $rec 'diagnosticsByCode' @{})[$_])" }) -join ', ')); modules NOT reviewed by the what-if: $($mods -join ', '); live guardrails below are the proof for them" -Evidence @{ skippedModules = $mods; diagnosticCount = $dc; potentialChangeCount = (Get-Prop $rec 'potentialChangeCount' 0) }))
    }
    $dwText = if ($Provision -and (Get-Prop $Provision 'demoWarm' '')) { [string]$Provision.demoWarm } else { 'false' }   # DEV-084: a fresh estate is provisioned warm from the start; a record that predates this says false
    $subs.Add((New-SubCheck -Name "azd provision completed with demoWarm=$dwText" -Status $(if ($Provision -and [int]$Provision.exitCode -eq 0) { 'pass' } elseif ($Provision) { 'fail' } else { 'blocked' }) -Detail $(if ($Provision) { "exit $($Provision.exitCode) after $($Provision.minutes) minutes" } else { 'no azd-provision.json' })))
    # reuse mode: a later incremental provision of the kept estate is part of GS-01 (the second what-if below is the one taken after it)
    if ($IncrementalProvision) { $subs.Add((New-SubCheck -Name 'the latest incremental azd provision of the kept estate completed (reuse run)' -Status $(if ([int](Get-Prop $IncrementalProvision 'exitCode' 1) -eq 0) { 'pass' } else { 'fail' }) -Detail "exit $(Get-Prop $IncrementalProvision 'exitCode' '?') after $(Get-Prop $IncrementalProvision 'minutes' '?') minutes, $(Get-Prop $IncrementalProvision 'capturedUtc' '')")) }
    if ($Second) {
        $ok = [int]$Second.unexplainedCount -eq 0
        $subs.Add((New-SubCheck -Name 'second what-if shows only the documented known-noise list (every change matches a row; it need not be empty)' -Status $(if ($ok) { 'pass' } else { 'fail' }) -Detail "changes $($Second.changeCount): known noise $($Second.noiseCount), unexplained $($Second.unexplainedCount); rules seen: $($Second.observedRules -join ', ')" -Evidence @{ unexplained = $Second.unexplained; observedRules = $Second.observedRules; notSeenRules = $Second.notSeenRules }))
    }
    else { $subs.Add((New-SubCheck -Name 'second what-if' -Status 'blocked' -Detail 'no whatif-second.json')) }
    foreach ($l in $Live) { $subs.Add($l) }
    return @($subs)
}

function Complete-SkelGs01 {
    param([Parameter(Mandatory)][string]$Environment)
    $first = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'whatif-first.json')
    $second = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'whatif-second.json')
    $prov = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'azd-provision.json')
    $wg = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'whatif-guardrails.json')
    $guard = @(if ($wg) { @($wg.subChecks | ForEach-Object { New-SubCheck -Name $_.name -Status $_.status -Detail $_.detail }) })
    $av = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'arm-validate.json')
    $pc = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'apim-policy-check.json')
    $inc = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'azd-provision-incremental.json')
    $est = Read-SkelEstate
    if ($inc -and $est -and ((Format-SkelStampValue $inc.capturedUtc) -lt (Format-SkelStampValue $est.createdUtc))) { $inc = $null }   # an incremental provision of an earlier estate is not this estate's (ISO UTC text compares in time order)
    $live = @(Test-SkelLiveGuardrails -Environment $Environment)
    # DEV-052 / DEV-055: the policies and the two model deployments (module foundry-rai) are previewed by the Template-level what-if AND read live on the provisioned estate; a failed read is `blocked`, never a pass
    $live += @(try { Test-SkelLiveFoundryRai -Environment $Environment } catch { New-SubCheck -Name 'live:foundry-rai policies and deployments' -Status 'blocked' -Detail "could not read: $($_.Exception.GetType().Name)" })
    return (Write-CheckResult -Id 'GS-01' -SubChecks @(Get-ProvisionSubChecks -First $first -Second $second -Provision $prov -Live $live -WhatIfGuardrails $guard -ArmValidate $av -HasArmValidate -PolicyCheck $pc -HasPolicyCheck -IncrementalProvision $inc) -Owner 'iac-author (Bicep, what-if noise list: Demo/infra/what-if-known-noise.md gets the observed and not-seen rows)' -Evidence @{ whatIfFirst = 'out/evidence/whatif-first.json'; whatIfSecond = 'out/evidence/whatif-second.json' } -Limitations @(
        'The what-if evidence holds resource types, change types and property paths only; the "confirm by" column of the known-noise list is checked by the deployer by eye.'))
}

function Get-ColdMetrics {
    <# Pure. t0 = start of the first request of the run (client clock); rows = gateway rows; stepStart = the first agent_step_started event time (SQL clock). Intervals in seconds, $null when not measurable. #>
    param([Parameter(Mandatory)][DateTimeOffset]$T0, [object[]]$Rows, [object]$StepStart = $null)
    $first = Get-FirstGatewayOk -Rows $Rows -Since $T0
    $a = if ($first) { [math]::Round(($first - $T0).TotalSeconds, 1) } else { $null }
    $b = if ($first -and $StepStart) { [math]::Round(($first - (ConvertTo-DateTimeOffset $StepStart)).TotalSeconds, 1) } else { $null }
    return @{ registerToFirstToolSec = $a; stepStartToFirstToolSec = $b; firstToolUtc = $(if ($first) { ConvertTo-SkelStamp $first } else { $null }) }
}

function Get-SkelExtractionOutcome {
    <# Pure (DEV-072). How did the extraction step of a presentation end, from the client steps of its run (`Steps` = label -> step line)?
         EXTRACTED      the poll reached EXTRACTED (or later) with no manual-queue overlay;
         needs_human    the poll reached EXTRACTED (or later) AND the manual-queue overlay was set (the designed `needs_human` outcome of the agent: the orchestration enters the manual queue and still records
                        EXTRACTED), or the report counted a `manual_queue_entered` event;
         not-extracted  the poll did not reach EXTRACTED;  unknown  there is no poll step. #>
    param($Steps)
    if ($null -eq $Steps -or -not $Steps.ContainsKey('poll')) { return @{ outcome = 'unknown'; finalState = $null } }
    $poll = $Steps['poll']; $pd = Get-Prop $poll 'detail'
    $final = [string](Get-Prop $pd 'finalState' '')
    if ([string](Get-Prop $poll 'status' '') -ne 'ok' -or $final -notin 'EXTRACTED', 'UNDER_EXAMINATION', 'AWAITING_DECISIONS', 'CLEARED', 'RELEASED', 'REFUSED', 'SEALED') { return @{ outcome = 'not-extracted'; finalState = $final } }
    $mq = [bool](Get-Prop (Get-Prop $pd 'overlays' @{}) 'manual_queue' $false) -or ([bool](Get-Prop $pd 'needsHuman' $false))
    if (-not $mq -and $Steps.ContainsKey('report')) { $mq = @(@(Get-PropPath $Steps['report'] 'detail.events') | Where-Object { $_ -and [string](Get-Prop $_ 'type' '') -eq 'manual_queue_entered' }).Count -gt 0 }
    return @{ outcome = $(if ($mq) { 'needs_human' } else { 'EXTRACTED' }); finalState = $final }
}

function New-SkelExtractionOutcomeSubCheck {
    <# Pure. The info sub-check that records the extraction outcome of one GS-05 run (the final deployment extraction-quality item; never counted in the verdict). #>
    param([Parameter(Mandatory)][string]$Label, [Parameter(Mandatory)]$Outcome)
    $o = [string]$Outcome.outcome
    $text = switch ($o) {
        'EXTRACTED' { 'EXTRACTED (the agent answered completed)' }
        'needs_human' { 'needs_human (manual-queue overlay, then EXTRACTED: a designed outcome, accepted for the timing check)' }
        default { "$o (final state '$($Outcome.finalState)')" }
    }
    return (New-SubCheck -Name "extraction outcome of the $Label run (information for the final deployment extraction-quality item)" -Status 'info' -Detail $text -Evidence @{ outcome = $o; finalState = $Outcome.finalState })
}

function Get-SkelOutcomeDistribution {
    <# Pure. `Outcomes` = outcome strings of the GS-05 runs -> @{ EXTRACTED; needs_human; other; total; text }. #>
    param([string[]]$Outcomes = @())
    $o = @($Outcomes)
    $e = @($o | Where-Object { $_ -eq 'EXTRACTED' }).Count; $n = @($o | Where-Object { $_ -eq 'needs_human' }).Count
    return @{ EXTRACTED = $e; needs_human = $n; other = ($o.Count - $e - $n); total = $o.Count; text = "EXTRACTED $e, needs_human $n, other $($o.Count - $e - $n) of $($o.Count) run(s)" }
}

function Get-SkelGs05TimingSubCheck {
    <# Pure (DEV-071, project decision). The first tool round trip of one GS-05 run: first request of the presentation to the first APIM-served tool call (200), SQL resume included.
       The GATING run (the warm window: DEMO_WARM=true on the estate, SQL paused) passes at or under the threshold and fails over it or when it cannot be measured.
       -InformationOnly (the fully cold figure, the warm run straight after it, the run after the warm-up script): the value is recorded and compared with the threshold in words; status `info`, never a verdict. #>
    param([Parameter(Mandatory)][string]$Name, $Metrics, [Parameter(Mandatory)][int]$ThresholdSeconds, [switch]$InformationOnly, [string]$LogReadFailure = '')
    $v = if ($Metrics) { Get-Prop $Metrics 'registerToFirstToolSec' } else { $null }
    $s = if ($Metrics) { Get-Prop $Metrics 'stepStartToFirstToolSec' } else { $null }
    $detail = "registerToFirstToolSec $(if ($null -eq $v) { 'not measurable' } else { $v }), stepStartToFirstToolSec $(if ($null -eq $s) { 'n/a' } else { $s }); limit $ThresholdSeconds s"
    if ($InformationOnly) {
        $cmp = if ($null -eq $v) { 'not measurable' } elseif ([double]$v -le $ThresholdSeconds) { "within $ThresholdSeconds s" } else { "over $ThresholdSeconds s" }
        return (New-SubCheck -Name $Name -Status 'info' -Detail "$detail; $cmp. Information only: it never fails GS-05." -Evidence $Metrics)
    }
    # DEV-073: a timing that cannot be measured because the gateway logs could not be read (Log Analytics refused, both routes) is `blocked` with the reason, not a failed timing
    if ($null -eq $v -and $LogReadFailure) { return (New-SubCheck -Name $Name -Status 'blocked' -Detail "$detail; $LogReadFailure" -Evidence $Metrics) }
    return (New-SubCheck -Name $Name -Status $(if ($null -ne $v -and [double]$v -le $ThresholdSeconds) { 'pass' } else { 'fail' }) -Detail $detail -Evidence $Metrics)
}

function ConvertTo-SkelInformationSubChecks {
    <# Pure. The functional sub-checks of a run that only informs GS-05 (the cold run, the warm run straight after it): a fail or blocked result is kept as `info` with its own status in the text. #>
    param([object[]]$SubChecks = @(), [Parameter(Mandatory)][string]$Prefix)
    return @(@($SubChecks) | ForEach-Object {
            $st = [string]$_.status
            New-SubCheck -Name "$Prefix$($_.name)" -Status $(if ($st -eq 'pass') { 'pass' } else { 'info' }) -Detail $(if ($st -eq 'pass') { [string]$_.detail } else { "($st, information only) $($_.detail)" }) -Evidence $_.evidence
        })
}

function Get-SkelMinReplicas {
    <# Pure. `properties.template.scale.minReplicas` of a Container App (absent = 0, the Container Apps default). #>
    param($App)
    $m = Get-PropPath $App 'properties.template.scale.minReplicas'
    return $(if ($null -eq $m -or [string]$m -eq '') { 0 } else { [int]$m })
}

function Get-SkelAppMinReplicas {
    <# Read-only (ARM GETs). minReplicas of the Container App whose ingress FQDN is the host of the azd value `UriEnvName` (for example SERVICE_DOCS_SERVICE_URI); $null when it cannot be read. #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$UriEnvName)
    $uri = Get-EnvValue -Name $UriEnvName -Default ''
    if (-not $uri) { return $null }
    $appHost = ([Uri]$uri).Host
    $rg = Get-DemoResourceGroup -Environment $Environment
    foreach ($a in @(Get-SkelEstateResources -ResourceGroup $rg | Where-Object { $_.type -eq 'microsoft.app/containerapps' })) {
        $b = Invoke-Arm -Method GET -IdPath $a.id -ApiVersion '2025-07-01' -AllowFail
        if (Test-AzFailed $b) { continue }
        if ([string](Get-PropPath $b 'properties.configuration.ingress.fqdn') -ieq $appHost) { return (Get-SkelMinReplicas -App $b) }
    }
    return $null
}

function Measure-SkelPresentation {
    <# One timed presentation (register, poll, report) and its first-tool-call metric from the gateway logs. Returns @{ Hp1; Metrics; Subs; Outcome }. GS-05 runs accept the designed needs_human outcome (DEV-072). #>
    param([Parameter(Mandatory)][string]$Environment, [Parameter(Mandatory)][string]$RefPrefix, [Parameter(Mandatory)][string]$Label, [switch]$AcceptNeedsHuman)
    $r = Invoke-SkelHp1Run -Environment $Environment -RefPrefix $RefPrefix -AcceptNeedsHuman:$AcceptNeedsHuman
    $reg = Get-SkelStep -ClientRun $r.Run -Label 'register'; $rep = Get-SkelStep -ClientRun $r.Run -Label 'report'
    $subs = @(Get-Hp1SubChecks -Steps $r.Run.Steps | Where-Object { $_.name -like 'workflow: presentation reached*' -or $_.name -like 'register:*' })
    $outcome = Get-SkelExtractionOutcome -Steps $r.Run.Steps
    $t0 = if ($reg -and (Get-PropPath $reg 'detail.t0Utc')) { ConvertTo-DateTimeOffset (Get-PropPath $reg 'detail.t0Utc') } else { $null }
    if (-not $t0) { return @{ Hp1 = $r; Metrics = $null; Outcome = $outcome; Subs = @($subs + (New-SubCheck -Name "$Label timing" -Status 'blocked' -Detail 'no t0 from the register step')) } }
    $w = Wait-ApimGatewayRows -Since $t0 -Until { param($rows) $null -ne (Get-FirstGatewayOk -Rows $rows -Since $t0) }
    $stepStart = @((Get-PropPath $rep 'detail.events') | Where-Object { $_.type -eq 'agent_step_started' } | Sort-Object { $_.first }) | Select-Object -First 1
    $m = Get-ColdMetrics -T0 $t0 -Rows $w.Rows -StepStart $(if ($stepStart) { $stepStart.first } else { $null })
    return @{ Hp1 = $r; Metrics = $m; Outcome = $outcome; Subs = $subs; LogReadFailure = [string](Get-Prop $w 'BlockReason' (Get-Prop $w 'LogReadFailure' '')) }
}

function Get-SkelWarmAppsMinReplicas {
    <# Read-only (ARM). minReplicas of every warm app (Get-SkelWarmApps) of the estate, by the Container App name `ca-<key>-<env>`: an ordered map key -> minReplicas, $null for an app that is not there or cannot be read
       (unknown is not warm). One resource listing, one GET per warm app. #>
    param([Parameter(Mandatory)][string]$Environment)
    $rg = Get-DemoResourceGroup -Environment $Environment
    $apps = @(Get-SkelEstateResources -ResourceGroup $rg | Where-Object { $_.type -eq 'microsoft.app/containerapps' })
    $map = [ordered]@{}
    foreach ($k in (Get-SkelWarmApps)) {
        $map[$k] = $null
        $a = $apps | Where-Object { $_.name -eq "ca-$k-$Environment" } | Select-Object -First 1
        if (-not $a) { continue }
        $b = Invoke-Arm -Method GET -IdPath $a.id -ApiVersion '2025-07-01' -AllowFail
        if (-not (Test-AzFailed $b)) { $map[$k] = (Get-SkelMinReplicas -App $b) }
    }
    return $map
}

function Get-SkelWarmState {
    <# Read-only. Is the estate in the demo-window (warm) configuration? `envWarm` = DEMO_WARM=true in the azd environment (process values after Sync-SkelEnv); the replicas are read from ARM: minReplicas >= 1 on ALL SIX apps that carry
       `warm: true` (docs-service, mcp-adapters and the four simulators; DEV-084: it used to read only the first two).
       Returns @{ envWarm; docsService; mcpAdapters; apps (key -> minReplicas); notWarm (the keys that are not at 1 or more, or cannot be read); warm }; a replica count that cannot be read is $null and `warm` is then $false
       (unknown is not warm). #>
    param([Parameter(Mandatory)][string]$Environment)
    $read = try { Get-SkelWarmAppsMinReplicas -Environment $Environment } catch { $null }
    $map = [ordered]@{}
    foreach ($k in (Get-SkelWarmApps)) { $map[$k] = $(if ($null -ne $read -and $read.Contains($k)) { $read[$k] } else { $null }) }
    $notWarm = @((Get-SkelWarmApps) | Where-Object { $null -eq $map[$_] -or [int]$map[$_] -lt 1 })
    $envWarm = Test-SkelDemoWarm
    return @{ envWarm = $envWarm; docsService = $map['docs-service']; mcpAdapters = $map['mcp-adapters']; apps = $map; notWarm = @($notWarm); warm = ($envWarm -and $notWarm.Count -eq 0) }
}

function Get-SkelWarmText {
    <# Pure. One line with the minReplicas of the warm apps of a warm state (`apps` map), or of the two named ones when only those are known. #>
    param($State)
    $apps = Get-Prop $State 'apps'
    if ($apps -and @($apps.Keys).Count -gt 0) { return ((@($apps.Keys) | ForEach-Object { "$_ $(if ($null -eq $apps[$_]) { 'unreadable' } else { $apps[$_] })" }) -join ', ') }
    return "docs-service $(Get-Prop $State 'docsService' 'unreadable'), mcp-adapters $(Get-Prop $State 'mcpAdapters' 'unreadable')"
}

function Get-SkelLatestWarmup {
    <# The newest `.azure/<env>/warmup-*.json` written by warm-up.ps1 (timings and statuses only), or $null. #>
    param([Parameter(Mandatory)][string]$Environment)
    $dir = Get-AzdEnvDir $Environment
    if (-not (Test-Path $dir)) { return $null }
    $f = @(Get-ChildItem -Path $dir -Filter 'warmup-*.json' -File -ErrorAction SilentlyContinue | Sort-Object Name) | Select-Object -Last 1
    if (-not $f) { return $null }
    try { return (Get-Content $f.FullName -Raw | ConvertFrom-Json -AsHashtable -Depth 8) } catch { return $null }
}

function Get-SkelClamAvWarmSubCheck {
    <# Pure (project decision). The ClamAV warm call of warm-up.ps1 as an INFORMATION sub-check, never a defect: `GET /docs/scan/status` needs a platform role (Svc.Workflow or Svc.Workbench) that the operator does not hold, so a
       401 / 403 (`mode unauthenticated`, ready False) is the expected answer; warm-up.ps1 then waits the settle time after a cold docs-service start. 200 = clamd answered VERSION (daemon ready). #>
    param($Warmup)
    $c = Get-Prop $Warmup 'clamav'
    $name = 'ClamAV warm call of warm-up.ps1 (information: GET /docs/scan/status needs a platform role)'
    if ($null -eq $c) { return (New-SubCheck -Name $name -Status 'info' -Detail 'no ClamAV warm call recorded (no warm-up report, or SERVICE_DOCS_SERVICE_URI is not set)') }
    $st = [string](Get-Prop $c 'status' '?'); $mode = [string](Get-Prop $c 'mode' '?'); $ready = [bool](Get-Prop $c 'ready' $false)
    $why = if ($ready) { 'clamd answered: the daemon is ready' } elseif ($mode -eq 'unauthenticated') { "HTTP $st is expected from the operator machine (no platform role); the settle wait of $(Get-Prop $c 'settleSec' 0) s stood in for the readiness proof. Not a defect" } else { "HTTP $st, mode ${mode}: the daemon was not proven ready" }
    return (New-SubCheck -Name $name -Status 'info' -Detail "status $st, mode $mode, ready $ready, attempts $(Get-Prop $c 'attempts' '?'): $why" -Evidence @{ status = $st; mode = $mode; ready = $ready })
}

function Get-SkelFirstHp1ColdSubCheck {
    <# The fully cold figure, INFORMATION only (project decision: no extra wait for SQL to pause). It comes from the first HP-1 upload of the estate (GS-04): first request to the first APIM 200, measured from the gateway logs.
       `Evidence` = out/evidence/hp1-estate-first.json (t0Utc and the agent step start); `Rows` = the gateway rows since t0 ($null when they could not be read). #>
    param($Evidence, $Rows, [int]$ThresholdSeconds = 90, [string]$LogReadFailure = '')
    $name = 'the fully cold first tool round trip of the estate: the first HP-1 upload of GS-04 (information only; no extra wait)'
    if (-not $Evidence -or -not (Get-Prop $Evidence 't0Utc')) { return (New-SubCheck -Name $name -Status 'info' -Detail 'not available: no HP-1 run of this estate recorded a start time (run GS-04 first)') }
    if ($null -eq $Rows) { return (New-SubCheck -Name $name -Status 'info' -Detail "not measurable: $(if ($LogReadFailure) { $LogReadFailure } else { 'the gateway logs could not be read' })") }
    $m = Get-ColdMetrics -T0 (ConvertTo-DateTimeOffset (Get-Prop $Evidence 't0Utc')) -Rows @($Rows) -StepStart (Get-Prop $Evidence 'stepStartUtc')
    $sub = Get-SkelGs05TimingSubCheck -Name $name -Metrics $m -ThresholdSeconds $ThresholdSeconds -InformationOnly
    $sub.detail = "$($sub.detail) First HP-1 of the estate: the replicas and SQL may or may not have been cold, so this is a figure, not a controlled cold measurement."
    return $sub
}

function Invoke-SkelCheckColdStart {
    <#
    .SYNOPSIS GS-05, rule of the project decisions: the demo runs WARM, so GS-05 passes or fails on the warm estate; there is NO SQL-pause wait and no cold run (the SQL resume case is not tested).
    .DESCRIPTION
      Sequence:
        1. the estate must be warm: DEMO_WARM=true in the azd environment AND minReplicas >= 1 on all SIX apps that carry `warm: true` (docs-service, mcp-adapters and the four simulators; read from ARM). DEV-084: a fresh
           estate is provisioned warm from the start (the Env phase sets DEMO_WARM=true before the first provision), so this step only VERIFIES the warm state and records it (`warm` in out/estate.json): no second provision.
           When the estate is not warm (an estate provisioned cold, or -NoWarmFromStart) the Gate asks, `azd env set DEMO_WARM true` and `azd provision --no-state` run (IaC and estate agree; no `az containerapp update`, no drift),
           and the replicas are read again;
        2. warm-up.ps1 (health hops, SQL resume through the job, docs-service last with the ClamAV warm call);
        3. the GATING run (GS-WARMWIN): first request of a new presentation to the first APIM-served tool call (200) <= the threshold (90 s). needs_human (manual-queue overlay, then EXTRACTED) is accepted for the timing;
        4. information only: the fully cold figure of the estate, taken from the first HP-1 upload of GS-04 (no wait, no extra run), and the ClamAV warm-call mode of warm-up.ps1.
      DEMO_WARM is NOT restored here: the estate stays warm (that is what the next incremental provision must keep). `postdown` resets it to false at teardown; the Teardown phase sets it again afterwards.
      -SkipWarmupVariant skips everything (GS-05 is then `blocked`, never `pass`). The metric is the time from the first request of the run to the first APIM-served tool call (200) in the gateway logs.
    #>
    param([Parameter(Mandatory)][string]$Environment, [int]$ThresholdSeconds = 90, [switch]$SkipWarmupVariant, [scriptblock]$ConfirmProvision = { $false })
    $subs = [System.Collections.Generic.List[hashtable]]::new(); $ev = [ordered]@{ thresholdSec = $ThresholdSeconds; rule = 'warm window (DEMO_WARM=true, after warm-up.ps1): pass or fail; the fully cold figure (first HP-1 upload) is information only; the SQL resume is not tested' }
    $outcomes = [System.Collections.Generic.List[string]]::new()
    $title = 'warm window (DEMO_WARM=true, warm-up script, gating run)'
    if ($SkipWarmupVariant) { $subs.Add((New-SubCheck -Name $title -Status 'blocked' -Detail '-SkipWarmupVariant: the warm-window measurement that GS-05 passes or fails on is not recorded')) }
    else {
        $ready = $true
        $ws = Get-SkelWarmState -Environment $Environment
        $ev.warmBefore = $ws
        if ($ws.warm) {
            $subs.Add((New-SubCheck -Name 'the estate is warm (DEMO_WARM=true, minReplicas >= 1 on the six warm apps, read from ARM): no DEMO_WARM provision is needed' -Status 'pass' -Detail "minReplicas: $(Get-SkelWarmText -State $ws)"))
            $null = Set-SkelEstateWarm -Warm $true -State $ws -Source 'verified-by-gs05'
        }
        elseif (-not (& $ConfirmProvision)) { $ready = $false; $subs.Add((New-SubCheck -Name $title -Status 'blocked' -Detail 'the azd provision with DEMO_WARM=true was not approved: the warm-window measurement that GS-05 passes or fails on is not recorded')) }
        else {
            Set-AzdEnvValue -Name 'DEMO_WARM' -Value 'true' -Environment $Environment   # stays true: the estate stays warm; postdown (teardown) resets it
            try {
                $prov = Invoke-SkelProvision -Environment $Environment -LogName 'azd-provision-demowarm' -NoState   # --no-state: ARM really runs; DEMO_WARM -> main.bicepparam -> minReplicas (no az containerapp update, no drift)
                $ev.demoWarmProvision = $prov
                $subs.Add((New-SubCheck -Name 'azd provision with DEMO_WARM=true completed (the demo-window configuration, by IaC)' -Status 'pass' -Detail "exit $($prov.exitCode) after $($prov.minutes) minutes"))
                Sync-SkelEnv -Environment $Environment
                $ws2 = Get-SkelWarmState -Environment $Environment
                $ev.warmReplicas = [ordered]@{ docsService = $ws2.docsService; mcpAdapters = $ws2.mcpAdapters; apps = (Get-Prop $ws2 'apps') }
                $notWarm2 = @(Get-Prop $ws2 'notWarm' @())
                $subs.Add((New-SubCheck -Name 'the estate is warm: minReplicas >= 1 on the six warm apps (read from ARM)' -Status $(if ($ws2.warm) { 'pass' } elseif (@($notWarm2 | Where-Object { $null -eq (Get-Prop (Get-Prop $ws2 'apps' @{}) $_) }).Count -gt 0 -or $null -eq $ws2.docsService -or $null -eq $ws2.mcpAdapters) { 'blocked' } else { 'fail' }) -Detail "minReplicas: $(Get-SkelWarmText -State $ws2)$(if ($notWarm2.Count -gt 0) { '; not warm or unreadable: ' + ($notWarm2 -join ', ') })"))
                $null = Set-SkelEstateWarm -Warm ([bool]$ws2.warm) -State $ws2 -Source 'demo-warm-provision'
            }
            catch { $ready = $false; $subs.Add((New-SubCheck -Name 'azd provision with DEMO_WARM=true completed (the demo-window configuration, by IaC)' -Status 'fail' -Detail (Hide-Secrets $_.Exception.Message))) }
        }
        if ($ready) {
            if (-not $ev.Contains('warmReplicas')) { $ev.warmReplicas = [ordered]@{ docsService = $ws.docsService; mcpAdapters = $ws.mcpAdapters; apps = (Get-Prop $ws 'apps') } }
            # 2. warm-up.ps1 (the demo-window procedure): health hops, SQL resume, docs-service LAST, ClamAV warm call
            $sw = [Diagnostics.Stopwatch]::StartNew(); $warmupOk = $false; $warmupErr = ''
            try { & (Join-Path (Get-DemoRoot) 'scripts/hooks/warm-up.ps1') -EnvironmentName $Environment | Out-Null; $warmupOk = $true } catch { $warmupErr = $_.Exception.Message }
            $ev.warmupScriptSeconds = [math]::Round($sw.Elapsed.TotalSeconds, 1)
            $subs.Add((New-SubCheck -Name 'warm-up.ps1 ran (health hops, SQL resume through the job, docs-service last with the ClamAV warm call)' -Status $(if ($warmupOk) { 'pass' } else { 'fail' }) -Detail $(if ($warmupOk) { "$($ev.warmupScriptSeconds) s" } else { Hide-Secrets $warmupErr })))
            $subs.Add((Get-SkelClamAvWarmSubCheck -Warmup (Get-SkelLatestWarmup -Environment $Environment)))
            # 3. the gating run, straight after the warm-up
            $g = Measure-SkelPresentation -Environment $Environment -RefPrefix 'GS-WARMWIN' -Label 'warm window' -AcceptNeedsHuman
            foreach ($s in $g.Subs) { $subs.Add($s) }
            $ev.warmWindow = $g.Metrics
            $subs.Add((Get-SkelGs05TimingSubCheck -Name "warm window (DEMO_WARM=true, after warm-up.ps1): first tool round trip (first request to first APIM 200) under $ThresholdSeconds s" -Metrics $g.Metrics -ThresholdSeconds $ThresholdSeconds -LogReadFailure ([string](Get-Prop $g 'LogReadFailure' ''))))
            $subs.Add((New-SkelExtractionOutcomeSubCheck -Label 'warm window' -Outcome $g.Outcome)); $outcomes.Add([string]$g.Outcome.outcome)
            $subs.Add((New-SubCheck -Name 'DEMO_WARM stays true while the estate stays (not restored here)' -Status 'info' -Detail 'minReplicas 1 on the warm apps costs a little per hour; the Teardown phase (postdown) resets DEMO_WARM to false. An incremental provision keeps the estate warm.'))
        }
    }
    # 4. information only: the fully cold figure, from the first HP-1 upload of the estate
    try {
        $first = Read-SkelJson -Path (Join-Path (Get-SkelDir 'evidence') 'hp1-estate-first.json')
        $rows = $null; $lf = ''
        if ($first -and (Get-Prop $first 't0Utc')) { Reset-LogReadState; $rows = Get-ApimGatewayRows -Since (ConvertTo-DateTimeOffset (Get-Prop $first 't0Utc')); $lf = Get-SkelLogReadFailure }
        $coldSub = Get-SkelFirstHp1ColdSubCheck -Evidence $first -Rows $rows -ThresholdSeconds $ThresholdSeconds -LogReadFailure $lf
        $subs.Add($coldSub); $ev.coldFirstHp1 = $coldSub.evidence
    }
    catch { $subs.Add((New-SubCheck -Name 'the fully cold first tool round trip of the estate (information only)' -Status 'info' -Detail "not read: $(Hide-Secrets $_.Exception.Message)")) }
    $dist = Get-SkelOutcomeDistribution -Outcomes @($outcomes)
    $ev.extractionOutcomes = $dist
    $subs.Add((New-SubCheck -Name 'extraction outcome of the GS-05 gating run (information for the final deployment extraction-quality item)' -Status 'info' -Detail $dist.text -Evidence $dist))
    $null = Write-SkelEvidence -Name 'cold-start' -Object $ev
    return (Write-CheckResult -Id 'GS-05' -SubChecks @($subs) -Owner 'developer (warm-up, readiness, ClamAV start: the implementation), iac-author (demoWarm minReplicas) or the user (threshold)' -Evidence $ev -Limitations @(
        'Rule (project decisions): the demo runs warm (DEMO_WARM=true), so GS-05 passes or fails on the warm estate: first request of a new presentation to the first APIM-served tool call <= 90 s, after warm-up.ps1. The SQL resume case is NOT tested (no SQL-pause wait). The fully cold figure is the first HP-1 upload of GS-04, recorded as information only.'
        'needs_human (manual-queue overlay, then EXTRACTED) is a designed outcome of the agent: the tool round trip happened, so it does not fail the timing check. GS-04 (HP-1) still requires EXTRACTED.'
        'The ClamAV warm call of warm-up.ps1 answers 401 from the operator machine (the route needs a platform role): recorded as information, not a defect; the settle wait stands in for the readiness proof.'
        'The repeat runs use the same five documents: Document Intelligence is served from the SHA-256 layout cache (T12), so the timings exclude a Layout call.'))
}
